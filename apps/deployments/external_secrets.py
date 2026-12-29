"""Pull selected secrets from operator-configured sources. No provider values enter task arguments."""

import json
from pathlib import Path
from urllib.parse import quote, urlsplit

import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from huey import crontab

from apps.core import audit
from apps.core.locks import LockBusy, operation_lock
from config.huey import huey

from . import shared
from .models import Application, SharedSetting
from .scheduling import PolicyError


def encoded(path):
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise PolicyError("Invalid provider path.")
    return "/".join(quote(part, safe="") for part in parts)


def extract(source, fields, key):
    if not source.get("expiry_field"):
        return fields[key]
    expiry = parse_datetime(fields[source["expiry_field"]])
    if not expiry or timezone.is_naive(expiry):
        raise PolicyError("Use a timestamp with a timezone for the expiration field.")
    return fields[key], expiry


def read_source(source):
    provider = source["provider"]
    if provider == "aws":
        import boto3
        from botocore.config import Config

        config = Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 1})
        with boto3.client("secretsmanager", region_name=source["region"], config=config) as client:
            result = client.get_secret_value(SecretId=source["secret_id"])["SecretString"]
        return extract(source, json.loads(result), source["field"]) if source.get("field") else result

    base = source["url"].rstrip("/")
    parts = urlsplit(base)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.path
            or parts.query or parts.fragment or "\\" in base):
        raise PolicyError("Provide the provider HTTPS origin.")
    token = Path(source["token_file"]).read_text(encoding="utf-8").strip()
    if not token:
        raise PolicyError("Missing provider token.")
    if provider == "vault":
        path = f"/v1/{encoded(source['mount'])}/data/{encoded(source['path'])}"
        headers = {"X-Vault-Token": token}
        params = {}
    elif provider == "infisical":
        path = "/api/v4/secrets/" + encoded(source["key"])
        headers = {"Authorization": "Bearer " + token}
        params = {
            "projectId": source["project_id"], "environment": source["environment"],
            "secretPath": source.get("path", "/"), "type": "shared", "viewSecretValue": "true",
            "includeImports": "false", "expandSecretReferences": "false",
        }
    else:
        raise PolicyError("Unknown secret source.")
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(base + path, headers=headers, params=params, allow_redirects=False,
                               verify=source.get("ca_file") or True, timeout=(4, 8))
        if response.status_code != 200:
            raise PolicyError("Provider did not return a secret.")
        data = response.json()
    if provider == "vault":
        return extract(source, data["data"]["data"], source["field"])
    secret = data["secret"]
    if secret.get("secretValueHidden") is not False:
        raise PolicyError("Provider masked the secret.")
    return extract(source, secret, "secretValue")


def synchronize(pk):
    config = settings.SECRET_SOURCES[str(pk)]
    with operation_lock(f"secret-source-{pk}"):
        item = SharedSetting.objects.get(
            pk=pk, secret=True, name=config["name"], scope=config["scope"]
        )
        previous = item.versions.latest("pk")
        result = read_source(config)
        expires = None
        if config.get("expiry_field"):
            if not isinstance(result, tuple):
                raise PolicyError("Choose a structured secret containing an expiration timestamp.")
            value, expires = result
        else:
            value = result
        if value == previous.value:
            if expires and expires != previous.expires_at:
                item.versions.filter(pk=previous.pk).update(expires_at=expires)
            return False
        if expires and expires <= timezone.now():
            raise PolicyError("Refusing to rotate to an expired value.")
        with transaction.atomic():
            locked = SharedSetting.objects.select_for_update().get(
                pk=pk, secret=True, name=config["name"], scope=config["scope"]
            )
            shared.change(dict(action="rotate", id=pk, version=previous.pk, value=value))
            if expires:
                current = locked.versions.latest("pk")
                current.expires_at = expires
                current.save(update_fields=["expires_at"])
            queued = 0
            if config.get("deploy") is True:
                from .queueing import create_deployment
                from .stacks.runs import enqueue

                for service in Application.objects.filter(
                    bindings__setting=locked, runtime__stopped=False, runtime__applied__isnull=False,
                ).distinct():
                    job = create_deployment(service, "deploy")
                    transaction.on_commit(lambda job=job: enqueue(job))
                    queued += 1
            audit.record(None, "secret.synchronized", target=locked, detail={"deployments": queued})
            return True


def refresh(pk):
    try:
        return "rotated" if synchronize(pk) else "unchanged"
    except LockBusy:
        return "busy"
    except Exception:
        # Provider errors may contain credentials, paths or secret content.
        audit.record(None, "secret.sync_failed", detail={"setting_id": pk})
        return "failed"


@huey.task()
def refresh_task(pk):
    return refresh(pk)


@huey.periodic_task(crontab(minute="*/15"))
def schedule_refresh():
    for key, config in settings.SECRET_SOURCES.items():
        if key.isdecimal() and config.get("automatic") is True:
            refresh_task(int(key))
