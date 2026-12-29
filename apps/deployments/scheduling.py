"""Environment admission, discovery and placement for every deployment path."""

import re
from collections import Counter, defaultdict

from django.conf import settings
from django.db import connection
from django.db.models import F

from orchestrator.spec import Placement

from .models import ACTIVE_DEPLOYMENT_STATES, Deployment, Environment, ServiceJobRun

SCHEDULING_FIELDS = (
    "reserve_cpu_millicores",
    "reserve_memory_mb",
    "node_role",
    "required_labels",
    "spread_by",
    "max_per_node",
    "global_mode",
    "recreate",
)
QUOTAS = {
    "services": "services",
    "cpu_millicores": "CPU (millicores)",
    "memory_mb": "memory (MiB)",
    "volumes": "named volumes",
}
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}")
VALUE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}")


class PolicyError(ValueError):
    pass


def capacity_explanation(engine, service_id, desired):
    """Explain a pending Swarm task without exposing other services or changing placement."""
    from orchestrator.errors import OrchestratorError

    try:
        nodes = engine.list_nodes()
        tasks = engine.active_tasks()
    except OrchestratorError:
        return "No suitable node. Reservation and placement details are unavailable."
    used = defaultdict(Counter)
    replicas = Counter()
    for task in tasks:
        if task.node_id and task.desired_state == "running":
            used[task.node_id].update(task.reservations)
            if task.service_id == service_id:
                replicas[task.node_id] += 1
    rules = desired.placement
    reasons = Counter()
    for node in nodes:
        if not node.is_ready or node.availability != "active":
            reasons["not active or ready"] += 1
            continue
        values = {"node.id": node.id, "node.role": node.role, "node.hostname": node.hostname}
        values.update({"node.labels." + k: v for k, v in node.labels.items()})
        if any(
            values.get(key.strip()) != value.strip()
            for key, operator, value in (rule.partition("==") for rule in rules.constraints)
            if operator and (key.strip() in values or key.strip().startswith("node.labels."))
        ):
            reasons["placement mismatch"] += 1
            continue
        if rules.max_per_node and replicas[node.id] >= rules.max_per_node:
            reasons["replica cap reached"] += 1
            continue
        available = used[node.id]
        if (desired.resources.reserve_cpus or 0) * 1e9 > node.cpu_cores * 1e9 - available["NanoCPUs"]:
            reasons["insufficient CPU"] += 1
        elif (desired.resources.reserve_memory_mb or 0) * 2**20 > node.memory_mb * 2**20 - available["MemoryBytes"]:
            reasons["insufficient memory"] += 1
        else:
            reasons["no obvious constraint"] += 1
    summary = ", ".join(f"{reasons[key]} {key}" for key in sorted(reasons))
    return "No suitable node. Node estimates: " + (summary or "no nodes reported") + "."


def network_name(scope):
    return (
        f"{settings.OBJECT_PREFIX}-env-{scope.pk}"
        if scope.private_network
        else settings.PROXY_NETWORK
    )


def discovery_alias(slug):
    # Management containers join several overlays. Never let a workload claim
    # another service's canonical name or a control-plane hostname.
    if slug.startswith(settings.OBJECT_PREFIX + "-") or slug in {
        "web",
        "worker",
        "traefik",
        "localhost",
        "docker",
    }:
        return slug + ".internal"
    return slug


def parse_labels(text):
    labels = {}
    if not text:
        return labels
    for raw in text.split(","):
        key, _, value = raw.strip().partition("=")
        if not KEY.fullmatch(key) or not VALUE.fullmatch(value):
            raise PolicyError("Use comma-separated labels such as region=lagos, storage=ssd.")
        if key in labels:
            raise PolicyError("Specify each label only once.")
        labels[key] = value
    return labels


def scheduling_errors(data, managed=False):
    errors = {}
    for key, label in [("cpu_millicores", "CPU"), ("memory_mb", "memory")]:
        if data.get(key) and (data.get("reserve_" + key) or 0) > data[key]:
            errors["reserve_" + key] = f"The {label} reservation cannot exceed its limit."
    if data.get("global_mode") and data.get("max_per_node"):
        errors["max_per_node"] = "Global services already run once per eligible node."
    if managed:
        for key in SCHEDULING_FIELDS[2:]:
            if data.get(key):
                errors[key] = "Managed resources must stay on their storage node."
    try:
        parse_labels(data.get("required_labels"))
    except PolicyError as exc:
        errors["required_labels"] = str(exc)
    if data.get("spread_by") and not KEY.fullmatch(data["spread_by"]):
        errors["spread_by"] = "Use a label name such as region."
    return errors


