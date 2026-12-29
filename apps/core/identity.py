"""Optional federated login. Only pre-linked, active local accounts may sign in."""

import time
from pathlib import Path
from urllib.parse import urlsplit

from authlib.integrations.django_client import OAuth
from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from . import audit
from .devices import check_code, local_allowed
from .models import LoginDevice

LABELS = {"github": "GitHub", "google": "Google", "oidc": "Single sign-on", "saml": "SAML"}


class LoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not local_allowed(user) or not check_code(user, self.data.get("code")):
            raise self.get_invalid_login_error()


def providers():
    return [dict(label=label, url=reverse("identity_start", args=[key])) for key, label in LABELS.items()
            if key in settings.IDENTITY_PROVIDERS]


def client(provider, config):
    oauth = OAuth()
    common = dict(name=provider, client_id=config["client_id"],
                  client_secret=Path(config["secret_file"]).read_text().strip())
    if provider == "github":
        return oauth.register(**common, authorize_url="https://github.com/login/oauth/authorize",
                              access_token_url="https://github.com/login/oauth/access_token",
                              api_base_url="https://api.github.com/",
                              client_kwargs={"scope": "read:user", "code_challenge_method": "S256",
                                             "token_endpoint_auth_method": "client_secret_post"})
    issuer = "https://accounts.google.com" if provider == "google" else config["issuer"]
    parsed = urlsplit(issuer)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError
    return oauth.register(**common, server_metadata_url=issuer.rstrip("/") + "/.well-known/openid-configuration",
                          client_kwargs={"scope": "openid", "code_challenge_method": "S256"})


def configuration(request, provider):
    if provider not in LABELS or provider not in settings.IDENTITY_PROVIDERS:
        raise Http404
    if not request.is_secure() or request.user.is_authenticated:
        raise PermissionDenied
    return settings.IDENTITY_PROVIDERS[provider]


@never_cache
@require_POST
@sensitive_variables()
def start(request, provider):
    config = configuration(request, provider)
    try:
        if provider == "saml":
            from .directory import saml_start
            return saml_start(request, config)
        callback = request.build_absolute_uri(reverse("identity_callback", args=[provider]))
        if callback != config["callback"]:
            raise ValueError
        request.session["identity_flow"] = [provider, time.time(), callback, config["client_id"], config.get("issuer")]
        return client(provider, config).authorize_redirect(request, callback)
    except Exception:
        raise PermissionDenied from None


@never_cache
@require_GET
@sensitive_variables()
def callback(request, provider):
    config = configuration(request, provider)
    try:
        key, started, url, app_id, issuer = request.session.pop("identity_flow")
        if (key != provider or not 0 <= time.time() - started < 600 or url != config["callback"]
                or app_id != config["client_id"] or issuer != config.get("issuer")
                or url != request.build_absolute_uri(request.path) or not request.GET.get("state")
                or not request.GET.get("code")):
            raise ValueError
        remote = client(provider, config)
        token = remote.authorize_access_token(request)
        if provider == "github":
            profile = remote.get("user", token=token, allow_redirects=False, timeout=8)
            if profile.status_code != 200:
                raise ValueError
            subject = str(int(profile.json()["id"]))
        else:
            if not token.get("id_token"):
                raise ValueError
            claims = token["userinfo"]
            if claims["iss"] != ("https://accounts.google.com" if provider == "google" else issuer):
                raise ValueError
            methods = claims.get("amr", [])
            if config.get("require_mfa") and (not isinstance(methods, list) or "mfa" not in methods):
                raise ValueError
            subject = claims["sub"]
        if not isinstance(subject, str) or not subject or (provider == "github" and config.get("require_mfa")):
            raise ValueError
        link = config["members"][subject]
        user = get_user_model().objects.get(pk=link["id"], username=link["username"], is_active=True)
        if LoginDevice.objects.filter(user=user).exclude(totp="").exists() and not config.get("require_mfa"):
            raise ValueError
    except Exception:
        audit.record(request, "identity.denied", detail={"provider": provider})
        return redirect("/login/?identity=denied")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    audit.record(request, "identity.login", detail={"provider": provider})
    return redirect("core:dashboard")
