"""Versioned multi-service plans with explicit ownership and optional Git polling."""

import re
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from django.conf import settings
from django.db import close_old_connections, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.core.access import is_owner
from apps.core.locks import LockBusy, operation_lock
from orchestrator import kubernetes

from .domains import MAX_DOMAINS, DomainForm, normalize_hostname
from .git_checkout import checkout
from .git_oauth import resolve_branch
from .models import Application, Environment, Fleet, FleetPlan, ServiceRuntime, SourceConnection
from .probes import validate_probes
from .resources.catalog import TEMPLATES
from .resources.install import DATABASE_TEMPLATES, InstallInput, configure, nodes
from .scaling import ScalingInput
from .scheduling import PolicyError, check_quota, lock_scope
from .shared import KEY
from .sources import image_host, repository_host
from .stacks.runs import job_for

LIMIT = 65536


class ManifestLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        data = super().construct_mapping(node, deep)
        if len(data) != len(node.value) or any(type(k) is not str for k in data):
            raise PolicyError("Use unique text keys in the manifest.")
        return data


def parse(raw):
    try:
        if not isinstance(raw, str) or len(raw.encode()) > LIMIT:
            raise PolicyError("Use a bumblecd.yaml of at most 64 KiB.")
        for token in yaml.scan(raw):
            if isinstance(
                token, (yaml.tokens.AliasToken, yaml.tokens.AnchorToken, yaml.tokens.TagToken)
            ):
                raise PolicyError("Tags, anchors and aliases are disabled.")
        doc = yaml.load(raw, Loader=ManifestLoader)
    except (RecursionError, yaml.YAMLError, ValueError, OverflowError):
        raise PolicyError("Check the YAML syntax and indentation.") from None
    if (
        not isinstance(doc, dict)
        or set(doc) - {"environments"} != {"apiVersion", "kind", "metadata", "services"}
        or doc["apiVersion"] not in ("bumblecd.io/v1", "waggle.io/v1")
        or doc["kind"] != "Stack"
        or not isinstance(doc["metadata"], dict)
        or set(doc["metadata"]) != {"name"}
        or not isinstance(doc["metadata"]["name"], str)
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,59}", doc["metadata"]["name"])
        or not isinstance(doc["services"], dict)
        or not 1 <= len(doc["services"]) <= 25
    ):
        raise PolicyError("Expected bumblecd.io/v1 Stack with metadata.name and 1–25 services.")
    if "environments" in doc:
        overlays = doc["environments"]
        if not isinstance(overlays, dict) or not 1 <= len(overlays) <= 50:
            raise PolicyError("Provide 1–50 environment overrides.")
        for key, changes in overlays.items():
            if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}/[a-zA-Z0-9_-]{1,80}", key)
                    or not isinstance(changes, dict) or changes.keys() - doc["services"].keys()
                    or any(not isinstance(item, dict) for item in changes.values())):
                raise PolicyError("Use project/environment keys with overrides for existing Stack services.")
    return doc


def for_scope(doc, scope):
    """Require an explicit destination, replacing nested values as a whole."""
    if "environments" not in doc:
        return doc
    key = f"{scope.project.slug}/{scope.slug}"
    if key not in doc["environments"]:
        raise PolicyError("The manifest has no overrides for this project and environment.")
    overrides = doc["environments"][key]
    selected = {}
    for slug, base in doc["services"].items():
        if not isinstance(base, dict):
            raise PolicyError("Each service needs a configuration.")
        selected[slug] = {**base, **overrides.get(slug, {})}
    return {**doc, "services": selected}


def amount(value, unit):
    if value is None:
        return None
    if not re.fullmatch(r"[1-9]\d{0,6}" + unit, str(value)):
        raise PolicyError("Use Mi for memory and m for CPU.")
    return int(value[: -len(unit)])


