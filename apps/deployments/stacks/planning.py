"""Validate every target without writing an application, allocating storage or deploying."""

from dataclasses import dataclass

from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import ValidationError

from apps.core.orchestration import get_orchestrator
from apps.deployments.database_templates import DATABASE_TEMPLATES
from apps.deployments.domains import MAX_DOMAINS, DomainForm, service_hostnames
from apps.deployments.envvars import parse_variable_items
from apps.deployments.forms import ApplicationForm
from apps.deployments.models import Application, Environment
from apps.deployments.networking import inherited
from apps.deployments.resources.catalog import TEMPLATES
from apps.deployments.resources.install import InstallInput, configure, nodes
from apps.deployments.scheduling import PolicyError, check_quota, network_name
from apps.deployments.volume_forms import MountForm
from orchestrator.errors import OrchestratorError

from .access import check_use, require
from .definitions import resolve


class Route(serializers.Serializer):
    hostname = serializers.CharField(max_length=254)
    target_port = serializers.IntegerField(
        min_value=1, max_value=65535, allow_null=True, default=None
    )
    path_prefix = serializers.CharField(max_length=200, allow_blank=True, default="")


class Target(serializers.Serializer):
    environment = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    slug = serializers.RegexField(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=40)
    values = serializers.DictField(default=dict)
    domains = Route(many=True, max_length=MAX_DOMAINS, default=list)
    confirm_binds = serializers.BooleanField(default=False)
    node = serializers.CharField(max_length=64, allow_blank=True, default="")
    dependency = serializers.IntegerField(
        min_value=1, max_value=2**63 - 1, allow_null=True, default=None
    )
    database = serializers.CharField(max_length=63, allow_blank=True, default="")
    username = serializers.CharField(max_length=64, allow_blank=True, default="")
    password = serializers.CharField(
        max_length=256, allow_blank=True, default="", trim_whitespace=False
    )


class PlanInput(serializers.Serializer):
    version = serializers.IntegerField(min_value=1, max_value=2147483647)
    deploy = serializers.BooleanField(default=True)
    instances = Target(many=True, min_length=1, max_length=25)


@dataclass
class Candidate:
    form: ApplicationForm
    domains: list
    preview: dict

    def save(self, user):
        app = self.form.save()
        app.assigned_members.add(user)
        for domain in self.domains:
            app.domains.create(**domain)
        return app


def validate_form(form):
    if not form.is_valid():
        field, errors = next(iter(form.errors.items()))
        raise ValidationError(f"{field.replace('_', ' ').capitalize()} — {errors[0]}")


def validate_mounts(app, definition, row):
    seen = set()
    warnings = []
    for raw in definition["volumes"]:
        form = MountForm(raw)
        validate_form(form)
        mount = form.mount()
        target = mount["target"]
        if target in seen:
            raise ValidationError("Each mount needs a unique target.")
        seen.add(target)
        if mount["type"] == "bind":
            if not row["confirm_binds"]:
                raise ValidationError("Confirm access to the host paths for this service.")
            warnings.append(f"Host path {mount['source']} may contain shared data.")
        if app.engine:
            root = TEMPLATES[app.engine].path
            if target == root or target.startswith(root + "/") or mount.get("name") == "data":
                raise ValidationError("This volume conflicts with managed storage.")
        app.volumes.append(mount)
    return warnings


