"""Observe controller leases independently of the lock used for election."""

import json
import logging
import os
import socket
import time
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import connection
from redis import Redis

from .locks import LockBusy, operation_lock

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def broker(url):
    return Redis.from_url(url, socket_timeout=1, socket_connect_timeout=1, decode_responses=True)


def prefix():
    return settings.INSTALLATION_NAMESPACE + ":controllers:"


_last = None
_witness = uuid4().hex


def election_drill():
    """Exercise session loss and takeover without touching the controller lease."""
    name = "election-drill-" + uuid4().hex
    with operation_lock(name) as leader:
        leader()
        try:
            with operation_lock(name):
                return False
        except LockBusy:
            pass
    with operation_lock(name) as replacement:
        replacement()
    return True


def record(role):
    global _last
    if not settings.HA or (_last is not None and time.monotonic() - _last < 9):
        return
    _last = time.monotonic()
    try:
        name = socket.gethostname() + "-" + str(os.getpid())
        marker = uuid4().hex
        root = Path(settings.DATA_DIR) / "ha-witness"
        root.mkdir(exist_ok=True, mode=0o700)
        # Store only a random witness on disk. Readers verify it from another process.
        path = root / _witness
        path.write_text(marker)
        client = broker(settings.REDIS_URL)
        client.set(prefix() + name, json.dumps(dict(name=name, role=role, marker=marker, key=_witness,
                                                    at=time.time())), ex=45)
        if role == "standby" and client.set(prefix() + "drill-lock", "1", ex=300, nx=True):
            try:
                passed = election_drill()
            except Exception:
                passed = False
            client.set(prefix() + "drill-result", json.dumps(dict(at=time.time(), passed=passed)), ex=600)
    except Exception:
        log.warning("Could not publish HA health witness.")


def status():
    report = dict(enabled=settings.HA, postgres=connection.vendor == "postgresql", redis=False, workers=[], drill=None)
    if not settings.HA:
        return report
    try:
        client = broker(settings.REDIS_URL)
        report["redis"] = bool(client.ping())
        now = time.time()
        for key in client.scan_iter(match=prefix() + "*", count=30):
            if key == prefix() + "drill-lock":
                continue
            raw = client.get(key)
            if not raw:
                continue
            item = json.loads(raw)
            if key == prefix() + "drill-result":
                report["drill"] = dict(age=max(0, int(now - item["at"])), passed=item["passed"] is True)
                continue
            name = item["key"]
            if len(name) != 32 or not all(c in "abcdef0123456789" for c in name):
                continue
            try:
                shared = (Path(settings.DATA_DIR) / "ha-witness" / name).read_text() == item["marker"]
            except OSError:
                shared = False
            report["workers"].append(dict(name=item["name"], role=item["role"],
                                          age=max(0, int(now - item["at"])), shared=shared))
            if len(report["workers"]) >= 100:
                break
    except Exception:
        report["redis"] = False
    return report