def configure_image(app, item, kube):
    keys = {
        "image",
        "port",
        "replicas",
        "registry",
        "command",
        "resources",
        "domains",
        "environment",
        "health",
        "autoscaling",
        "user",
        "restricted",
    }
    if kube:
        keys.update({"storage", "config", "allowFrom", "ingress", "batch", "placement"})
    if item.keys() - keys or not item.get("image") or app.engine or app.repository:
        raise PolicyError("Unsupported image setting or service type change.")
    app.image = item["image"]
    if "user" in item:
        uid = str(item["user"])
        if not re.fullmatch(r"[1-9][0-9]{0,8}", uid):
            raise PolicyError("Use a positive numeric user ID.")
        app.container_user = uid
    if "restricted" in item:
        if not kube or not isinstance(item["restricted"], bool):
            raise PolicyError("The restricted container profile requires a Kubernetes target and a boolean.")
        if item["restricted"] and not app.container_user:
            raise PolicyError("Choose a numeric user ID for the restricted profile.")
        app.restricted = item["restricted"]
    host = image_host(app.image)
    registry = item.get("registry")
    if kube:
        if registry or item.get("domains"):
            raise PolicyError(
                "The Kubernetes target supports internal image services with cluster-managed pull access."
            )
    else:
        connections = SourceConnection.objects.filter(kind="registry", host=host)
        if not registry and connections.count() != 1:
            raise PolicyError(f"Specify a registry connection ID for {host}.")
        app.connection = (
            get_object_or_404(connections, pk=registry) if registry else connections.get()
        )
    app.port = item.get("port", 8080)
    app.replicas = item.get("replicas", 1)
    env = item.get("environment", {})
    if not isinstance(env, dict) or any(
        not KEY.fullmatch(k) or not isinstance(v, str) or "\0" in v or "{{" in v
        for k, v in env.items()
    ):
        raise PolicyError("Use plain string environment values. Grant shared secrets separately.")
    app.environment = env
    app.environment_meta = {}
    command = item.get("command")
    if command is not None and (
        not isinstance(command, list)
        or not command
        or not all(isinstance(v, str) and "\0" not in v for v in command)
    ):
        raise PolicyError("Use a list of strings for command.")
    app.container_command = command
    checks = item.get("health", {})
    app.probes = validate_probes(
        {
            k: {"type": "http", "port": app.port, **v} if "command" not in v else v
            for k, v in checks.items()
        }
    )
    if "autoscaling" in item:
        scale = item["autoscaling"]
        if not isinstance(scale, dict) or set(scale) - {"enabled", "minReplicas", "maxReplicas", "targetCPU"}:
            raise PolicyError("Unsupported autoscaling option.")
        if scale.get("enabled", True) and not app.cpu_millicores:
            raise PolicyError("Set a CPU limit before enabling autoscaling.")
        form = ScalingInput(
            data=dict(
                revision=0,
                automatic=scale.get("enabled", True),
                minimum=scale.get("minReplicas", 1),
                maximum=scale.get("maxReplicas", 5),
                cpu=scale.get("targetCPU", 70),
                replicas=app.replicas,
            )
        )
        form.is_valid(raise_exception=True)
        if form.validated_data["automatic"]:
            return {
                k: v for k, v in form.validated_data.items() if k not in ("revision", "replicas")
            }
    return {}


