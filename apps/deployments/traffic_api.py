"""Session-managed intent and narrowly scoped, read-only node plans."""

import hashlib
import secrets
from ipaddress import ip_network
from urllib.parse import urlsplit

import bcrypt
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import path
from django.utils import timezone
from rest_framework import serializers as s
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core import audit
from apps.core.access import has_permission, is_owner
from apps.core.orchestration import get_orchestrator
from orchestrator.errors import OrchestratorError

from . import firewall, traffic
from .models import Application, Environment, NetworkPolicy, PolicyAgent, TrafficSettings
from .network_api import Conflict, ensure_idle, label, require
from .resources.access import available
from .scheduling import discovery_alias, lock_scope
from .ui_api import SessionView


def invalid(message):
    raise ValidationError({"detail": message})


def parse(cls, data):
    serializer = cls(data=data)
    if isinstance(data, dict) and set(data) - serializer.fields.keys():
        invalid("Unknown setting. Reload the form and try again.")
    if not serializer.is_valid():
        problem = serializer.errors
        keys = []
        while isinstance(problem, (dict, list)):
            if isinstance(problem, dict):
                key = next(iter(problem))
                keys.append(str(key + 1) if isinstance(key, int) else key)
                problem = problem[key]
            else:
                problem = next((item for item in problem if item), "Invalid entry.")
        invalid(" / ".join(keys) + " — " + str(problem))
    return serializer.validated_data


class Rule(s.Serializer):
    action = s.ChoiceField(choices=["allow", "deny"])
    peer = s.CharField(max_length=24)
    port = s.IntegerField(min_value=0, max_value=65535)


class Group(s.Serializer):
    name = s.CharField(max_length=64)
    targets = s.ListField(child=s.CharField(max_length=24), allow_empty=False, max_length=128)
    direction = s.ChoiceField(choices=["in", "out"])
    rules = Rule(many=True, allow_empty=False, max_length=64)


class Document(s.Serializer):
    revision = s.IntegerField(min_value=0)
    groups = Group(many=True, max_length=64)


def selectors(user):
    require(user, "networks.policy")
    apps = Application.objects.filter(scope__private_network=True).select_related("scope__project")
    if not is_owner(user) and apps.exclude(assigned_members=user).exists():
        raise PermissionDenied("Cluster policies require access to every private service.")
    envs = Environment.objects.filter(private_network=True).select_related("project")
    return {
        "*": "All private services",
        **{f"e:{e.pk}": label(e) + " / All services" for e in envs},
        **{f"s:{a.pk}": f"{label(a.scope)} / {a.slug}" for a in apps},
    }


class Policies(SessionView):
    def get(self, request):
        choices = selectors(request.user)
        policy, _ = NetworkPolicy.objects.get_or_create(pk=1)
        try:
            nodes = firewall.coverage(get_orchestrator().list_nodes(), policy.revision)
        except OrchestratorError:
            nodes = []
        return Response(
            dict(groups=policy.groups, revision=policy.revision, nodes=nodes, selectors=choices)
        )

    def post(self, request):
        choices = selectors(request.user)
        doc = parse(Document, request.data)
        groups = doc["groups"]
        names = set()
        for g in groups:
            if g["name"].casefold() in names:
                invalid("Give each rule group a unique name.")
            names.add(g["name"].casefold())
            if any(k not in choices for k in [*g["targets"], *(r["peer"] for r in g["rules"])]):
                invalid("Select an existing service or environment.")
        with transaction.atomic():
            NetworkPolicy.objects.get_or_create(pk=1)
            if not NetworkPolicy.objects.filter(pk=1, revision=doc["revision"]).update(
                groups=groups, revision=doc["revision"] + 1, updated_at=timezone.now()
            ):
                raise Conflict("Rules changed. Reload and try again.")
            audit.record(
                request,
                "network.policy",
                target=NetworkPolicy.objects.get(pk=1),
                detail={"revision": doc["revision"] + 1, "groups": len(groups)},
            )
        return self.get(request)


