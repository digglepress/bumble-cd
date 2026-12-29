"""Conservative maintenance checks for registered Swarm workers."""

from apps.servers.models import Server

from .guardrails import capacity, maintenance
from .models import Application, StorageVolume
from .scheduling import PolicyError


def worker(engine, node):
    found = next((n for n in engine.list_nodes() if n.id == node), None)
    if not found or not found.is_ready or found.role != "worker":
        raise PolicyError("Select a ready Swarm worker. Managers are excluded.")
    if Server.objects.filter(swarm_node_id=node, is_local=True).exists():
        raise PolicyError("Cannot drain the control plane.")
    return found


def drained(engine, node):
    if worker(engine, node).availability != "drain":
        return False
    for service in engine.list_services(prefix=""):
        if not service.is_converged or any(
            t.node_id == node and (t.is_running or t.desired_state == "running")
            for t in engine.service_tasks(service.id)
        ):
            return False
    return True


def preflight(engine, node):
    worker(engine, node)
    reasons = []
    info = capacity(engine, node)
    if not info["nodes"] or info["free_cpu"] < info["cpu"] or info["free_memory"] < info["memory"]:
        reasons.append("Insufficient remaining CPU or memory reservations.")
    if any(row["blocked"] for row in maintenance(engine, node)):
        reasons.append("A disruption budget would be violated.")
    if StorageVolume.objects.filter(node=node).exists() or Application.objects.filter(database_node_id=node).exists():
        reasons.append("Move or recover pinned volumes and databases first.")
    services = {s.id: s for s in engine.list_services()}
    affected = {t.service_id for t in engine.active_tasks() if t.node_id == node}
    for pk in affected:
        live = services.get(pk)
        owner = live.labels.get("bumblecd.app-id") if live else None
        if not owner or not str(owner).isdigit() or not live.is_converged:
            reasons.append("An unmanaged or unconverged workload needs manual review.")
            continue
        app = Application.objects.select_related("runtime__applied").filter(pk=owner).first()
        runtime = getattr(app, "runtime", None)
        if not runtime or not runtime.applied or runtime.state != "healthy":
            reasons.append(f"Service {owner} has no healthy applied revision.")
            continue
        spec = runtime.applied.spec
        if (app.engine or app.volumes or app.storage.exists() or app.global_mode or live.placement.get("Constraints")
                or any(spec.get(key) for key in ("volumes", "storage", "workload"))):
            reasons.append(f"Service {app.slug} needs a manual storage or scheduling review.")
    return dict(**info, blockers=sorted(set(reasons)))


def transition(engine, node, action):
    from apps.core import audit
    from apps.core.locks import operation_lock

    with operation_lock("swarm-maintenance"):
        current = worker(engine, node)
        if action == "drain":
            if current.availability != "active":
                raise PolicyError("Drain requires an active node.")
            report = preflight(engine, node)
            if report["blockers"]:
                raise PolicyError(" ".join(report["blockers"]))
            target = "drain"
        elif action == "resume" and drained(engine, node):
            target = "active"
        else:
            raise PolicyError("Wait for a healthy drained worker and converged workloads.")
        engine.update_node(node, availability=target)
        state = Server.Status.DRAINING if target == "drain" else Server.Status.READY
        Server.objects.filter(swarm_node_id=node).update(availability=target, status=state)
        audit.record(None, "maintenance." + action, detail={"node": node})


