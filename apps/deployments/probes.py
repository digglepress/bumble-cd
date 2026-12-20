"""Per-replica checks. Only Swarm supplies the destination address."""

import errno
import ipaddress
import re
import socket
import ssl
import time
from functools import lru_cache

from django.conf import settings

from orchestrator.errors import OrchestratorError

KINDS = ("startup", "readiness", "liveness")
TIMINGS = {
    # default, minimum, maximum (seconds for timings, counts for thresholds)
    "delay": (0, 0, 3600),
    "interval": (10, 1, 3600),
    "timeout": (3, 1, 20),
    "successes": (1, 1, 100),
    "failures": (3, 1, 100),
}


def validate_probes(value):
    if not isinstance(value, dict) or value.keys() - set(KINDS):
        raise ValueError("Choose startup, readiness or liveness checks.")
    result = {}
    for kind, raw in value.items():
        if not isinstance(raw, dict) or raw.get("type") not in ("http", "https", "tcp", "command"):
            raise ValueError(f"Choose a valid {kind} check type.")
        check = {"type": raw["type"]}
        for key, (default, low, high) in TIMINGS.items():
            number = raw.get(key, default)
            if type(number) is not int or not low <= number <= high:
                raise ValueError(f"Set {kind} {key} between {low} and {high}.")
            check[key] = number
        if raw["type"] == "command":
            command = raw.get("command")
            if (
                not isinstance(command, str)
                or not command.strip()
                or len(command) > 500
                or "\0" in command
            ):
                raise ValueError(f"Enter a {kind} command up to 500 characters long.")
            check["command"] = command
        else:
            port = raw.get("port")
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError(f"Enter a {kind} port from 1 to 65535.")
            check["port"] = port
            if raw["type"] != "tcp":
                path = raw.get("path", "/")
                if not isinstance(path, str) or not re.fullmatch(
                    r"/(?!/)[-A-Za-z0-9._~/]{0,255}", path
                ):
                    raise ValueError(f"Enter an absolute {kind} path such as /readyz.")
                check["path"] = path
                host = raw.get("host", "")
                if not isinstance(host, str) or (
                    host and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}", host)
                ):
                    raise ValueError("Enter a hostname without a scheme or port.")
                check["host"] = host
        if raw.keys() - check.keys():
            raise ValueError(f"Unexpected fields in {kind} check.")
        result[kind] = check
    return result


def task_address(task, network=None):
    try:
        address = ipaddress.IPv4Address(task.addresses.get(network or settings.PROXY_NETWORK, ""))
    except ValueError:
        return None
    if (
        address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_multicast
    ):
        return None
    return str(address)


@lru_cache(maxsize=1)
def _tls():
    return ssl.create_default_context()


def _http_ok(stream, deadline):
    # Read only a bounded status line. A slow peer cannot reset the timeout
    # indefinitely by sending one more byte before each read expires.
    line = bytearray()
    while len(line) < 4096:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        stream.settimeout(remaining)
        chunk = stream.recv(4096 - len(line))
        if not chunk:
            return False
        line.extend(chunk)
        if b"\n" in chunk:
            status = line.split(b"\n", 1)[0].rstrip(b"\r")
            return re.fullmatch(rb"HTTP/1\.[01] [23][0-9]{2}(?: [^\r\n]*)?", status) is not None
    return False


def probe(engine, app, task, check, network=None):
    """Return None for missing infrastructure. Never treat SSH trouble as a sick app."""
    if check["type"] == "command":
        from .terminal import TerminalError, run_terminal

        try:
            result = run_terminal(
                engine, app, task.id, check["command"], probe_timeout=check["timeout"]
            )
        except (OSError, OrchestratorError, TerminalError):
            return None
        return None if result["exit_code"] in (-1, 125, 126, 127) else result["exit_code"] == 0
    address = task_address(task, network)
    if not address:
        return None
    try:
        deadline = time.monotonic() + check["timeout"]
        with socket.create_connection((address, check["port"]), timeout=check["timeout"]) as sock:
            if check["type"] == "tcp":
                return True
            # The optional host is only for Host and verified TLS SNI. Never resolve it,
            # follow redirects, use ambient proxies or forward credentials.
            host = check["host"] or address
            sock.settimeout(max(0.001, deadline - time.monotonic()))
            stream = (
                _tls().wrap_socket(sock, server_hostname=host) if check["type"] == "https" else sock
            )
            with stream:
                stream.sendall(
                    f"GET {check['path']} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode(
                        "ascii"
                    )
                )
                return _http_ok(stream, deadline)
    except OSError as exc:
        if exc.errno in (
            errno.ENETDOWN,
            errno.ENETUNREACH,
            errno.EHOSTUNREACH,
            errno.EADDRNOTAVAIL,
        ):
            return None
        return False


def evaluate(checks, previous, run, now=None):
    """Persist counters by task ID so replacement replicas always start cold."""
    now = time.time() if now is None else now
    record = {k: dict(v) for k, v in previous.items() if k in checks}
    for kind in KINDS:
        if kind not in checks:
            continue
        if kind != "startup" and "startup" in checks and record["startup"]["state"] != "passed":
            break
        check = checks[kind]
        status = record.setdefault(
            kind,
            {
                "state": "waiting",
                "next": now + check["delay"],
                "good": 0,
                "bad": 0,
            },
        )
        if (kind == "startup" and status["state"] == "passed") or status["next"] > now:
            continue
        ok = run(check)
        status["next"] = now + check["interval"]
        for field, result in (("good", True), ("bad", False)):
            status[field] = min(100, status[field] + 1) if ok is result else 0
        if ok is None:
            status["state"] = "unknown"
        elif status["state"] == "unknown":
            status["state"] = "waiting"
        if status["good"] >= check["successes"]:
            status["state"] = "passed"
        elif status["bad"] >= check["failures"]:
            status["state"] = "failed"
    return record


def ready(results):
    return all(
        results.get(kind, {}).get("state", "passed") == "passed"
        for kind in ("startup", "readiness")
    )


def needs_restart(results):
    return any(results.get(k, {}).get("state") == "failed" for k in ("startup", "liveness"))
