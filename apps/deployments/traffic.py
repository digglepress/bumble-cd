"""Opt-in HTTP routing. Backends come exclusively from verified applications."""

import hashlib
import json
from datetime import timedelta
from ipaddress import ip_network
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.conf import settings
from django.utils import timezone
from django.utils.crypto import salted_hmac

from orchestrator.errors import OrchestratorError
from orchestrator.spec import FileRef, Resources, ServiceSpec, UpdateConfig

from . import probes, readiness
from .models import Application, TrafficSettings
from .scheduling import network_name

PROXY_IMAGE = (
    "haproxy:3.2-alpine@sha256:b0277d2d1dd31051fc74fe5f81b3ed1c9df10046b43a5ec3cf7eb3ce1e7a7d62"
)


def proxy_name(pk):
    return f"{settings.OBJECT_PREFIX}-private-{pk}"


def issue(alias):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, alias)])
    now = timezone.now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(alias)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    return cert.public_bytes(pem).decode(), key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def ranges(allowed, denied):
    result = [ip_network(n) for n in (allowed or ["0.0.0.0/0", "::/0"])]
    for excluded in map(ip_network, denied):
        rest = []
        for block in result:
            if block.version != excluded.version or not block.overlaps(excluded):
                rest.append(block)
            elif excluded.subnet_of(block) and excluded != block:
                rest.extend(block.address_exclude(excluded))
        result = rest
    return [str(n) for n in result]


def middleware(g):
    # The managed Caddy edge appends the client address on the last hop.
    forwarded = {"ipStrategy": {"depth": 1}} if settings.CADDY_EDGE else {}
    if g["allow"] or g["deny"]:
        yield {"ipAllowList": {"sourceRange": ranges(g["allow"], g["deny"]), **forwarded}}
    if g["rate"]:
        rate = {"average": g["rate"], "burst": g["rate"], "period": "1s"}
        if forwarded:
            rate["sourceCriterion"] = forwarded
        yield {"rateLimit": rate}
    if g.get("auth"):
        yield {"basicAuth": {"users": [g["auth"]], "removeHeader": True}}
    if g["limit"]:
        yield {"buffering": {"maxRequestBodyBytes": g["limit"] * 1024}}
    if g["breaker"]:
        yield {"circuitBreaker": {"expression": "ResponseCodeRatio(500, 600, 0, 600) > 0.5"}}
    headers = {}
    if g["request"]:
        headers["customRequestHeaders"] = g["request"]
    if g["response"]:
        headers["customResponseHeaders"] = g["response"]
    if g["origins"]:
        headers.update(
            accessControlAllowOriginList=g["origins"],
            addVaryHeader=True,
            accessControlAllowHeaders=["Content-Type", "Authorization"],
            accessControlAllowMethods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
        )
    if headers:
        yield {"headers": headers}


def bind(labels, app, config):
    """Only names go in Swarm labels. Keep credentials out of inspection output."""
    if not config or not config.gateway:
        return
    g = config.gateway
    prefix = f"gateway-{app.pk}"
    for key, service in list(labels.items()):
        if not key.startswith("traefik.http.routers.") or not key.endswith(".service"):
            continue
        router = key.removesuffix(".service")
        route = router.split(".")[-1]
        labels[router + ".middlewares"] = prefix + "@file"
        if g["maintenance"] or g["mirror"]:
            labels["bumblecd.backend." + route] = service
            labels[key] = prefix + "-" + route + "@file"


def endpoints(engine, app):
    from .services import service_name

    runtime = getattr(app, "runtime", None)
    if (
        not runtime
        or runtime.stopped
        or not runtime.applied_id
        or runtime.applied.application_id != app.pk
        or runtime.applied.state != "submitted"
    ):
        return []
    live = engine.get_service(service_name(app))
    if (
        not live
        or not live.replicas_desired
        or live.name != service_name(app)
        or (
            live.image != runtime.applied.image
            and not live.image.startswith(runtime.applied.image + "@sha256:")
        )
        or live.labels.get("bumblecd.managed") != "true"
        or live.labels.get("bumblecd.app-id") != str(app.pk)
        or live.labels.get("bumblecd.deployment-id") != str(runtime.applied_id)
        or live.labels.get("bumblecd.environment-network") != network_name(app.scope)
    ):
        return []
    port = int(runtime.applied.spec["port"])
    checks = runtime.applied.spec.get("probes") or {}
    result = []
    for task in engine.service_tasks(live.id):
        if not task.is_running or task.desired_state != "running" or task.service_id != live.id:
            continue
        states = runtime.replicas.get(task.id, {})
        if any(states.get(k, {}).get("state") != "passed" for k in checks):
            continue
        if address := probes.task_address(task, network_name(app.scope)):
            result.append(f"{address}:{port}")
    return sorted(set(result))


