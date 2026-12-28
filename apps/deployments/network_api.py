"""Session endpoints for BumbleCD-owned overlays. Docker names never come from a client."""

from ipaddress import IPv4Address, IPv4Network

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework import serializers
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import has_permission, is_owner
from apps.core.orchestration import get_orchestrator
from orchestrator.errors import OrchestratorError

from .models import (
    ACTIVE_DEPLOYMENT_STATES,
    Application,
    Environment,
    EnvironmentNetwork,
    ServiceNetwork,
    SwarmNetwork,
)
from .networking import connected, custom, provision, schedule
from .resources.access import visible
from .scheduling import PolicyError, discovery_alias, lock_scope
from .services import service_name
from .ui_api import SessionView


class Conflict(APIException):
    status_code = 409


def require(user, *permissions):
    if not user.is_staff or not all(
        has_permission(user, p)
        for p in ("networks.view", "projects.view", "services.view", *permissions)
    ):
        raise PermissionDenied


def networks():
    return SwarmNetwork.objects.filter(
        Q(owner=None) | Q(owner_id__in=Environment.objects.filter(private_network=True))
    )


def check_source(user, net, scope):
    if net.owner_id == scope.pk:
        raise PolicyError("The default environment network cannot be changed.")
    if net.owner_id and not net.owner.private_network:
        raise PolicyError("The source environment no longer has a private overlay.")
    if not scope.private_network:
        raise PolicyError("Migrate this environment to private networking first.")
    if not net.owner_id or net.owner.project_id != scope.project_id:
        require(user, "networks.share")
    if net.owner_id:
        require(user, "environments.policy")
    if (
        not is_owner(user)
        and connected(net).exclude(pk__in=visible(user, Application.objects.all())).exists()
    ):
        raise PermissionDenied


def check_target(user, apps, kind, action):
    require(
        user,
        f"networks.{action}_{kind}",
        "environments.policy" if kind == "environment" else "services.change_configuration",
    )
    if (
        not is_owner(user)
        and apps.exclude(pk__in=visible(user, Application.objects.all())).exists()
    ):
        raise PermissionDenied


def initial_networks(request, app, ids, confirmed):
    if not ids:
        return
    if not confirmed:
        raise PolicyError("Confirm shared network access.")
    if len(ids) > 64 or any(
        not str(pk).isascii() or not str(pk).isdecimal() or len(str(pk)) > 18 for pk in ids
    ):
        raise PolicyError("Select valid network IDs.")
    app.scope = lock_scope(app.scope_id)
    check_target(request.user, Application.objects.filter(pk=app.pk), "service", "attach")
    for pk in sorted(set(map(int, ids))):
        net = networks().select_for_update().filter(pk=pk).first()
        if not net:
            raise PolicyError("Selected network is no longer available.")
        check_source(request.user, net, app.scope)
        ServiceNetwork.objects.create(application=app, network=net)
        audit.record(request, "network.attach_service", target=net, detail={"service": app.pk})


class NetworkInput(serializers.Serializer):
    name = serializers.RegexField(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=50)
    description = serializers.CharField(max_length=300, allow_blank=True, default="")
    driver = serializers.ChoiceField(choices=["overlay"], default="overlay")
    subnet = serializers.CharField(allow_blank=True, default="")
    gateway = serializers.CharField(allow_blank=True, default="")
    encrypted = serializers.BooleanField(default=False)
    attachable = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if set(self.initial_data) - self.fields.keys():
            raise ValidationError("Unknown network setting.")
        if attrs.get("name") in {
            "ingress",
            "host",
            "none",
            "bridge",
            "proxy",
            "admin",
            "docker-gwbridge",
        }:
            raise ValidationError("This network name is reserved.")
        if self.partial:
            if set(attrs) - {"name", "description"}:
                raise ValidationError("Only name and description can be edited.")
            return attrs
        gateway = attrs["gateway"] or None
        attrs["gateway"] = gateway
        attrs.pop("driver")
        if not attrs["subnet"] and not gateway:
            return attrs
        try:
            block = IPv4Network(attrs["subnet"])
            if not 8 <= block.prefixlen <= 29 or not any(
                block.subnet_of(IPv4Network(n))
                for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            ):
                raise ValueError
            if gateway and (
                IPv4Address(gateway) not in block
                or IPv4Address(gateway) in (block.network_address, block.broadcast_address)
            ):
                raise ValueError
        except ValueError as exc:
            raise ValidationError(
                "Enter a private IPv4 subnet (/8 to /29) and an optional gateway inside it."
            ) from exc
        if any(
            block.overlaps(IPv4Network(s))
            for s in SwarmNetwork.objects.exclude(subnet="").values_list("subnet", flat=True)
        ):
            raise ValidationError("Subnet overlaps an existing network.")
        attrs["subnet"] = str(block)
        return attrs


