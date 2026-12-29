"""Terminate a disposable election participant and verify standby takeover."""
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.core import audit
from apps.core.locks import LockBusy, operation_lock

PARTICIPANT = """
import sys, time
from pathlib import Path
import django
django.setup()
from apps.core.locks import operation_lock
with operation_lock(sys.argv[1]) as heartbeat:
    Path(sys.argv[2]).touch()
    for _ in range(60):
        heartbeat()
        time.sleep(1)
"""


class Command(BaseCommand):
    help = "Exercise real loss of a disposable PostgreSQL leader session, without touching running controllers."

    def handle(self, **options):
        if not settings.HA:
            raise CommandError("Configure HA before running a takeover drill.")
        key = "takeover-" + uuid4().hex
        with TemporaryDirectory() as folder:
            ready = Path(folder) / "ready"
            child = subprocess.Popen([sys.executable, "-c", PARTICIPANT, key, str(ready)], cwd=settings.BASE_DIR)
            try:
                deadline = time.monotonic() + 30
                while not ready.exists():
                    if child.poll() is not None or time.monotonic() >= deadline:
                        raise CommandError("The test participant failed to acquire the leader lease.")
                    time.sleep(0.1)
                try:
                    with operation_lock(key):
                        raise CommandError("Two leaders acquired the test lease.")
                except LockBusy:
                    pass
            finally:
                child.kill()
                child.wait(timeout=10)
            start = time.monotonic()
            while time.monotonic() < start + 15:
                try:
                    with operation_lock(key) as heartbeat:
                        heartbeat()
                        elapsed = round(time.monotonic() - start, 3)
                        audit.record(None, "ha.takeover", detail={"seconds": elapsed})
                        return f"Test standby took over in {elapsed}s."
                except LockBusy:
                    time.sleep(0.1)
            raise CommandError("Test standby failed to take over within 15 seconds.")
