"""Host-side upgrade supervisor. Deliberately independent of Django and its worker."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

DEPLOY = Path(__file__).resolve().parent
if __package__:
    from .image_extraction import SLOW_QUOTA, Extraction
else:
    # The installer invokes this trusted host script with python3 -I.
    sys.path.insert(0, str(DEPLOY))
    from image_extraction import SLOW_QUOTA, Extraction

DOCKER = ["docker"] if not hasattr(os, "geteuid") or os.geteuid() == 0 else ["sudo", "docker"]
MIB = 1024 * 1024
DEFERRED, ATTENTION = 75, 76


def output(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, text=True, timeout=10).strip()


def atomic_write(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(data)
    try:
        os.chmod(handle.name, mode)
        os.replace(handle.name, path)
    finally:
        Path(handle.name).unlink(missing_ok=True)


def settings(data):
    return dict(line.split("=", 1) for line in data.decode().splitlines()
                if re.match(r"^[A-Z][A-Z0-9_]*=", line))


def updated_env(original, defaults, image):
    lines = original.decode().splitlines()
    current = settings(original)
    lines.extend(f"{k}={v}" for k, v in settings(defaults).items() if k not in current)
    lines = [line for line in lines if not line.startswith("BUMBLECD_IMAGE=")]
    return ("\n".join([*lines, "BUMBLECD_IMAGE=" + image, ""])).encode()


def memory():
    values = {line.split(":")[0]: int(line.split()[1]) // 1024
              for line in Path("/proc/meminfo").read_text().splitlines()
              if line.startswith(("MemTotal:", "MemAvailable:"))}
    return values["MemTotal"], values["MemAvailable"]


def ticks():
    # Include steal time in unavailable CPU capacity on shared VMs.
    counts = list(map(int, Path("/proc/stat").read_text().splitlines()[0].split()[1:9]))
    return sum(counts), counts[3] + counts[4]


def pressure(previous, current, total, available):
    elapsed, idle = current[0] - previous[0], current[1] - previous[1]
    if elapsed <= 0 or idle < elapsed * 0.15:
        return "less than 15% CPU headroom"
    if available < min(512, max(128, total // 6)):
        return f"only {available} MiB memory available"
    for resource, limit in (("memory", 5), ("io", 15)):
        path = Path("/proc/pressure") / resource
        if path.exists():
            match = re.search(r"^full avg10=([0-9.]+)", path.read_text(), re.M)
            if match and float(match[1]) >= limit:
                return f"high {resource} pressure"
    return ""


def routes(labels, caddy):
    """Only local ingress. Never resolve a tenant's address or follow its redirects."""
    hosts = set()
    for key, rule in labels.items():
        if key.startswith("traefik.http.routers.") and key.endswith(".rule"):
            prefix = re.search(r"Path\(`(/[a-zA-Z0-9._~/-]*)`\)", rule)
            path = prefix[1] if prefix else "/"
            tls = caddy or labels.get(key[:-4] + "tls") == "true"
            for host in re.findall(r"Host\(`([a-zA-Z0-9.-]+)`\)", rule):
                if len(host) > 253 or ".." in path.split("/"):
                    raise ValueError("Invalid application route")
                hosts.add((host.lower(), path, tls))
    return hosts


def probe(route):
    host, path, tls = route
    scheme, port = ("https", 443) if tls else ("http", 80)
    result = output(
        "curl", "-q", "--silent", "--noproxy", "*", "--head", "--max-time", "4",
        "--resolve", f"{host}:{port}:127.0.0.1", "--output", os.devnull,
        "--write-out", "%{http_code} %{time_total}", f"{scheme}://{host}{path}",
    )
    code, seconds = result.split()
    return int(code), float(seconds)


