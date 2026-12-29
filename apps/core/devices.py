"""Local sign-in factors. Challenges and enrollment are bound to the current session."""
import json
import secrets
import time
from datetime import timedelta
from urllib.parse import urlsplit

import pyotp
from django.conf import settings
from django.contrib.auth import login
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST
from fido2.server import Fido2Server, reject_cross_origin
from fido2.utils import websafe_encode
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticationResponse,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from . import audit, crypto
from .models import FederationRequest, LoginDevice


def local_allowed(user):
    return user.is_active and not any(
        link.get("federated_only") is True and link["id"] == user.pk
        for conf in settings.IDENTITY_PROVIDERS.values() for link in conf.get("members", {}).values()
    )


def check_code(user, code):
    device = LoginDevice.objects.filter(user=user).first()
    if not device or not device.totp:
        return True
    key = f"login-totp:{user.pk}"
    if cache.add(key, 1, timeout=180) is False and cache.incr(key) > 8:
        return False
    step = int(time.time()) // 30
    if not isinstance(code, str) or not pyotp.TOTP(device.totp).verify(code, for_time=step * 30):
        return False
    return bool(LoginDevice.objects.filter(pk=device.pk, last_step__lt=step).update(last_step=step))


def challenge(request, action, value):
    nonce = secrets.token_hex(32)
    now = timezone.now()
    FederationRequest.objects.filter(expires__lte=now).delete()
    FederationRequest.objects.create(key=nonce, binding=action, expires=now + timedelta(minutes=3))
    request.session["device_flow"] = [action, request.user.pk, nonce, value]


def consume(request, action):
    kind, uid, nonce, value = request.session.pop("device_flow")
    if (action != kind or request.user.pk != uid
            or not FederationRequest.objects.filter(key=nonce, binding=kind, expires__gt=timezone.now()).delete()[0]):
        raise ValueError
    return value


@never_cache
@require_POST
@sensitive_post_parameters()
@sensitive_variables()
def device(request):
    try:
        if not request.is_secure() or len(request.body) > 64000:
            raise ValueError
        data = json.loads(request.body)
        action = data["action"]
        user = request.user
        origin = request.build_absolute_uri("/").rstrip("/")
        server = Fido2Server(PublicKeyCredentialRpEntity(id=urlsplit(origin).hostname, name="BumbleCD"),
                             verify_origin=lambda supplied: supplied == origin, verify_top_origin=reject_cross_origin)
        uv = UserVerificationRequirement.REQUIRED
        if not user.is_authenticated:
            if action == "signin":
                options, state = server.authenticate_begin(user_verification=uv)
                challenge(request, action, state)
                return JsonResponse(dict(options))
            if action != "verify":
                raise ValueError
            state = consume(request, "signin")
            reply = AuthenticationResponse.from_dict(data["response"])
            with transaction.atomic():
                row = LoginDevice.objects.select_for_update().get(credential_id=websafe_encode(reply.raw_id))
                user = row.user
                server.authenticate_complete(state, [AttestedCredentialData(bytes(row.credential))], reply)
                count = reply.response.authenticator_data.counter
                if ((row.counter or count) and count <= row.counter or not local_allowed(user)
                        or reply.response.user_handle != str(user.pk).encode()):
                    raise ValueError
                row.counter = count
                row.save(update_fields=["counter"])
            if not check_code(user, data.get("code")):
                raise ValueError
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
        else:
            if not local_allowed(user):
                raise ValueError
            if action == "status":
                row = LoginDevice.objects.filter(user=user).first()
                return JsonResponse(dict(totp=bool(row and row.totp), passkey=bool(row and row.credential)))
            if not user.check_password(data["password"]):
                raise ValueError
            with transaction.atomic():
                row, _ = LoginDevice.objects.select_for_update().get_or_create(user=user)
                if action == "setup" and not row.totp:
                    secret = pyotp.random_base32()
                    challenge(request, action, crypto.encrypt(secret))
                    return JsonResponse(dict(secret=secret))
                if action == "enable" and not row.totp:
                    secret = crypto.decrypt(consume(request, "setup"))
                    step = int(time.time()) // 30
                    if not pyotp.TOTP(secret).verify(data["code"], for_time=step * 30):
                        raise ValueError
                    row.totp, row.last_step = secret, step
                elif action == "register" and not row.credential:
                    if not check_code(user, data.get("code")):
                        raise ValueError
                    options, state = server.register_begin(
                        PublicKeyCredentialUserEntity(id=str(user.pk).encode(), name=user.get_username(),
                                                      display_name=user.get_username()),
                        resident_key_requirement=ResidentKeyRequirement.REQUIRED, user_verification=uv)
                    challenge(request, action, state)
                    return JsonResponse(dict(options))
                elif action == "finish" and not row.credential:
                    auth = server.register_complete(consume(request, "register"), data["response"])
                    row.credential = bytes(auth.credential_data)
                    row.credential_id = websafe_encode(auth.credential_data.credential_id)
                    row.counter = auth.counter
                elif action in ("remove", "disable") and check_code(user, data.get("code")):
                    if action == "disable":
                        row.totp, row.last_step = "", -1
                    else:
                        row.refresh_from_db(fields=["last_step"])
                        row.credential, row.credential_id, row.counter = b"", None, 0
                    request.session.pop("device_flow", None)
                else:
                    raise ValueError
                row.save()
        audit.record(request, "identity." + action)
        return JsonResponse(dict(ok=True))
    except (ValueError, TypeError, AttributeError, IndexError, KeyError, LoginDevice.DoesNotExist, IntegrityError):
        audit.record(request, "identity.device_denied")
        return JsonResponse({"error": "Check your credentials and try again."}, status=400)
