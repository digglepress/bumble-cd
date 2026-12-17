"""Session-authenticated resource management with an explicit operation boundary."""

from importlib import import_module

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import HttpResponseBase
from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework.exceptions import PermissionDenied
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import has_permission, is_owner
from apps.deployments.models import Application, Deployment
from apps.deployments.queueing import DeploymentConflict, create_deployment, enqueue_deployment
from apps.deployments.ui_api import SessionView

from .access import assigned
from .actions import actions
from .catalog import TEMPLATES
from .common import Problem, require, target
from .install import Install


def instance(request, pk):
    app = get_object_or_404(Application, pk=pk)
    if (
        app.engine not in TEMPLATES
        or not assigned(request.user, app)
        or not has_permission(request.user, "services.view")
    ):
        raise PermissionDenied
    return app


def members():
    return get_user_model().objects.filter(is_active=True, is_superuser=False)


class Manager(SessionView):
    def get(self, request, pk):
        app = instance(request, pk)
        template = TEMPLATES[app.engine]
        return Response(
            dict(
                name=app.slug,
                engine=app.engine,
                manager=template.manager,
                owner=is_owner(request.user),
                outdated=app.template_revision < template.revision or app.image != template.image,
                members=list(members().values("id", "username")) if is_owner(request.user) else [],
                assigned=list(
                    app.assigned_members.filter(is_active=True, is_superuser=False).values_list(
                        "pk", flat=True
                    )
                )
                if is_owner(request.user)
                else [],
                actions=[
                    action.public(name)
                    for name, action in actions(app, request.user).items()
                    if action.group
                ],
            )
        )

    def post(self, request, pk):
        app = instance(request, pk)
        if not is_owner(request.user):
            raise PermissionDenied
        ids = request.data.get("members") if isinstance(request.data, dict) else None
        if (
            not isinstance(ids, list)
            or not all(type(i) is int and 0 < i < 2**63 for i in ids)
            or members().filter(pk__in=ids).count() != len(ids)
        ):
            return Response({"error": "Choose active members."}, status=400)
        with transaction.atomic():
            app.assigned_members.set(ids)
            audit.record(request, "resource.assign", target=app, detail={"members": ids})
        return Response({"message": "Assignments saved."})


class Operation(SessionView):
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def post(self, request, pk, manager):
        app = instance(request, pk)
        op = request.data.get("action") if isinstance(request.data, dict) else None
        if not isinstance(op, str) or manager != TEMPLATES[app.engine].manager:
            raise PermissionDenied
        action = actions(app, request.user).get(op)
        if not action or op == "upload":
            raise PermissionDenied
        if action.confirm and request.data.get("confirm") != app.slug:
            return Response({"error": "Type the service name to confirm."}, status=400)
        try:
            fields = set(action.fields.split()) | {"cursor", "offset"}
            if manager == "storage":
                fields.update(["bucket", "key", "handle", "part", "parts", "file"])
            data = {k: request.data[k] for k in fields if k in request.data}
            require(
                all(
                    isinstance(v, str) and len(v) <= 1_048_576
                    for k, v in data.items()
                    if k != "file"
                )
            )
            if op == "migrate":
                with transaction.atomic():
                    app = Application.objects.select_for_update().get(pk=app.pk)
                    require(not app.persistent_acl)
                    app.persistent_acl = True
                    app.save(update_fields=["persistent_acl"])
                    job = create_deployment(app, Deployment.Operation.DEPLOY)
                    transaction.on_commit(lambda: enqueue_deployment(job))
                    result = {
                        "message": "ACL migration queued. Wait for the new replica before managing access."
                    }
            else:
                adapter = import_module(f"{__package__}.{manager}")
                data["_actor"] = request.user.pk
                result = adapter.run(target(app), op, data)
        except DeploymentConflict:
            return Response(
                {"error": "Wait for the current deployment to finish first."}, status=409
            )
        except Problem as exc:
            return Response({"error": str(exc)}, status=400)
        except (KeyError, TypeError, ValueError):
            return Response({"error": "Check the operation fields and data types."}, status=400)
        except Exception:
            # Native errors may contain credentials, SQL literals or document contents.
            return Response(
                {
                    "error": "Operation failed. Check service health, permissions and resource names."
                },
                status=409,
            )
        if action.permission not in ("inspect", "read") and op not in ("part", "start"):
            audit.record(request, "resource." + op, target=app, detail={"engine": app.engine})
        return result if isinstance(result, HttpResponseBase) else Response(result)


urlpatterns = [
    path("environments/<int:pk>/install/", Install.as_view()),
    path("services/<int:pk>/manage/", Manager.as_view()),
    path("services/<int:pk>/manage/<slug:manager>/", Operation.as_view()),
]