class Guard:
    def __init__(self, caddy):
        self.caddy = caddy
        self.previous = ticks()
        total, available = memory()
        self.adapt(total, available)
        self.inventory = None
        self.nodes = set()
        self.services = {}
        self.targets = set()
        self.baseline = {}
        self.resource_pressure = False

    def adapt(self, total, available):
        self.total = total
        self.small = total < 2048 or available < 512 or (os.cpu_count() or 1) < 3
        self.interval = 6 if self.small else 4

    def membership(self):
        rows = output(*DOCKER, "node", "ls", "--format", "{{.ID}} {{.Status}} {{.Availability}}")
        ready = set()
        for line in rows.splitlines():
            node, status, availability = line.split()
            if availability == "Active":
                if status != "Ready":
                    return f"active Swarm node {node} is not ready"
                ready.add(node)
        if not rows or not self.nodes <= ready:
            return "Swarm membership changed"
        self.nodes = ready
        return ""

    def workloads(self):
        rows = output(*DOCKER, "service", "ls", "--format", "{{.ID}} {{.Replicas}}")
        live = {}
        for line in rows.splitlines():
            service, counts, *rest = line.split()
            if "completed)" in rest:  # Swarm jobs finish by design.
                continue
            live[service] = tuple(map(int, counts.split("/")))
        active = {key for key, (_, desired) in live.items() if desired}
        for service, expected in self.services.items():
            running, desired = live.get(service, (0, 0))
            if desired < expected or running < desired:
                return f"service {service} below its expected replica count"
        if self.inventory != active:
            tracked, targets = {}, set()
            if active:
                data = output(*DOCKER, "service", "inspect", "--format",
                              "{{.ID}} {{json .Spec.Labels}}", *sorted(active))
                seen = set()
                for line in data.splitlines():
                    full_id, raw = line.split(" ", 1)
                    key = full_id[:12]
                    seen.add(key)
                    labels = json.loads(raw) or {}
                    if not any(labels.get(p + ".managed") == "true" for p in ("bumblecd", "waggle")):
                        continue
                    running, desired = live[key]
                    if running < desired:
                        return f"service {key} below its expected replica count"
                    tracked[key] = desired
                    targets.update(routes(labels, self.caddy))
                if seen != active or not self.services.keys() <= tracked.keys():
                    return "Swarm inventory changed during inspection"
            self.inventory = active
            self.services, self.targets = tracked, targets
            print(f"Protecting {len(tracked)} Swarm services and {len(targets)} HTTP routes.")
        # Submit only one small batch at a time. Stop immediately on failure
        # rather than queuing every domain while the gateway is already slow.
        width = 1 if self.small else 3
        targets = sorted(self.targets)
        with ThreadPoolExecutor(max_workers=width) as pool:
            for offset in range(0, len(targets), width):
                group = targets[offset:offset + width]
                for index, (code, seconds) in enumerate(pool.map(probe, group)):
                    route = group[index]
                    reason = self.evaluate(route, code, seconds)
                    if reason:
                        return reason
        return ""

    def evaluate(self, route, code, seconds):
        # An API root can legitimately return 401, 404 or 405.
        if not 200 <= code < 500 or code in (408, 429) or seconds >= 2:
            return f"{route[0]} HTTP {code}, {seconds:.2f}s"
        previous = self.baseline.get(route)
        if previous and (code != previous[0] or seconds > max(1, 4 * previous[1])):
            return f"{route[0]} response changed (HTTP {code}, {seconds:.2f}s)"
        self.baseline.setdefault(route, (code, seconds))
        return ""

    def sample(self):
        self.resource_pressure = False
        try:
            current = ticks()
            previous, self.previous = self.previous, current
            total, available = memory()
            self.adapt(total, available)
            resource = pressure(previous, current, total, available)
            reason = ""
            for path in (DEPLOY, Path("/var/lib/docker")):
                if path.exists() and shutil.disk_usage(path).free < 512 * MIB:
                    reason = f"less than 512 MiB free disk space on {path}"
            failure = self.membership() or self.workloads() or reason
            self.resource_pressure = bool(resource and not failure)
            return failure or resource
        except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError) as exc:
            return f"availability check failed ({type(exc).__name__})"


