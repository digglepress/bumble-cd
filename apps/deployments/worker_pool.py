"""Opt-in, single-writer autoscaling for dedicated disposable Swarm workers."""

from datetime import timedelta

import boto3
from django.conf import settings
from django.utils import timezone
from huey import crontab

from apps.core import audit
from apps.core.locks import LockBusy, operation_lock
from apps.core.orchestration import get_orchestrator
from config.huey import huey

from .cloud_pool import CloudPool
from .maintenance import drained, preflight
from .models import ACTIVE_DEPLOYMENT_STATES, Deployment, IdleWorker
from .scheduling import PolicyError


def idle_candidate(engine, nodes, tasks, minutes):
    """Require consecutive five-minute, empty-worker observations before draining."""
    if type(minutes) is not int or not 15 <= minutes <= 1440:
        raise PolicyError("Choose 15–1440 minutes of observed idle time.")
    now = timezone.now()
    busy = {t.node_id for t in tasks}
    eligible = [n for n in nodes if n.availability == "active" and n.id not in busy
                and n.labels.get("bumblecd.disposable") == "true" and not n.labels.get("bumblecd.retire")]
    IdleWorker.objects.exclude(node__in=[n.id for n in eligible]).delete()
    for node in eligible:
        instance = node.labels["bumblecd.instance"]
        row, _ = IdleWorker.objects.get_or_create(node=node.id, defaults=dict(instance=instance, since=now, sampled=now))
        if row.instance != instance or not timedelta() <= now - row.sampled <= timedelta(minutes=7):
            row.instance = instance
            row.since = now
        row.sampled = now
        row.save()
        if now - row.since >= timedelta(minutes=minutes):
            review = preflight(engine, node.id)
            if not review["blockers"] and not review["affected"]:
                return "drain:" + instance
    return "stable"


def proposal(engine, group, config):
    name = group["AutoScalingGroupName"]
    if (name != config["group"] or group.get("MixedInstancesPolicy")
            or not any(t["Key"] == "bumblecd-pool" and t["Value"] == config["cluster"] for t in group["Tags"])
            or engine.swarm_info().cluster_id != config["cluster"]):
        raise PolicyError("Requires a dedicated, tagged, single-size pool for this Swarm.")
    desired = group["DesiredCapacity"]
    maximum = min(group["MaxSize"], config["maximum"])
    minimum = max(group["MinSize"], config["minimum"])
    price = config["hourly_cents"]
    budget = config["budget_cents"]
    if (any(type(n) is not int or n <= 0 for n in (minimum, maximum, price, budget))
            or minimum > maximum or minimum * price > budget):
        raise PolicyError("Check pool bounds, hourly estimate and hourly budget.")
    instances = group["Instances"]
    if len(instances) != desired or any(i["LifecycleState"] != "InService" or i["HealthStatus"] != "Healthy"
                                        for i in instances):
        return "waiting"
    ids = {i["InstanceId"] for i in instances}
    nodes = [n for n in engine.list_nodes() if n.labels.get("bumblecd.pool") == name
             and n.labels.get("bumblecd.instance") in ids]
    if (len(nodes) != desired or any(not n.is_ready or n.role != "worker" for n in nodes)
            or {n.labels.get("bumblecd.instance") for n in nodes} != ids):
        return "waiting"
    workloads = {s.id for s in engine.list_services() if s.labels.get("bumblecd.managed") == "true"}
    tasks = engine.active_tasks()
    pending = [t for t in tasks if t.service_id in workloads and not t.node_id
               and t.desired_state == "running" and t.state == "pending"]
    if desired < minimum or any(t.updated_at and t.updated_at <= timezone.now() - timedelta(minutes=2) for t in pending):
        if desired >= maximum or (desired + 1) * price > budget:
            return "limited"
        return f"grow:{desired + 1}"
    if (desired > minimum and not any(not t.node_id or not t.is_running for t in tasks)
            and not Deployment.objects.filter(state__in=ACTIVE_DEPLOYMENT_STATES).exists()):
        for n in nodes:
            if (n.availability == "drain" and n.labels.get("bumblecd.retire") == "true" and drained(engine, n.id)
                    and not preflight(engine, n.id)["blockers"]):
                return "retire:" + n.labels["bumblecd.instance"]
        if config.get("idle_minutes") and all(n.availability == "active" for n in nodes):
            return idle_candidate(engine, nodes, tasks, config["idle_minutes"])
    return "stable"


