"""Explicit account mapping for directory and service-provider initiated SAML login."""
import hashlib
import json
import secrets
import ssl
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from . import audit
from .devices import check_code
from .models import FederationRequest, LoginDevice


def mapped(config, subject):
    link = config["members"][subject]
    return get_user_model().objects.get(pk=link["id"], username=link["username"], is_active=True)


@never_cache
@require_POST
@sensitive_post_parameters()
@sensitive_variables()
def directory_login(request):
    if not request.is_secure() or request.user.is_authenticated:
        raise PermissionDenied
    try:
        import ldap3

        config = settings.IDENTITY_PROVIDERS["ldap"]
        subject, password = request.POST["username"], request.POST["password"]
        user = mapped(config, subject)
        dn = config["members"][subject]["dn"]
        if not dn.strip() or not password or "\x00" in password or ":" in config["host"]:
            raise ValueError
        tls = ldap3.Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=config.get("ca_file"))
        server = ldap3.Server(config["host"], port=config.get("port", 636), use_ssl=True, tls=tls,
                              connect_timeout=5, get_info=ldap3.NONE)
        conn = ldap3.Connection(server, user=dn, password=password, receive_timeout=8, auto_referrals=False)
        try:
            if not conn.bind():
                raise ValueError
        finally:
            conn.unbind()
        if config.get("require_mfa") and not LoginDevice.objects.filter(user=user).exclude(totp="").exists():
            raise ValueError
        if not check_code(user, request.POST.get("code")):
            raise ValueError
    except Exception:
        audit.record(request, "identity.ldap_denied")
        return redirect("/login/?identity=denied")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    audit.record(request, "identity.ldap_login")
    return redirect("core:dashboard")


def saml(request, config):
    from onelogin.saml2.auth import OneLogin_Saml2_Auth

    options = json.loads(Path(config["settings_file"]).read_text())
    options.update(strict=True, debug=False)
    options.setdefault("security", {}).update(
        wantMessagesSigned=True, wantAssertionsSigned=True, rejectDeprecatedAlgorithm=True,
        rejectUnsolicitedResponsesWithInResponseTo=True, destinationStrictlyMatches=True,
    )
    callback = request.build_absolute_uri("/login/saml/consume/")
    if (callback != options["sp"]["assertionConsumerService"]["url"]
            or not options["idp"]["singleSignOnService"]["url"].startswith("https://")
            or not options["idp"]["x509cert"].strip()):
        raise ValueError
    return OneLogin_Saml2_Auth(dict(https="on", http_host=request.get_host(), script_name=request.path,
                                    get_data=request.GET.dict(), post_data=request.POST.dict()), options)


def saml_start(request, config):
    auth = saml(request, config)
    url = auth.login(return_to=request.build_absolute_uri("/"))
    nonce = secrets.token_urlsafe(36)
    now = timezone.now()
    FederationRequest.objects.filter(expires__lte=now).delete()
    key = auth.get_last_request_id()
    FederationRequest.objects.create(key=key, expires=now + timedelta(minutes=5),
                                     binding=hashlib.sha256(nonce.encode()).hexdigest())
    response = redirect(url)
    response.set_cookie("__Host-saml", key + "." + nonce, max_age=300, secure=True, httponly=True, samesite="None")
    return response


# IdP POST cannot supply Django CSRF. Require the one-use request and its host-only browser cookie.
@csrf_exempt
@never_cache
@require_POST
@sensitive_post_parameters()
@sensitive_variables()
def consume(request):
    if not request.is_secure() or request.user.is_authenticated:
        raise PermissionDenied
    try:
        config = settings.IDENTITY_PROVIDERS["saml"]
        key, nonce = request.COOKIES["__Host-saml"].split(".", 1)
        binding = hashlib.sha256(nonce.encode()).hexdigest()
        if not FederationRequest.objects.filter(key=key, binding=binding, expires__gt=timezone.now()).delete()[0]:
            raise ValueError
        auth = saml(request, config)
        auth.process_response(request_id=key)
        if auth.get_errors() or not auth.is_authenticated() or auth.get_last_response_in_response_to() != key:
            raise ValueError
        user = mapped(config, auth.get_nameid())
        contexts = auth.get_last_authn_contexts()
        if config.get("require_mfa") and not set(contexts).intersection(config["mfa_contexts"]):
            raise ValueError
        if LoginDevice.objects.filter(user=user).exclude(totp="").exists() and not config.get("require_mfa"):
            raise ValueError
    except Exception:
        audit.record(request, "identity.saml_denied")
        return redirect("/login/?identity=denied")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    audit.record(request, "identity.saml_login")
    response = redirect("core:dashboard")
    response.delete_cookie("__Host-saml")
    return response