class PullBudget:
    """One clock for the entire pull, including retries and recovery checks."""

    INITIAL = 20 * 60
    GRACE = 5 * 60
    MAXIMUM = 60 * 60

    def __init__(self):
        self.started = time.monotonic()
        self.deadline = self.started + self.INITIAL
        self.last_scope = None
        self.layer_bytes = {}
        self.next_log = 0

    def expired(self, limiter=None):
        now = time.monotonic()
        limit = self.started + self.MAXIMUM
        if now >= self.deadline:
            return True
        if not limiter or self.deadline == limit:
            return False
        progress = limiter.progress()
        if not progress:
            return False

        # A new worker establishes a baseline. Replaying the same bytes on a
        # retry must not keep a stalled layer alive.
        scope, chain, count = progress
        previous = self.layer_bytes.get(chain, 0)
        self.layer_bytes[chain] = max(previous, count)
        advancing = scope == self.last_scope and count > previous
        self.last_scope = scope
        if advancing and now + self.GRACE > self.deadline:
            self.deadline = min(limit, now + self.GRACE)
            if now >= self.next_log:
                print(f"Image extraction progressing ({count} bytes in current layer). "
                      f"Extended pull budget to {self.deadline - self.started:.0f}s total.")
                self.next_log = now + self.GRACE
        return False


