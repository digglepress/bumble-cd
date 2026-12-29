from __future__ import annotations

from django.urls import path

from . import api, automation

app_name = "api"

urlpatterns = [
    path("me", api.me, name="me"),
    path("cluster", automation.cluster_status, name="cluster"),
    path("stack-plans/<int:pk>/apply", automation.apply_plan, name="apply_plan"),
    path("services/", api.services, name="services"),
    path("services/<int:pk>/", api.service_detail, name="service"),
    path("services/<int:pk>/deploy", api.deploy, name="deploy"),
    path("services/<int:pk>/signal", automation.signal, name="signal"),
    path("services/<int:pk>/scale", automation.scale, name="scale"),
    path("services/<int:pk>/logs", automation.logs, name="logs"),
    path("services/<int:pk>/rollback", api.rollback, name="rollback"),
    path("deployments/<int:pk>/", api.deployment_detail, name="deployment"),
]