def prepare(user, definition, row, ready):
    kind = definition["kind"]
    template = TEMPLATES.get(kind)
    scope = get_object_or_404(Environment.objects.select_related("project"), pk=row["environment"])
    values = resolve(definition, row["values"])
    try:
        env, meta = parse_variable_items(
            [
                {**info, "name": name, "value": values["env." + name]}
                for name, info in definition["metadata"].items()
            ]
        )
    except ValueError as exc:
        raise ValidationError("Check the environment variables for this service.") from exc
    attrs = {key: v for key, v in values.items() if not key.startswith("env.")}
    attrs["slug"] = row["slug"]
    attrs.setdefault("replicas", "1")
    attrs["submodule_connections"] = [
        v for v in attrs.get("submodule_connections", "").split(",") if v
    ]
    for field in [
        "connection",
        "build_registry",
        "memory_mb",
        "cpu_millicores",
        "health_interval",
        "health_timeout",
        "health_start_period",
        "health_retries",
    ]:
        if attrs.get(field) and len(attrs[field]) > 10:
            raise ValidationError("A numeric input is out of range.")
    if any(not v.isdecimal() or len(v) > 10 for v in attrs["submodule_connections"]):
        raise ValidationError("Select valid submodule connections.")
    if definition.get("probes"):
        attrs["probes"] = definition["probes"]
    if attrs.get("healthcheck") or attrs.get("probes"):
        require(user, "services.change_healthcheck")
    app = Application(scope=scope)
    if template:
        if (
            template.revision != definition["template_revision"]
            or template.image != definition["image"]
        ):
            raise ValidationError(
                "The catalog version has changed. Save a new stack from a current resource."
            )
        if row["node"] not in {n.id for n in ready}:
            raise ValidationError("Select a ready storage node.")
        if definition["dependency_required"] and not row["dependency"]:
            raise ValidationError("Select a compatible database for this service.")
        if row["dependency"] and not template.databases:
            raise ValidationError("This template cannot use a database dependency.")
        if row["password"] and not row["dependency"]:
            raise ValidationError("Managed credentials are generated on installation.")
        if row["dependency"]:
            require(user, "databases.view")
        install = InstallInput(data={**row, "template": kind, "environment": "", "settings": {}})
        if not install.is_valid():
            raise ValidationError("Check database settings and storage node.")
        app.database_node_id = row["node"]
        app.template_revision = template.revision
        configure(app, install.validated_data, user, ready)
        attrs.update(image=template.image, port=template.port)
        attrs.setdefault("healthcheck", template.health)
        attrs.setdefault("health_start_period", 90)
        if set(env) & set(app.environment):
            raise ValidationError("A variable conflicts with a managed value.")
    elif kind not in ("registry", "git"):
        raise ValidationError("Unsupported template.")
    elif any(row[k] for k in ("node", "dependency", "database", "username", "password")):
        raise ValidationError("Unexpected resource settings.")
    app.environment = {**app.environment, **env}
    app.environment_meta = meta
    warnings = validate_mounts(app, definition, row)
    form = ApplicationForm(
        attrs, instance=app, scope=scope, kind="git" if kind == "git" else "registry"
    )
    validate_form(form)
    if kind == "git" and app.git_branch and attrs.get("revision") not in ("HEAD", app.revision):
        raise ValidationError("Use HEAD for a branch or enter its current commit.")
    if row["domains"]:
        require(user, "services.add_domain")
        if "Domains" not in definition["sections"]:
            raise ValidationError("This stack excludes domains.")
        if kind in DATABASE_TEMPLATES:
            raise ValidationError("Databases are private.")
    domains = []
    for route in row["domains"]:
        domain = DomainForm(route, app=app)
        validate_form(domain)
        domains.append(domain.cleaned_data)
    if definition["routes"] and not domains:
        warnings.append("No domains selected. The source routes will not be copied.")
    if template:
        warnings.append("New credentials and an empty data volume will be created.")
    preview = dict(
        slug=app.slug,
        environment=scope.name,
        project=scope.project.name,
        network=network_name(scope),
        additional_networks=inherited(scope),
        revision=app.revision,
        image=app.image,
        domains=domains,
        mounts=app.volumes,
        warnings=warnings,
        node=app.database_node_id,
        dependency=app.database_dependency_id,
        database=row["database"],
        username=row["username"],
        parameters=[
            dict(
                name=f["name"],
                key=f["key"],
                value="••••••" if f["type"] == "secret" else values[f["key"]],
                overridden=f["key"] in row["values"],
            )
            for f in definition["fields"]
        ],
    )
    # Integration identifiers alone do not detect a reconfigured account.
    integrations = [
        app.connection,
        app.build_registry,
        *form.cleaned_data.get("submodule_connections", []),
    ]
    preview["connections"] = [
        dict(
            id=c.pk,
            name=c.name,
            host=c.host,
            namespace=c.registry_namespace,
            updated=c.updated_at.isoformat(),
        )
        for c in integrations
        if c
    ]
    return Candidate(form, domains, preview)


def prepare_batch(user, definition, data):
    check_use(user, definition, data["deploy"])
    ready = nodes() if definition["kind"] in TEMPLATES else []
    names = set()
    taken = set()
    if any(r["domains"] for r in data["instances"]):
        require(user, "services.add_domain")
        try:
            for service in get_orchestrator().list_services():
                taken.update(service_hostnames(service.labels))
        except OrchestratorError as exc:
            raise ValidationError("Cannot verify live routes. Check the Swarm manager.") from exc
    results = []
    for pos, row in enumerate(data["instances"], 1):
        try:
            key = (row["environment"], row["slug"])
            if key in names:
                raise ValidationError("Duplicate service name in this environment.")
            names.add(key)
            item = prepare(user, definition, row, ready)
            for domain in item.domains:
                if domain["hostname"] in taken:
                    raise ValidationError("Hostname already routed or repeated in the batch.")
                taken.add(domain["hostname"])
            results.append(item)
        except ValidationError as exc:
            message = exc.detail[0] if isinstance(exc.detail, list) else "Check resource settings."
            raise ValidationError(f"Service {pos} — {message}") from exc
    scopes = {item.form.scope.pk: item.form.scope for item in results}
    for scope in scopes.values():
        try:
            check_quota(scope, [item.form.instance for item in results if item.form.scope.pk == scope.pk])
        except PolicyError as exc:
            raise ValidationError(str(exc)) from exc
    return results
