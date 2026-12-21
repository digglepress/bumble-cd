"""Stack membership augments role and per-member permissions."""

from django.shortcuts import get_object_or_404
from rest_framework.exceptions import PermissionDenied

from apps.core.access import has_permission, is_owner
from apps.deployments.models import Stack
from apps.deployments.resources.access import visible

from .definitions import ENV, HEALTH, VOLUMES

ACTIONS = ("view", "create", "change", "delete", "use", "manage_access")


def permissions(user):
    return [a for a in ACTIONS if has_permission(user, "stacks." + a)]


def require(user, *codes):
    if not (user.is_staff or is_owner(user)) or not all(has_permission(user, c) for c in codes):
        raise PermissionDenied


def accessible(user):
    require(user, "stacks.view")
    stacks = Stack.objects.select_related("creator")
    return stacks if is_owner(user) else stacks.filter(members=user)


def get_stack(user, pk, action="view"):
    require(user, "stacks." + action)
    return get_object_or_404(accessible(user), pk=pk)


def check_source(user, app):
    require(user, "stacks.view", "stacks.create", "services.view", "services.change_configuration")
    if not visible(user, type(app).objects.filter(pk=app.pk)).exists():
        raise PermissionDenied
    if app.engine:
        require(user, "resources.credentials")
    else:
        require(user, "integrations.view")
    if app.database_engine:
        require(user, "databases.view")


def check_use(user, definition, deploy):
    require(user, "stacks.view", "stacks.use", "services.view", "projects.view")
    from apps.deployments.database_templates import DATABASE_TEMPLATES

    kind = definition["kind"]
    if kind in ("registry", "git"):
        require(user, "services.change_configuration", "integrations.view")
    elif kind in DATABASE_TEMPLATES:
        require(user, "databases.create", "databases.view")
    else:
        require(user, "resources.install")
    if any(f["section"] == ENV for f in definition["fields"]):
        require(user, "services.add_environment_variable")
    if definition["volumes"] and VOLUMES in definition["sections"]:
        require(user, "services.add_volume")
    if definition.get("probes") or HEALTH in definition["sections"] and any(
        f["key"] == "healthcheck" and f["default"] for f in definition["fields"]
    ):
        require(user, "services.change_healthcheck")
    if deploy:
        require(user, "services.add_deployment")
