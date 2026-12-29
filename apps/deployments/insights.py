"""Owner-only diagnostics, with bounded reads and explicit incident lifecycles."""

import json
from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.core.orchestration import get_orchestrator
from orchestrator.errors import OrchestratorError

from .live_logs import runtime_tail
from .models import Application, ClusterEvent, Environment, Incident, SavedLogSearch
from .scheduling import PolicyError
from .services import owned_service


def track(runtime, now):
    rows = Incident.objects.filter(application_id=runtime.application_id, resolved_at=None)
    if runtime.state == "healthy":
        rows.filter(code__startswith="service.").update(resolved_at=now, updated_at=now)
        return
    row, created = Incident.objects.get_or_create(
        application_id=runtime.application_id, code="service." + runtime.state,
        resolved_at=None, defaults={"message": runtime.message},
    )
    if not created:
        rows.filter(pk=row.pk).update(
            message=runtime.message, updated_at=now, occurrences=F("occurrences") + 1,
        )


def acknowledge(pk):
    now = timezone.now()
    if not Incident.objects.filter(pk=pk, resolved_at=None, acknowledged_at=None).update(
        acknowledged_at=now, updated_at=now
    ):
        raise PolicyError("This incident has already been acknowledged or resolved.")
    return "Incident acknowledged. It will close when the condition clears."


def matching_lines(text, query, minutes, severity):
    since = timezone.now() - timedelta(minutes=minutes)
    for line in text.splitlines():
        if query not in line.casefold():
            continue
        stamp, _, entry = line.partition(" ")
        if minutes:
            try:
                at = parse_datetime(stamp)
            except ValueError:
                continue
            if at is None or timezone.is_naive(at) or at < since:
                continue
        if severity:
            try:
                record = json.loads(line if line.startswith("{") else entry)
            except (ValueError, RecursionError):
                continue
            if not isinstance(record, dict):
                continue
            level = str(record.get("level") or record.get("severity", "")).lower()
            if level != severity and not (level == "warn" and severity == "warning"):
                continue
        yield line


def filters(data):
    query = str(data.get("query", "")).strip()
    minutes = int(data.get("minutes", 0))
    severity = data.get("severity", "")
    if len(query) > 128 or minutes not in (0, 5, 15, 60, 1440) or severity not in (
        "", "info", "debug", "warning", "error", "critical"
    ):
        raise PolicyError("Check the search filters.")
    return dict(query=query, minutes=minutes, severity=severity)


@transaction.atomic
def save_search(user, data):
    rows = SavedLogSearch.objects.filter(owner=user)
    if data["action"] == "remove":
        get_object_or_404(rows, pk=int(data["id"])).delete()
        return "Search removed."
    name = data.get("name", "").strip()
    if data["action"] != "save" or not 1 <= len(name) <= 60:
        raise PolicyError("Choose a search name of up to 60 characters.")
    if rows.count() >= 30:
        raise PolicyError("Remove a saved search before adding another. You can save up to 30.")
    scope = get_object_or_404(Environment, pk=int(data["scope"])) if data.get("scope") else None
    SavedLogSearch.objects.create(owner=user, name=name, scope=scope, filters=filters(data))
    return "Search saved."


def searches(user):
    return [
        dict(id=row.pk, name=row.name, scope=row.scope_id, **row.filters)
        for row in SavedLogSearch.objects.filter(owner=user).order_by("name")
    ]


def search(data):
    """A bounded live tail across services. Do not persist log contents."""
    apps = Application.objects.select_related("scope__project").order_by("pk")
    if data.get("scope"):
        apps = apps.filter(scope_id=int(data["scope"]))
    if data.get("service"):
        apps = apps.filter(pk=int(data["service"]))
    options = filters(data)
    options["query"] = options["query"].casefold()
    apps = list(apps.filter(pk__gt=int(data.get("after", 0)))[:6])
    engine = get_orchestrator()
    lines = []
    for app in apps[:5]:
        label = f"{app.scope.project.name} / {app.scope.name} / {app.slug}"
        try:
            live = owned_service(engine, app)
            if not live:
                lines.append(dict(name=label, text="No active service."))
                continue
            text = runtime_tail(engine, live.id, app)
            matches = list(matching_lines(text, **options))
            lines.append(dict(name=label, text="\n".join(matches[-100:])[-32000:]))
        except OrchestratorError:
            lines.append(dict(name=label, text="Logs unavailable."))
    return dict(lines=lines, after=apps[4].pk if len(apps) > 5 else None)


def incidents():
    return list(Incident.objects.order_by(F("resolved_at").desc(nulls_first=True), "-updated_at").values(
        "id", "application_id", "application__slug", "code", "message", "occurrences",
        "created_at", "updated_at", "acknowledged_at", "resolved_at",
    )[:100])


def timeline(pk):
    row = Incident.objects.get(pk=pk)
    events = ClusterEvent.objects.filter(application_id=row.application_id, created_at__gte=row.created_at)
    if row.resolved_at:
        events = events.filter(created_at__lte=row.resolved_at)
    return list(events.values("created_at", "code", "message")[:50])
