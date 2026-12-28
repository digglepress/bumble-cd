"""Ordered sets of real, single-writer Swarm services. A stopped slot keeps its disk."""

import uuid
from datetime import timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers

from apps.core.locks import LockBusy, operation_lock
from orchestrator.errors import OrchestratorError

from . import storage
from .envvars import parse_dotenv
from .fleets import configure_image
from .models import (
    ACTIVE_DEPLOYMENT_STATES,
    Application,
    Deployment,
    Environment,
    SourceConnection,
    StatefulSet,
    StorageVolume,
)
from .queueing import DeploymentConflict, create_deployment, enqueue_deployment
from .resources.install import nodes
from .scheduling import PolicyError, check_quota, discovery_alias, lock_scope
from .shared import path_valid


class Create(serializers.Serializer):
    scope = serializers.IntegerField(min_value=1)
    name = serializers.RegexField(r"^[a-z0-9]+(?:-[a-z0-9]+)*\Z", max_length=32)
    image = serializers.CharField(max_length=300)
    registry = serializers.IntegerField(min_value=1)
    replicas = serializers.IntegerField(min_value=1, max_value=20)
    port = serializers.IntegerField(min_value=1, max_value=65535)
    driver = serializers.CharField(max_length=64)
    node = serializers.CharField(max_length=64, allow_blank=True, default="")
    target = serializers.CharField(max_length=180)
    size_gib = serializers.IntegerField(
        min_value=1, max_value=999999, allow_null=True, default=None
    )
    cpu_millicores = serializers.IntegerField(min_value=1, max_value=64000, default=500)
    memory_mb = serializers.IntegerField(min_value=16, max_value=1048576, default=256)
    environment = serializers.CharField(max_length=65536, allow_blank=True, default="")
    healthcheck = serializers.CharField(max_length=500, allow_blank=True, default="")


def listing():
    for group in (
        StatefulSet.objects.select_related("scope")
        .prefetch_related("members__service__runtime", "members__volume")
        .order_by("name")
    ):
        members = []
        for member in group.members.all():
            app = member.service
            runtime = getattr(app, "runtime", None)
            members.append(
                dict(
                    id=app.pk,
                    name=app.slug,
                    ordinal=member.ordinal,
                    volume=member.volume.name,
                    node=member.volume.node,
                    state=(
                        "stopped"
                        if runtime and runtime.stopped
                        else runtime.state
                        if runtime
                        else "pending"
                    ),
                    storage=member.volume.state,
                )
            )
        yield dict(
            id=group.pk,
            name=group.name,
            scope=group.scope_id,
            desired=group.desired,
            revision=group.revision,
            message=group.message,
            state=group.state,
            image=group.template["image"],
            members=members,
        )


def allocate(group):
    """Reserve identities and charge quotas before dispatching any storage operation."""
    count = group.members.count()
    if group.desired <= count:
        return
    spec = group.template
    accessible = storage.accessible_nodes()
    pool = sorted(
        n.id for n in nodes() if n.id in accessible and (not spec["node"] or n.id == spec["node"])
    )
    if not pool:
        raise PolicyError(
            "Choose an active manager or a ready worker with pinned administrative SSH access."
        )
    options = storage.capacity(spec["driver"], spec["size_gib"])
    occupied = list(group.members.values_list("volume__node", flat=True))
    for ordinal in range(count, group.desired):
        name = f"{group.name}-{ordinal}"
        if discovery_alias(name) != name:
            raise PolicyError("Use a set name without the reserved installation prefix.")
        node = min(pool, key=occupied.count)
        occupied.append(node)
        app = Application(
            scope=group.scope,
            slug=name,
            replicas=1,
            memory_mb=spec["memory_mb"],
            cpu_millicores=spec["cpu_millicores"],
            healthcheck=spec["healthcheck"],
        )
        configure_image(
            app,
            dict(
                image=spec["image"],
                port=spec["port"],
                registry=group.registry_id,
                environment=spec["environment"],
            ),
            False,
        )
        app.full_clean()
        app.save()
        volume = StorageVolume.objects.create(
            name=f"set-{group.pk}-{name}",
            source="pending-" + uuid.uuid4().hex,
            service=app,
            node=node,
            target=spec["target"],
            driver=spec["driver"],
            options=options,
            state="create",
        )
        group.members.create(ordinal=ordinal, service=app, volume=volume)
        transaction.on_commit(lambda v=volume: storage.enqueue(v, "create"))
    check_quota(group.scope)


