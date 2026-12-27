"""A plan can be consumed once. Only the server's encrypted inputs are applied."""

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import is_owner
from apps.deployments.models import Application, Deployment, Stack, StackInstance, StackRun
from apps.deployments.networking import inherited
from apps.deployments.queueing import (
    DeploymentConflict,
    DeploymentQueueError,
    create_deployment,
    enqueue_deployment,
)
from apps.deployments.resources.access import visible
from apps.deployments.scheduling import PolicyError, check_quota, lock_scope, network_name
from apps.deployments.ui_api import SessionView

from .access import check_use, get_stack, require
from .planning import PlanInput, prepare_batch


class Conflict(APIException):
    status_code = 409
    default_detail = "The plan is stale. Review a new plan."


def instances(user, queryset):
    allowed = visible(user, Application.objects.all())
    owner = is_owner(user)
    records = (
        queryset.filter(service__in=allowed)
        .select_related("service__scope__project", "deployment", "run__version")
        .order_by("pk")
    )
    return [
        dict(
            id=i.pk,
            service=i.service_id,
            slug=i.service.slug,
            project=i.service.scope.project.name,
            environment=i.service.scope.name,
            version=i.run.version.number,
            run=i.run_id if owner or i.run.actor_id == user.pk else None,
            job=i.deployment_id,
            state=i.deployment.state if i.deployment_id else "created",
        )
        for i in records
    ]


def report(user, run):
    rows = instances(user, run.instances)
    states = {r["state"] for r in rows}
    if not run.applied_at:
        state = "planned" if run.expires_at > timezone.now() else "expired"
    elif states.intersection(("queued", "running", "converging")):
        state = "running"
    elif "failed" in states:
        state = "partial" if len(states) > 1 else "failed"
    else:
        state = "complete"
    return Response(
        dict(
            run=run.pk,
            stack=run.version.stack_id,
            version=run.version.number,
            state=state,
            instances=rows,
        )
    )


def enqueue(job):
    # One broken broker submission must not skip the other on-commit callbacks.
    try:
        enqueue_deployment(job)
    except DeploymentQueueError:
        pass  # enqueue_deployment has persisted the failed job for retry.


def job_for(app):
    job = create_deployment(app, Deployment.Operation.DEPLOY, resolved_revision=app.revision)
    transaction.on_commit(lambda: enqueue(job))
    return job


class Plan(SessionView):
    def post(self, request, pk):
        stack = get_stack(request.user, pk, "use")
        form = PlanInput(data=request.data)
        if not form.is_valid():
            raise ValidationError("Check service names, domains, target environments and inputs.")
        data = form.validated_data
        version = get_object_or_404(stack.versions, number=data["version"])
        candidates = prepare_batch(request.user, version.definition, data)
        preview = [item.preview for item in candidates]
        now = timezone.now()
        StackRun.objects.filter(expires_at__lte=now, plan__isnull=False).update(plan=None)
        run = StackRun.objects.create(
            version=version,
            actor=request.user,
            deploy=data["deploy"],
            expires_at=now + timedelta(minutes=15),
            plan=dict(data=data, preview=preview, revision=stack.revision),
        )
        audit.record(
            request, "stack.plan", target=stack, detail={"run": run.pk, "count": len(preview)}
        )
        return Response(
            dict(run=run.pk, expires=run.expires_at, preview=preview, deploy=run.deploy)
        )