def peers(app, pk):
    return (
        Application.objects.select_related("scope", "runtime__applied")
        .filter(pk=pk, scope_id=app.scope_id, database_engine="", template_key="")
        .exclude(pk=app.pk)
        .first()
    )


def gateway_file(engine, row, labels):
    g = row.gateway
    app = row.application
    prefix = f"gateway-{app.pk}"
    chain = {f"{prefix}-m{i}": item for i, item in enumerate(middleware(g))}
    if chain:
        chain[prefix] = {"chain": {"middlewares": list(chain)}}
    else:
        chain[prefix] = {"headers": {"contentTypeNosniff": True}}
    services = {}
    for key, backend in labels.items():
        if not key.startswith("bumblecd.backend."):
            continue
        service = prefix + "-" + key.removeprefix("bumblecd.backend.")
        if g["maintenance"]:
            servers = [{"url": f"http://{proxy_name(app.pk)}:8081"}]
            services[service] = {"loadBalancer": {"servers": servers}}
        elif g["mirror"]:
            target = peers(app, g["mirror"])
            addresses = endpoints(engine, target) if target else []
            mirror = prefix + "-shadow"
            services[mirror] = {
                "loadBalancer": {"servers": [{"url": "http://" + a} for a in addresses]}
            }
            services[service] = {
                "mirroring": {
                    "service": backend if backend.endswith("@file") else backend + "@swarm",
                    "mirrorBody": False,
                    "maxBodySize": 0,
                    "mirrors": [{"name": mirror, "percent": g["percent"]}] if addresses else [],
                }
            }
    return {"http": {"middlewares": chain, "services": services}}


def haproxy(row, primary, secondary):
    p = row.private
    lines = [
        "global",
        "    maxconn 512",
        "defaults",
        "    mode http",
        "    timeout connect 4s",
        "    timeout client 60s",
        "    timeout server 60s",
    ]
    if row.gateway.get("maintenance"):
        lines += [
            "listen maintenance",
            "    bind :8081",
            '    http-request return status 503 content-type text/html string "<h1>Maintenance</h1><p>Please try again shortly.</p>" hdr Retry-After 60',
        ]
    if p:
        lines += [
            "listen internal",
            "    bind :8443 ssl crt /run/secrets/tls.pem" if p["tls"] else "    bind :8080",
            "    balance roundrobin",
        ]
        if p["sticky"]:
            lines.append(
                "    cookie BUMBLECD_ROUTE insert indirect nocache httponly"
                + (" secure" if p["tls"] else "")
            )
        share = p["weight"]
        for key, addresses, weight in [("a", primary, 100 - share), ("b", secondary, share)]:
            for address in addresses:
                # Account for unequal replica counts. Swarm applications have at most 100 replicas.
                relative = weight / len(addresses)
                scale = max((100 - share) / max(len(primary), 1), share / max(len(secondary), 1))
                value = max(1, round(256 * relative / scale))
                name = key + hashlib.sha256(address.encode()).hexdigest()[:10]
                cookie = f" cookie {name}" if p["sticky"] else ""
                lines.append(
                    f"    server {name} {address} check inter 2s fall 2 rise 1 weight {value}{cookie}"
                )
    return "\n".join(lines) + "\n"


