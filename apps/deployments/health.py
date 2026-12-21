"""Evaluate the same checks during a rollout and throughout its lifetime."""

import time
from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.db import close_old_connections

from . import readiness
from .models import ClusterEvent, ServiceRuntime
from .probes import evaluate, needs_restart, probe, ready, task_address

# Bound concurrency across services, including both Huey deployment threads.
_workers = ThreadPoolExecutor(max_workers=6, thread_name_prefix="probe")


def _evaluate_task(engine, app, task, checks, previous, network):
    try:
        return evaluate(checks, previous, lambda check: probe(engine, app, task, check, network))
    finally:
        close_old_connections()


def check_tasks(engine, app, spec, tasks, runtime, checks):
    tasks = [t for t in tasks if t.is_running and t.desired_state == "running"]
    current = {}
    pending = {
        task.id: _workers.submit(
            _evaluate_task, engine, app, task, checks, runtime.replicas.get(task.id, {}), spec.networks[0]
        )
        for task in tasks
    }
    for task in tasks:
        previous = runtime.replicas.get(task.id, {})
        results = pending[task.id].result()
        current[task.id] = results
        for kind, status in results.items():
            state = status["state"]
            old = previous.get(kind, {}).get("state")
            if state != old and state != "waiting":
                ClusterEvent.objects.create(
                    application=app,
                    code=f"probe.{kind}.{state}",
                    message=f"Replica {task.slot} · {kind} check {state}.",
                    level="info" if state == "passed" else "warning",
                )
    if current != runtime.replicas:
        runtime.replicas = current
        runtime.save(update_fields=["replicas"])
    readiness.publish(app.pk, spec.labels, tasks, current)
    return current


def rollout_observer(engine, deployment, spec):
    """Publish healthy new targets during Swarm's rolling update, including restarts."""
    if not deployment or not deployment.spec.get("probes"):
        return None
    runtime, _ = ServiceRuntime.objects.get_or_create(application=deployment.application)

    def observe(tasks):
        check_tasks(engine, deployment.application, spec, tasks, runtime, deployment.spec["probes"])

    return observe


def wait_for_checks(engine, app, spec, service_id, checks, timeout):
    """A running container alone cannot complete a probed deployment."""
    runtime, _ = ServiceRuntime.objects.get_or_create(application=app)
    deadline = time.monotonic() + timeout
    routed = bool(dict(readiness.endpoints(spec.labels)))
    while True:
        tasks = [
            t
            for t in engine.service_tasks(service_id)
            if t.service_id == service_id and t.is_running and t.desired_state == "running"
        ]
        current = check_tasks(engine, app, spec, tasks, runtime, checks)
        if any(needs_restart(result) for result in current.values()):
            return "Startup or liveness failure threshold reached."
        if (
            len(current) == (len(tasks) if spec.global_mode and tasks else spec.replicas)
            and all(
                ready(result) and all(result.get(k, {}).get("state") == "passed" for k in checks)
                for result in current.values()
            )
            and (not routed or all(task_address(task, spec.networks[0]) for task in tasks))
        ):
            return ""
        if time.monotonic() >= deadline:
            return (
                "Timed out waiting for healthy replicas. Review probe settings and worker access."
            )
        time.sleep(1)


def edge_available(engine, spec):
    return not dict(readiness.endpoints(spec.labels)) or (
        bool(settings.READINESS_DIR) and engine.readiness_available()
    )