class Upgrade:
    def __init__(self, env, old, image, version):
        self.env, self.old, self.image, self.version = env, old, image, version
        self.original = env.read_bytes()
        config = settings(self.original)
        self.port = int(config.get("BUMBLECD_HTTP_PORT", "8000").split(":")[-1])
        self.timeout = int(os.getenv("BUMBLECD_HEALTH_TIMEOUT", "180"))
        self.guard = Guard(config.get("BUMBLECD_CADDY_EDGE") == "1")
        self.compose = [*DOCKER, "compose", "--env-file", str(env), "-f", str(DEPLOY / "docker-compose.yml")]
        self.paused = False
        self.pull_budget = None

    def status(self, paused):
        if self.paused == paused:
            return
        self.paused = paused
        if os.getenv("BUMBLECD_UPGRADE_MANAGED") == "1":
            state = DEPLOY.parent / ".upgrade/status/state"
            phase = "paused" if paused else "running"
            atomic_write(state, f"{phase} {self.version}\n".encode(), 0o644)

    def checkpoint(self, stage):
        print(f"Checking availability before {stage}.")
        deadline = time.monotonic() + 120
        good = 0
        while time.monotonic() < deadline:
            time.sleep(self.guard.interval)
            reason = self.guard.sample()
            if reason:
                print(f"Paused before {stage}: {reason}.")
                self.status(True)
                good = 0
            else:
                good += 1
                if good >= 2:
                    self.status(False)
                    return True
        return False

    def watch_pull(self, child, limiter):
        bad = good = 0
        slowed = None
        deadline = 0
        while True:
            try:
                return child.wait(timeout=self.guard.interval) == 0
            except subprocess.TimeoutExpired:
                pass
            if self.pull_budget and self.pull_budget.expired(limiter):
                print("Image pull exceeded its time budget.")
                break
            reason = self.guard.sample()
            if reason:
                print(f"During upgrade: {reason}.")
            bad = bad + 1 if reason else 0
            good = 0 if reason else good + 1
            scope = limiter.scope if limiter else None
            if slowed and good >= 2:
                limiter.adjust(slowed, False)
                slowed = None
                self.status(False)
                print("Extraction checks recovered.")
            # Only CPU, memory and I/O pressure qualify for the longer recovery
            # window. Losing a route, disk space, a replica or a node never does.
            if reason and self.guard.resource_pressure and scope:
                if slowed != scope and limiter.adjust(scope, True):
                    print("Keeping extraction at 0.2% of one CPU while resource pressure clears.")
                    self.status(True)
                    if not slowed:
                        deadline = time.monotonic() + 120
                    slowed = scope
                if slowed == scope and limiter.limited(scope, SLOW_QUOTA) and time.monotonic() < deadline:
                    continue
            if bad >= 2:
                print("Stopping image pull until workloads recover.")
                break
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
        self.status(True)
        return False

    def monitored(self, args, *, pull=False, image=None):
        # Only a pull may be interrupted. Never freeze a database writer or
        # block recovery of the dashboard partway through Compose replacement.
        env = dict(os.environ, BUMBLECD_IMAGE=image or self.old)
        limiter = None
        if pull and self.guard.small:
            limiter = Extraction.prepare(self.image, self.guard.total)
            if not limiter:
                print("Extraction limits unavailable. Using monitored pull with cancellation.")
        with subprocess.Popen(args, env=env, stdin=subprocess.DEVNULL) as child:
            if pull:
                with limiter or nullcontext():
                    return self.watch_pull(child, limiter)
            while True:
                try:
                    return child.wait(timeout=self.guard.interval) == 0
                except subprocess.TimeoutExpired:
                    reason = self.guard.sample()
                    if reason:
                        print(f"During upgrade: {reason}.")

    def ready(self):
        try:
            code = output("curl", "-q", "-s", "--noproxy", "*", "--max-time", "4",
                          "-H", "Host: localhost", "-H", "X-Forwarded-Proto: https",
                          "--output", os.devnull, "--write-out", "%{http_code}",
                          f"http://127.0.0.1:{self.port}/readyz")
            return code == "200" and bool(output(*self.compose, "ps", "--status", "running", "-q", "worker"))
        except subprocess.SubprocessError:
            return False

    def start(self, image):
        if not self.monitored([*self.compose, "up", "-d", "--no-build", "web", "worker"], image=image):
            return False
        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            if self.ready():
                return True
            reason = self.guard.sample()
            if reason:
                print(f"Waiting for control-plane readiness: {reason}.")
            time.sleep(3)
        return False

    def run(self):
        self.pull_budget = PullBudget()
        for attempt in range(5):
            if not self.checkpoint("image pull"):
                return DEFERRED
            if self.pull_budget.expired():
                return DEFERRED
            if self.monitored([*DOCKER, "pull", "--quiet", self.image], pull=True):
                break
            if self.pull_budget.expired():
                return DEFERRED
            if attempt < 4:
                time.sleep(5 * 2**attempt)
        else:
            if self.paused:
                return DEFERRED
            raise RuntimeError("Image pull failed after five attempts.")

        if not self.checkpoint("backup"):
            return DEFERRED
        print("Backing up the database and environment.")
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        atomic_write(self.env.with_name(self.env.name + ".bak-" + stamp), self.original)
        execute = [*self.compose, "exec", "-T", "web"]
        manage = [*execute, "nice", "-n", "15" if self.guard.small else "10", "python", "manage.py"]
        folder = "/var/lib/bumblecd/backups"
        output(*execute, "mkdir", "-p", "-m", "700", folder)
        # One Django startup instead of two, using the running release's backend.
        backup = (
            "from django.core.management import call_command\n"
            "from django.db import connection\n"
            "suffix = {'sqlite':'sqlite3', 'postgresql':'pgdump'}[connection.vendor]\n"
            f"call_command('backup_data', '{folder}/pre-upgrade-{stamp}.' + suffix)"
        )
        if not self.monitored([*manage, "shell", "-c", backup]):
            raise RuntimeError("Database backup failed.")
        if not self.checkpoint("control-plane replacement"):
            return DEFERRED
        if self.env.read_bytes() != self.original:
            raise RuntimeError("Environment changed during upgrade. Retry with the new configuration.")
        defaults = DEPLOY / ".env.example"
        atomic_write(self.env, updated_env(self.original, defaults.read_bytes() if defaults.exists() else b"", self.image))
        print("Replacing the control plane.")
        try:
            healthy = self.start(self.image)
            if healthy:
                recovered = self.checkpoint("completion")
                healthy = self.ready()
        except (OSError, subprocess.SubprocessError):
            healthy = False
        if not healthy:
            print("Control plane unhealthy. Restoring previous environment and image.")
            atomic_write(self.env, self.original)
            if self.start(self.old):
                raise RuntimeError("Upgrade failed and was rolled back.")
            raise RuntimeError("Rollback unhealthy. Check the Compose logs.")
        if not recovered:
            return ATTENTION
        print("Upgrade healthy.")
        return 0


if __name__ == "__main__":
    try:
        result = Upgrade(Path(sys.argv[1]), *sys.argv[2:]).run()
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError) as error:
        sys.exit(f"Upgrade failed: {error}")
    if result == DEFERRED:
        print("Upgrade deferred. Existing control plane retained. Retry when stable.")
    elif result == ATTENTION:
        print("New control plane healthy but workloads need attention. Check service health.")
    sys.exit(result)
