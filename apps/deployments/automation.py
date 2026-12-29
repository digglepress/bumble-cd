"""Service-scoped automation endpoints shared by collectors and the CLI."""

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.decorators import api_view, authentication_classes, renderer_classes
from rest_framework.response import Response

from apps.core import audit
from apps.core.api_auth import require_token
from apps.core.orchestration import get_orchestrator
from orchestrator.errors import OrchestratorError

from . import fleets
from .api import JSON_RENDERERS
from .git_oauth import GitProviderError
from .live_logs import runtime_tail
from .models import Application, FleetPlan, ServiceRuntime
from .monitoring_api import save_policy
from .queueing import DeploymentConflict
from .scaling import PUSH_METRICS, observe
from .scheduling import PolicyError
from .services import owned_service


class Signal(serializers.Serializer):
    metric = serializers.ChoiceField(choices=PUSH_METRICS)
    value = serializers.FloatField(min_value=0, max_value=1e15)


class Manual(serializers.Serializer):
    replicas = serializers.IntegerField(min_value=1, max_value=100)


def service(request, pk):
    return get_object_or_404(request.api_token.services(Application.objects.all()), pk=pk)


@api_view(["GET"])
@authentication_classes([])
@renderer_classes(JSON_RENDERERS)
@require_token("cluster")
def cluster_status(request):
    try:
        engine = get_orchestrator()
        nodes = engine.list_nodes()
        services = engine.list_services()
    except OrchestratorError:
        return Response({"error": "Swarm status unavailable."}, status=503)
    return Response({
        "nodes": len(nodes), "ready": sum(n.is_ready for n in nodes),
        "managers": sum(n.is_manager for n in nodes),
        "services": len(services), "converged": sum(s.is_converged for s in services),
    }, headers={"Cache-Control": "no-store"})


@api_view(["POST"])
@authentication_classes([])
@renderer_classes(JSON_RENDERERS)
@require_token("apply-plan")
def apply_plan(request, pk):
    if not request.api_token.allows(f"plan:{pk}"):
        return Response({"error": "Token is not authorized for this plan."}, status=403)
    if request.data:
        return Response({"error": "Apply takes no overrides. Generate a new plan to make changes."}, status=400)
    row = get_object_or_404(FleetPlan, pk=pk)
    try:
        fleets.apply_plan(row)
    except (DeploymentConflict, IntegrityError, GitProviderError, OrchestratorError,
            ValidationError, serializers.ValidationError, ValueError):
        return Response({"error": "Cannot apply this plan. Review the target and current plan."}, status=409)
    row.refresh_from_db(fields=["deployments", "applied_at"])
    audit.record(request, "operations.stacks.apply", target=row, detail={"token": request.api_token.name})
    return Response({"id": pk, "applied_at": row.applied_at, "deployments": row.deployments})


@api_view(["POST"])
@authentication_classes([])
@renderer_classes(JSON_RENDERERS)
@require_token("signal")
def signal(request, pk):
    form = Signal(data=request.data)
    form.is_valid(raise_exception=True)
    try:
        observe(service(request, pk), **form.validated_data)
    except PolicyError as exc:
        return Response({"error": str(exc)}, status=409)
    return Response({"accepted": True}, status=202)


@api_view(["POST"])
@authentication_classes([])
@renderer_classes(JSON_RENDERERS)
@require_token("scale")
def scale(request, pk):
    app = service(request, pk)
    form = Manual(data=request.data)
    form.is_valid(raise_exception=True)
    runtime = get_object_or_404(ServiceRuntime, application=app)
    if runtime.scaling.get("automatic"):
        return Response({"error": "Switch to manual scaling first."}, status=409)
    return save_policy(request, app, dict(
        automatic=False, revision=runtime.scaling_revision, **form.validated_data,
    ))


@api_view(["GET"])
@authentication_classes([])
@renderer_classes(JSON_RENDERERS)
@require_token("logs")
def logs(request, pk):
    app = service(request, pk)
    engine = get_orchestrator()
    try:
        live = owned_service(engine, app)
        if not live:
            return Response({"error": "Service unavailable."}, status=404)
        text = runtime_tail(engine, live.id, app)
    except OrchestratorError:
        return Response({"error": "Logs unavailable."}, status=503)
    audit.record(request, "service.logs", target=app, detail={"token": request.api_token.name})
    return Response({"logs": text}, headers={"Cache-Control": "no-store"})
