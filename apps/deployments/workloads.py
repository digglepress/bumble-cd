"""Run a service group using Swarm services and single-completion jobs.

Called under the primary's runtime lock. Companions use only the home overlay.
Lifecycle commands run inside Swarm tasks, never in a host shell.
"""

import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from apps.core.logs import deployment_log_path
from orchestrator.errors import OrchestratorError
from orchestrator.spec import RegistryAuth, Resources, RestartPolicy, ServiceSpec, UpdateConfig

from . import services, shared
from .build_logs import deployment_line
from .models import ACTIVE_DEPLOYMENT_STATES, Application, ClusterEvent, Deployment
from .scheduling import PolicyError

PHASES = ("init", "pre_deploy", "companion", "post_deploy", "pre_stop", "rollback")


def steps(job, phase):
    return (
        [s for s in job.spec.get("workload", {}).get("steps", []) if s["phase"] == phase]
        if job
        else []
    )


def companions(job):
    return {s["name"]: s for s in steps(job, "companion")}


def address(pk, key):
    return f"{settings.OBJECT_PREFIX}-aux-{pk}-{key}"


def owned(engine, pk, key):
    name = address(pk, key)
    current = engine.get_service(name)
    if current and (
        current.name != name
        or current.labels.get("bumblecd.companion") != str(pk)
        or current.labels.get("bumblecd.component") != key
    ):
        raise OrchestratorError(f"Companion {key} has conflicting ownership.")
    return current


def scrub(text, spec):
    text = shared.redact(text, spec)
    for value in spec.get("environment", {}).values():
        if value:
            text = text.replace(str(value), "••••")
    return text


def blocked(job, engine):
    """Read live Swarm state and the controller's recent probe verdict."""
    for dep in job.spec.get("workload", {}).get("dependencies", []):
        app = (
            Application.objects.select_related("runtime__applied")
            .filter(pk=dep["service"], scope_id=job.application.scope_id)
            .exclude(pk=job.application_id)
            .first()
        )
        if not app:
            return "Dependency missing from this environment."
        runtime = getattr(app, "runtime", None)
        live = services.owned_service(engine, app)
        if (
            not runtime
            or runtime.stopped
            or not runtime.applied_id
            or not live
            or not live.replicas_running
            or live.labels.get("bumblecd.deployment-id") != str(runtime.applied_id)
            or app.deployments.filter(state__in=ACTIVE_DEPLOYMENT_STATES).exists()
        ):
            return f"Waiting for {app.slug} to run."
        if dep["condition"] == "healthy" and (
            not live.is_converged
            or runtime.state != "healthy"
            or not runtime.checked_at
            or runtime.checked_at < timezone.now() - timedelta(seconds=90)
        ):
            return f"Waiting for {app.slug} to be healthy."
    return ""


def check_dependencies(job, engine):
    if reason := blocked(job, engine):
        raise services.DeploymentError(reason)


def validate(values):
    targets = {item["target"] for item in values.get("storage", [])}
    if any(
        s.get("shared_volume") and s["shared_volume"] not in targets
        for s in values.get("workload", {}).get("steps", [])
    ):
        raise PolicyError("An attached workload volume changed. Review the workload settings.")


def component(job, primary, step):
    single = step["phase"] != "companion"
    key = step["name"]
    name = (
        f"{settings.OBJECT_PREFIX}-step-{job.pk}-{key}"
        if single
        else address(job.application_id, key)
    )
    labels = {
        "traefik.enable": "false",
        "bumblecd.component": key,
        "bumblecd.step" if single else "bumblecd.companion": str(job.application_id),
        "bumblecd.revision": str(job.pk),
    }
    command = step["command"]
    mounts = tuple(m for m in primary.mounts if m.target == step["shared_volume"])
    if step["shared_volume"] and not mounts:
        raise services.DeploymentError("The requested retained volume is missing.")
    # Never send the primary's registry credentials to an alternate image.
    return ServiceSpec(
        name=name,
        image=step["image"] or primary.image,
        registry_auth=None if step["image"] else primary.registry_auth,
        replicas=step["replicas"],
        single_run=single,
        networks=primary.networks[:1],
        labels=labels,
        container_labels=labels,
        command=("/bin/sh", "-c") if command else None,
        args=(command,) if command else None,
        env=primary.env if step["inherit_env"] else {},
        working_dir=None if step["image"] else primary.working_dir,
        user=None if step["image"] else primary.user,
        mounts=mounts,
        placement=primary.placement,
        resources=Resources(cpus=step["cpu_millicores"] / 1000, memory_mb=step["memory_mb"]),
        restart_policy=RestartPolicy(condition="none", max_attempts=0)
        if single
        else RestartPolicy(),
        update_config=UpdateConfig(order="stop-first"),
        disable_image_healthcheck=single,
    )


def event(job, step, state):
    message = f"{step['phase']} · {step['name']} · {state}"
    ClusterEvent.objects.create(
        application_id=job.application_id,
        code="workload." + step["phase"],
        message=message,
        level="warning" if state not in ("started", "completed") else "info",
    )
    try:
        deployment_line(deployment_log_path(job.pk), message)
    except OSError:
        pass


