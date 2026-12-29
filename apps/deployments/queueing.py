"""Create and enqueue deployments from the web UI and the API."""

from __future__ import annotations

import logging

from django.db import IntegrityError, transaction

from apps.deployments.git_oauth import resolve_branch
from apps.deployments.models import Deployment, ServiceRuntime
from apps.deployments.networking import extras
from apps.deployments.scheduling import PolicyError, check_revision, lock_scope, network_name
from apps.deployments.services import snapshot
from apps.deployments.tasks import deploy_application

logger = logging.getLogger("bumblecd.deployments")


class DeploymentConflict(RuntimeError):
    """The service already has queued or running deployment."""


class DeploymentQueueError(RuntimeError):
    """The job was created but the worker could not be reached."""


def queue_deployment(app, operation, *, target=None) -> Deployment:
    job = create_deployment(app, operation, target=target)
    enqueue_deployment(job)
    return job


def create_deployment(
    app, operation, *, target=None, resolved_revision=None, stateful_group=None
) -> Deployment:
    member = getattr(app, "stateful_member", None)
    if member and member.group_id != stateful_group:
        raise DeploymentConflict(
            "Use Operations → Stateful to start, redeploy or stop this replica in order."
        )
    # Historical builds inherit the destination network, never a retired shared network.
    revision = None
    if not target and operation in {Deployment.Operation.DEPLOY, Deployment.Operation.NO_CACHE} and app.git_branch:
        revision = resolved_revision or resolve_branch(app.connection, app.repository, app.git_branch)
    try:
        with transaction.atomic():
            scope = lock_scope(app.scope_id)
            app.scope = scope
            if operation == Deployment.Operation.ROLLBACK and target is None:
                runtime = ServiceRuntime.objects.select_related("applied").filter(application=app).first()
                applied = runtime.applied if runtime else None
                if applied:
                    # A Swarm rollback only restores one service. Replay the previous
                    # successful group snapshot, including its pinned commands.
                    prior = app.deployments.filter(
                        state=Deployment.State.SUBMITTED, pk__lt=applied.pk,
                    ).exclude(image="").first()
                    if applied.spec.get("workload") or (prior and prior.spec.get("workload")):
                        if not prior:
                            raise DeploymentConflict("No previous workload deployment is available.")
                        target = prior
            spec = {**target.spec, "network": network_name(scope),
                      "additional_networks": [n.docker_name for n in extras(app)]} if target else snapshot(app)
            if revision:
                spec["revision"] = revision
            if operation != Deployment.Operation.STOP and app.storage.exclude(
                state__in=["available", "failed", "measure", "restore"]
            ).exists():
                raise DeploymentConflict("Wait for the volume operation to finish.")
            if app.rollouts.filter(finished=False).exists():
                raise DeploymentConflict("Finish or abort the staged deployment first.")
            if operation == Deployment.Operation.DELETE:
                if app.job_runs.filter(finished_at=None).exists():
                    raise DeploymentConflict("Wait for active jobs to finish or cancel them first.")
            pending = False
            if operation in (Deployment.Operation.DEPLOY, Deployment.Operation.NO_CACHE, Deployment.Operation.ROLLBACK):
                if scope.admission.get("hardened"):
                    spec["hardened"] = True
                if operation == Deployment.Operation.ROLLBACK and target is None and any(
                    scope.admission.get(k) for k in ("hardened", "scan", "signed", "review")
                ):
                    raise PolicyError("Select a recorded deployment for policy checks.")
                check_revision(app, spec)
                pending = scope.admission.get("review", False)
            return Deployment.objects.create(
                approval="pending" if pending else "",
                error="Awaiting Owner approval in Operations." if pending else "",
                application=app,
                operation=operation,
                spec=spec,
                rollback_target=target,
                image=target.image if target else "",
            )
    except PolicyError as exc:
        raise DeploymentConflict(str(exc)) from exc
    except IntegrityError as exc:
        raise DeploymentConflict from exc


def enqueue_deployment(job):
    if job.approval == "pending":
        return
    try:
        deploy_application(job.pk)
    except Exception as exc:  # noqa: BLE001 - surface a clean API/UI error
        logger.exception("Could not enqueue deployment %s", job.pk)
        Deployment.objects.filter(pk=job.pk, state=Deployment.State.QUEUED).update(
            state=Deployment.State.FAILED,
            error="Could not queue deployment. Check the worker logs.",
        )
        raise DeploymentQueueError from exc