def placement(app, data):
    if app.engine:
        return Placement(constraints=(f"node.id == {app.database_node_id}",))
    rules = []
    if role := data.get("node_role"):
        rules.append(f"node.role == {role}")
    for key, value in parse_labels(data.get("required_labels")).items():
        rules.append(f"node.labels.{key} == {value}")
    spread = data.get("spread_by")
    return Placement(
        constraints=tuple(rules),
        max_per_node=data.get("max_per_node"),
        preferences=(("spread", f"node.labels.{spread}"),) if spread else (),
    )


def lock_scope(pk):
    """Serialize admissions, including SQLite where SELECT FOR UPDATE is a no-op."""
    if connection.vendor == "sqlite":
        Environment.objects.filter(pk=pk).update(private_network=F("private_network"))
    return Environment.objects.select_for_update().get(pk=pk)


def _allocation(spec):
    count = 0 if spec.get("global_mode") else spec.get("replicas", 1)
    # Companions have independent replica counts. Only one lifecycle step runs at once.
    steps = spec.get("workload", {}).get("steps", [])
    companions = [s for s in steps if s["phase"] == "companion"]
    temporary = [s for s in steps if s["phase"] != "companion"]

    def total(key):
        if not count or not spec.get(key):
            return None
        return (count * spec[key] + sum(s[key] * s["replicas"] for s in companions)
                + max((s[key] for s in temporary), default=0))

    return {
        "services": 1 + len(companions) + bool(temporary),
        "cpu_millicores": total("cpu_millicores"),
        "memory_mb": total("memory_mb"),
        "volumes": sum(m.get("type", "volume") == "volume" for m in spec.get("volumes", [])),
    }


def usage(scope, candidates=(), extra=None):
    # Never release a live reservation just because an operator saved a smaller draft.
    # Charge the maximum of draft, applied and queued configurations per service.
    rows = defaultdict(list)
    for draft in scope.services.values("pk", "global_mode", "replicas", "cpu_millicores", "memory_mb", "volumes", "workload"):
        rows[draft["pk"]].append(_allocation(draft))
    for app in candidates:
        rows[app.pk or id(app)] = [_allocation(vars(app))]
    deployed = Deployment.objects.filter(
        application__scope=scope,
        application__runtime__stopped=False,
        pk=F("application__runtime__applied_id"),
    )
    inflight = Deployment.objects.filter(
        application__scope=scope,
        state__in=ACTIVE_DEPLOYMENT_STATES,
        operation__in=["deploy", "no_cache", "rollback"],
    )
    for pk, spec, job, applied, target, previous in (deployed | inflight).values_list(
        "application_id", "spec", "pk", "application__runtime__applied_id",
        "application__runtime__target_replicas", "application__runtime__previous_replicas",
    ):
        if "replicas" in spec:
            rows[pk].append(_allocation(spec))
            if job == applied and target is not None:
                rows[pk].append(_allocation({**spec, "replicas": max(1, target, previous or 0)}))
    # A job runs separately from the web replicas. Keep its reservation until cleanup.
    active = ServiceJobRun.objects.filter(application__scope=scope, finished_at=None)
    for pk, spec in active.values_list("pk", "deployment__spec"):
        rows[("job", pk)].append(_allocation({**(spec or {}), "replicas": 1, "global_mode": False, "volumes": [], "workload": {}}))
    from .models import Rollout
    for pk, spec in Rollout.objects.filter(application__scope=scope, finished=False).values_list("pk", "candidate__spec"):
        rows[("rollout", pk)].append(_allocation(spec))
    if extra:
        rows[extra[0]].append(_allocation(extra[1]))
    for volume in scope.services.filter(storage__isnull=False).values_list("storage__pk", flat=True):
        rows[("storage", volume)].append({"services": 0, "volumes": 1, "memory_mb": 0, "cpu_millicores": 0})
    return {
        key: None
        if any(row[key] is None for group in rows.values() for row in group)
        else sum(max(row[key] for row in group) for group in rows.values())
        for key in QUOTAS
    }


def check_quota(scope, candidates=(), extra=None):
    limits = {k: getattr(scope, "max_" + k) for k in QUOTAS}
    if all(limit is None for limit in limits.values()):
        return
    totals = usage(scope, candidates, extra)
    for key, limit in limits.items():
        if limit is None:
            continue
        if totals[key] is None:
            raise PolicyError(
                f"Set a per-replica {QUOTAS[key]} limit on every service before using this quota."
            )
        if totals[key] > limit:
            raise PolicyError(
                f"Environment quota exceeded for {QUOTAS[key]} ({totals[key]} requested, {limit} allowed)."
            )


def admit(app):
    check_quota(lock_scope(app.scope_id), [app])


def check_revision(app, spec):
    from .guardrails import enforce
    from .workloads import validate

    validate(spec)
    scope = Environment.objects.get(pk=app.scope_id)
    enforce(scope, app, spec)
    if spec.get("network", settings.PROXY_NETWORK) != network_name(scope):
        raise PolicyError(
            "The environment network changed. Deploy the current service configuration."
        )
    check_quota(scope, extra=(app.pk, spec))
