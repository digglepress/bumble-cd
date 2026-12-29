import io
import json
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pyotp
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.management import CommandError
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core import devices, identity
from apps.core.models import LoginDevice
from apps.deployments import cloud_pool, cluster_tools
from apps.deployments.management.commands import recovery_bundle
from apps.deployments.models import Environment, Fleet, Project
from apps.deployments.scheduling import PolicyError


class LocalLoginTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("member", password="test-password")
        self.client.force_login(self.user)

    def action(self, action, **data):
        return self.client.post("/login/device/", dict(action=action, password="test-password", **data),
                                content_type="application/json", secure=True)

    def test_authenticator_is_verified_encrypted_and_replay_protected(self):
        reply = self.action("setup")
        key = reply.json()["secret"]
        self.assertFalse(LoginDevice.objects.get().totp)
        self.assertEqual(self.action("enable", code=pyotp.TOTP(key).now()).status_code, 200)
        with connection.cursor() as cursor:
            cursor.execute("SELECT totp FROM core_logindevice")
            self.assertNotIn(key, cursor.fetchone()[0])
        self.assertFalse(devices.check_code(self.user, pyotp.TOTP(key).now()))
        credentials = dict(username="member", password="test-password")
        self.assertFalse(identity.LoginForm(data=credentials).is_valid())
        ts = int(time.time()) + 60
        with patch("apps.core.devices.time.time", return_value=ts):
            self.assertTrue(identity.LoginForm(data=dict(credentials, code=pyotp.TOTP(key).at(ts))).is_valid())

    def test_passkey_challenge_is_bound_to_session_and_requires_verification(self):
        self.assertEqual(self.action("register").json()["publicKey"]["authenticatorSelection"]["userVerification"],
                         "required")
        self.assertEqual(self.action("finish", response={}).status_code, 400)
        self.assertNotIn("device_flow", self.client.session)
        self.client.logout()
        self.assertEqual(self.action("signin").json()["publicKey"]["userVerification"], "required")
        self.assertEqual(self.action("verify", response={}).status_code, 400)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_mapped_only_member_cannot_enroll(self):
        with self.settings(IDENTITY_PROVIDERS={"ldap": {"members": {"user": {"id": self.user.pk, "federated_only": True}}}}):
            self.assertEqual(self.action("register").status_code, 400)
        self.assertEqual(self.client.post("/login/device/").status_code, 400)

    def test_ldap_uses_configured_dn(self):
        self.client.logout()
        config = dict(host="internal.example", members={"member": dict(id=self.user.pk, username="member", dn="cn=member")})
        with self.settings(IDENTITY_PROVIDERS={"ldap": config}), patch("ldap3.Connection") as bind:
            bind.return_value.bind.return_value = True
            for username in ("unlinked", "member"):
                self.client.post("/login/ldap/", dict(username=username, password="secret"), secure=True)
            self.assertEqual(bind.call_count, 1)
            self.assertEqual(bind.call_args.kwargs["user"], "cn=member")
            self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))

    def test_saml_requires_bound_request_and_rejects_replay(self):
        self.client.logout()
        config = dict(members={"subject": dict(id=self.user.pk, username="member")})
        with self.settings(IDENTITY_PROVIDERS={"saml": config}), patch("apps.core.directory.saml") as provider:
            auth = provider.return_value
            auth.login.return_value = "https://sso.example/"
            auth.get_last_request_id.return_value = "request"
            auth.get_last_response_in_response_to.return_value = "request"
            auth.get_errors.return_value = []
            auth.get_nameid.return_value = "subject"
            self.client.post("/login/saml/start/", secure=True)
            cookie = self.client.cookies["__Host-saml"].value
            self.client.post("/login/saml/consume/", secure=True)
            self.assertEqual(self.client.session["_auth_user_id"], str(self.user.pk))
            self.client.logout()
            self.client.cookies["__Host-saml"] = cookie
            self.client.post("/login/saml/consume/", secure=True)
            self.assertNotIn("_auth_user_id", self.client.session)


