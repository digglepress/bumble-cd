"""Explicit DRF adapters for Django management workflows."""

from django.http import QueryDict
from django.urls import path
from rest_framework import serializers
from rest_framework.response import Response

from apps.core import team, upgrades
from apps.core import views as core_views
from apps.core.access import has_permission, is_owner
from apps.deployments import database_views, views
from apps.deployments.ui_api import SessionView
from apps.servers.views import SSHKeyCreateView, SSHKeyListView

PANEL_VIEWS = {
    "domain": views.domains,
    "service": views.edit,
    "database": database_views.configure,
    "webhooks": database_views.webhooks,
    "delete": views.delete_service,
    "notifications": views.notifications,
    "team": team.team,
    "member": team.update_team,
    "audit": core_views.audit_log,
    "upgrade": upgrades.upgrade,
    "keys": SSHKeyListView.as_view(),
    "new-key": SSHKeyCreateView.as_view(),
}

PANEL_PERMISSIONS = {
    "service": "services.change_configuration",
    "domain": "services.change_domain",
    "database": "databases.create",
    "webhooks": "databases.change",
    "delete": "services.delete",
    "notifications": None,
    "team": "team.manage",
    "member": "team.manage",
    "audit": "audit.view",
    "upgrade": "control_plane.manage",
    "keys": "servers.view",
    "new-key": "servers.add",
}


def panel_permission(request, panel, kwargs):
    if panel == "domain":
        if request.method == "GET":
            return "services.view"
        if request.method == "POST" and request.data.get("action") == "delete":
            return "services.delete_domain"
        return "services.change_domain" if kwargs.get("domain_id") else "services.add_domain"
    if panel == "service" and request.method == "GET":
        return "services.view"
    if panel == "service" and request.method == "POST":
        names = set(request.data)
        if any(name.startswith("mounts-") for name in names):
            return "services.change_volume"
        if {"healthcheck", "health_interval", "health_timeout", "health_retries"} & names:
            return "services.change_healthcheck"
        if "variables" in names or "inline_env" in names:
            return "services.change_environment_variable"
    if panel == "database" and request.method == "GET":
        return "databases.view"
    if panel == "webhooks" and request.method == "GET":
        return "databases.view"
    if panel == "delete" and request.method == "GET":
        return "services.view"
    return PANEL_PERMISSIONS.get(panel)


class ManagementPanel(SessionView):
    def get(self, request, panel, **kwargs):
        return self.dispatch_panel(request, panel, **kwargs)

    def post(self, request, panel, **kwargs):
        return self.dispatch_panel(request, panel, **kwargs)

    def dispatch_panel(self, request, panel, **kwargs):
        if panel in {"team", "member"}:
            if not is_owner(request.user):
                self.permission_denied(request)
        else:
            if (panel == "service" and request.method == "POST"
                    and isinstance(request.data, dict) and request.data.get("probes") not in (None, "", "{}")
                    and not has_permission(request.user, "services.change_healthcheck")):
                self.permission_denied(request)
            required = panel_permission(request, panel, kwargs)
            if required and not has_permission(request.user, required):
                self.permission_denied(request)
        incoming = request._request
        incoming.management_panel = True
        if request.method == "POST":
            if not isinstance(request.data, dict):
                raise serializers.ValidationError("Expected a mapping of form fields.")
            data = QueryDict(mutable=True)
            for key, value in request.data.items():
                if isinstance(value, list) and all(isinstance(item, str) for item in value):
                    data.setlist(key, value)
                elif isinstance(value, str):
                    data[key] = value
                else:
                    raise serializers.ValidationError("Form values must be strings.")
            incoming.POST = data
        result = PANEL_VIEWS[panel](incoming, **kwargs)
        if result.status_code in {301, 302, 303}:
            if not result.url.startswith("/") or result.url.startswith("//"):
                return Response({"error": "Unexpected destination."}, status=502)
            return Response({"url": result.url})
        if result.headers.get("Content-Type", "").startswith("application/json"):
            return result
        return Response({"error": "This action could not be completed."}, status=result.status_code)


urlpatterns = [
    path("panels/services/<int:pk>/edit/", ManagementPanel.as_view(), {"panel": "service"}),
    path("panels/services/<int:pk>/domains/", ManagementPanel.as_view(), {"panel": "domain"}),
    path("panels/services/<int:pk>/domains/<int:domain_id>/", ManagementPanel.as_view(), {"panel": "domain"}),
    path("panels/services/<int:pk>/webhooks/", ManagementPanel.as_view(), {"panel": "webhooks"}),
    path("panels/services/<int:pk>/delete/", ManagementPanel.as_view(), {"panel": "delete"}),
    path("panels/environments/<int:env_id>/new/<str:kind>/", ManagementPanel.as_view(), {"panel": "service"}),
    path("panels/environments/<int:env_id>/databases/<slug:engine_id>/", ManagementPanel.as_view(), {"panel": "database"}),
    path("panels/notifications/", ManagementPanel.as_view(), {"panel": "notifications"}),
    path("panels/team/", ManagementPanel.as_view(), {"panel": "team"}),
    path("panels/team/<int:pk>/", ManagementPanel.as_view(), {"panel": "member"}),
    path("panels/audit/", ManagementPanel.as_view(), {"panel": "audit"}),
    path("panels/upgrade/", ManagementPanel.as_view(), {"panel": "upgrade"}),
    path("panels/keys/", ManagementPanel.as_view(), {"panel": "keys"}),
    path("panels/keys/add/", ManagementPanel.as_view(), {"panel": "new-key"}),
]
