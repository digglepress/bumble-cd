"""Compile both directions at the originating task, before Swarm VIP translation."""

import hashlib
import json
from collections import defaultdict
from datetime import timedelta
from ipaddress import IPv4Address

from django.conf import settings
from django.utils import timezone

from .models import Application, PolicyAgent, ServiceJobRun
from .services import service_name


def matches(selector, app):
    return selector in {"*", f"s:{app.pk}", f"e:{app.scope_id}"}


def decision(groups, source, target):
    """Explicit denials win. An allow list restricts its direction independently."""
    denied = set()
    permitted = None
    for direction, local, peer in (("out", source, target), ("in", target, source)):
        allowed = set()
        restricted = False
        for group in groups:
            if group["direction"] != direction or not any(
                matches(s, local) for s in group["targets"]
            ):
                continue
            for rule in group["rules"]:
                allow = rule["action"] == "allow"
                restricted |= allow
                if matches(rule["peer"], peer):
                    (allowed if allow else denied).add(rule["port"])
        if restricted and 0 not in allowed:
            permitted = allowed if permitted is None else permitted & allowed
    if 0 in denied:
        return {"mode": "allow", "ports": []}
    if permitted is not None:
        return {"mode": "allow", "ports": sorted(permitted - denied)}
    return {"mode": "deny", "ports": sorted(denied)}


def plan(engine, node, policy):
    from .traffic import proxy_name

    apps = {a.pk: a for a in Application.objects.filter(scope__private_network=True)}
    targets = defaultdict(lambda: defaultdict(set))
    local = []
    runs = {
        f"{settings.OBJECT_PREFIX}-job-{token.hex}": pk
        for token, pk in ServiceJobRun.objects.filter(finished_at=None).values_list(
            "token", "application_id"
        )
    }
    active = defaultdict(list)
    for task in engine.active_tasks():
        active[task.service_id].append(task)
    # A listener is a destination only. Policy on the caller must cover its
    # private DNS alias and VIP as well as the application's direct addresses.
    for live in engine.list_services(prefix=""):
        proxy = live.labels.get("bumblecd.private-proxy")
        companion = live.labels.get("bumblecd.companion")
        step = live.labels.get("bumblecd.step")
        ident = (
            proxy
            or companion
            or step
            or str(runs.get(live.name) or live.labels.get("bumblecd.app-id", ""))
        )
        if not ident.isdecimal() or not (app := apps.get(int(ident))):
            continue
        name = proxy_name(app.pk) if proxy else service_name(app)
        if companion or step:
            prefix = (
                "aux-" + companion
                if companion
                else "step-" + live.labels.get("bumblecd.revision", "")
            )
            name = f"{settings.OBJECT_PREFIX}-{prefix}-" + live.labels.get("bumblecd.component", "")
        if live.name != name and live.name not in runs:
            continue
        for network, address in live.virtual_ips.items():
            targets[app.pk][network].add(str(IPv4Address(address)))
        for task in active[live.id]:
            if not task.is_running or task.service_id != live.id:
                continue
            if task.node_id == node and not proxy and task.container_id:
                local.append((task.container_id, app, set(live.network_ids) | set(task.addresses)))
            for name, ip in task.addresses.items():
                # Swarm task attachments carry names, service VIPs carry IDs.
                targets[app.pk][name].add(str(IPv4Address(ip)))
    from .models import SwarmNetwork

    names = {
        net.docker_id: net.docker_name
        for net in SwarmNetwork.objects.filter(
            docker_id__in={n for _, _, nets in local for n in nets}
        )
    }
    tasks = {}
    for container, source, networks in local:
        rules = []
        names_here = networks | {names[n] for n in networks if n in names}
        for pk in sorted(targets):
            if pk == source.pk:
                continue
            addresses = sorted(
                {ip for key, ips in targets[pk].items() if key in names_here for ip in ips}
            )
            if not addresses:
                continue
            result = decision(policy.groups, source, apps[pk])
            if result["mode"] == "allow" or result["ports"]:
                rules.append({"addresses": addresses, **result})
        tasks[container] = rules
    data = {"revision": policy.revision, "tasks": tasks}
    data["digest"] = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return data


def coverage(nodes, revision):
    agents = {a.node: a for a in PolicyAgent.objects.all()}
    result = []
    for node in nodes:
        agent = agents.get(node.id)
        if not agent:
            state = "missing"
        elif not agent.seen or agent.seen < timezone.now() - timedelta(seconds=30):
            state = "offline"
        elif agent.failed:
            state = "failed"
        elif agent.revision != revision or not agent.applied or agent.applied != agent.desired:
            state = "pending"
        else:
            state = "applied"
        result.append({"name": node.hostname, "state": state})
    return result
