"""Session-only Stack library and immutable definition history."""

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.urls import path
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response

from apps.core import audit
from apps.core.access import has_permission
from apps.deployments.database_templates import DATABASE_TEMPLATES
from apps.deployments.models import Application, Environment, SourceConnection, Stack, StackVersion
from apps.deployments.resources.access import available, visible
from apps.deployments.resources.catalog import TEMPLATES
from apps.deployments.resources.install import nodes
from apps.deployments.ui_api import SessionView

from .access import accessible, check_source, get_stack, permissions, require
from .definitions import capture, customize
from .runs import Apply, Conflict, Instances, Plan, Run


class Changes(serializers.Serializer):
    name = serializers.CharField(max_length=100, required=False)
    description = serializers.CharField(max_length=500, allow_blank=True, required=False)
    notes = serializers.CharField(max_length=500, allow_blank=True, default="")
    members = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=2**63 - 1), required=False
    )
    revision = serializers.IntegerField(min_value=1, required=False)
    source = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    duplicate = serializers.IntegerField(min_value=1, max_value=2**63 - 1, required=False)
    restore = serializers.IntegerField(min_value=1, max_value=2147483647, required=False)


def members():
    return get_user_model().objects.filter(is_active=True, is_staff=True).order_by("username")


def roster(user):
    if not has_permission(user, "stacks.manage_access"):
        return {}
    return {"people": list(members().values("id", "username"))}


def connections(user, kind):
    if kind not in ("registry", "git") or not has_permission(user, "integrations.view"):
        return []
    return list(
        SourceConnection.objects.filter(Q(oauth_provider="") | ~Q(credential="")).values(
            "id", "kind", "name", "host", "oauth_provider"
        )
    )


def list_stacks(user):
    owned = visible(user, Application.objects.all())
    rows = accessible(user).annotate(
        total=Count(
            "versions__runs__instances", filter=Q(versions__runs__instances__service__in=owned)
        )
    )
    return [
        dict(
            id=s.pk,
            name=s.name,
            description=s.description,
            kind=s.kind,
            version=s.revision,
            creator=s.creator.username if s.creator else "Former member",
            updated=s.updated_at,
            count=s.total if has_permission(user, "services.view") else 0,
        )
        for s in rows.order_by("-updated_at")
    ]


def describe(user, stack):
    result = dict(
        id=stack.pk,
        name=stack.name,
        description=stack.description,
        kind=stack.kind,
        version=stack.revision,
        connections=connections(user, stack.kind),
        versions=[
            dict(
                number=v.number,
                notes=v.notes,
                created=v.created_at,
                author=v.author.username if v.author else "Former member",
                definition={key: value for key, value in v.definition.items() if key != "probes"},
            )
            for v in stack.versions.select_related("author").all()
        ],
        **roster(user),
    )
    if "people" in result:
        result["members"] = list(stack.members.values_list("pk", flat=True))
    return result


def save_version(request, stack=None, source_id=None):
    user = request.user
    require(user, "stacks.view")
    form = Changes(data=request.data)
    if not form.is_valid():
        raise ValidationError("Check the stack name, description, members and version notes.")
    attrs = form.validated_data
    if "members" in attrs:
        require(user, "stacks.manage_access")
        ids = set(attrs["members"])
        if members().filter(pk__in=ids).count() != len(ids):
            raise ValidationError("Select active team members.")
    if stack:
        if attrs.get("revision") != stack.revision:
            raise Conflict("This stack changed. Reload before editing.")
        if "restore" in attrs:
            definition = get_object_or_404(stack.versions, number=attrs["restore"]).definition
        else:
            definition = customize(stack.versions.first().definition, request.data)
    else:
        require(user, "stacks.create")
        if not attrs.get("name"):
            raise ValidationError("Enter a stack name.")
        if "duplicate" in attrs and source_id is None:
            other = get_stack(user, attrs["duplicate"])
            definition = customize(other.versions.first().definition, request.data)
            source = other.source
        else:
            source = get_object_or_404(Application, pk=source_id or attrs.get("source"))
            check_source(user, source)
            definition = customize(capture(source), request.data, source)
        stack = Stack(creator=user, source=source, kind=definition["kind"])
    try:
        with transaction.atomic():
            creating = stack.pk is None
            if not creating:
                current = Stack.objects.select_for_update().get(pk=stack.pk)
                if current.revision != stack.revision:
                    raise Conflict
                stack.revision += 1
            stack.name = attrs.get("name", stack.name)
            stack.description = attrs.get("description", stack.description)
            stack.save()
            if "members" in attrs:
                stack.members.set(ids)
            if creating:
                stack.members.add(user)
            StackVersion.objects.create(
                stack=stack,
                number=stack.revision,
                definition=definition,
                author=user,
                notes=attrs["notes"],
            )
            audit.record(
                request,
                "stack.create" if creating else "stack.change",
                target=stack,
                detail={"version": stack.revision, "restore": attrs.get("restore")},
            )
            if "members" in attrs:
                audit.record(request, "stack.access", target=stack, detail={"members": sorted(ids)})
    except IntegrityError as exc:
        raise Conflict("Name or revision already in use. Refresh the library.") from exc
    return Response({"id": stack.pk, "version": stack.revision}, status=201)