def sync_proxy(engine, row, running):
    app = row.application
    name = proxy_name(app.pk)
    current = engine.get_service(name)
    if current and current.labels.get("bumblecd.private-proxy") != str(app.pk):
        raise OrchestratorError("Unexpected private proxy ownership.")
    keep = []
    if running and (row.private or row.gateway.get("maintenance")):
        p = row.private
        alternate = peers(app, p["alternate"]) if p.get("alternate") else None
        config = haproxy(
            row,
            endpoints(engine, app) if p else [],
            endpoints(engine, alternate) if alternate else [],
        )
        files = {"haproxy.cfg": config}
        if p.get("tls"):
            files["tls.pem"] = row.certificate + row.private_key
        refs = []
        for key, data in files.items():
            secret = (
                f"bc-lb-{app.pk}-"
                + salted_hmac("private-proxy", data, algorithm="sha256").hexdigest()[:24]
            )
            keep.append(secret)
            exists = engine.has_secret(secret)
            if secret not in row.secrets:
                if exists:
                    raise OrchestratorError("Private proxy secret is not tracked by this service.")
                row.secrets = [*row.secrets, secret]
                row.save(update_fields=["secrets"])
            if not exists:
                engine.create_secret(
                    secret, data.encode(), labels={"bumblecd.private-proxy": str(app.pk)}
                )
            refs.append(FileRef(secret, target=key, uid="99", gid="99", mode=0o400))
        fingerprint = hashlib.sha256(
            json.dumps([PROXY_IMAGE, p, keep], sort_keys=True).encode()
        ).hexdigest()
        network = network_name(app.scope)
        spec = ServiceSpec(
            name=name,
            image=PROXY_IMAGE,
            command=("haproxy", "-W", "-db", "-f", "/run/secrets/haproxy.cfg"),
            user="99:99",
            networks=(network,),
            network_aliases={network: (p["alias"],)} if p else {},
            secrets=tuple(refs),
            resources=Resources(memory_mb=64, cpus=0.25),
            labels={
                "bumblecd.private-proxy": str(app.pk),
                "bumblecd.config": fingerprint,
                "traefik.enable": "false",
            },
            update_config=UpdateConfig(failure_action="pause", monitor_s=5),
        )
        if not current:
            engine.create_service(spec)
            return False
        if current.labels.get("bumblecd.config") != fingerprint:
            engine.update_service(current.id, spec)
            return False
        if (
            not current.is_converged
            or not current.replicas_running
            or current.update_state in ("updating", "paused")
        ):
            return False
    elif current:
        engine.remove_service(current.id)
    for secret in set(row.secrets) - set(keep):
        try:
            engine.remove_secret(secret)
        except OrchestratorError:
            continue
        row.secrets = [s for s in row.secrets if s != secret]
        row.save(update_fields=["secrets"])
    return True


def withdraw(engine, row):
    if settings.READINESS_DIR:
        (Path(settings.READINESS_DIR) / f"gateway-{row.application_id}.yml").unlink(missing_ok=True)
    if row.private or row.secrets or row.gateway.get("maintenance"):
        sync_proxy(engine, row, False)


def reconcile(engine, runtime, live):
    from .reconciliation import repair_labels
    from .services import make_spec, service_name

    app = runtime.application
    row = getattr(app, "traffic", None)
    if not row:
        return

    def status(text):
        if row.status != text:
            TrafficSettings.objects.filter(pk=row.pk, revision=row.revision).update(status=text)

    if runtime.stopped or not live or not live.replicas_desired or not app.scope.private_network:
        withdraw(engine, row)
        return status("Waiting for a running private service")
    if (
        not runtime.applied_id
        or not runtime.applied.image
        or live.name != service_name(app)
        or runtime.applied.application_id != app.pk
        or runtime.applied.state != "submitted"
        or (
            live.image != runtime.applied.image
            and not live.image.startswith(runtime.applied.image + "@sha256:")
        )
        or live.labels.get("bumblecd.app-id") != str(app.pk)
        or live.labels.get("bumblecd.managed") != "true"
        or live.labels.get("bumblecd.deployment-id") != str(runtime.applied_id)
        or live.labels.get("bumblecd.environment-network") != network_name(app.scope)
        or live.update_state in {"updating", "rollback_started", "paused", "rollback_paused"}
    ):
        return status("Waiting for a verified deployment")
    desired = make_spec(runtime.applied, runtime.applied.image)
    labels = repair_labels(live, desired)
    path = Path(settings.READINESS_DIR) / f"gateway-{app.pk}.yml"
    if row.gateway:
        if not settings.READINESS_DIR or not engine.readiness_available():
            if row.private or row.secrets:
                sync_proxy(engine, row, True)
            return status("Gateway requires the Traefik file provider")
        readiness.write_route(path, json.dumps(gateway_file(engine, row, labels), sort_keys=True))

    # Apply only gateway-owned fields, retaining replica counts, operator labels,
    # placement and all other live settings, even on monitor-only services.
    def managed(key):
        return key.startswith("bumblecd.backend.") or (
            key.startswith("traefik.http.routers.") and key.endswith((".middlewares", ".service"))
        )

    changes = {
        k
        for k in labels.keys() | live.labels.keys()
        if managed(k) and labels.get(k) != live.labels.get(k)
    }
    if changes:
        patched = {k: v for k, v in live.labels.items() if k not in changes}
        patched.update({k: labels[k] for k in changes if k in labels})
        engine.repair_service(
            live, replicas=live.replicas_desired, labels=patched, limits=live.limits
        )
    if settings.READINESS_DIR and not row.gateway:
        path.unlink(missing_ok=True)
    if (row.private or row.secrets or row.gateway.get("maintenance")) and not sync_proxy(
        engine, row, True
    ):
        status("Waiting for private proxy convergence")
    elif row.gateway and not labels.get("bumblecd.domains"):
        status("Waiting for a deployed domain")
    else:
        status("Configured" if row.private or row.gateway else "Disabled")
    return bool(changes)
