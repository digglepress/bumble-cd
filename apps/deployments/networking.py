"""Desired overlay membership. Access is live policy, never a historical deployment setting."""

from django.conf import settings
from django.db.models import F, Q

from orchestrator.errors import OrchestratorError

from .models import Application, ClusterEvent, ServiceRuntime, SwarmNetwork
from .scheduling import network_name


def extras(app):
    if not app.pk or not app.scope.private_network:
        return []
    return list(
        SwarmNetwork.objects.filter(
            Q(environment_links__environment_id=app.scope_id)
            | Q(service_links__application_id=app.pk)
        )
        .exclude(owner_id=app.scope_id)
        .distinct()
        .order_by("pk")
    )


def inherited(scope):
    return list(scope.network_links.order_by("network_id").values_list("network_id", flat=True))


def custom(engine, net, *, remove=False):
    return engine.custom_overlay(
        net.docker_name,
        str(net.identity),
        expected_id=net.docker_id,
        subnet=net.subnet,
        gateway=net.gateway,
        encrypted=net.encrypted,
        attachable=net.attachable,
        remove=remove,
    )


def provision(engine, net, routed=False):
    if net.docker_name == settings.PROXY_NETWORK or (
        net.owner_id and not net.owner.private_network
    ):
        raise OrchestratorError("The selected network is protected.")
    identifier = (
        engine.ensure_environment_network(net.docker_name, routed=routed)
        if net.owner_id
        else custom(engine, net)
    )
    if net.docker_id != identifier:
        SwarmNetwork.objects.filter(pk=net.pk).update(docker_id=identifier)
        net.docker_id = identifier
    return identifier


def prepare(engine, app, spec):
    primary = network_name(app.scope)
    if primary != spec.networks[0]:
        raise OrchestratorError("The primary network changed. Redeploy the service.")
    if not app.scope.private_network:
        engine.ensure_network(primary)
        return ()
    links = extras(app)
    if spec.networks[1:] != tuple(net.docker_name for net in links):
        raise OrchestratorError("Network access changed. Retry the deployment.")
    home, _ = SwarmNetwork.objects.get_or_create(owner_id=app.scope_id)
    return (
        provision(engine, home, spec.labels.get("traefik.enable") == "true"),
        *(provision(engine, net) for net in links),
    )


def schedule(apps):
    # The reconciliation worker drains these durable requests under the same
    # per-service lock as deploy, restart and rollback. Never start a stopped app.
    ServiceRuntime.objects.filter(application__in=apps).update(
        network_revision=F("network_revision") + 1, network_state="pending"
    )


def reconcile_networks(runtime, engine, live, maintenance):
    app = runtime.application
    if not app.scope.private_network or not live:
        return False
    # A stopped replicated service still pins overlays in its Docker spec.
    # Only touch that spec for a requested change, and keep replicas at zero.
    if runtime.stopped and (
        live.replicas_desired or runtime.network_state not in {"pending", "rolling"}
    ):
        return False
    links = extras(app)
    state = runtime.network_state
    if not links and not state:
        return False
    if state == "failed":
        return False
    queued = state in {"pending", "rolling"}
    if not queued and runtime.policy != ServiceRuntime.Policy.AUTO:
        return False

    def mark(status, message):
        if state != status and ServiceRuntime.objects.filter(
            pk=runtime.pk, network_revision=runtime.network_revision
        ).update(network_state=status):
            ClusterEvent.objects.create(
                application=app,
                code="network." + status,
                message=message,
                level="error" if status == "failed" else "info",
            )
        return status != "ready"

    if live.update_state in {"updating", "rollback_started"}:
        return queued
    if (
        live.labels.get("bumblecd.managed") != "true"
        or live.labels.get("bumblecd.app-id") != str(app.pk)
        or live.labels.get("bumblecd.environment-network") != network_name(app.scope)
        or live.update_state in {"paused", "rollback_paused"}
        and state != "pending"
    ):
        return mark("failed", "Check service ownership, primary network and rollout status.")
    if (
        app.rollouts.filter(finished=False).exists()
        or app.job_runs.filter(finished_at=None).exists()
    ):
        return queued
    home = app.scope.overlay
    desired = [home.docker_id, *(net.docker_id for net in links)]
    if all(desired) and set(desired) == set(live.network_ids):
        if not live.is_converged:
            return queued
        if queued:
            expected = {home.docker_name, *(net.docker_name for net in links)}
            for task in engine.service_tasks(live.id):
                if task.is_running and task.addresses and set(task.addresses) != expected:
                    return mark(
                        "failed",
                        "Task networks differ from the requested overlays. Check Swarm and retry.",
                    )
        return mark("ready", "Swarm network membership verified.")
    if (
        not runtime.stopped
        and maintenance
        and (
            app.database_node_id in maintenance
            or any(
                t.node_id in maintenance and t.desired_state == "running"
                for t in engine.service_tasks(live.id)
            )
        )
    ):
        return queued
    if state == "rolling":
        return mark("failed", "Swarm did not retain the requested networks. Check the rollout.")
    try:
        primary = provision(engine, home)
        additional = [provision(engine, net) for net in links]
        if primary not in live.network_ids:
            return mark("failed", "Redeploy to restore the primary overlay.")
        if set(live.network_ids) == {primary, *additional}:
            return mark("ready", "Swarm network membership verified.")
        if not ServiceRuntime.objects.filter(
            pk=runtime.pk, network_revision=runtime.network_revision
        ).exists():
            return True
        engine.change_networks(live, primary, additional)
        return mark("rolling", "Swarm is replacing tasks to apply network changes.")
    except OrchestratorError:
        return mark("failed", "Network update failed. Check the Swarm overlays and retry.")


def connected(net):
    return Application.objects.filter(
        Q(scope_id=net.owner_id)
        | Q(scope__network_links__network=net)
        | Q(network_links__network=net)
    ).distinct()
