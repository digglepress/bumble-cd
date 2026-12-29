"""Owner operations on preconfigured peer installations, using their v1 service scopes."""

import re
from pathlib import Path
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core import signing
from django.core.exceptions import PermissionDenied

from apps.core.access import has_permission, is_owner

from .scheduling import PolicyError

SALT = "bumblecd.remote.review"


def targets():
    return {
        name: config for name, config in settings.SWARM_TARGETS.items()
        if re.fullmatch("[a-z][a-z0-9-]{0,39}", name) and isinstance(config, dict)
    }


def destination(name):
    config = targets().get(name, {})
    url = config.get("url", "")
    parts = urlsplit(url)
    if (not parts.hostname or parts.scheme != "https" or parts.username is not None or parts.query
            or parts.fragment or parts.path not in ("", "/") or "\\" in url or not config.get("token_file")):
        raise PolicyError("Check the remote dashboard HTTPS origin and token file.")
    return config, url.rstrip("/")


def call(config, url, path, *, deploy=False):
    try:
        token = Path(config["token_file"]).read_text(encoding="utf-8").strip()
        if not token:
            raise PolicyError("The remote token file is empty.")
        with requests.Session() as session:
            session.trust_env = False
            response = session.request(
                "POST" if deploy else "GET", url + "/api/v1/" + path, timeout=(4, 12),
                headers={"Authorization": "Bearer " + token}, allow_redirects=False,
                verify=config.get("ca_file") or True,
            )
            if response.status_code != (202 if deploy else 200):
                raise PolicyError(f"Remote dashboard returned HTTP {response.status_code}. Check the target and token scopes.")
            result = response.json()
            if not isinstance(result, dict):
                raise PolicyError("Unexpected remote response.")
            return result
    except (OSError, ValueError, requests.RequestException) as exc:
        if isinstance(exc, PolicyError):
            raise
        raise PolicyError("Remote request failed. Check deployment status before retrying.") from exc


def fields(service):
    job = service["latest_deployment"]
    return dict(
        id=int(service["id"]), project=service["project"], environment=service["environment"],
        slug=service["slug"], replicas=int(service["replicas"]), image=service["image"],
        latest=job["id"] if job else None, state=job["state"] if job else "undeployed",
    )


def allowed(user, name, deploy=False):
    if is_owner(user):
        return True
    config = targets().get(name, {})
    role = config.get("members", {}).get(str(user.pk))
    return (role in ("view", "deploy") and has_permission(user, "projects.view")
            and (not deploy or (role == "deploy" and has_permission(user, "services.add_deployment"))))


def inspect(name, after, user):
    if not allowed(user, name):
        raise PermissionDenied
    config, url = destination(name)
    cursor = int(after)
    if not 0 <= cursor < 2**63:
        raise PolicyError("Invalid remote cursor.")
    response = call(config, url, f"services/?after={cursor}")
    services = []
    for raw in response["services"][:200]:
        row = fields(raw)
        if config.get("deploy") is True and allowed(user, name, deploy=True):
            row["review"] = signing.dumps([name, url, row.copy(), user.pk], salt=SALT)
        services.append(row)
    return dict(services=services, after=response.get("after"))


def deploy(review, user):
    try:
        name, url, previous, actor = signing.loads(review, salt=SALT, max_age=300)
    except (signing.BadSignature, ValueError) as exc:
        raise PolicyError("Refresh the remote service list before deploying.") from exc
    if user.pk != actor or not allowed(user, name, deploy=True):
        raise PermissionDenied
    config, current = destination(name)
    if url != current or config.get("deploy") is not True:
        raise PolicyError("Remote deployment is disabled or the target changed.")
    path = f"services/{previous['id']}/"
    service = call(config, current, path)["service"]
    if fields(service) != previous:
        raise PolicyError("Remote service changed. Refresh and review it again.")
    job = call(config, current, path + "deploy", deploy=True)["deployment"]
    return name, previous["id"], int(job["id"])
