"""Limit only a verified containerd decompressor during a BumbleCD image pull."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import threading
from pathlib import Path

PROC = Path("/proc")
SLICE = Path("/sys/fs/cgroup/system.slice")
SERVICE = SLICE / "containerd.service"
BLOBS = Path("/var/lib/containerd/io.containerd.content.v1.content/blobs/sha256")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
ERRORS = (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError)
SLOW_QUOTA = 2000  # microseconds per second, 0.2% of one CPU
SNAPSHOT_TIMEOUT = 12


def command(*args, timeout=3):
    return subprocess.check_output(
        args, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=timeout
    ).strip()


def metadata(digest):
    # Read only small OCI metadata blobs. Never decompress or hash image layers here.
    if not DIGEST.fullmatch(digest):
        raise ValueError("Invalid OCI digest")
    with (BLOBS / digest[7:]).open("rb") as stream:
        data = stream.read(2 * 1024 * 1024 + 1)
    if len(data) > 2 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != digest[7:]:
        raise ValueError("Unverified OCI metadata")
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError("Invalid OCI metadata")
    return result


def layer_chains(digest):
    """containerd names an extraction snapshot after the cumulative OCI chain ID."""
    manifest = metadata(digest)
    if "manifests" in manifest:
        arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
        matches = [item["digest"] for item in manifest["manifests"]
                   if item["platform"]["os"] == "linux" and item["platform"]["architecture"] == arch]
        if len(matches) != 1:
            raise ValueError("Ambiguous platform")
        manifest = metadata(matches[0])
    layers = manifest["layers"]
    diffs = metadata(manifest["config"]["digest"])["rootfs"]["diff_ids"]
    if len(layers) != len(diffs):
        raise ValueError("Inconsistent image layers")
    chains = {}
    chain = ""
    for index, diff in enumerate(diffs):
        blob = layers[index]["digest"]
        if not DIGEST.fullmatch(diff) or not DIGEST.fullmatch(blob):
            raise ValueError("Invalid layer")
        if chain:
            chain = "sha256:" + hashlib.sha256(f"{chain} {diff}".encode()).hexdigest()
        else:
            chain = diff
        chains[chain] = blob[7:]
    return chains


def extract_chain():
    # Listing snapshots competes with layer writes on small managers. A timeout
    # leaves ownership unknown, so rediscover the worker on the next poll.
    try:
        rows = command("ctr", "--namespace", "moby", "snapshots", "ls", timeout=SNAPSHOT_TIMEOUT).splitlines()
    except subprocess.TimeoutExpired:
        print("Containerd snapshot lookup timed out. Retrying while the pull is active.")
        return None
    active = [row.split() for row in rows if row.startswith("extract-")]
    if len(active) == 1 and active[0][-1].lower() == "active":
        return active[0][1]
    return None


def workers(parent):
    # Only direct children still in the system containerd unit can be candidates.
    found = []
    for pid in (SERVICE / "cgroup.procs").read_text().split():
        task = PROC / pid
        try:
            if (task / "comm").read_text().strip() != "unpigz":
                continue
            stat = (task / "stat").read_text().split()
            if stat[3] == parent and (task / "exe").resolve().name in {"pigz", "unpigz"}:
                found.append((pid, int(stat[21])))
        except FileNotFoundError:
            continue
    return found


def systemd(method, signature, *args):
    command("busctl", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
            "org.freedesktop.systemd1.Manager", method, signature, *args)


class Extraction:
    """A short-lived observer. The kernel releases the quota when unpigz exits."""

    def __init__(self, digest, parent, quota):
        self.digest, self.parent, self.quota = digest, parent, quota
        self.started = int(float((PROC / "uptime").read_text().split()[0]) * os.sysconf("SC_CLK_TCK"))
        self.chains = {}
        self.scope = None
        self.tracked = None
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.observe, daemon=True)

    @classmethod
    def prepare(cls, image, total):
        digest = image.partition("@")[2]
        if not DIGEST.fullmatch(digest):
            return None
        try:
            if (not hasattr(os, "geteuid") or os.geteuid()
                    or not (SERVICE / "cgroup.procs").exists()
                    or not all(shutil.which(name) for name in ("busctl", "systemctl", "ctr"))
                    or os.getenv("DOCKER_CONTEXT", "default") != "default"
                    or os.getenv("DOCKER_HOST", "unix:///var/run/docker.sock") != "unix:///var/run/docker.sock"):
                return None
            if command("docker", "context", "show") != "default":
                return None
            parent = command("systemctl", "show", "containerd.service", "--value", "-p", "MainPID")
            if not parent.isdecimal() or parent == "0" or (PROC / parent / "comm").read_text().strip() != "containerd":
                return None
            return cls(digest, parent, SLOW_QUOTA if total < 1536 else 30000)
        except ERRORS:
            return None

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()

    def observe(self):
        while not self.stop.wait(0.25):
            try:
                self.attach()
            except FileNotFoundError:
                # A short layer can finish between discovery and inspection.
                continue
            except ERRORS as error:
                print(f"Extraction limiter unavailable ({type(error).__name__}). Keeping pull checks.")
                return

    def open_chains(self):
        blobs = {str(BLOBS / blob): chain for chain, blob in self.chains.items()}
        opened = set()
        for fd in (PROC / self.parent / "fd").iterdir():
            try:
                path = os.readlink(fd)
            except FileNotFoundError:
                continue
            if path in blobs:
                opened.add(blobs[path])
        return opened

    def attach(self):
        candidates = workers(self.parent)
        if len(candidates) != 1:
            return
        pid, started = candidates[0]
        if started < self.started:
            return
        if not self.chains:
            self.chains = layer_chains(self.digest)
        opened = self.open_chains()
        if not opened:
            return
        chain = extract_chain()
        # The layer or worker may have changed during a slow snapshot lookup.
        if self.stop.is_set() or chain not in opened or chain not in self.open_chains():
            return
        if workers(self.parent) != candidates or self.stop.is_set():
            return
        scope = f"bumblecd-unpack-{pid}-{started}.scope"
        systemd("StartTransientUnit", "ssa(sv)a(sa(sv))", scope, "fail", "2",
                "PIDs", "au", "1", pid, "CPUQuotaPerSecUSec", "t", str(self.quota), "0")
        self.scope = scope
        self.tracked = (scope, pid, started, chain)
        print(f"Limiting image extraction to {self.quota / 10000:g}% of one CPU ({scope}).")

    def progress(self):
        """Sample bytes written to the extraction pipe by the verified worker."""
        tracked = self.tracked
        if not tracked:
            return None
        scope, pid, started, chain = tracked
        task = PROC / pid
        try:
            # Check identity after reading the counter to reject exited or reused PIDs.
            count = re.search(r"^wchar:\s*(\d+)$", (task / "io").read_text(), re.M)
            stat = (task / "stat").read_text().split()
            if (count and stat[1] == "(unpigz)" and stat[3] == self.parent and int(stat[21]) == started
                    and (SLICE / scope / "cgroup.procs").read_text().split() == [pid]
                    and self.limited(scope, self.quota)):
                return scope, chain, int(count[1])
        except (OSError, ValueError, IndexError):
            pass
        return None

    def limited(self, scope, quota):
        if scope != self.scope:
            return False
        try:
            maximum, period = (SLICE / scope / "cpu.max").read_text().split()
            return 0 < int(maximum) * 1000000 <= int(period) * quota
        except (OSError, ValueError):
            return False

    def adjust(self, scope, slow):
        # Keep making bounded progress under resource pressure. A hard freeze
        # could strand containerd if the supervisor exits unexpectedly.
        if self.quota == SLOW_QUOTA:
            return self.limited(scope, SLOW_QUOTA)
        if not self.limited(scope, self.quota):
            return False
        quota = SLOW_QUOTA if slow else self.quota
        try:
            systemd("SetUnitProperties", "sba(sv)", scope, "true", "1",
                    "CPUQuotaPerSecUSec", "t", str(quota))
            return self.limited(scope, quota)
        except ERRORS:
            return False
