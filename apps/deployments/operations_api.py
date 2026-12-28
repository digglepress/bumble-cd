"""Administrative surfaces for operations spanning service boundaries."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.urls import path
from rest_framework import serializers
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import is_owner
from orchestrator.errors import OrchestratorError
from orchestrator.kubernetes import KubernetesError

from . import database_ha, fleets, rollouts, shared, stateful, storage
from .git_oauth import GitProviderError
from .models import (
    Application,
    BackupStorageConnection,
    Deployment,
    Environment,
    Fleet,
    Project,
    Rollout,
    SourceConnection,
    StorageVolume,
)
from .queueing import DeploymentConflict
from .resources.install import nodes
from .scheduling import PolicyError
from .ui_api import SessionView


def stacks():
    for fleet in Fleet.objects.select_related("scope").order_by("name"):
        plan = fleet.plans.order_by("-pk").first()
        yield dict(
            id=fleet.pk,
            name=fleet.name,
            scope=fleet.scope_id,
            repository=fleet.repository,
            automatic=fleet.automatic,
            checked=fleet.checked,
            revision=fleet.revision,
            message=fleet.message,
            plan=plan.pk if plan else None,
            applied=bool(plan and plan.applied_at),
            target=plan.manifest["target"] if plan else "swarm",
            preview=plan.preview if plan else [],
            deployments=list(
                Deployment.objects.filter(pk__in=plan.deployments).values(
                    "id", "application_id", "state"
                )
            )
            if plan
            else [],
        )


class Operations(SessionView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if not is_owner(request.user):
            self.permission_denied(request)

    def get(self, request):
        return Response(
            dict(
                ha=settings.HA,
                kubernetes=bool(settings.KUBE_API),
                drivers=settings.VOLUME_DRIVERS,
                classes=list(storage.storage_classes()),
                destinations=list(BackupStorageConnection.objects.values("id", "name")),
                stateful=list(stateful.listing()),
                clusters=list(database_ha.listing()),
                projects=list(Project.objects.values("id", "name")),
                environments=[
                    dict(id=e.pk, name=f"{e.project.name} / {e.name}")
                    for e in Environment.objects.select_related("project")
                ],
                services=[
                    dict(id=a.pk, name=f"{a.scope.project.name} / {a.scope.name} / {a.slug}")
                    for a in Application.objects.filter(
                        template_key="", database_engine=""
                    ).select_related("scope__project")
                ],
                nodes=[dict(id=n.id, name=n.hostname) for n in nodes()],
                connections=list(SourceConnection.objects.values("id", "name", "kind", "host")),
                settings=shared.listing(),
                volumes=[
                    dict(
                        id=v.pk,
                        name=v.name,
                        driver=v.driver,
                        node=v.node,
                        service=v.service_id,
                        state=v.state,
                        target=v.target,
                        usage=v.usage_bytes,
                        capacity=v.options.get("capacity_bytes"),
                        monitor=bool(v.options.get("monitor")),
                        measured_at=v.options.get("measured_at"),
                        size_gib=v.options.get("size_gib"),
                        managed=hasattr(v, "stateful_member"),
                        provisioning=v.source.startswith("pending-"),
                        generation=v.generation,
                        archives=list(
                            v.archives.order_by("-pk").values(
                                "id", "created_at", "size", "storage_connection__name"
                            )
                        ),
                    )
                    for v in StorageVolume.objects.select_related("stateful_member")
                    .prefetch_related("archives")
                    .order_by("name")
                ],
                stacks=list(stacks()),
                rollouts=list(
                    Rollout.objects.order_by("finished", "-id").values(
                        "id",
                        "application_id",
                        "candidate_id",
                        "baseline_id",
                        "state",
                        "message",
                        "weight",
                        "requested",
                        "finished",
                    )[:100]
                ),
            )
        )

    def post(self, request):
        data = request.data
        if not isinstance(data, dict) or not isinstance(data.get("action"), str):
            return Response({"error": "Choose an operation."}, status=400)
        section = data.get("section")
        try:
            if section == "stacks":
                message = fleets.change(data, request.user)
            elif section == "rollouts":
                message = rollouts.change(data)
            elif section == "settings":
                message = shared.change(data)
            elif section == "volumes":
                message = storage.change(data)
            elif section == "stateful":
                message = stateful.change(data)
            elif section == "clusters":
                message = database_ha.change(data)
            else:
                raise PolicyError("Unknown operation.")
        except (PolicyError, KubernetesError, DeploymentConflict, GitProviderError) as exc:
            return Response({"error": str(exc) or "Operation already in progress."}, status=400)
        except IntegrityError:
            return Response(
                {"error": "This name, target or operation is already in use."}, status=409
            )
        except (
            ValidationError,
            serializers.ValidationError,
            OrchestratorError,
            ValueError,
            TypeError,
            KeyError,
            OverflowError,
            AttributeError,
        ):
            return Response(
                {"error": "Check the selected resource, manifest and required fields."}, status=400
            )
        audit.record(
            request,
            "operations." + section + "." + data["action"],
            detail=(
                {
                    "cluster": data["name"],
                    "member": data.get("target", "") if data["action"] != "inspect" else "",
                }
                if section == "clusters"
                else {"id": data.get("id") if type(data.get("id")) is int else None}
            ),
        )
        return Response({"message": message})


urlpatterns = [path("operations/", Operations.as_view())]