def compile_plan(fleet, manifest, apply=False):
    doc = for_scope(parse(manifest["yaml"]), fleet.scope)
    kube = manifest["target"] != "swarm"
    if doc["metadata"]["name"] != fleet.name:
        raise PolicyError("Keep the Stack name unchanged.")
    preview, apps, seen = [], [], set()
    for slug, item in doc["services"].items():
        if not isinstance(item, dict):
            raise PolicyError("Each service needs a configuration.")
        app = fleet.scope.services.filter(slug=slug).first()
        if app and (kube or not fleet.members.filter(pk=app.pk).exists()):
            raise PolicyError("A service belongs to another Stack or was created separately.")
        app = app or Application(scope=fleet.scope, slug=slug)
        previous = app.updated_at.isoformat() if app.pk else ""
        resources = item.get("resources", {})
        if not isinstance(resources, dict) or resources.keys() - {"cpu", "memory"}:
            raise PolicyError("Unsupported resource limit.")
        app.memory_mb = amount(resources.get("memory"), "Mi")
        app.cpu_millicores = amount(resources.get("cpu"), "m")
        policy = None
        if key := item.get("template"):
            if (
                kube
                or key not in DATABASE_TEMPLATES
                or set(item) - {"template", "node", "resources"}
            ):
                raise PolicyError(
                    "Managed database templates require Swarm and an explicit storage node."
                )
            if app.pk:
                if key != app.engine or item.get("node") != app.database_node_id:
                    raise PolicyError("The database engine and storage node are fixed.")
            else:
                ready = nodes()
                template = TEMPLATES[key]
                if item.get("node") not in {n.id for n in ready}:
                    raise PolicyError("Choose a ready node for each database.")
                form = InstallInput(data=dict(template=key, slug=slug, node=item["node"]))
                form.is_valid(raise_exception=True)
                app.image, app.port = template.image, template.port
                app.database_node_id = item["node"]
                app.template_revision = template.revision
                app.health_start_period = 90
                configure(app, form.validated_data, fleet.author, ready)
        else:
            policy = configure_image(app, item, kube)
        app.full_clean()
        if kube:
            if fleet.scope.admission.get("scan") or fleet.scope.admission.get("signed"):
                raise PolicyError("Worker image checks require Swarm. Use a separate environment for Kubernetes.")
            kubernetes.configure(fleet, app, item, policy, doc["services"], manifest["target"])
            if getattr(app, "kube_route", None):
                host = app.kube_route["host"]
                if host in seen:
                    raise PolicyError("Ingress hostnames must be unique in a Stack.")
                seen.add(host)
        from .guardrails import enforce
        values = {key: getattr(app, key) for key in (
            "memory_mb", "image", "container_user", "healthcheck", "probes", "workload"
        )}
        values["hardened"] = not kube or getattr(app, "restricted", False)
        enforce(fleet.scope, app, values)
        if app.pk and app.bindings.filter(target__in=app.environment.keys()).exists():
            raise PolicyError(
                "A YAML variable would replace a shared setting. Choose a different name."
            )
        if app.pk and app.storage.exists() and (app.replicas != 1 or policy):
            raise PolicyError(
                "A volume attachment requires exactly one replica and no autoscaling."
            )
        hosts = item.get("domains", [])
        if not isinstance(hosts, list) or len(hosts) > MAX_DOMAINS:
            raise PolicyError("Use a list of domains within the service limit.")
        forms = []
        for host in hosts:
            host = normalize_hostname(host)
            instance = app.domains.filter(hostname=host).first() if app.pk else None
            form = DomainForm({"hostname": host}, app=app, instance=instance)
            if host in seen or not form.is_valid():
                raise PolicyError("Invalid or duplicate service hostname.")
            forms.append(form)
            seen.add(host)
        domains = [f.cleaned_data["hostname"] for f in forms]
        if app.pk and app.domains.exclude(hostname__in=domains).exists():
            raise PolicyError("Remove obsolete domains explicitly before applying this Stack.")
        preview.append(
            dict(
                name=slug,
                action="Apply" if kube else "Update" if app.pk else "Create",
                image=app.image,
                replicas=app.replicas,
                domains=domains,
                previous=previous,
                **({"resources": kubernetes.summary(app)} if kube else {}),
            )
        )
        apps.append(app)
        if apply and not kube:
            app.save()
            fleet.members.add(app)
            app.assigned_members.add(fleet.author)
            for form in forms:
                form.instance.application = app
                form.save()
            if policy is not None:
                runtime, _ = ServiceRuntime.objects.get_or_create(application=app)
                runtime.scaling = policy
                runtime.scaling_revision += 1
                runtime.save(update_fields=["scaling", "scaling_revision"])
    if not kube:
        check_quota(fleet.scope, apps)
        for slug in fleet.members.exclude(slug__in=doc["services"]).values_list("slug", flat=True):
            preview.append(
                dict(name=slug, action="Retain", image="", replicas=0, domains=[], previous="")
            )
    return preview, apps


@transaction.atomic
def plan(fleet, raw, revision="", target="swarm"):
    fleet = Fleet.objects.select_for_update().get(pk=fleet.pk)
    last = fleet.plans.order_by("-id").first()
    if target not in ("swarm", "kubernetes", *kubernetes.targets()) or (last and last.manifest["target"] != target):
        raise PolicyError("Choose a new Stack name to switch targets.")
    manifest = {"yaml": raw, "target": target}
    if "environments" in parse(raw):
        manifest["scope_key"] = f"{fleet.scope.project.slug}/{fleet.scope.slug}"
    preview, apps = compile_plan(fleet, manifest)
    if target != "swarm":
        config = kubernetes.destination(target)
        manifest["destination"] = [config["api"], config["namespace"]]
        if last and last.manifest.get("destination", manifest["destination"]) != manifest["destination"]:
            raise PolicyError("This Stack is bound to another cluster or namespace. Choose a new Stack name.")
        kubernetes.submit(fleet, apps, preview=True, target=target)
    row = fleet.plans.create(preview=preview, manifest=manifest, revision=revision)
    fleet.message = "Awaiting approval"
    fleet.revision = revision
    fleet.save()
    return row


def managed_values(app):
    fields = ("image", "connection_id", "port", "replicas", "memory_mb", "cpu_millicores",
              "container_command", "container_user", "environment", "probes")
    values = {key: getattr(app, key) for key in fields}
    values["domains"] = sorted(d.hostname for d in app.domains.all())
    runtime = getattr(app, "runtime", None)
    values["scaling"] = runtime.scaling if runtime else {}
    return values


