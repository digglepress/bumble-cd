from __future__ import annotations

from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect
from django.urls import include, path

from apps.core import ui_api as core_ui_api
from apps.core.setup import initial_setup, setup_available


def login_view(request):
    if setup_available():
        return redirect("initial_setup")
    if settings.REACT_DASHBOARD:
        from apps.core.react_dashboard import react_login_view

        response = react_login_view(request)
        if response is not None:
            return response
    return auth_views.LoginView.as_view()(request)


@login_required
def account_route(request):
    """React owns the account screen; direct non-React requests return home."""
    return redirect("core:dashboard")


urlpatterns = [
    path("setup/", initial_setup, name="initial_setup"),
    path("login/", login_view, name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("password/change/", account_route, name="password_change"),
    path("", include("apps.core.urls")),
    path("", include("apps.servers.urls")),
    path("apps/", include("apps.deployments.urls")),
    path("api/ui/v1/account/password/", core_ui_api.PasswordChange.as_view()),
    path("api/ui/v1/", include("apps.deployments.ui_api")),
    path("api/ui/v1/", include("apps.deployments.management_api")),
    path("api/ui/v1/", include("apps.deployments.panel_api")),
    path("api/v1/", include("apps.deployments.api_urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATICFILES_DIRS[0])