class ProviderBoundaries(TestCase):
    @override_settings(KUBE_API="", KUBE_TARGETS={
        "east": dict(api="https://east.test", namespace="demo", token_file="/token", ca_file="/ca"),
        "west": dict(api="https://west.test", namespace="demo", token_file="/token", ca_file="/ca"),
    })
    def test_cluster_catalog_only_includes_latest_applied_matching_namespace(self):
        project = Project.objects.create(name="Tests", slug="tests")
        scope = Environment.objects.create(project=project, name="Demo", slug="demo")
        fleet = Fleet.objects.create(scope=scope, name="example")
        for name, namespace, applied in (("old", "demo", True), ("live", "demo", True), ("draft", "demo", False)):
            fleet.plans.create(manifest=dict(target="kubernetes:east", destination=["https://east.test", namespace]),
                               preview=[dict(name=name)], applied_at=timezone.now() if applied else None)
        user = SimpleNamespace(pk=5)
        with patch.object(cluster_tools, "is_owner", return_value=True):
            with self.assertNumQueries(1):
                east, west = cluster_tools.catalog(user)
            self.assertEqual(east["workloads"], [dict(fleet=fleet.pk, service="live")])
            self.assertEqual(west["workloads"], [])
            fleet.plans.create(manifest=dict(target="kubernetes:east", destination=["https://east.test", "other"]),
                               preview=[dict(name="moved")], applied_at=timezone.now())
            self.assertEqual(cluster_tools.catalog(user)[0]["workloads"], [])

    def test_cloud_verifies_provider_tags_and_ip(self):
        cluster = "a" * 25
        for provider in ("hetzner", "digitalocean"):
            pool = cloud_pool.CloudPool(dict(provider=provider, group="pool", cluster=cluster, minimum=1,
                                              maximum=4, region="lab", size="small"))
            vm = dict(name="pool-123456789abc", id=1, size_slug="small", region={"slug": "lab"}, locked=False,
                      location={"name": "lab"}, status="active" if pool.do else "running",
                      private_net=[{"ip": "10.0.0.1"}], server_type={"name": "small"}, labels=pool.labels.copy(),
                      protection={"delete": False}, tags=pool.tags.copy(),
                      networks={"v4": [{"type": "private", "ip_address": "10.0.0.1"}]})
            pool.call = Mock(return_value=dict(droplets=[vm], servers=[vm], meta=dict(total=1, pagination=dict(total_entries=1))))
            self.assertEqual(pool.group()["DesiredCapacity"], 1)
            pool.verify(SimpleNamespace(address="10.0.0.1"), "1")
            with self.assertRaises(PolicyError):
                pool.retire(SimpleNamespace(address="10.0.0.1"), "1")
            vm.update(tags=[], labels={})
            with self.assertRaises(PolicyError):
                pool.group()

    @override_settings(KUBE_TARGETS={"east": dict(api="https://example.test", namespace="demo", token_file="/token",
                                                  ca_file="/ca", members={"5": ["view", "helm"]})})
    def test_cluster_requires_assignment_role_and_operator_enablement(self):
        user = SimpleNamespace(pk=5)
        with patch.object(cluster_tools, "is_owner", return_value=False), patch.object(cluster_tools, "has_permission", return_value=True):
            self.assertEqual(cluster_tools.grants(user, "kubernetes:east"), ["view"])
            with self.assertRaises(PermissionDenied):
                cluster_tools.operate(SimpleNamespace(user=user, data=dict(operation="helm", target="kubernetes:east")))
            self.assertEqual(cluster_tools.grants(SimpleNamespace(pk=6), "kubernetes:east"), [])

    def test_partial_bundle_is_not_published(self):
        from apps.core.crypto import encrypt

        inventory = encrypt(json.dumps(dict(files=[["control-plane.dump", 32, "", ""]])))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "destination"
            with self.assertRaises(CommandError):
                recovery_bundle.receive(io.BytesIO(inventory.encode() + b"\nshort"), path, {})
            self.assertFalse(path.exists())
