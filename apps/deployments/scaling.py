"""Replica decisions use the applied revision and complete, consecutive samples."""

import math
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from .models import ACTIVE_DEPLOYMENT_STATES, ClusterEvent, DemandSignal, ServiceRuntime
from .monitoring import MAX_AGE
from .scheduling import PolicyError, check_quota, lock_scope

PUSH_METRICS = ("redis", "rabbitmq", "connections", "custom")


class ScalingInput(serializers.Serializer):
    revision = serializers.IntegerField(min_value=0)
    automatic = serializers.BooleanField()
    replicas = serializers.IntegerField(min_value=1, max_value=100, required=False)
    minimum = serializers.IntegerField(min_value=0, max_value=100, default=1)
    metric = serializers.ChoiceField(choices=("", "requests", "latency", *PUSH_METRICS), default="")
    target = serializers.IntegerField(min_value=1, max_value=1000000000, default=100)
    schedule = serializers.RegexField(r"^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$",
                                     default="", allow_blank=True)
    scheduled = serializers.IntegerField(min_value=1, max_value=100, default=1)
    maximum = serializers.IntegerField(min_value=1, max_value=100, default=5)
    cpu = serializers.IntegerField(min_value=1, max_value=100, allow_null=True, default=None)
    memory = serializers.IntegerField(min_value=1, max_value=100, allow_null=True, default=None)
    interval = serializers.IntegerField(min_value=30, max_value=600, default=30)
    stabilization = serializers.IntegerField(min_value=60, max_value=1800, default=300)
    step = serializers.IntegerField(min_value=1, max_value=10, default=2)

    def validate(self, data):
        if not data["automatic"]:
            if "replicas" not in data:
                raise serializers.ValidationError("Enter a manual replica count.")
        elif data["minimum"] > data["maximum"]:
            raise serializers.ValidationError("Minimum replicas cannot exceed maximum replicas.")
        elif data["schedule"] and (
            data["scheduled"] > data["maximum"] or data["schedule"][:5] == data["schedule"][6:]
        ):
            raise serializers.ValidationError("Use distinct times and keep scheduled replicas within the maximum.")
        elif not (data["cpu"] or data["memory"] or data["metric"] or data["schedule"]):
            raise serializers.ValidationError("Set a resource target, event metric or schedule.")
        elif data["minimum"] == 0 and (data["cpu"] or data["memory"] or data["metric"] in ("requests", "latency")):
            raise serializers.ValidationError("Zero replicas requires an external signal or schedule without local metrics.")
        return data


def eligibility(app, job, policy):
    if app.pk and app.rollouts.filter(finished=False).exists():
        return "Finish the staged deployment before changing scaling."
    if app.engine or app.global_mode or app.volumes or (job and (job.spec.get("volumes") or job.spec.get("storage"))):
        return "Scaling is limited to stateless Git and image services without mounts."
    if not job or job.state != "submitted" or job.application_id != app.pk:
        return "Deploy the service before configuring scaling."
    if policy.get("automatic"):
        for key, field, label in (
            ("cpu", "cpu_millicores", "CPU"),
            ("memory", "memory_mb", "memory"),
        ):
            if policy.get(key) and not job.spec.get(field):
                return f"Set and deploy a {label} limit before using this target."
    return ""


def desired_count(runtime):
    return runtime.target_replicas if runtime.target_replicas is not None else (
        runtime.applied.spec.get("replicas") if runtime.applied else None
    )


def _demand(data, tasks, job, policy):
    readings = data["replicas"]
    if (
        data["deployment"] != str(job.pk)
        or data["desired"] != len(tasks)
        or set(readings) != tasks
        or not tasks
    ):
        return None
    ratios = []
    for key, field in (("cpu", "cpu_millicores"), ("memory", "memory_mb")):
        if policy[key]:
            if any(key not in row for row in readings.values()):
                return None
            mean = sum(row[key] for row in readings.values()) / len(tasks)
            ratios.append(100 * mean / job.spec[field] / policy[key])
    metric = policy.get("metric")
    if metric in ("requests", "latency"):
        value = data.get(metric)
        if value is None:
            if metric != "latency" or data.get("requests") != 0:
                return None
            value = 0
        denominator = policy["target"] * (len(tasks) if metric == "requests" else 1)
        ratios.append(value / denominator)
    return max(ratios, default=0)


@transaction.atomic
def observe(app, metric, value):
    """Accept a current gauge from a trusted collector. Silence is never a zero."""
    runtime = ServiceRuntime.objects.select_for_update().filter(application=app).first()
    if (not runtime or not runtime.applied_id or metric not in PUSH_METRICS
            or runtime.scaling.get("metric") != metric or not runtime.scaling.get("automatic")
            or not math.isfinite(value) or not 0 <= value <= 1e15):
        raise PolicyError("Select a matching external metric and send a nonnegative, finite reading.")
    now = timezone.now()
    previous = DemandSignal.objects.filter(application=app, deployment=runtime.applied, metric=metric).first()
    idle = None
    if value == 0:
        idle = now
        if previous and previous.idle_since and (now - previous.observed).total_seconds() <= MAX_AGE:
            idle = previous.idle_since
    DemandSignal.objects.update_or_create(application=app, defaults={
        "metric": metric, "deployment": runtime.applied, "observed": now,
        "value": value, "idle_since": idle,
    })