def label(env):
    return f"{env.project.name} / {env.name}"


def resources(user, apps):
    items = (
        visible(user, apps)
        .select_related("scope__project", "runtime")
        .only(
            "pk",
            "slug",
            "legacy_service_name",
            "scope__name",
            "scope__project__name",
            "runtime__stopped",
            "runtime__network_state",
            "runtime__applied_id",
        )
    )
    result = []
    for app in items.order_by("pk"):
        runtime = getattr(app, "runtime", None)
        state = runtime.network_state if runtime else ""
        if not runtime or not runtime.applied_id or (runtime.stopped and state in {"", "ready"}):
            state = "next deployment"
        result.append(
            dict(
                id=app.pk,
                name=f"{label(app.scope)} / {app.slug}",
                dns=service_name(app),
                alias=discovery_alias(app.slug),
                environment=app.scope_id,
                status=state or "default",
            )
        )
    return result


def describe(user, net, services=None):
    if services is None:
        services = resources(user, connected(net))
    environments = [link.environment_id for link in net.environment_links.all()]
    direct = {link.application_id for link in net.service_links.all()}
    scopes = {net.owner_id, *environments}
    return dict(
        id=net.pk,
        name=str(net),
        owner=net.owner_id,
        description=net.description,
        driver="overlay",
        docker_name=net.docker_name,
        docker_id=net.docker_id,
        encrypted=net.encrypted,
        attachable=bool(net.owner_id or net.attachable),
        subnet=net.subnet,
        gateway=net.gateway,
        services=[s for s in services if s["environment"] in scopes or s["id"] in direct],
        environments=environments,
        direct=[s["id"] for s in services if s["id"] in direct],
        used=bool(net.owner_id or environments or direct),
    )


def catalog(user, services=None):
    if services is None:
        services = resources(user, Application.objects.filter(scope__private_network=True))
    items = (
        networks()
        .select_related("owner__project")
        .prefetch_related("environment_links", "service_links")
    )
    return [describe(user, net, services) for net in items.order_by("pk")]


def ensure_idle(apps):
    if (
        apps.filter(deployments__state__in=ACTIVE_DEPLOYMENT_STATES).exists()
        or apps.filter(rollouts__finished=False).exists()
        or apps.filter(job_runs__isnull=False, job_runs__finished_at=None).exists()
    ):
        raise Conflict(
            "Wait for deployments, previews and jobs to finish before changing networks."
        )


class NetworkList(SessionView):
    def get(self, request):
        require(request.user)
        services = resources(request.user, Application.objects.filter(scope__private_network=True))
        return Response(
            dict(
                networks=catalog(request.user, services),
                environments=[
                    dict(id=e.pk, name=label(e))
                    for e in Environment.objects.filter(private_network=True).select_related(
                        "project"
                    )
                ],
                services=services,
            )
        )

    def post(self, request):
        require(request.user, "networks.create")
        data = NetworkInput(data=request.data)
        if not data.is_valid():
            return Response({"error": str(next(iter(data.errors.values()))[0])}, status=400)
        try:
            with transaction.atomic():
                net = SwarmNetwork.objects.create(**data.validated_data)
                provision(get_orchestrator(), net)
                audit.record(request, "network.create", target=net)
        except IntegrityError as exc:
            raise Conflict("Network name already in use.") from exc
        except OrchestratorError as exc:
            raise Conflict(
                "Swarm could not create this overlay. Check the manager and subnet."
            ) from exc
        return Response(describe(request.user, net), status=201)


class NetworkResources(SessionView):
    def get(self, request, pk):
        require(request.user)
        return Response(describe(request.user, get_object_or_404(networks(), pk=pk)))


class NetworkDetail(NetworkResources):
    @transaction.atomic
    def patch(self, request, pk):
        require(request.user, "networks.change")
        net = get_object_or_404(networks().select_for_update(), pk=pk, owner=None)
        data = NetworkInput(data=request.data, partial=True)
        data.is_valid(raise_exception=True)
        for key, value in data.validated_data.items():
            setattr(net, key, value)
        try:
            net.save()
        except IntegrityError as exc:
            raise Conflict("Network name already in use.") from exc
        audit.record(request, "network.change", target=net)
        return Response(describe(request.user, net))

    @transaction.atomic
    def delete(self, request, pk):
        require(request.user, "networks.delete")
        net = get_object_or_404(networks().select_for_update(), pk=pk, owner=None)
        if not isinstance(request.data, dict) or request.data.get("confirm") != net.name:
            raise ValidationError("Confirm the network name.")
        if net.environment_links.exists() or net.service_links.exists():
            raise Conflict("Detach all environments and services first.")
        try:
            custom(get_orchestrator(), net, remove=True)
        except OrchestratorError as exc:
            raise Conflict(
                "Swarm could not remove the overlay. Check active endpoints and ownership."
            ) from exc
        audit.record(request, "network.delete", target=net)
        net.delete()
        return Response({"ok": True})


