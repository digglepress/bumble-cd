"""Owner-defined environment admission rules and Swarm disruption budgets."""

import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import serializers

from orchestrator.errors import OrchestratorError

from .models import Application, Deployment, Environment
from .scheduling import PolicyError, lock_scope


class Admission(serializers.Serializer):
    review = serializers.BooleanField(default=False)
    signed = serializers.BooleanField(default=False)
    scan = serializers.BooleanField(default=False)
    hardened = serializers.BooleanField(default=False)
    revision = serializers.IntegerField(min_value=0)
    health = serializers.BooleanField(default=False)
    memory = serializers.BooleanField(default=False)
    backup = serializers.BooleanField(default=False)
    nonroot = serializers.BooleanField(default=False)
    registries = serializers.CharField(max_length=512, allow_blank=True, default="")

    def validate_registries(self, value):
        hosts = sorted(set(value.lower().replace(",", " ").split()))
        if any(not re.fullmatch(r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?", h) for h in hosts):
            raise serializers.ValidationError("Enter registry hosts without paths.")
        return hosts


def registry(image):
    host, slash, _ = image.partition("/")
    if slash and ("." in host or ":" in host or host == "localhost"):
        return host.lower()
    return "docker.io"


def enforce(scope, app, spec):
    from .image_checks import validate

    policy = scope.admission
    if not policy:
        return
    validate(policy, spec)
    if policy.get("health") and not (spec.get("healthcheck") or spec.get("probes", {}).get("readiness")):
        raise PolicyError("This environment requires a health check or readiness probe.")
    if policy.get("backup") and app.database_engine and (
        not app.pk or not app.backup_schedules.filter(enabled=True, database_name="").exists()
    ):
        raise PolicyError("Enable scheduled instance backups before deploying this database.")
    steps = spec.get("workload", {}).get("steps", [])
    if policy.get("memory") and any(not item.get("memory_mb") for item in [spec, *steps]):
        raise PolicyError("Set a memory limit for each container in this environment.")
    if (policy.get("nonroot") or policy.get("hardened")) and (
        steps or not re.fullmatch(r"[1-9][0-9]{0,8}(?::[0-9]{1,9})?", spec.get("container_user") or "")
    ):
        raise PolicyError("Set a nonzero numeric container UID. Auxiliary steps cannot guarantee this policy.")
    if policy.get("hardened") and not spec.get("hardened"):
        raise PolicyError("This environment requires a fresh restricted deployment.")
    approved = policy.get("registries")
    if approved:
        from .models import SourceConnection

        image = spec.get("image")
        host = registry(image) if image else settings.REGISTRY_HOST
        if not image and spec.get("build_registry_id"):
            host = SourceConnection.objects.filter(
                pk=spec["build_registry_id"], kind="registry"
            ).values_list("host", flat=True).first()
        if host not in approved or any(
            step.get("image") and registry(step["image"]) not in approved for step in steps
        ):
            raise PolicyError("Choose an approved image or build registry for every container.")


def reviews():
    for job in Deployment.objects.filter(approval="pending", state="queued").select_related("application").order_by("pk"):
        yield dict(id=job.pk, scope=job.application.scope_id, name=job.application.slug, operation=job.operation,
                   revision=job.image or job.spec.get("image") or job.spec.get("revision") or "Previous release",
                   expires=job.created_at + timedelta(hours=24))


@transaction.atomic
def change(data):
    if data["action"] in ("approve", "reject"):
        from .stacks.runs import enqueue

        approve = data["action"] == "approve"
        now = timezone.now()
        pending = Deployment.objects.filter(pk=data["id"], approval="pending", state="queued",
                                             created_at__gt=now - timedelta(hours=24))
        if not pending.update(approval="approved" if approve else "rejected", updated_at=now,
                              state="queued" if approve else "failed", error="" if approve else "Rejected by Owner."):
            raise PolicyError("This deployment is no longer awaiting review.")
        if approve:
            job = Deployment.objects.get(pk=data["id"])
            transaction.on_commit(lambda: enqueue(job))
            return "Deployment approved for execution."
        return "Deployment rejected."
    if data["action"] == "admission":
        scope = get_object_or_404(Environment, pk=data["id"])
        scope = lock_scope(scope.pk)
        form = Admission(data=data)
        form.is_valid(raise_exception=True)
        rules = dict(form.validated_data)
        if rules["signed"] and not settings.COSIGN_PUBLIC_KEY:
            raise PolicyError("Configure BUMBLECD_COSIGN_PUBLIC_KEY before enabling signature checks.")
        if any(rules.get(key) for key in ("review", "scan", "signed", "hardened")) and Application.objects.filter(
            scope=scope, rollouts__finished=False
        ).exists():
            raise PolicyError("Finish or abort staged deployments before enabling these checks.")
        if rules.pop("revision") != scope.admission_revision:
            raise PolicyError("Refresh before replacing a newer policy.")
        scope.admission = rules if any(rules.values()) else {}
        scope.admission_revision += 1
        scope.save(update_fields=["admission", "admission_revision"])
        return "Deployment requirements saved. Running services are unchanged."
    if data["action"] == "budget":
        app = get_object_or_404(Application.objects.select_for_update(), pk=data["id"])
        count = int(data["minimum"])
        if not 0 <= count <= 100:
            raise PolicyError("Choose a minimum between 0 and 100.")
        app.minimum_available = count
        app.save(update_fields=["minimum_available"])
        return "Maintenance budget saved."
    raise PolicyError("Unknown policy operation.")


def maintenance(engine, node):
    from .probes import needs_restart, ready
    from .services import owned_service

    result = []
    available = {n.id for n in engine.list_nodes() if n.is_ready and n.availability != "drain"}
    for app in Application.objects.filter(minimum_available__gt=0).select_related("scope__project", "runtime__applied"):
        live = owned_service(engine, app)
        if not live:
            continue
        tasks = [t for t in engine.service_tasks(live.id)
                 if t.service_id == live.id and t.desired_state == "running" and t.is_running]
        affected = sum(t.node_id == node for t in tasks)
        if affected:
            runtime = getattr(app, "runtime", None)
            probes = runtime.applied.spec.get("probes") if runtime and runtime.applied else {}
            results = runtime.replicas if runtime else {}
            remaining = len({
                t.slot or t.node_id for t in tasks
                if t.node_id != node and t.node_id in available
                and (not probes or (t.id in results and ready(results[t.id]) and not needs_restart(results[t.id])))
            })
            result.append(dict(
                id=app.pk, name=str(app), minimum=app.minimum_available,
                affected=affected, remaining=remaining, blocked=remaining < app.minimum_available,
            ))
    return result


def capacity(engine, node):
    """Summarize live Swarm reservations. Final placement remains the scheduler's decision."""
    from collections import Counter

    nodes = engine.list_nodes()
    others = [n for n in nodes if n.id != node and n.is_ready and n.availability == "active"]
    destinations = {n.id for n in others}
    active = [t for t in engine.active_tasks() if t.desired_state == "running"]
    counts = Counter(t.service_id for t in active if t.node_id == node)
    services = {s.id: s.name for s in engine.list_services()}
    managers = [n for n in nodes if n.is_manager]

    def reserved(key, ids, divisor):
        return sum(t.reservations.get(key, 0) for t in active if t.node_id in ids) / divisor

    return dict(
        affected=[{"name": services.get(pk, pk), "count": count} for pk, count in counts.items()],
        managers=[{"name": n.hostname, "leader": n.is_leader, "state": n.state} for n in managers],
        nodes=len(others),
        cpu=reserved("NanoCPUs", {node}, 1e6),
        memory=reserved("MemoryBytes", {node}, 2**20),
        free_cpu=sum(n.cpu_cores * 1000 for n in others) - reserved("NanoCPUs", destinations, 1e6),
        free_memory=sum(n.memory_mb for n in others) - reserved("MemoryBytes", destinations, 2**20),
    )


def require_budget(engine, node):
    if any(row["blocked"] for row in maintenance(engine, node)):
        raise OrchestratorError("Drain blocked by a service availability budget. Review Operations before retrying.")


def update_availability(engine, node, availability, *, remove=False):
    from apps.core.locks import LockBusy, operation_lock

    try:
        with operation_lock("swarm-maintenance"):
            if availability == "drain":
                require_budget(engine, node)
            engine.update_node(node, availability=availability)
            if remove:
                engine.remove_node(node, force=True)
    except LockBusy as exc:
        raise OrchestratorError("Another maintenance operation is in progress. Retry shortly.") from exc