def floor(policy, now):
    schedule = policy.get("schedule")
    if schedule:
        start, end = schedule.split("-")
        clock = now.strftime("%H:%M")
        active = start <= clock < end if start < end else clock >= start or clock < end
        if active:
            return max(policy["minimum"], policy["scheduled"])
    return policy["minimum"]


def event_demand(runtime, now):
    policy = runtime.scaling
    signal = DemandSignal.objects.filter(
        application=runtime.application, deployment=runtime.applied, metric=policy["metric"],
        observed__gte=now - timedelta(seconds=MAX_AGE),
    ).first()
    if not signal:
        return None
    return math.ceil(signal.value / policy["target"]), signal.idle_since


def recommendation(runtime, tasks, now):
    """Add at most step replicas and remove one at a time, with a 10% deadband."""
    policy, job, current = runtime.scaling, runtime.applied, len(tasks)
    if reason := eligibility(runtime.application, job, policy):
        return current, reason
    metric = policy.get("metric")
    minimum = floor(policy, now)
    if policy.get("schedule") and current < minimum:
        return min(current + policy["step"], minimum), "Scheduled minimum."
    if metric in PUSH_METRICS:
        demand = event_demand(runtime, now)
        if demand is None:
            return current, "Waiting for a fresh external metric."
        requested, idle = demand
        minimum = max(minimum, min(requested, policy["maximum"]))
        if current < minimum:
            return min(current + policy["step"], minimum), "External demand."
        if current == 1 and not minimum and (
            not idle or (now - idle).total_seconds() < policy["stabilization"]
        ):
            return current, "Waiting for continuous idle readings."
    if (metric in PUSH_METRICS or policy.get("schedule")) and not (
        policy["cpu"] or policy["memory"] or metric in ("requests", "latency")
    ):
        if current <= minimum:
            return current, "At the scheduled or external target."
        if runtime.scaled_at and (now - runtime.scaled_at).total_seconds() < policy["stabilization"]:
            return current, "Waiting for the scale-down window."
        return current - 1, "Scheduled or external demand decreased."
    since = now - timedelta(seconds=policy["stabilization"] + MAX_AGE)
    samples = runtime.application.samples.filter(collected_at__gte=since).order_by("-collected_at")
    newest, last = None, now
    for sample in samples:
        if (last - sample.collected_at).total_seconds() > MAX_AGE or (
            runtime.scaled_at and sample.collected_at < runtime.scaled_at
        ):
            break
        ratio = _demand(sample.data, tasks, job, policy)
        if ratio is None:
            break
        if newest is None:
            newest = sample.collected_at
            if current < minimum:
                return min(current + policy["step"], minimum), "Below minimum replicas."
            if current > policy["maximum"]:
                return current - 1, "Above maximum replicas."
            if ratio > 1.1:
                target = min(
                    policy["maximum"], current + policy["step"], math.ceil(current * ratio)
                )
                return target, "Usage above target." if target > current else "At maximum replicas."
            if current == minimum and ratio < 0.9:
                return current, "At minimum replicas."
        if ratio >= 0.9 or math.ceil(current * ratio) >= current:
            return current, "Holding the current replica count."
        if (newest - sample.collected_at).total_seconds() >= policy["stabilization"]:
            return current - 1, "Sustained usage below target."
        last = sample.collected_at
    if newest:
        return current, "Waiting for sustained low usage."
    return current, "Waiting for fresh readings from every replica."


def admit_target(runtime, target):
    scope = lock_scope(runtime.application.scope_id)
    check_quota(scope, extra=(runtime.application_id, {**runtime.applied.spec, "replicas": max(1, target)}))


def _status(runtime, message, *, warning=False):
    if runtime.scaling_status != message:
        ServiceRuntime.objects.filter(
            pk=runtime.pk, scaling_revision=runtime.scaling_revision
        ).update(scaling_status=message)
        runtime.scaling_status = message
        if warning:
            ClusterEvent.objects.create(
                application=runtime.application,
                code="scaling.blocked",
                level="warning",
                message=message,
            )


def autoscale(runtime, tasks):
    if not runtime.scaling.get("automatic") or runtime.policy != ServiceRuntime.Policy.AUTO:
        return
    now = timezone.now()
    if (
        runtime.scaled_at
        and (now - runtime.scaled_at).total_seconds() < runtime.scaling["interval"]
    ):
        return
    current = desired_count(runtime)
    if len(tasks) != current:
        return
    target, reason = recommendation(runtime, tasks, now)
    if current == target:
        return _status(runtime, reason)
    app = runtime.application
    try:
        with transaction.atomic():
            admit_target(runtime, target)
            if app.deployments.filter(state__in=ACTIVE_DEPLOYMENT_STATES).exists():
                return
            message = f"Scaling from {current} to {target} replicas. {reason}"
            changed = ServiceRuntime.objects.filter(
                pk=runtime.pk,
                policy=ServiceRuntime.Policy.AUTO,
                stopped=False,
                scaling_revision=runtime.scaling_revision,
                applied=runtime.applied,
                target_replicas=runtime.target_replicas,
            ).update(
                target_replicas=target,
                previous_replicas=current,
                scaled_at=now,
                scaling_status=message,
                scaling_revision=runtime.scaling_revision + 1,
                attempts=0,
                retry_at=None,
            )
            if changed:
                ClusterEvent.objects.create(
                    application=app, code="scaling.automatic", message=message
                )
                return target
    except PolicyError as exc:
        _status(runtime, str(exc), warning=True)