def drift(row):
    """Compare only Stack-managed configuration. Never expose the original or live secrets."""
    if not row or not row.applied_at or not row.manifest.get("managed"):
        return []
    apps = {a.slug: a for a in row.fleet.members.select_related("runtime").prefetch_related("domains")}
    changes = []
    for slug, saved in row.manifest["managed"].items():
        app = apps.get(slug)
        if app is None:
            changes.append({"name": slug, "fields": ["missing service"]})
            continue
        live = managed_values(app)
        fields = [key for key, value in saved.items() if live.get(key) != value]
        if fields:
            changes.append({"name": slug, "fields": fields})
    return changes


@transaction.atomic
def apply_plan(row, *, owner_review=False):
    fleet = Fleet.objects.select_for_update().get(pk=row.fleet_id)
    scope = lock_scope(fleet.scope_id)
    row = fleet.plans.get(pk=row.pk)
    if row.applied_at:
        return
    if "scope_key" in row.manifest and row.manifest["scope_key"] != f"{scope.project.slug}/{scope.slug}":
        raise PolicyError("Environment changed. Review a new plan.")
    if row.manifest["target"] != "swarm" and scope.admission.get("review") and not owner_review:
        raise PolicyError("An Owner must apply this Kubernetes plan in Operations.")
    if (
        not fleet.author
        or not fleet.author.is_active
        or not is_owner(fleet.author)
        or fleet.plans.filter(pk__gt=row.pk).exists()
        or row.created_at < timezone.now() - timedelta(hours=24)
        or (
            row.revision
            and (
                not fleet.connection
                or resolve_branch(fleet.connection, fleet.repository, fleet.branch) != row.revision
            )
        )
    ):
        raise PolicyError("Plan expired or superseded. Generate a new plan.")
    preview, apps = compile_plan(fleet, row.manifest, apply=True)
    if row.preview != preview:
        raise PolicyError("Services changed. Review a fresh plan.")
    target = row.manifest["target"]
    if target != "swarm":
        config = kubernetes.destination(target)
        if row.manifest.get("destination") != [config["api"], config["namespace"]]:
            raise PolicyError("Cluster destination changed. Review a fresh plan.")
        kubernetes.submit(fleet, apps, preview=True, target=target)
        kubernetes.submit(fleet, apps, preview=False, target=target)
        fleet.message = "Kubernetes accepted the resources"
    else:
        row.deployments = [job_for(app).pk for app in apps]
        row.manifest["managed"] = {
            app.slug: managed_values(app)
            for app in fleet.members.filter(pk__in=[a.pk for a in apps if not a.engine]).select_related(
                "runtime"
            ).prefetch_related("domains")
        }
        fleet.message = "Deployments queued"
    row.applied_at = timezone.now()
    row.save()
    fleet.save()


def repairable(fleet, row):
    if (not fleet.automatic or str(fleet.pk) not in settings.GITOPS_REPAIR_FLEETS
            or row.revision != fleet.revision or not row.revision or row.manifest["target"] != "swarm"
            or row.applied_at > timezone.now() - timedelta(minutes=15)):
        return False
    from .models import Deployment

    allowed = {"port", "image", "replicas", "memory_mb", "cpu_millicores", "container_command", "container_user"}
    changes = drift(row)
    if not changes or any(set(change["fields"]) - allowed for change in changes):
        return False
    for app in fleet.members.select_related("runtime"):
        current = app.deployments.first()
        if (app.engine or app.storage.exists() or not current or current.pk not in row.deployments
                or current.state != Deployment.State.SUBMITTED or not hasattr(app, "runtime")
                or app.runtime.stopped or app.runtime.applied_id != current.pk or app.runtime.scaling.get("automatic")):
            return False
    return True


