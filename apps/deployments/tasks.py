import logging

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import F
from django.utils import timezone
from huey import crontab

from apps.core import notify
from apps.core.locks import LockBusy, operation_lock
from apps.core.logs import deployment_log_path
from apps.deployments import readiness, services, shared, workloads
from apps.deployments.build_logs import deployment_line
from apps.deployments.models import ClusterEvent, Deployment, ServiceRuntime
from apps.deployments.service_deletion import delete_service
from apps.deployments.services import DeploymentError, change_service_state, deploy, rollback
from config.huey import huey
from orchestrator.errors import OrchestratorError

logger = logging.getLogger("bumblecd.deployments")


@huey.periodic_task(crontab(minute="*/15"))
def rebalance_services():
    from .maintenance import rebalance

    if settings.REBALANCE_SERVICES:
        try:
            rebalance(services.get_orchestrator(), settings.REBALANCE_SERVICES)
        except LockBusy:
            return


@huey.task()
def deploy_application(pk):
    close_old_connections()
    try:
        _run(pk)
    finally:
        close_old_connections()


def _run(pk):
    app_id = Deployment.objects.filter(pk=pk).values_list("application_id", flat=True).first()
    if app_id is None:
        return
    try:
        with operation_lock(f"runtime-{app_id}"):
            _execute(pk)
    except LockBusy:
        # A short controller sweep or another worker owns this service.
        if Deployment.objects.filter(pk=pk, state=Deployment.State.QUEUED).exists():
            deploy_application.schedule((pk,), delay=3)


