"""Consumer entrypoint for ``huey_consumer config.worker.huey``.

Django has to be configured before ``config.huey`` (and therefore any task
module) is imported, so this module exists purely to own that ordering.

Import every task module below: Huey only knows about a task if the decorated
function was imported in the consumer process.
"""

from __future__ import annotations

import logging
import os
import threading

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")
django.setup()

from django.conf import settings  # noqa: E402

import apps.core.backup_tasks  # noqa: E402,F401
import apps.deployments.alerts  # noqa: E402,F401
import apps.deployments.database_backups  # noqa: E402,F401
import apps.deployments.database_ha  # noqa: E402,F401
import apps.deployments.external_secrets  # noqa: E402,F401
import apps.deployments.recovery  # noqa: E402,F401
import apps.deployments.storage  # noqa: E402,F401
import apps.deployments.tasks  # noqa: E402,F401  (registers tasks)
import apps.deployments.worker_pool  # noqa: E402,F401
import apps.servers.tasks  # noqa: E402,F401
from apps.core.locks import LockBusy  # noqa: E402
from apps.core.orchestration import get_orchestrator  # noqa: E402
from apps.deployments import readiness  # noqa: E402
from apps.deployments.reconciliation import reconnect_networks, run_controller  # noqa: E402
from config.huey import huey  # noqa: E402,F401

_controller = None
_controller_lock = threading.Lock()
_stop = threading.Event()


def _supervise():
    while not _stop.is_set():
        try:
            run_controller(_stop)
        except LockBusy:
            from apps.core.ha import record
            record("standby")
            _stop.wait(10)
        except Exception:
            logging.getLogger(__name__).exception("Restarting service controller")
            _stop.wait(10)


def _local_networks():
    # The elected controller sees only the Docker containers on its own host.
    while not _stop.is_set():
        try:
            reconnect_networks(get_orchestrator())
        except Exception:
            logging.getLogger(__name__).exception("Cannot restore local overlay memberships")
        _stop.wait(15)


def _local_routes():
    while not _stop.is_set():
        try:
            readiness.mirror_routes()
        except OSError:
            logging.getLogger(__name__).exception("Cannot refresh local edge routes")
        _stop.wait(1)


@huey.on_startup()
def start_controller():
    global _controller
    with _controller_lock:
        if not _controller or not _controller.is_alive():
            _stop.clear()
            _controller = threading.Thread(
                target=_supervise, name="service-controller", daemon=True
            )
            if settings.HA:
                if settings.LOCAL_ROUTES_DIR:
                    from pathlib import Path

                    Path(settings.READINESS_DIR).mkdir(mode=0o700, parents=True, exist_ok=True)
                    threading.Thread(target=_local_routes, name="local-routes", daemon=True).start()
                threading.Thread(target=_local_networks, name="local-networks", daemon=True).start()
            _controller.start()


@huey.on_shutdown()
def stop_controller():
    _stop.set()
