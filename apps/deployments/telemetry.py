"""Owner-only views of the applied graph and optional operator-managed telemetry."""

import json
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.db.models import Count, OuterRef, Q, Subquery

from .models import Application, ResourceSample
from .scheduling import PolicyError, network_name


def topology(scope):
    latest = ResourceSample.objects.filter(application_id=OuterRef("id")).order_by("-collected_at")
    apps = Application.objects.filter(scope_id=scope).select_related("runtime__applied").annotate(
        failures=Count("incidents", filter=Q(incidents__resolved_at=None)),
        stats=Subquery(latest.values("data")[:1]), sampled=Subquery(latest.values("collected_at")[:1]),
    ).select_related("scope").prefetch_related(
        "domains", "storage", "scope__network_links__network", "network_links__network"
    ).order_by("slug")
    for app in apps:
        runtime = getattr(app, "runtime", None)
        spec = runtime.applied.spec if runtime and runtime.applied else {}
        links = {item["service"] for item in spec.get("workload", {}).get("dependencies", [])}
        if app.database_dependency_id:
            links.add(app.database_dependency_id)
        metrics = app.stats or {}
        replicas = metrics.get("replicas", {})
        networks = {network_name(app.scope)}
        if app.scope.private_network:
            for entity in (app.scope, app):
                networks.update(link.network.docker_name for link in entity.network_links.all())
        volumes = [dict(name=v.name, node=v.node, state=v.state) for v in app.storage.all()]

        def total(key, replicas=replicas):
            if replicas and all(key in r for r in replicas.values()):
                return round(sum(r[key] for r in replicas.values()), 1)
            return None

        yield dict(id=app.pk, name=app.slug, links=sorted(links), domains=[d.hostname for d in app.domains.all()],
                   health=("stopped" if runtime.stopped else runtime.state) if runtime else "undeployed",
                   failures=app.failures, sampled=app.sampled, cpu=total("cpu"), memory=total("memory"),
                   replicas=len(replicas) if app.stats else None, desired=metrics.get("desired"),
                   requests=metrics.get("requests"), networks=sorted(networks), volumes=volumes,
                   nodes=sorted({v["node"] for v in volumes} | ({app.database_node_id} if app.database_node_id else set())))


def read(source, path, params):
    config = settings.TELEMETRY.get(source, {})
    base = config.get("url", "").rstrip("/")
    parts = urlsplit(base)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.path
            or parts.query or parts.fragment or "\\" in base):
        raise PolicyError("Configure a trusted HTTPS telemetry origin.")
    headers = {"Accept": "application/json"}
    try:
        if config.get("token_file"):
            headers["Authorization"] = "Bearer " + Path(config["token_file"]).read_text().strip()
        with requests.Session() as session:
            session.trust_env = False
            with session.get(base + path, headers=headers, params=params, verify=config.get("ca_file") or True,
                             stream=True, allow_redirects=False, timeout=(4, 10)) as response:
                if response.status_code != 200:
                    raise PolicyError("Telemetry provider did not return data.")
                payload = bytearray()
                for chunk in response.iter_content(65536):
                    payload.extend(chunk)
                    if len(payload) > 4194304:
                        raise PolicyError("Telemetry result is too large. Narrow the time range.")
                return json.loads(payload)
    except (OSError, ValueError, RecursionError) as exc:
        raise PolicyError("Telemetry request failed. Check the configured provider.") from exc


def trace(trace_id):
    if not re.fullmatch("[0-9a-fA-F]{32}", trace_id):
        raise PolicyError("Use a 32-character hexadecimal trace ID.")
    data = read("tempo", "/api/traces/" + trace_id, {})
    rows = []
    for batch in data.get("resourceSpans", data.get("batches", [])):
        service = next((a["value"].get("stringValue", "") for a in batch["resource"].get("attributes", [])
                        if a["key"] == "service.name"), "Unknown")
        for group in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
            for span in group["spans"]:
                start = int(span["startTimeUnixNano"])
                rows.append(dict(name=str(service)[:80] + " · " + str(span["name"])[:180], id=span["spanId"],
                                 parent=span.get("parentSpanId", ""), start=start,
                                 duration=round((int(span["endTimeUnixNano"]) - start) / 1e6, 3)))
    if not rows:
        raise PolicyError("No spans found for this trace.")
    rows.sort(key=lambda s: s["start"])
    origin = rows[0]["start"]
    for row in rows:
        row["start"] = round((row["start"] - origin) / 1e6, 3)
    return rows[:500]


def logs(data):
    minutes = int(data["minutes"])
    query = data["query"].strip()
    if not query or len(query) > 128 or minutes not in (5, 15, 60, 1440):
        raise PolicyError("Enter a short text filter and choose a time range.")
    end = time.time_ns()
    selector = settings.TELEMETRY["loki"]["selector"]
    result = read("loki", "/loki/api/v1/query_range", dict(
        query=selector + " |= " + json.dumps(query, ensure_ascii=False), limit=100, direction="backward",
        start=end - minutes * 60 * 10**9, end=end,
    ))
    return [dict(name=str(row["stream"].get("service_name", "Log stream"))[:100],
                 text="\n".join(str(line[1])[:2048] for line in row["values"])[:32000])
            for row in result["data"]["result"][:100]]