class Library(SessionView):
    def get(self, request):
        return Response(
            dict(stacks=list_stacks(request.user), permissions=permissions(request.user))
        )

    def post(self, request):
        return save_version(request)


class FromService(SessionView):
    def get(self, request, pk):
        source = get_object_or_404(Application, pk=pk)
        check_source(request.user, source)
        definition = capture(source)
        return Response(
            dict(
                name=source.slug,
                definition={key: value for key, value in definition.items() if key != "probes"},
                connections=connections(request.user, definition["kind"]),
                **roster(request.user),
            )
        )

    def post(self, request, pk):
        return save_version(request, source_id=pk)


class Detail(SessionView):
    def get(self, request, pk):
        return Response(describe(request.user, get_stack(request.user, pk)))

    def patch(self, request, pk):
        if isinstance(request.data, dict) and set(request.data) == {"members"}:
            stack = get_stack(request.user, pk, "manage_access")
            form = Changes(data=request.data)
            form.is_valid(raise_exception=True)
            ids = set(form.validated_data["members"])
            if members().filter(pk__in=ids).count() != len(ids):
                raise ValidationError("Select active team members.")
            with transaction.atomic():
                stack.members.set(ids)
                audit.record(request, "stack.access", target=stack, detail={"members": sorted(ids)})
            return Response({"id": stack.pk, "version": stack.revision})
        return save_version(request, get_stack(request.user, pk, "change"))

    def delete(self, request, pk):
        stack = get_stack(request.user, pk, "delete")
        with transaction.atomic():
            audit.record(request, "stack.delete", target=stack)
            stack.delete()
        return Response({"deleted": True})


class Versions(SessionView):
    def get(self, request, pk):
        return Response(
            {"versions": describe(request.user, get_stack(request.user, pk))["versions"]}
        )

    def post(self, request, pk):
        return save_version(request, get_stack(request.user, pk, "change"))


class Options(SessionView):
    def get(self, request, pk):
        user = request.user
        stack = get_stack(user, pk, "use")
        require(user, "projects.view", "services.view")
        template = TEMPLATES.get(stack.kind)
        dependencies = []
        if template and template.databases and has_permission(user, "databases.view"):
            deps = available(
                user, Application.objects.filter(database_engine__in=template.databases)
            )
            dependencies = list(deps.values("id", "slug", "scope_id", "database_engine"))
        if not template:
            require(user, "integrations.view")
        return Response(
            dict(
                environments=[
                    dict(id=e.pk, name=e.name, project=e.project.name, project_id=e.project_id)
                    for e in Environment.objects.select_related("project").order_by(
                        "project__name", "name"
                    )
                ],
                connections=connections(user, stack.kind),
                dependencies=dependencies,
                nodes=[dict(id=n.id, name=n.hostname) for n in nodes()] if template else [],
                databases=list(template.databases) if template else [],
                database=bool(template and stack.kind in DATABASE_TEMPLATES),
                canDeploy=has_permission(user, "services.add_deployment"),
            )
        )


urlpatterns = [
    path("stacks/", Library.as_view()),
    path("services/<int:pk>/stacks/", FromService.as_view()),
    path("stacks/<int:pk>/", Detail.as_view()),
    path("stacks/<int:pk>/versions/", Versions.as_view()),
    path("stacks/<int:pk>/options/", Options.as_view()),
    path("stacks/<int:pk>/plan/", Plan.as_view()),
    path("stacks/<int:pk>/apply/", Apply.as_view()),
    path("stacks/<int:pk>/instances/", Instances.as_view()),
    path("stack-runs/<int:pk>/", Run.as_view()),
]