def _execute(pk):
    state = Deployment.State
    queued = Deployment.objects.filter(pk=pk, state=state.QUEUED).select_related("application__scope").first()
    if not queued:
        return
    if queued.approval == "pending":
        return
    if (queued.operation in ("deploy", "rollback", "no_cache") and not queued.approval
            and queued.application.scope.admission.get("review")):
        Deployment.objects.filter(pk=pk, state=state.QUEUED, approval="").update(
            approval="pending", error="Awaiting Owner approval in Operations.", updated_at=timezone.now()
        )
        return
    config = queued.spec.get("workload", {})
    if (queued.operation in (Deployment.Operation.DEPLOY, Deployment.Operation.NO_CACHE) or queued.rollback_target_id) and (
            config.get("dependencies") and (timezone.now() - queued.created_at).total_seconds() < config["timeout"]):
        try:
            reason = workloads.blocked(queued, services.get_orchestrator())
        except OrchestratorError:
            reason = "Waiting for the cluster to report dependencies."
        if reason:
            if queued.error != reason:
                ClusterEvent.objects.create(application=queued.application, code="workload.waiting", message=reason)
            Deployment.objects.filter(pk=pk, state=state.QUEUED).update(error=reason, updated_at=timezone.now())
            # Free the worker so another service in this batch can start.
            deploy_application.schedule((pk,), delay=5)
            return
    if not Deployment.objects.filter(pk=pk, state=state.QUEUED).update(state=state.RUNNING, error="", updated_at=timezone.now()):
        return
    job = Deployment.objects.select_related("application").get(pk=pk)
    path = deployment_log_path(pk)
    runtime, _ = ServiceRuntime.objects.get_or_create(application=job.application)
    applied = runtime.applied
    ClusterEvent.objects.create(application=job.application, code="deployment.started",
                                message=f"{job.get_operation_display()} #{pk} started.")

    def write_line(message):
        try:
            deployment_line(path, shared.redact(message, job.spec))
        except OSError:
            logger.warning("Could not write deployment log %s", pk)

    def mark_converging():
        job.state = state.CONVERGING
        Deployment.objects.filter(pk=pk).update(state=state.CONVERGING, updated_at=timezone.now())
        if job.operation == Deployment.Operation.STOP:
            mark_removed()
            write_line("Waiting for the running tasks to stop.")
        else:
            write_line("Waiting for the new tasks to become healthy.")

    def log_progress(progress):
        write_line(progress.message)

    def mark_removed():
        # Only suppress recovery once deletion preflight has succeeded.
        runtime.stopped = True
        runtime.save(update_fields=["stopped"])
        readiness.publish(job.application_id, {}, [], {})

    try:
        deployment_line(path, f"Starting {job.get_operation_display().lower()} for {job.application.slug}.")
        if job.operation == Deployment.Operation.RESTART and job.spec.get("rebalance"):
            from .maintenance import imbalance

            if (str(job.application_id) not in settings.REBALANCE_SERVICES
                    or imbalance(services.get_orchestrator(), job.application) != job.spec["rebalance"]):
                raise DeploymentError("Rebalance cancelled because placement or availability changed.")
        if job.operation == Deployment.Operation.DELETE:
            delete_service(job, log=write_line, on_removed=mark_removed)
            return
        if job.operation in {Deployment.Operation.STOP, Deployment.Operation.RESTART}:
            group = applied and applied.spec.get("workload")
            if group:
                engine = services.get_orchestrator()
                if job.operation == Deployment.Operation.STOP and not runtime.stopped:
                    workloads.before_stop(engine, job, applied)
                elif job.operation == Deployment.Operation.RESTART and not runtime.stopped:
                    workloads.check_dependencies(applied, engine)
                    primary = workloads.applied_spec(applied)
                    for step in workloads.companions(applied).values():
                        workloads.start(engine, applied, primary, step)
            change_service_state(job.application, job.operation, on_converge=mark_converging,
                                 on_progress=log_progress)
            if group and job.operation == Deployment.Operation.STOP:
                workloads.remove(engine, applied)
            job.state = state.SUBMITTED
        elif job.operation == Deployment.Operation.ROLLBACK and not job.image:
            applied = rollback(job.application, on_progress=log_progress)
            job.state = state.SUBMITTED
        else:
            if config.get("dependencies"):
                reason = workloads.blocked(job, services.get_orchestrator())
                if reason:
                    raise DeploymentError("Dependency timeout. " + reason)
            job.image = deploy(
                job, resolved_image=job.image or None,
                on_converge=mark_converging, on_progress=log_progress,
            )
            applied = job
            job.state = state.SUBMITTED
    except (DeploymentError, OrchestratorError, shared.PolicyError) as exc:
        job.state, job.error = state.FAILED, shared.redact(str(exc), job.spec)[:2000]
    except Exception:
        logger.exception("Deployment %s failed unexpectedly", pk)
        job.state, job.error = state.FAILED, "Unexpected failure. Check the worker logs."
    try:
        if job.state == state.SUBMITTED:
            message = (
                "Service stopped." if job.operation == Deployment.Operation.STOP
                else "Deployment converged and is running."
            )
            deployment_line(path, message)
        else:
            deployment_line(path, job.error or "Deployment failed.")
    except OSError:
        logger.warning("Could not write deployment log %s", pk)
    with transaction.atomic():
        job.save(update_fields=["state", "image", "error", "updated_at"])
        success = job.state == state.SUBMITTED
        if success:
            stopped = job.operation == Deployment.Operation.STOP
            ServiceRuntime.objects.filter(pk=runtime.pk).update(
                **({"network_state": "pending"} if not stopped and (runtime.network_state or job.spec.get("additional_networks")) else {}),
                applied=applied, stopped=stopped, state="stopped" if stopped else "pending",
                message="", attempts=0, retry_at=None, checked_at=None,
                **({
                    "target_replicas": None, "previous_replicas": None, "scaling_status": "", "scaled_at": timezone.now(),
                    "scaling_revision": F("scaling_revision") + 1,
                } if stopped or applied != runtime.applied else {}),
                **({"replicas": {}} if stopped or not applied or not applied.spec.get("probes") else {}),
            )
        ClusterEvent.objects.create(
            application=job.application, code="deployment.completed" if success else "deployment.failed",
            level="info" if success else "error",
            message=f"{job.get_operation_display()} #{pk} {'completed' if success else 'failed'}.",
        )
    try:
        if not success:
            readiness.retain_applied(job.application_id, runtime.applied_id)
        elif stopped or not applied or not readiness.gated(applied.spec):
            readiness.publish(job.application_id, {}, [], {})
    finally:
        notify.deployment_finished(job)