def sync(pk):
    with operation_lock(f"gitops-{pk}"):
        fleet = Fleet.objects.get(pk=pk)
        if (
            not fleet.connection
            or not fleet.author
            or not fleet.author.is_active
            or not is_owner(fleet.author)
        ):
            raise PolicyError("Git sync requires an active Owner and connection.")
        revision = resolve_branch(fleet.connection, fleet.repository, fleet.branch)
        if revision == fleet.revision:
            latest = fleet.plans.order_by("-pk").first()
            if latest and latest.applied_at:
                with transaction.atomic():
                    current = Fleet.objects.select_for_update().get(pk=pk)
                    lock_scope(current.scope_id)
                    if (current.updated_at == fleet.updated_at and current.plans.latest("pk").pk == latest.pk
                            and repairable(current, latest)):
                        apply_plan(plan(current, latest.manifest["yaml"], revision))
                return
            if latest and latest.created_at >= timezone.now() - timedelta(hours=24):
                # An earlier attempt may have hit a temporary deployment conflict.
                # Reuse the approved revision and run the same freshness checks.
                if fleet.automatic and latest.revision == revision:
                    apply_plan(latest)
                return
        with TemporaryDirectory() as folder:
            root = Path(folder) / "repo"
            checkout(
                root, fleet.repository, revision, [fleet.connection], timeout=45, submodules=False
            )
            path = root / "bumblecd.yaml"
            if not path.exists() and not path.is_symlink():
                path = root / "waggle.yaml"
            if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
                raise PolicyError("Missing or invalid bumblecd.yaml.")
            raw = path.read_text(encoding="utf-8")
        with transaction.atomic():
            current = Fleet.objects.select_for_update().get(pk=pk)
            if (
                current.updated_at != fleet.updated_at
                or not is_owner(current.author)
                or not current.author.is_active
            ):
                return
            row = plan(current, raw, revision)
        if current.automatic:
            apply_plan(row)


def poll():
    try:
        for pk in Fleet.objects.exclude(repository="").values_list("pk", flat=True):
            try:
                sync(pk)
            except LockBusy:
                continue
            except Exception:
                Fleet.objects.filter(pk=pk).update(
                    message="Sync failed. Review repository access, settings and manifest."
                )
            Fleet.objects.filter(pk=pk).update(checked=timezone.now())
    finally:
        close_old_connections()


def change(data, user):
    action = data["action"]
    if action == "replan":
        source = get_object_or_404(FleetPlan, pk=data["id"], applied_at__isnull=False)
        return change(dict(action="plan", yaml=source.manifest["yaml"], target=source.manifest["target"],
                           scope=source.fleet.scope_id), user)
    if action == "promote":
        source = get_object_or_404(FleetPlan, pk=data["id"], applied_at__isnull=False)
        if int(data["scope"]) == source.fleet.scope_id:
            raise PolicyError("Select a different destination environment.")
        doc = parse(source.manifest["yaml"])
        if "environments" in doc:
            destination = get_object_or_404(Environment, pk=data["scope"])
            for_scope(doc, destination)
        if any(item.get("environment") or item.get("domains") or item.get("template")
               or item.get("ingress") or item.get("storage") or item.get("batch")
               for item in doc["services"].values()):
            raise PolicyError("Submit a fresh manifest with destination-specific values, domains and data services.")
        return change(dict(action="plan", yaml=source.manifest["yaml"], target=data["target"],
                           scope=data["scope"]), user)
    if action == "apply":
        apply_plan(get_object_or_404(FleetPlan, pk=data["id"]), owner_review=True)
        return "Stack applied."
    if action == "disconnect":
        fleet = get_object_or_404(Fleet, pk=data["id"])
        fleet.connection = None
        fleet.repository = fleet.revision = fleet.message = ""
        fleet.automatic = False
        fleet.save()
        return "Git sync disabled. Existing services retained."
    with transaction.atomic():
        scope = get_object_or_404(Environment, pk=data["scope"])
        name = parse(data["yaml"])["metadata"]["name"] if action == "plan" else data["name"]
        if not re.fullmatch("[a-z0-9][a-z0-9-]{0,59}", name):
            raise PolicyError("Enter the Stack name in the manifest.")
        fleet, _ = Fleet.objects.select_for_update().get_or_create(
            scope=scope, name=name, defaults={"author": user}
        )
        if fleet.connection:
            raise PolicyError("Disconnect the current repository before replacing it.")
        fleet.author = user
        fleet.save()
        if action == "plan":
            plan(fleet, data["yaml"], target=data.get("target", "swarm"))
            return "Plan ready for review."
        if action != "connect":
            raise PolicyError("Unknown Stack action.")
        latest = fleet.plans.order_by("-pk").first()
        if latest and latest.manifest["target"] != "swarm":
            raise PolicyError("Git sync currently targets Swarm Stacks.")
        fleet.repository = data["repository"]
        fleet.branch = data["branch"]
        fleet.connection = get_object_or_404(
            SourceConnection,
            pk=data["connection"],
            kind="git",
            host=repository_host(fleet.repository),
        )
        fleet.automatic = data.get("automatic") is True
        fleet.message = "Waiting for Git sync"
        fleet.full_clean(exclude=["checked"])
        fleet.save()
        return "Connected. The controller checks bumblecd.yaml every minute."
