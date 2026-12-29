from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.http import HttpResponseRedirect
from django.test import Client, TestCase, override_settings


class IdentityTests(TestCase):
    def setUp(self):
        self.member = get_user_model().objects.create_user("person")
        self.start = "/login/oidc/start/"
        self.callback = "/login/oidc/callback/"
        self.config = dict(issuer="https://id.example", client_id="console", secret_file="/private",
                           callback="https://testserver" + self.callback, require_mfa=True,
                           members={"abc": {"id": self.member.pk, "username": self.member.username}})
        self.enterContext(override_settings(IDENTITY_PROVIDERS={"oidc": self.config}))

    def test_enforces_https_csrf_and_exact_subject(self):
        self.assertEqual(self.client.post(self.start).status_code, 403)
        self.assertEqual(Client(enforce_csrf_checks=True).post(self.start, secure=True).status_code, 403)
        self.assertEqual(self.client.post("/login/google/start/", secure=True).status_code, 404)
        with patch("apps.core.identity.client") as factory:
            remote = factory.return_value
            remote.authorize_redirect.return_value = HttpResponseRedirect("https://id.example")
            for sub, amr, expected in (("unknown", ["mfa"], False), ("abc", [], False), ("abc", ["mfa"], True)):
                remote.authorize_access_token.return_value = dict(
                    id_token="opaque", userinfo=dict(sub=sub, amr=amr, iss=self.config["issuer"]),
                )
                self.assertEqual(self.client.post(self.start, secure=True).status_code, 302)
                self.client.get(self.callback, {"state": "session", "code": "one-time"}, secure=True)
                self.assertEqual("_auth_user_id" in self.client.session, expected)
            self.assertEqual(self.client.session["_auth_user_id"], str(self.member.pk))

    def test_provider_real_oauth_state_and_uninitiated_callback(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from urllib.parse import parse_qs, urlsplit

        with TemporaryDirectory() as folder:
            key = Path(folder) / "secret"
            key.write_text("fake")
            with self.settings(IDENTITY_PROVIDERS={"github": {
                "client_id": "id", "secret_file": str(key), "callback": "https://testserver/login/github/callback/"
            }}):
                response = self.client.post("/login/github/start/", secure=True)
                self.assertEqual(response.status_code, 302)
                auth = urlsplit(response.url)
                self.assertEqual(auth.hostname, "github.com")
                self.assertIn("state", parse_qs(auth.query))
                self.assertIn("code_challenge", parse_qs(auth.query))
                self.client.get("/login/github/callback/?code=x&state=wrong", secure=True)
                self.assertNotIn("_auth_user_id", self.client.session)
