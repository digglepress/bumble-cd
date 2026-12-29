from __future__ import annotations

from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.urls import include, path

from apps.core import devices, directory, identity
from apps.core import ui_api as core_ui_api
from apps.core.setup import initial_setup, setup_available


def login_view(request):
    if setup_available():
        return redirect("initial_setup")
    from apps.core.react_dashboard import react_login_view

    return react_login_view(request)


@login_required
def stack_route(request, **kwargs):
    return redirect("core:dashboard")


@login_required
def account_route(request):
    """React owns the account screen; direct non-React requests return home."""
    return redirect("core:dashboard")


urlpatterns = [
    path("setup/", initial_setup, name="initial_setup"),
    path("login/", login_view, name="login"),
    path("login/device/", devices.device),
    path("login/ldap/", directory.directory_login),
    path("login/saml/consume/", directory.consume),
    path("login/<slug:provider>/start/", identity.start, name="identity_start"),
    path("login/<slug:provider>/callback/", identity.callback, name="identity_callback"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/change/", account_route, name="password_change"),
    path("networks/", stack_route, name="networks"),
    path("stacks/", stack_route, name="stacks"),
    path("stacks/save/<int:pk>/", stack_route, name="stack_save"),
    path("stacks/<int:pk>/", stack_route, name="stack_detail"),
    path("stacks/<int:pk>/create/", stack_route, name="stack_use"),
    path("stacks/runs/<int:pk>/", stack_route, name="stack_run"),
    path("", include("apps.core.urls")),
    path("", include("apps.servers.urls")),
    path("apps/", include("apps.deployments.urls")),
    path("api/ui/v1/account/password/", core_ui_api.PasswordChange.as_view()),
    path("api/ui/v1/", include("apps.core.access_urls")),
    path("api/ui/v1/", include("apps.deployments.network_api")),
    path("api/ui/v1/", include("apps.deployments.traffic_api")),
    path("api/ui/v1/", include("apps.deployments.stacks.api")),
    path("api/ui/v1/", include("apps.deployments.resources.api")),
    path("api/ui/v1/", include("apps.deployments.ui_api")),
    path("api/ui/v1/", include("apps.deployments.operations_api")),
    path("api/ui/v1/", include("apps.deployments.jobs_api")),
    path("api/ui/v1/", include("apps.deployments.workload_api")),
    path("api/ui/v1/", include("apps.deployments.monitoring_api")),
    path("api/ui/v1/", include("apps.deployments.management_api")),
    path("api/ui/v1/", include("apps.deployments.panel_api")),
    path("api/v1/", include("apps.deployments.api_urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0])