def verify_instance(engine, config, target, pool=None):
    selected = [n for n in engine.list_nodes() if n.labels.get("bumblecd.instance") == target]
    if len(selected) != 1 or selected[0].labels.get("bumblecd.pool") != config["group"]:
        raise PolicyError("Worker identity changed.")
    node = selected[0]
    if pool:
        pool.verify(node, target)
        return node
    ec2 = boto3.client("ec2", region_name=config["region"])
    response = ec2.describe_instances(InstanceIds=[target])
    matches = [i for reservation in response["Reservations"] for i in reservation["Instances"]]
    if (len(matches) != 1 or matches[0]["InstanceId"] != target or not node.address
            or matches[0]["PrivateIpAddress"] != node.address or matches[0]["State"]["Name"] != "running"
            or not any(t["Key"] == "aws:autoscaling:groupName" and t["Value"] == config["group"]
                       for t in matches[0]["Tags"])):
        raise PolicyError("Verify worker instance, group and private address.")
    return node


def reconcile(confirm=None, *, automatic=False):
    config = settings.WORKER_POOL
    name = config["group"]
    with operation_lock("swarm-maintenance"):
        pool = None
        if config.get("provider", "aws") == "aws":
            client = boto3.client("autoscaling", region_name=config["region"])
            groups = client.describe_auto_scaling_groups(AutoScalingGroupNames=[name])["AutoScalingGroups"]
        else:
            pool = CloudPool(config)
            groups = [pool.group()]
        if len(groups) != 1:
            raise PolicyError("No matching worker pool.")
        engine = get_orchestrator()
        action = proposal(engine, groups[0], config)
        kind, _, target = action.partition(":")
        if not target:
            return action
        if automatic:
            if config.get("auto_retire" if kind == "drain" else "auto_" + kind) is not True:
                return action
        elif confirm != name + ":" + action:
            if confirm:
                raise PolicyError("Pool proposal changed. Review the current plan.")
            return name + ":" + action
        if kind == "grow":
            if pool:
                pool.grow(int(target))
            else:
                client.set_desired_capacity(AutoScalingGroupName=name, DesiredCapacity=int(target), HonorCooldown=True)
        else:
            node = verify_instance(engine, config, target, pool)
            report = preflight(engine, node.id)
            if report["blockers"] or report["affected"]:
                raise PolicyError("Worker is no longer idle.")
            if kind == "drain" and node.availability == "active" and node.labels.get("bumblecd.disposable") == "true":
                engine.update_node(node.id, availability="drain", expected_labels=node.labels,
                                   labels={**node.labels, "bumblecd.retire": "true"})
            elif kind == "retire" and node.labels.get("bumblecd.retire") == "true" and drained(engine, node.id):
                if pool:
                    pool.retire(node, target)
                else:
                    client.terminate_instance_in_auto_scaling_group(InstanceId=target, ShouldDecrementDesiredCapacity=True)
            else:
                raise PolicyError("Worker state changed. Check the proposal again.")
            IdleWorker.objects.filter(node=node.id).delete()
        audit.record(None, "workers." + kind, detail={"group": name, "target": target})
        return "Requested " + action


@huey.periodic_task(crontab(minute="*/5"))
def poll_pool():
    if settings.WORKER_POOL and any(settings.WORKER_POOL.get(k) is True for k in ("auto_grow", "auto_retire")):
        try:
            reconcile(automatic=True)
        except LockBusy:
            return
        except Exception:
            audit.record(None, "workers.sync_failed")
