"""Scheduled service-level objectives, log thresholds and secret-age alerts."""

import logging
import re
from datetime import timedelta

import requests
from django.conf import settings
from django.core.mail import send_mail
from django.db.models import F
from django.utils import timezone
from huey import crontab

from apps.core.locks import LockBusy, operation_lock
from apps.core.orchestration import get_orchestrator
from config.huey import huey

from .insights import matching_lines
from .live_logs import runtime_tail
from .models import Application, ClusterEvent, Incident
from .services import owned_service

logger = logging.getLogger(__name__)


def evaluate(app, rule, now):
    metric = rule["metric"]
    if metric in ("secret_age_days", "secret_days_left"):
        setting = app.bindings.filter(setting_id=rule["setting"], setting__secret=True).first()
        if not setting:
            return None
        current = setting.setting.versions.latest("pk")
        if metric == "secret_days_left":
            return (current.expires_at - now).total_seconds() / 86400 if current.expires_at else None
        return (now - current.created_at).total_seconds() / 86400
    minutes = int(rule.get("minutes", 5))
    if not 1 <= minutes <= 360:
        raise ValueError
    if metric == "logs":
        engine = get_orchestrator()
        live = owned_service(engine, app)
        if not live:
            return None
        query = rule["contains"].strip().casefold()
        if not query:
            raise ValueError
        return sum(1 for _ in matching_lines(runtime_tail(engine, live.id, app), query, minutes, ""))
    if metric == "unexpected_processes":
        from .terminal import run_terminal, select_tasks

        allowed = rule["allow"]
        if not isinstance(allowed, list) or not allowed or not all(isinstance(x, str) for x in allowed):
            raise ValueError
        engine = get_orchestrator()
        tasks = select_tasks(engine, app)
        if not tasks or len(tasks) > 25:
            return None
        count = 0
        for task in tasks:
            result = run_terminal(engine, app, task.id, 'for f in /proc/[0-9]*/comm; do read -r p < "$f" && echo "$p"; done',
                                  probe_timeout=4)
            if result["exit_code"] or result["truncated"]:
                return None
            count += sum(p not in allowed for p in result["output"].splitlines())
        return count
    if metric not in ("latency", "errors", "requests"):
        raise ValueError
    rows = app.samples.filter(collected_at__gte=now - timedelta(minutes=minutes)).order_by("-collected_at")
    points = list(rows.values_list("collected_at", "data")[:500])
    if not points or points[0][0] < now - timedelta(minutes=2):
        return None
    # Weight successive rates by sample duration. Skip unavailable readings.
    total = weight = 0
    for (at, data), (before, _) in zip(points, points[1:], strict=False):
        if data.get(metric) is None:
            continue
        seconds = (at - before).total_seconds()
        if not 0 < seconds <= 120:
            continue
        factor = seconds * (1 if metric == "requests" else data.get("requests", 0))
        weight += factor
        total += data[metric] * factor
    return total / weight if weight else None


def deliver(channel, text):
    if "email" in channel:
        if not send_mail("BumbleCD incident", text, settings.DEFAULT_FROM_EMAIL, [channel["email"]]):
            raise ValueError
        return
    url = channel["url"]
    if not url.startswith("https://"):
        raise ValueError
    if channel.get("type") == "discord":
        body = {"content": text, "allowed_mentions": {"parse": []}}
    elif channel.get("type") == "telegram":
        body = {"chat_id": channel["chat_id"], "text": text}
    else:
        body = {"text": text}
    with requests.Session() as session:
        session.trust_env = False
        with session.post(url, json=body, allow_redirects=False, timeout=(4, 6), stream=True) as response:
            if not 200 <= response.status_code < 300:
                raise ValueError


def check(name, rule, now):
    app = Application.objects.get(pk=rule["service"])
    code = "rule." + name
    rows = Incident.objects.filter(application=app, code=code, resolved_at=None)
    value = evaluate(app, rule, now)
    if value is None:
        return
    expiry = rule["metric"] == "secret_days_left"
    threshold = float(rule["below" if expiry else "above"])
    if (value >= threshold if expiry else value <= threshold):
        if rows.update(resolved_at=now, updated_at=now):
            ClusterEvent.objects.create(application=app, code=code, message="Threshold recovered.")
        return
    message = f"{rule['metric']} {value:.3g} {'below' if expiry else 'exceeded'} {threshold:g}."
    row, created = rows.get_or_create(defaults={"message": message}, application=app, code=code, resolved_at=None)
    if created:
        ClusterEvent.objects.create(application=app, code=code, level="warning", message=message)
    else:
        rows.update(occurrences=F("occurrences") + 1, updated_at=now, message=message)
    hours = rule.get("mute_hours_utc", [])
    if row.acknowledged_at or now.hour in hours:
        return
    for index, channel in enumerate(rule.get("notify", [])):
        delay = int(channel.get("after_minutes", 0))
        if delay > 0 and now < row.created_at + timedelta(minutes=delay):
            continue
        event = f"alert.sent.{row.pk}.{index}"
        if app.events.filter(code=event).exists():
            continue
        try:
            deliver(channel, f"BumbleCD #{row.pk} · {app.slug} · {name} · {message}")
        except Exception:
            logger.warning("Unable to notify channel %s for incident %s", index, row.pk)
        else:
            app.events.create(code=event, message=f"Notified channel {index + 1}.")


@huey.periodic_task(crontab(minute="*"))
def evaluate_rules():
    for name, rule in settings.ALERT_RULES.items():
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", name):
            continue
        try:
            with operation_lock("alert-" + name):
                check(name, rule, timezone.now())
        except LockBusy:
            continue
        except Exception:
            logger.warning("Could not evaluate incident rule %s", name)