def imbalance(engine, app):
    """Return an optimistic placement ticket only for safe, stateless rolling restarts."""
    from collections import Counter

    from .services import owned_service

    runtime = getattr(app, "runtime", None)
    if (not runtime or runtime.state != "healthy" or runtime.stopped or not runtime.applied_id
            or runtime.policy != "automatic" or runtime.scaling or app.scope.admission.get("review")
            or app.engine or app.storage.exists() or app.volumes or app.workload
            or app.rollouts.filter(finished=False).exists() or hasattr(app, "stateful_member")):
        return None
    spec = runtime.applied.spec
    if any(spec.get(key) for key in ("workload", "volumes", "storage", "recreate", "max_per_node", "spread_by")):
        return None
    live = owned_service(engine, app)
    if (not live or not live.rolling_stateless or not live.is_converged or live.mode != "replicated"
            or live.update_state not in ("", "completed") or live.replicas_desired <= max(1, app.minimum_available)
            or live.labels.get("bumblecd.deployment-id") != str(runtime.applied_id)):
        return None
    nodes = engine.list_nodes()
    if len(nodes) < 2 or any(n.availability != "active" or not n.is_ready for n in nodes):
        return None
    counts = Counter({node.id: 0 for node in nodes})
    tasks = [t for t in engine.service_tasks(live.id) if t.desired_state == "running"]
    if (len(tasks) != live.replicas_desired or len({t.slot for t in tasks}) != len(tasks)
            or any(not t.is_running or t.node_id not in counts for t in tasks)):
        return None
    counts.update(t.node_id for t in tasks)
    if max(counts.values()) - min(counts.values()) < 2:
        return None
    return dict(service=live.id, version=live.version, revision=runtime.applied_id, distribution=dict(counts))


def rebalance(engine, service_ids):
    """Queue at most one rolling restart per pass. Swarm decides final placement."""
    from datetime import timedelta

    from django.db import transaction
    from django.utils import timezone

    from apps.core import audit
    from apps.core.locks import operation_lock

    from .models import ACTIVE_DEPLOYMENT_STATES, Deployment
    from .queueing import create_deployment, enqueue_deployment

    with operation_lock("swarm-maintenance"), transaction.atomic():
        if Deployment.objects.filter(state__in=ACTIVE_DEPLOYMENT_STATES).exists():
            return
        recent = timezone.now() - timedelta(hours=24)
        for app in Application.objects.filter(pk__in=service_ids).select_related("scope", "runtime__applied").order_by("id"):
            if app.deployments.filter(created_at__gte=recent).exists():
                continue
            ticket = imbalance(engine, app)
            if ticket:
                job = create_deployment(app, Deployment.Operation.RESTART)
                job.spec = {**job.spec, "rebalance": ticket}
                job.save(update_fields=["spec"])
                audit.record(None, "maintenance.rebalance", target=app, detail={"job": job.pk})
                transaction.on_commit(lambda job=job: enqueue_deployment(job))
                return job.pk



def automate(engine, node, hook, *, rebalance_after=False, timeout=600):
    """Run only a host-admin installed maintenance program after a verified drain."""
    import subprocess
    import time
    from datetime import timedelta
    from pathlib import Path

    from django.utils import timezone

    from apps.core import audit
    from apps.core.locks import operation_lock
    from apps.core.models import ControlPlaneBackupSchedule

    if not hook or not Path(hook).is_absolute() or not Path(hook).is_file():
        raise PolicyError("Mount a trusted maintenance executable first.")
    schedule = ControlPlaneBackupSchedule.objects.filter(pk=1).first()
    if (not schedule or not schedule.last_success_at or schedule.last_error
            or schedule.last_success_at < timezone.now() - timedelta(hours=schedule.interval_hours)
            or schedule.last_drill.get("kind") not in ("PostgreSQL restore", "SQLite restore")):
        raise PolicyError("Run a recent control-plane backup and restore drill first.")

    def wait():
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if drained(engine, node):
                    return
            except PolicyError:
                pass
            time.sleep(5)
        raise PolicyError("Worker did not converge. Inspect the worker before resuming.")

    with operation_lock("worker-maintenance-sequence"):
        transition(engine, node, "drain")
        wait()
        with operation_lock("swarm-maintenance") as heartbeat:
            if not drained(engine, node):
                raise PolicyError("Worker is no longer drained.")
            try:
                subprocess.run([hook, node], timeout=timeout, check=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except (subprocess.SubprocessError, OSError) as exc:
                audit.record(None, "maintenance.failed", detail={"node": node})
                raise PolicyError("Maintenance failed. Worker left drained for inspection.") from exc
            heartbeat()
            wait()
        transition(engine, node, "resume")
        audit.record(None, "maintenance.completed", detail={"node": node})
    if rebalance_after:
        return rebalance(engine, Application.objects.values_list("pk", flat=True))