class Agent(APIView):
    authentication_classes = []
    permission_classes = []

    def post(self, request, node):
        header = request.headers.get("Authorization", "")
        agent = PolicyAgent.objects.filter(node=node).first()
        if (
            not header.startswith("Bearer ")
            or not agent
            or not secrets.compare_digest(
                agent.token_hash, hashlib.sha256(header[7:].encode()).hexdigest()
            )
        ):
            raise PermissionDenied
        data = request.data
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("applied"), str)
            or len(data["applied"]) > 64
            or type(data.get("failed")) is not bool
        ):
            invalid("Invalid agent report.")
        policy, _ = NetworkPolicy.objects.get_or_create(pk=1)
        try:
            result = firewall.plan(get_orchestrator(), node, policy)
        except (OrchestratorError, ValueError):
            return Response({"detail": "Swarm inventory unavailable."}, status=503)
        if not PolicyAgent.objects.filter(node=node, token_hash=agent.token_hash).update(
            applied=data["applied"],
            failed=data["failed"],
            desired=result["digest"],
            revision=policy.revision,
            seen=timezone.now(),
        ):
            raise PermissionDenied
        return Response(result, headers={"Cache-Control": "no-store"})


class Private(s.Serializer):
    alias = s.RegexField(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.internal\Z", max_length=64)
    tls = s.BooleanField(default=False)
    renew = s.BooleanField(default=False)
    sticky = s.BooleanField(default=False)
    alternate = s.IntegerField(min_value=1, max_value=2**63 - 1, default=None, allow_null=True)
    weight = s.IntegerField(min_value=0, max_value=99, default=0)


class Gateway(s.Serializer):
    allow = s.ListField(child=s.CharField(max_length=64), max_length=32, default=list)
    deny = s.ListField(child=s.CharField(max_length=64), max_length=32, default=list)
    rate = s.IntegerField(min_value=0, max_value=100000, default=0)
    limit = s.IntegerField(min_value=0, max_value=1048576, default=0)
    breaker = s.BooleanField(default=False)
    maintenance = s.BooleanField(default=False)
    request = s.DictField(
        child=s.CharField(max_length=2048, allow_blank=True, trim_whitespace=False), default=dict
    )
    response = s.DictField(
        child=s.CharField(max_length=2048, allow_blank=True, trim_whitespace=False), default=dict
    )
    origins = s.ListField(child=s.URLField(max_length=256), default=list, max_length=32)
    mirror = s.IntegerField(min_value=1, max_value=2**63 - 1, default=None, allow_null=True)
    percent = s.IntegerField(min_value=1, max_value=100, default=10)
    confirmed = s.BooleanField(default=False)
    username = s.RegexField(r"^[A-Za-z0-9._-]+\Z", max_length=64, allow_blank=True, default="")
    password = s.CharField(trim_whitespace=False, max_length=72, allow_blank=True, default="")


def validate_gateway(data, previous):
    import re

    if data["mirror"] and (data["maintenance"] or not data.pop("confirmed")):
        invalid("Disable maintenance and confirm sharing mirrored requests.")
    data.pop("confirmed", None)
    try:
        for key in ["allow", "deny"]:
            data[key] = [str(ip_network(n, strict=True)) for n in data[key]]
    except ValueError:
        invalid("Enter valid IP addresses or CIDR networks.")
    if not traffic.ranges(data["allow"], data["deny"]):
        invalid("The IP policy would block every request.")
    for value in data["origins"]:
        origin = urlsplit(value)
        if (
            origin.scheme not in {"http", "https"}
            or origin.username is not None
            or value != f"{origin.scheme}://{origin.netloc}"
        ):
            invalid("Use HTTP or HTTPS origins without a path or credentials.")
    for headers in [data["request"], data["response"]]:
        if len(headers) > 32 or len(set(k.lower() for k in headers)) != len(headers):
            invalid("Use up to 32 unique headers.")
        for key, value in headers.items():
            if (
                not re.fullmatch("[A-Za-z0-9-]{1,100}", key)
                or not re.fullmatch("[ -~]*", value)
                or key.lower()
                in {
                    "host",
                    "connection",
                    "upgrade",
                    "content-length",
                    "transfer-encoding",
                    "forwarded",
                    "x-real-ip",
                    "te",
                    "trailer",
                    "proxy-authorization",
                }
                or key.lower().startswith("x-forwarded-")
            ):
                invalid("Invalid or reserved HTTP header.")
    password = data.pop("password").encode()
    if password:
        if not data["username"] or not 12 <= len(password) <= 72:
            invalid("Enter a username and a password of 12 to 72 bytes.")
        data["auth"] = data["username"] + ":" + bcrypt.hashpw(password, bcrypt.gensalt()).decode()
    elif data["username"]:
        if data["username"] != previous.get("username") or not previous.get("auth"):
            invalid("Enter a password for the new username.")
        data["auth"] = previous["auth"]


def access(user, pk):
    require(user, "services.change_configuration")
    apps = available(
        user,
        Application.objects.filter(
            database_engine="", template_key="", scope__private_network=True
        ),
    )
    app = get_object_or_404(apps, pk=pk)
    sections = []
    if has_permission(user, "networks.balance"):
        sections.append("private")
    if has_permission(user, "networks.gateway") and has_permission(user, "services.change_domain"):
        sections.append("gateway")
    if not sections:
        raise PermissionDenied
    return app, sections, apps.filter(scope_id=app.scope_id).exclude(pk=pk)


class Traffic(SessionView):
    def get(self, request, pk):
        app, sections, peers = access(request.user, pk)
        row = getattr(app, "traffic", None) or TrafficSettings(application=app)
        runtime = getattr(app, "runtime", None)
        paused = runtime and runtime.policy == "paused"
        result = dict(
            revision=row.revision,
            status="Reconciliation paused" if paused else row.status or "Disabled",
            enabled=[k for k in sections if getattr(row, k)],
            sections=sections,
            peers=[dict(id=p.pk, name=p.slug) for p in peers],
        )
        if "private" in sections:
            result.update(private=row.private, certificate=row.certificate)
        if "gateway" in sections:
            result["gateway"] = {k: v for k, v in row.gateway.items() if k != "auth"}
        return Response(result, headers={"Cache-Control": "no-store"})

    @transaction.atomic
    def post(self, request, pk):
        app, sections, peers = access(request.user, pk)
        lock_scope(app.scope_id)
        ensure_idle(Application.objects.filter(pk=pk))
        if not isinstance(request.data, dict):
            invalid("Expected traffic settings.")
        section = request.data.get("section")
        if section not in sections:
            raise PermissionDenied
        row, _ = TrafficSettings.objects.select_for_update().get_or_create(application=app)
        revision = request.data.get("revision")
        if type(revision) is not int or revision != row.revision:
            raise Conflict("Traffic settings changed. Reload and try again.")
        raw = request.data.get("settings")
        if not isinstance(raw, dict):
            invalid("Expected a settings object.")
        data = parse(Private if section == "private" else Gateway, raw) if raw else {}
        target = data.get("alternate") or data.get("mirror")
        if target and not peers.filter(pk=target).exists():
            invalid("Select an accessible application in this environment.")
        if section == "private":
            if bool(target) != bool(data.get("weight")):
                invalid("Select another application and assign it 1 to 99 percent.")
            if data:
                slug = data["alias"].removesuffix(".internal")
                if discovery_alias(slug) != slug:
                    invalid("This name is reserved for Swarm service discovery.")
                NetworkPolicy.objects.select_for_update().get_or_create(pk=1)
                if (
                    TrafficSettings.objects.filter(private__alias=data["alias"])
                    .exclude(pk=row.pk)
                    .exists()
                ):
                    invalid("That private alias is already in use.")
            renew = data.pop("renew", False)
            if not data.get("tls"):
                row.certificate = row.private_key = ""
            elif renew or not row.certificate or row.private.get("alias") != data["alias"]:
                row.certificate, row.private_key = traffic.issue(data["alias"])
        elif data:
            validate_gateway(data, row.gateway)
        setattr(row, section, data)
        row.revision += 1
        row.status = "Pending reconciliation"
        row.save(
            update_fields=[
                section,
                "status",
                "revision",
                "certificate",
                "private_key",
                "updated_at",
            ]
        )
        audit.record(
            request,
            "network." + section,
            target=app,
            detail={"enabled": bool(data), "revision": row.revision},
        )
        return self.get(request, pk)


urlpatterns = [
    path("networks/policies/", Policies.as_view()),
    path("networks/agent/<slug:node>/", Agent.as_view()),
    path("services/<int:pk>/traffic/", Traffic.as_view()),
]
