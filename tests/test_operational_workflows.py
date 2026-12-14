"""Automation, backup transfers and worker setup in an isolated test database."""

import io
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from apps.core.backup_storage import BackupStorageError, download_file, upload_file
from apps.core.models import APIToken
from apps.deployments.git_checkout import checkout
from apps.deployments.git_oauth import GitProviderError
from apps.deployments.models import TerminalAccess
from apps.servers.models import Server


class AutomationTests(TestCase):
    def test_token_lifecycle_from_cli_to_api(self):
        output = io.StringIO()
        call_command("create_api_token", "--name", "pipeline", stdout=output)
        token = APIToken.objects.get(name="pipeline")
        raw = output.getvalue().split("token:  ")[-1].strip()
        auth = {"Authorization": f"Bearer {raw}"}
        self.assertEqual(token.scopes, ["read"])
        self.assertEqual(self.client.get("/api/v1/me", headers=auth).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/services/1/deploy", headers=auth).status_code, 403)
        call_command("create_api_token", "--revoke", token.prefix, stdout=io.StringIO())
        self.assertEqual(self.client.get("/api/v1/me", headers=auth).status_code, 401)
        output = io.StringIO()
        call_command("create_api_token", "--list", stdout=output)
        self.assertIn("disabled", output.getvalue())
        self.assertNotIn(raw, output.getvalue())
        for args in ([], ["--revoke", "missing"]):
            with self.assertRaises(CommandError):
                call_command("create_api_token", *args)

    def test_every_automation_route_rejects_anonymous_access(self):
        for method, path in [
            ("get", "me"), ("get", "services/"), ("get", "services/1/"), ("get", "deployments/1/"),
            ("post", "services/1/deploy"), ("post", "services/1/rollback"),
        ]:
            with self.subTest(path=path):
                self.assertEqual(getattr(self.client, method)("/api/v1/" + path).status_code, 401)

    @patch("apps.servers.management.commands.sync_cluster.reconcile_all")
    def test_cluster_sync_reports_unreachable_nodes(self, reconcile):
        reconcile.return_value = {"local": "manager", "refreshed": 1, "offline": 2, "failed": 1}
        out = io.StringIO()
        call_command("sync_cluster", stdout=out)
        self.assertIn("local=manager refreshed=1 offline=2 failed=1", out.getvalue())

    def test_worker_terminal_configuration_checks_node_pin_and_private_key(self):
        command = "configure_terminal_access"
        pin = "SHA256:" + "a" * 43
        server = Server.objects.create(name="worker", address="192.0.2.1", swarm_node_id="worker-id")
        for node, fingerprint, key in [
            ("missing", pin, ""), ("worker-id", "invalid", ""), ("worker-id", pin, "x" * 16385),
            ("worker-id", pin, "invalid"),
        ]:
            with patch("sys.stdin", io.StringIO(key)), self.assertRaises(CommandError):
                call_command(command, node, fingerprint)
        self.assertFalse(TerminalAccess.objects.exists())
        for key in ["fixture-1", "fixture-2"]:
            with patch("sys.stdin", io.StringIO(key)), patch(
                "apps.deployments.management.commands.configure_terminal_access.load_private_key",
            ):
                call_command(command, server.swarm_node_id, pin, "--port", "2224", stdout=io.StringIO())
        access = TerminalAccess.objects.get(server=server)
        self.assertEqual((access.port, access.private_key, access.fingerprint), (2224, "fixture-2", pin))


class TransferTests(SimpleTestCase):
    @patch("apps.core.management.commands.backup_data.dump_database")
    def test_dumps_use_the_requested_path_and_handle_failures(self, dump):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "archive"
            call_command("backup_data", str(path), stdout=io.StringIO())
            dump.assert_called_once_with(path)
            for problem in [OSError("no space"), subprocess.CalledProcessError(1, "pg_dump")]:
                dump.side_effect = problem
                with self.assertRaises(CommandError):
                    call_command("backup_data", str(path))

    @patch("apps.core.backup_storage.boto3.client")
    def test_archive_round_trip_and_failure_preserves_previous_copy(self, client):
        bucket = {}
        storage = SimpleNamespace(endpoint="https://storage.example.org", region="region", access_key_id="id",
                                  secret_access_key="key", path_style=True, prefix="/daily/", bucket="archive")

        def upload(source, name, key, **kwargs):
            bucket[name, key] = Path(source).read_bytes()

        def download(name, key, destination):
            Path(destination).write_bytes(bucket[name, key])

        client.return_value.upload_file.side_effect = upload
        client.return_value.download_file.side_effect = download
        with TemporaryDirectory() as temp:
            source = Path(temp) / "source"
            source.write_bytes(b"snapshot")
            destination = Path(temp) / "restore" / "download"
            key = upload_file(storage, source, "/app/db")
            self.assertEqual(key, "app/db")
            self.assertIn(("archive", "daily/app/db"), bucket)
            download_file(storage, key, destination)
            self.assertEqual(destination.read_bytes(), source.read_bytes())
            client.return_value.download_file.side_effect = OSError("interrupted")
            destination.with_suffix(".partial").write_bytes(b"partial")
            with self.assertRaises(BackupStorageError):
                download_file(storage, key, destination)
            self.assertEqual(destination.read_bytes(), b"snapshot")
            self.assertFalse(destination.with_suffix(".partial").exists())
            client.return_value.upload_file.side_effect = OSError("interrupted")
            with self.assertRaises(BackupStorageError):
                upload_file(storage, source, key)

    @patch("apps.deployments.git_checkout.access_token", return_value="fixture-credential")
    @patch("apps.deployments.git_checkout.subprocess.run")
    def test_checkout_is_pinned_and_excludes_git_metadata(self, run, token):
        repo = "https://github.com/example/web.git"
        commit = "a" * 40
        conn = SimpleNamespace(host="github.com", oauth_provider="github")
        with TemporaryDirectory() as temp:
            dest = Path(temp) / "work"
            with self.assertRaises(GitProviderError):
                checkout(dest, repo, "HEAD", [conn], timeout=5)
            run.assert_not_called()

            def simulate_git(command, **kwargs):
                if command[1] == "init":
                    (dest / ".git").mkdir()

            run.side_effect = simulate_git
            checkout(dest, repo, commit, [conn], timeout=5)
            self.assertFalse((dest / ".git").exists())
            self.assertEqual([call.args[0][1] for call in run.call_args_list],
                             ["init", "remote", "fetch", "checkout", "submodule"])
            self.assertIn(commit, run.call_args_list[2].args[0])
            for call in run.call_args_list:
                self.assertNotIn(token.return_value, " ".join(call.args[0]))
                self.assertEqual(call.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "https")
                self.assertEqual(call.kwargs["timeout"], 5)
            run.side_effect = OSError("fixture-credential")
            with self.assertRaises(GitProviderError) as failed:
                checkout(Path(temp) / "failed", repo, commit, [conn], timeout=5)
            self.assertNotIn(token.return_value, str(failed.exception))