class Apply(SessionView):
    def post(self, request, pk):
        user = request.user
        stack = get_stack(user, pk, "use")
        if (
            not isinstance(request.data, dict)
            or set(request.data) != {"run"}
            or type(request.data["run"]) is not int
            or not 0 < request.data["run"] < 2**63
        ):
            raise ValidationError("Apply accepts only the reviewed plan ID.")
        run = get_object_or_404(
            StackRun.objects.select_related("version"),
            version__stack=stack,
            actor=user,
            pk=request.data["run"],
        )
        if run.applied_at:
            require(user, "services.view")
            return report(user, run)
        if (
            not run.plan
            or run.expires_at <= timezone.now()
            or stack.revision != run.plan["revision"]
        ):
            raise Conflict
        # Verify external dependencies and resolve Git outside the write transaction.
        candidates = prepare_batch(user, run.version.definition, run.plan["data"])
        if [item.preview for item in candidates] != run.plan["preview"]:
            raise Conflict
        try:
            with transaction.atomic():
                # Conditional update also serializes duplicate requests on SQLite.
                now = timezone.now()
                claimed = StackRun.objects.filter(
                    pk=run.pk, applied_at=None, expires_at__gt=now
                ).update(applied_at=now, plan=None)
                if not claimed:
                    run.refresh_from_db()
                    if run.applied_at:
                        return report(user, run)
                    raise Conflict
                if (
                    not Stack.objects.select_for_update()
                    .filter(pk=pk, revision=stack.revision)
                    .exists()
                ):
                    raise Conflict
                get_stack(user, pk, "use")
                for scope_id in sorted({item.form.scope.pk for item in candidates}):
                    scope = lock_scope(scope_id)
                    batch = [item for item in candidates if item.form.scope.pk == scope_id]
                    if any(item.preview["network"] != network_name(scope) or item.preview.get("additional_networks", []) != inherited(scope) for item in batch):
                        raise Conflict()
                    check_quota(scope, [item.form.instance for item in batch])
                for item, row in zip(candidates, run.plan["data"]["instances"], strict=True):
                    app = item.save(user)
                    StackInstance.objects.create(
                        run=run,
                        service=app,
                        overrides=row["values"],
                        deployment=job_for(app) if run.deploy else None,
                    )
                run.applied_at = now
                audit.record(
                    request,
                    "stack.apply",
                    target=stack,
                    detail={"run": run.pk, "deploy": run.deploy, "count": len(candidates)},
                )
        except PolicyError as exc:
            raise Conflict(str(exc)) from exc
        except (IntegrityError, DeploymentConflict) as exc:
            raise Conflict("A service or route changed. Generate a new plan.") from exc
        return report(user, run)


class Instances(SessionView):
    def get(self, request, pk):
        stack = get_stack(request.user, pk)
        require(request.user, "services.view")
        return Response(
            {
                "instances": instances(
                    request.user, StackInstance.objects.filter(run__version__stack=stack)
                )
            }
        )


class Run(SessionView):
    def lookup(self, user, pk):
        require(user, "services.view", "stacks.view")
        run = get_object_or_404(StackRun.objects.select_related("version"), pk=pk)
        get_stack(user, run.version.stack_id)
        if not is_owner(user) and run.actor_id != user.pk:
            raise PermissionDenied
        return run

    def get(self, request, pk):
        return report(request.user, self.lookup(request.user, pk))

    def post(self, request, pk):
        run = self.lookup(request.user, pk)
        check_use(request.user, run.version.definition, True)
        if (
            not isinstance(request.data, dict)
            or type(request.data.get("retry")) is not int
            or not 0 < request.data["retry"] < 2**63
        ):
            raise ValidationError("Choose a failed instance.")
        try:
            with transaction.atomic():
                item = get_object_or_404(
                    run.instances.select_for_update(),
                    pk=request.data["retry"],
                    service__in=visible(request.user, Application.objects.all()),
                )
                previous = item.deployment
                if (
                    not previous
                    or previous.state != Deployment.State.FAILED
                    or item.service.deployments.first().pk != previous.pk
                ):
                    raise Conflict("Only the latest failed deployment can be retried.")
                from apps.deployments.services import snapshot

                current = snapshot(item.service)
                if current != previous.spec:
                    raise Conflict(
                        "Configuration changed. Deploy directly from the service instead."
                    )
                item.deployment = job_for(item.service)
                item.save(update_fields=["deployment"])
                audit.record(
                    request,
                    "stack.retry",
                    target=item.service,
                    detail={"run": pk, "job": item.deployment_id},
                )
        except (DeploymentConflict, IntegrityError) as exc:
            raise Conflict("A deployment is already in progress.") from exc
        return report(request.user, run)
