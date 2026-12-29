"""Administrative surfaces for operations spanning service boundaries."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.urls import path
from rest_framework import serializers
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import is_owner
from apps.core.orchestration import get_orchestrator
from orchestrator.errors import OrchestratorError
from orchestrator.kubernetes import KubernetesError, targets

from . import (
    cluster_tools,
    database_ha,
    fleets,
    guardrails,
    insights,
    recovery,
    remote,
    rollouts,
    shared,
    stateful,
    storage,
    telemetry,
)
from .git_oauth import GitProviderError
from .models import (
    Application,
    BackupStorageConnection,
    Deployment,
    Environment,
    Fleet,
    FleetPlan,
    Incident,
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
            drift=fleets.drift(plan),
            target=plan.manifest["target"] if plan else "swarm",
            history=list(fleet.plans.order_by("-id").values(
                "id", "created_at", "applied_at", "revision",
            )[:10]),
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
                destinations_kube=list(targets()),
                remote_swarms=list(remote.targets()),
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
            if section == "remote" and data["action"] == "deploy":
                cluster, pk, job = remote.deploy(data["review"], request.user)
                audit.record(request, "operations.remote.deploy", detail={"cluster": cluster, "service": pk, "job": job})
                return Response({"message": f"Deployment #{job} queued on {cluster}."})
            if section == "policies":
                message = guardrails.change(data)
            elif section == "recovery" and data["action"] == "verify":
                message = recovery.request_check(data["kind"], data["id"])
            elif section == "incidents" and data["action"] == "acknowledge":
                message = insights.acknowledge(data["id"])
            elif section == "logs":
                message = insights.save_search(request.user, data)
            elif section == "stacks":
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


class Inspect(Operations):
    def get(self, request):
        return Response(dict(
            budgets=list(Application.objects.values("id", "slug", "scope_id", "minimum_available")),
            policies=list(Environment.objects.values("id", "admission", "admission_revision")),
            reviews=list(guardrails.reviews()),
            telemetry=[name for name in ("tempo", "loki") if name in settings.TELEMETRY],
            incidents=insights.incidents(), recovery=recovery.dashboard(),
            searches=insights.searches(request.user),
        ), headers={"Cache-Control": "no-store"})

    def post(self, request):
        data = request.data
        if not isinstance(data, dict):
            return Response({"error": "Select a report."}, status=400)
        try:
            if data.get("report") == "kubernetes":
                plan = FleetPlan.objects.filter(fleet_id=int(data["fleet"]), applied_at__isnull=False).order_by("-pk").first()
                if not plan or plan.manifest["target"] == "swarm":
                    raise PolicyError("Select an applied Kubernetes plan.")
                slug = data["service"]
                match = next((r for r in plan.preview if r["name"] == slug), None)
                if not match:
                    raise PolicyError("Select a service from the latest applied plan.")
                item = fleets.for_scope(fleets.parse(plan.manifest["yaml"]), plan.fleet.scope)["services"][slug]
                kind = "statefulset" if item.get("storage") else "deployment"
                if "batch" in item:
                    kind = "cronjob" if "schedule" in item["batch"] else "job"
                audit.record(request, "operations.kubernetes.logs" if data.get("pod") else "operations.kubernetes.status",
                             target=plan.fleet, detail={"service": slug})
                result = fleets.kubernetes.observe(plan.manifest["target"], plan.manifest.get("destination"),
                                                   f"wg-{plan.fleet_id}-{slug}", kind, data.get("pod"))
                if "log" in result:
                    for secret in item.get("environment", {}).values():
                        if secret:
                            result["log"] = result["log"].replace(str(secret), "••••")
                return Response(result, headers={"Cache-Control": "no-store"})
            if data.get("report") == "remote":
                return Response(remote.inspect(data["target"], data.get("after", 0), request.user), headers={"Cache-Control": "no-store"})
            if data.get("report") == "topology":
                return Response(dict(graph=list(telemetry.topology(int(data["scope"])))))
            if data.get("report") == "ha":
                from apps.core.ha import status
                return Response(dict(ha=status()))
            if data.get("report") in ("tempo", "loki"):
                source = data["report"]
                audit.record(request, "operations.telemetry." + source)
                results = dict(spans=telemetry.trace(data["trace"])) if source == "tempo" else dict(lines=telemetry.logs(data))
                return Response(results, headers={"Cache-Control": "no-store"})
            if data.get("report") == "logs":
                audit.record(request, "operations.logs.search")
                return Response(insights.search(data), headers={"Cache-Control": "no-store"})
            if data.get("report") == "timeline":
                return Response(dict(events=insights.timeline(int(data["id"]))))
            if data.get("report") == "drain":
                engine = get_orchestrator()
                node = data["node"]
                if node in {n.id for n in engine.list_nodes()}:
                    return Response(dict(
                        budgets=guardrails.maintenance(engine, node),
                        capacity=guardrails.capacity(engine, node),
                        volumes=list(StorageVolume.objects.filter(node=node).values_list("name", flat=True)),
                    ))
        except (PolicyError, KubernetesError) as exc:
            return Response({"error": str(exc)}, status=400)
        except OrchestratorError:
            return Response({"error": "Unable to read the cluster."}, status=503)
        except (KeyError, TypeError, ValueError, Incident.DoesNotExist, OverflowError):
            pass
        return Response({"error": "Check the report and selected resource."}, status=400)


class Peers(SessionView):
    """Deliberately separate from Owner reports and control-plane configuration."""

    def post(self, request):
        data = request.data
        if not isinstance(data, dict):
            return Response({"error": "Select a remote cluster."}, status=400)
        try:
            if data.get("action") == "kubernetes":
                return Response(cluster_tools.operate(request))
            if data.get("action") == "inspect":
                return Response(remote.inspect(data["target"], data.get("after", 0), request.user))
            if data.get("action") == "deploy":
                cluster, pk, job = remote.deploy(data["review"], request.user)
                audit.record(request, "operations.remote.deploy", detail={"cluster": cluster, "service": pk, "job": job})
                return Response({"message": f"Deployment #{job} queued on {cluster}."})
        except (PolicyError, KubernetesError) as exc:
            return Response({"error": str(exc)}, status=400)
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        return Response({"error": "Check the remote operation."}, status=400)


urlpatterns = [
    path("cluster/peers/", Peers.as_view()),
    path("operations/", Operations.as_view()),
    path("operations/inspect/", Inspect.as_view()),
]