def run_phase(engine, job, primary, phase, *, log_job=None):
    for step in steps(job, phase):
        spec = component(log_job or job, primary, step)
        event(log_job or job, step, "started")
        deadline = time.monotonic() + step["timeout"]
        sid = engine.create_service(spec)
        error = "timed out"
        try:
            while time.monotonic() < deadline:
                tasks = engine.service_tasks(sid)
                if any(
                    t.is_failed
                    or t.state in {"shutdown", "remove"}
                    or (t.state == "complete" and t.exit_code)
                    for t in tasks
                ):
                    error = "failed"
                    break
                # Swarm can omit the zero exit code on a completed task.
                if any(t.state == "complete" and t.exit_code in (0, None) for t in tasks):
                    error = ""
                    break
                time.sleep(1)
        finally:
            engine.remove_service(sid)
        event(log_job or job, step, error or "completed")
        if error and step["failure"] == "abort":
            raise services.DeploymentError(f"{phase} step {step['name']} {error}.")


def cleanup_interrupted(engine, job):
    """Remove only this interrupted operation's temporary jobs. Never replay a command."""
    prefix = f"{settings.OBJECT_PREFIX}-step-{job.pk}-"
    for live in engine.list_services(prefix=prefix):
        if (
            live.labels.get("bumblecd.step") == str(job.application_id)
            and live.labels.get("bumblecd.revision") == str(job.pk)
            and live.name == prefix + live.labels.get("bumblecd.component", "")
        ):
            engine.remove_service(live.id)


def start(engine, job, primary, step, *, wait=True):
    spec = component(job, primary, step)
    live = owned(engine, job.application_id, step["name"])
    if live:
        engine.update_service(live.id, spec, force=True)
        sid = live.id
    else:
        sid = engine.create_service(spec)
    if (
        wait
        and not engine.wait_for_convergence(
            sid, replicas=spec.replicas, timeout=step["timeout"]
        ).converged
    ):
        raise services.DeploymentError(f"Companion {step['name']} did not become ready.")


def remove(engine, job, keep=()):
    for key in reversed(list(companions(job))):
        if key not in keep and (live := owned(engine, job.application_id, key)):
            engine.remove_service(live.id)


def applied_spec(job):
    if job.spec.get("storage"):
        from .storage import verify_volume

        for volume in job.spec["storage"]:
            verify_volume(volume["node"], volume["source"])
    auth = None
    if job.spec["image"]:
        connection = services._deployment_connection(job)
        if connection and connection.credential:
            auth = RegistryAuth(connection.host, connection.username, connection.credential)
    else:
        auth = services._built_image_auth(job.spec, job.image)
    return services.make_spec(job, job.image, auth)


def restore(engine, previous, failed):
    """Undo companion changes without replaying migrations or touching foreign services."""
    remove(engine, failed, companions(previous))
    if companions(previous):
        spec = applied_spec(previous)
        for step in companions(previous).values():
            start(engine, previous, spec, step)


def rollout(engine, job, primary, previous, update, *, existing, changed_networks):
    check_dependencies(job, engine)
    validate(job.spec)
    for key in set(companions(job)) | set(companions(previous)):
        owned(engine, job.application_id, key)
    if job.operation == Deployment.Operation.ROLLBACK:
        run_phase(engine, job, primary, "rollback")
    else:
        run_phase(engine, job, primary, "init")
        run_phase(engine, job, primary, "pre_deploy")
    changed = False
    converged = False
    try:
        for step in companions(job).values():
            event(job, step, "started")
            changed = True
            start(engine, job, primary, step)
            event(job, step, "completed")
        check_dependencies(job, engine)
        update()
        converged = True
        run_phase(engine, job, primary, "post_deploy")
        remove(engine, previous, companions(job))
    except Exception:
        if converged or not existing:
            live = services.owned_service(engine, job.application)
            if live and live.labels.get("bumblecd.deployment-id") == str(job.pk):
                if not existing:
                    engine.remove_service(live.id)
                elif (
                    not changed_networks
                    and previous
                    and existing.labels.get("bumblecd.deployment-id") == str(previous.pk)
                ):
                    engine.rollback_service(live.id)
                    result = engine.wait_for_convergence(
                        live.id, replicas=existing.replicas_desired, expect_rollback=True
                    )
                    if not result.converged:
                        raise services.DeploymentError(
                            "Post-deploy failed and Swarm did not confirm rollback. Review the live revision."
                        ) from None
                else:
                    raise services.DeploymentError(
                        "Post-deploy failed. Network or ownership changed. Review the live revision."
                    ) from None
        if changed or converged:
            restore(engine, previous, job)
        raise


def before_stop(engine, operation, applied):
    if steps(applied, "pre_stop"):
        spec = applied_spec(applied)
        run_phase(engine, applied, spec, "pre_stop", log_job=operation)


def reconcile_companions(runtime, engine, maintenance):
    from .reconciliation import attempt, report

    job = runtime.applied
    for name, step in companions(job).items():
        live = owned(engine, job.application_id, name)
        if not live or live.replicas_desired != step["replicas"]:
            if maintenance or step["shared_volume"]:
                report(
                    runtime,
                    "blocked",
                    f"Review placement and storage for companion {name}.",
                    "warning",
                )
            else:
                attempt(
                    runtime,
                    f"Restore companion {name}.",
                    lambda step=step: start(engine, job, applied_spec(job), step, wait=False),
                )
            return True
        if live.labels.get("bumblecd.revision") != str(job.pk) or not live.is_converged:
            report(
                runtime, "unready", f"Companion {name} is not ready on this revision.", "warning"
            )
            return True
    return False