class Retry(SessionView):
    @transaction.atomic
    def post(self, request, pk):
        require(request.user, "networks.reconcile")
        net = get_object_or_404(networks().select_for_update(), pk=pk)
        require(request.user, "services.change_configuration", "environments.policy")
        apps = connected(net)
        if (
            not is_owner(request.user)
            and apps.exclude(pk__in=visible(request.user, Application.objects.all())).exists()
        ):
            raise PermissionDenied
        ensure_idle(apps)
        try:
            provision(get_orchestrator(), net)
        except OrchestratorError as exc:
            raise Conflict("Could not verify the overlay on the Swarm manager.") from exc
        schedule(apps)
        audit.record(request, "network.reconcile", target=net)
        return Response({"ok": True}, status=202)


class AttachmentInput(serializers.Serializer):
    network = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    action = serializers.ChoiceField(choices=["attach", "detach"])
    confirm = serializers.BooleanField()


class Membership(SessionView):
    def target(self, request, pk, kind, lock=False):
        require(request.user)
        if kind == "service":
            app = get_object_or_404(visible(request.user, Application.objects.all()), pk=pk)
            scope_id = app.scope_id
            apps = Application.objects.filter(pk=pk)
        else:
            scope_id = pk
            apps = Application.objects.filter(scope_id=pk)
        scope = lock_scope(scope_id) if lock else get_object_or_404(Environment, pk=scope_id)
        return scope, apps

    def get(self, request, pk, kind):
        scope, apps = self.target(request, pk, kind)
        return Response(
            dict(
                networks=catalog(request.user),
                environment=scope.pk,
                private=scope.private_network,
                traffic=kind=="service" and not apps.first().engine and (
                    is_owner(request.user) or apps.filter(assigned_members=request.user).exists()
                ) and has_permission(request.user, "services.change_configuration"),
                services=resources(request.user, apps),
            )
        )

    @transaction.atomic
    def post(self, request, pk, kind):
        data = AttachmentInput(data=request.data)
        data.is_valid(raise_exception=True)
        values = data.validated_data
        if not values["confirm"]:
            raise ValidationError("Confirm the network change.")
        try:
            scope, apps = self.target(request, pk, kind, lock=True)
        except Environment.DoesNotExist as exc:
            raise ValidationError("Environment unavailable.") from exc
        action = values["action"]
        check_target(request.user, apps, kind, action)
        net = get_object_or_404(networks().select_for_update(), pk=values["network"])
        try:
            check_source(request.user, net, scope)
        except PolicyError as exc:
            raise ValidationError(str(exc)) from exc
        if kind == "environment":
            links = EnvironmentNetwork.objects
            target = {"environment": scope}
            affected = apps.exclude(network_links__network=net)
        else:
            links = ServiceNetwork.objects
            target = {"application_id": pk}
            affected = apps.none() if scope.network_links.filter(network=net).exists() else apps
        ensure_idle(affected)
        if action == "attach":
            _, changed = links.get_or_create(network=net, **target)
        else:
            changed, _ = links.filter(network=net, **target).delete()
        if changed:
            schedule(affected)
            audit.record(request, f"network.{action}_{kind}", target=net, detail={kind: pk})
        return Response({"ok": True}, status=202)


class Effective(SessionView):
    def get(self, request, pk):
        scope, apps = Membership().target(request, pk, "service")
        items = [
            n
            for n in catalog(request.user)
            if n["owner"] == scope.pk or scope.pk in n["environments"] or pk in n["direct"]
        ]
        return Response(dict(networks=items, services=resources(request.user, apps)))


urlpatterns = [
    path("networks/", NetworkList.as_view()),
    path("networks/<int:pk>/", NetworkDetail.as_view()),
    path("networks/<int:pk>/resources/", NetworkResources.as_view()),
    path("networks/<int:pk>/reconcile/", Retry.as_view()),
    path("environments/<int:pk>/networks/", Membership.as_view(), {"kind": "environment"}),
    path("services/<int:pk>/networks/", Membership.as_view(), {"kind": "service"}),
    path("services/<int:pk>/networks/effective/", Effective.as_view()),
]