@transaction.atomic
def change(data):
    if data["action"] == "create":
        form = Create(data=data)
        form.is_valid(raise_exception=True)
        spec = dict(form.validated_data)
        scope = lock_scope(get_object_or_404(Environment, pk=spec.pop("scope")).pk)
        if not scope.private_network:
            raise PolicyError("Enable a private environment network for stable DNS names.")
        if not path_valid(spec["target"]):
            raise PolicyError("Choose an absolute data directory.")
        spec["environment"] = parse_dotenv(spec["environment"])
        registry = get_object_or_404(SourceConnection, pk=spec.pop("registry"), kind="registry")
        group = StatefulSet.objects.create(
            scope=scope,
            name=spec.pop("name"),
            desired=spec.pop("replicas"),
            registry=registry,
            template=spec,
        )
    else:
        group = get_object_or_404(StatefulSet.objects.select_for_update(), pk=data["id"])
        group.scope = lock_scope(group.scope_id)
        if group.revision != data["revision"] or group.state == "applying":
            raise PolicyError("Refresh and finish the active stateful operation first.")
        if data["action"] == "ungroup":
            if group.state != "stopped" or group.desired or data.get("confirm") != group.name:
                raise PolicyError("Stop every replica and confirm the set name before ungrouping.")
            for member in group.members.select_related("service", "volume"):
                storage.offline(member.service)
                if member.volume.state not in ("available", "failed"):
                    raise PolicyError("Wait for all volume operations to finish.")
            group.members.all().delete()
            group.delete()
            return "Services are now independent. All volumes remain attached."
        if data["action"] not in ("scale", "redeploy"):
            raise PolicyError("Unknown stateful operation.")
        if data["action"] == "scale":
            group.desired = serializers.IntegerField(min_value=0, max_value=20).run_validation(
                data["replicas"]
            )
        else:
            group.members.filter(ordinal__lt=group.desired).update(applied_revision=0)
        if group.members.filter(service__deployments__state__in=ACTIVE_DEPLOYMENT_STATES).exists():
            raise PolicyError("Wait for member deployments to finish.")
        group.state = "applying"
        group.pending = None
        group.message = ""
        group.revision += 1
        group.save()
    allocate(group)
    return "Ordered rollout queued. Stopped volumes are retained."


def advance(group):
    job = group.pending
    if job:
        if job.state in ACTIVE_DEPLOYMENT_STATES:
            return
        if job.state != Deployment.State.SUBMITTED:
            raise PolicyError(
                f"{job.application.slug} failed. Review deployment #{job.pk} before retrying."
            )
        member = group.members.get(service_id=job.application_id)
        member.applied_revision = group.revision if job.operation == "deploy" else 0
        member.save(update_fields=["applied_revision"])
        group.pending = None
        group.save(update_fields=["pending", "updated_at"])
    members = list(group.members.select_related("service__runtime", "volume"))
    # Never advance past an unready predecessor, even following a worker restart.
    for m in [*reversed(members[group.desired :]), *members[: group.desired]]:
        app = m.service
        runtime = getattr(app, "runtime", None)
        running = runtime and runtime.applied_id and not runtime.stopped
        failed_stop = runtime and runtime.stopped and storage.unconfirmed_stop(app)
        if m.ordinal >= group.desired:
            if not running and not failed_stop and not storage.failed_writer(app):
                continue
            action = "stop"
        else:
            if failed_stop:
                raise PolicyError("Retry scaling down to confirm the previous stop first.")
            if m.volume.state == "failed":
                raise PolicyError(f"Review {m.volume.name} in Volumes, then retry.")
            if m.volume.state != "available":
                if group.updated_at < timezone.now() - timedelta(hours=1):
                    raise PolicyError("Storage timed out. Check the storage worker.")
                return
            if running and m.applied_revision:
                if (
                    runtime.state == "healthy"
                    and runtime.checked_at
                    and runtime.checked_at >= timezone.now() - timedelta(seconds=90)
                ):
                    continue
                if group.updated_at < timezone.now() - timedelta(minutes=10):
                    raise PolicyError(
                        f"{app.slug} did not become healthy. Review monitoring before retrying."
                    )
                return
            if (
                app.slug != f"{group.name}-{m.ordinal}"
                or app.scope_id != group.scope_id
                or app.replicas != 1
                or app.global_mode
                or app.volumes
                or m.volume.service_id != app.pk
            ):
                raise PolicyError("Member identity or storage changed. Review this service.")
            action = "deploy"
        next_job = create_deployment(app, action, stateful_group=group.pk)
        group.pending = next_job
        group.message = f"{action.capitalize()} {app.slug} · deployment #{next_job.pk}"
        group.save(update_fields=["pending", "message", "updated_at"])
        transaction.on_commit(lambda job=next_job: enqueue_deployment(job), robust=True)
        return
    group.state = "ready" if group.desired else "stopped"
    group.message = (
        "Ordered rollout complete." if group.desired else "All replicas stopped. Data retained."
    )
    group.save(update_fields=["state", "message", "updated_at"])


def tick(pk):
    try:
        with operation_lock(f"stateful-{pk}"), transaction.atomic():
            group = StatefulSet.objects.select_for_update().filter(pk=pk, state="applying").first()
            if group:
                try:
                    advance(group)
                except OrchestratorError:
                    group.message = "Could not confirm the previous task stopped. Verify Swarm connectivity and retry."
                    group.state = "failed"
                    group.save(update_fields=["state", "message", "updated_at"])
                except (PolicyError, DeploymentConflict) as exc:
                    group.message = str(exc)[:256] or "A member is busy. Retry after it finishes."
                    group.state = "failed"
                    group.save(update_fields=["state", "message", "updated_at"])
    except LockBusy:
        return
