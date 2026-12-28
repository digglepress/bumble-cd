"""Service-scoped workload drafts. Only deployments can change live containers."""

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework import serializers
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import has_permission
from apps.core.orchestration import get_orchestrator
from orchestrator.errors import OrchestratorError

from . import workloads
from .models import Application
from .resources.access import visible
from .scheduling import PolicyError, check_quota, lock_scope
from .sources import image_host
from .ui_api import SessionView


def authorized(user):
    return user.is_staff and all(
        has_permission(user, code)
        for code in (
            "services.view",
            "services.manage_workload",
            "services.change_configuration",
            "services.use_terminal",
        )
    )


class Step(serializers.Serializer):
    name = serializers.RegexField(r"^[a-z][a-z0-9-]{0,22}[a-z0-9]\Z|^[a-z]\Z")
    phase = serializers.ChoiceField(choices=workloads.PHASES)
    image = serializers.CharField(max_length=300, allow_blank=True, default="")
    command = serializers.CharField(
        max_length=4096, allow_blank=True, default="", trim_whitespace=False
    )
    inherit_env = serializers.BooleanField(default=False)
    shared_volume = serializers.CharField(allow_blank=True, default="", max_length=255)
    memory_mb = serializers.IntegerField(min_value=8, max_value=1048576, default=128)
    cpu_millicores = serializers.IntegerField(min_value=1, max_value=64000, default=250)
    replicas = serializers.IntegerField(min_value=1, max_value=20, default=1)
    timeout = serializers.IntegerField(min_value=5, max_value=1800, default=120)
    failure = serializers.ChoiceField(choices=("abort", "continue"), default="abort")

    def validate(self, data):
        if data["image"]:
            try:
                image_host(data["image"])
            except ValueError as e:
                raise serializers.ValidationError(str(e)) from e
        if data["phase"] != "companion":
            if not data["command"].strip():
                raise serializers.ValidationError("Enter a shell command for each one-off step.")
            data["replicas"] = 1
        elif data["failure"] != "abort":
            raise serializers.ValidationError("Companions must start successfully.")
        if data["shared_volume"] and data["replicas"] != 1:
            raise serializers.ValidationError("Use one replica with a shared volume.")
        return data


class Dependency(serializers.Serializer):
    service = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    condition = serializers.ChoiceField(choices=("running", "healthy"), default="healthy")


class Definition(serializers.Serializer):
    revision = serializers.IntegerField(min_value=0)
    steps = Step(many=True, max_length=16)
    dependencies = Dependency(many=True, max_length=20)
    timeout = serializers.IntegerField(min_value=5, max_value=1800, default=300)

    def validate(self, data):
        names = [s["name"] for s in data["steps"]]
        ids = [d["service"] for d in data["dependencies"]]
        if len(names) != len(set(names)) or len(ids) != len(set(ids)):
            raise serializers.ValidationError(
                "Use unique step names and select each dependency once."
            )
        return data


def choices(user, app):
    return visible(user, app.scope.services.exclude(pk=app.pk))


def check_graph(user, app, draft):
    ids = {d["service"] for d in draft["dependencies"]}
    if ids - set(choices(user, app).values_list("pk", flat=True)):
        raise PolicyError(
            "Select an accessible dependency in this environment, excluding this service."
        )
    # Scope writes are serialized, including simultaneous A -> B and B -> A edits.
    if ids:
        graph = dict(app.scope.services.values_list("pk", "workload"))
        seen = set()
        while ids:
            pk = ids.pop()
            if pk == app.pk:
                raise PolicyError("This dependency would create a cycle.")
            seen.add(pk)
            ids.update(
                d["service"]
                for d in graph.get(pk, {}).get("dependencies", [])
                if d["service"] not in seen
            )
    targets = set(app.storage.values_list("target", flat=True))
    if any(s["shared_volume"] and s["shared_volume"] not in targets for s in draft["steps"]):
        raise PolicyError("Choose a retained volume attached to this service.")


def first_error(error):
    while isinstance(error, (dict, list)):
        items = error.values() if isinstance(error, dict) else error
        error = next((item for item in items if item), "Check the workload fields.")
    return str(error)


class Workload(SessionView):
    def application(self, request, pk):
        if not authorized(request.user):
            self.permission_denied(request)
        return get_object_or_404(Application, pk=pk, database_engine="", template_key="")

    def get(self, request, pk, name=None):
        app = self.application(request, pk)
        runtime = getattr(app, "runtime", None)
        applied = runtime.applied if runtime else None
        containers = workloads.companions(applied)
        if name and name not in containers:
            return Response({"detail": "Unknown companion."}, status=404)
        live = []
        try:
            if containers:
                engine = get_orchestrator()
                for key in containers:
                    if name and key != name:
                        continue
                    address = workloads.address(pk, key)
                    service = workloads.owned(engine, pk, key)
                    if name:
                        if not service:
                            return Response({"detail": "Companion is not running."}, status=409)
                        lines = engine.service_logs(service.id, tail=200, timestamps=True)
                        return Response(
                            {"output": workloads.scrub("".join(lines), applied.spec)[-65536:]}
                        )
                    live.append(
                        dict(
                            name=key,
                            address=address,
                            running=service.replicas_running if service else 0,
                            desired=0 if runtime.stopped else containers[key]["replicas"],
                        )
                    )
        except OrchestratorError:
            if name:
                return Response({"detail": "Could not read companion logs."}, status=503)
            live = None
        options = choices(request.user, app).values("id", "slug", "runtime__state")
        return Response(
            {
                "name": app.slug,
                "revision": app.workload_revision,
                "config": app.workload or {"steps": [], "dependencies": [], "timeout": 300},
                "choices": list(options),
                "volumes": list(app.storage.values_list("target", flat=True)),
                "live": live,
                "pending": app.workload != (applied.spec.get("workload", {}) if applied else {}),
            }
        )

    def post(self, request, pk):
        app = self.application(request, pk)
        form = Definition(data=request.data)
        if not form.is_valid():
            return Response({"detail": first_error(form.errors)}, status=400)
        draft = dict(form.validated_data)
        revision = draft.pop("revision")
        try:
            with transaction.atomic():
                scope = lock_scope(app.scope_id)
                app.refresh_from_db()
                if app.workload_revision != revision:
                    raise PolicyError("The workload changed. Refresh before saving.")
                check_graph(request.user, app, draft)
                app.workload = draft if draft["steps"] or draft["dependencies"] else {}
                app.workload_revision += 1
                check_quota(scope, [app])
                app.save(update_fields=["workload", "workload_revision", "updated_at"])
                audit.record(
                    request,
                    "service.workload.change",
                    target=app,
                    detail={
                        "revision": app.workload_revision,
                        "steps": len(draft["steps"]),
                        "dependencies": len(draft["dependencies"]),
                    },
                )
            return Response({"message": "Workload saved. Deploy the service to apply it."})
        except PolicyError as e:
            return Response({"detail": str(e)}, status=409)


urlpatterns = [
    path("services/<int:pk>/workload/", Workload.as_view()),
    path(
        "services/<int:pk>/workload/<slug:name>/logs/", Workload.as_view(http_method_names=["get"])
    ),
]
