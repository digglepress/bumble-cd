import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.core.locks import operation_lock
from apps.deployments import readiness
from apps.deployments.health import check_tasks
from apps.deployments.models import (
    Application,
    ClusterEvent,
    Deployment,
    Environment,
    Project,
    ServiceRuntime,
    SourceConnection,
)
from apps.deployments.probes import _http_ok, evaluate, needs_restart, probe, ready, validate_probes
from apps.deployments.reconciliation import check_nodes, inspect_service, next_probe, reconcile
from apps.deployments.services import make_spec, service_name, snapshot
from apps.deployments.tasks import _run
from apps.deployments.terminal import TerminalError
from orchestrator.fake import FakeOrchestrator
from orchestrator.types import TaskInfo


class ProbeTests(SimpleTestCase):
    def test_validate(self):
        for invalid in [
            [],
            {"other": {}},
            {"startup": {"type": "command", "command": " "}},
            {"readiness": {"type": "http", "port": 65536}},
            {"readiness": {"type": "tcp", "port": True}},
            {"liveness": {"type": "tcp", "port": 123, "successes": 0}},
            {"startup": {"type": "http", "port": 80, "path": "//external"}},
            {"startup": {"type": "https", "port": 80, "host": "bad\r\nHost: example.org"}},
            {"liveness": {"type": "tcp", "port": 80, "address": "example.org"}},
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_probes(invalid)

    def test_startup_gates_other_checks_and_consecutive_thresholds(self):
        checks = validate_probes(
            {
                "startup": {"type": "tcp", "port": 8080, "delay": 2, "successes": 2, "interval": 5},
                "readiness": {"type": "http", "port": 8080, "failures": 1},
                "liveness": {"type": "command", "command": "true", "failures": 2},
            }
        )
        run = MagicMock(
            side_effect=[True, True, False, False, True, None, True, False, True, False]
        )
        results = {}
        for now in (0, 1, 2, 6):
            results = evaluate(checks, results, run, now)
            self.assertFalse(ready(results))
        self.assertEqual(run.call_count, 1)
        results = evaluate(checks, results, run, 7)
        self.assertFalse(ready(results))
        self.assertFalse(needs_restart(results))
        results = evaluate(checks, results, run, 17)
        self.assertTrue(ready(results))
        self.assertEqual(results["liveness"]["state"], "unknown")
        self.assertFalse(needs_restart(evaluate(checks, results, run, 27)))
        results = evaluate(checks, results, lambda _: False, 27)
        self.assertTrue(needs_restart(evaluate(checks, results, run, 37)))
        self.assertEqual(run.call_count, 10)
        self.assertEqual(next_probe({"a": results}), 37)
        self.assertIsNone(next_probe({"a": {"startup": results["startup"]}}))

    def test_http_failure_and_bounded_status_read(self):
        for header in [b"HTTP/1.1 503 Unavailable\r\n", b"invalid 200 OK\r\n", b"x" * 4096, b""]:
            stream = MagicMock()
            stream.recv.return_value = header
            self.assertFalse(_http_ok(stream, float("inf")))
            stream.recv.assert_called_once()
        with patch("apps.deployments.probes.time.monotonic", side_effect=[0, 1, 2]):
            stream = MagicMock()
            stream.recv.return_value = b"x"
            self.assertFalse(_http_ok(stream, 2))
            self.assertEqual(stream.recv.call_count, 2)

    @override_settings(PROXY_NETWORK="test")
    def test_no_user_controlled_destination_or_redirects(self):
        task = TaskInfo(
            "task", "svc", "node", 1, "running", "running", addresses={"test": "10.1.2.3"}
        )
        with (
            patch("apps.deployments.probes.socket.create_connection") as connect,
            patch("apps.deployments.probes._tls") as tls,
        ):
            for method in ("http", "https", "tcp"):
                raw = {"type": method, "port": 443}
                if method != "tcp":
                    raw.update(host="site.example.com", path="/status")
                check = validate_probes({"startup": raw})["startup"]
                self.assertIsNone(probe(None, None, replace(task, addresses={}), check))
                stream = (
                    tls().wrap_socket.return_value
                    if method == "https"
                    else connect.return_value.__enter__.return_value
                )
                stream.recv.side_effect = [
                    b"HTTP/1.1 30",
                    b"2 Found\r\nLocation: http://external/\r\n\r\n",
                ]
                self.assertTrue(probe(None, None, task, check))
                connect.assert_called_once_with(("10.1.2.3", 443), timeout=3)
                connect.reset_mock()
            self.assertEqual(
                tls().wrap_socket.call_args.kwargs["server_hostname"], "site.example.com"
            )
        with patch("apps.deployments.terminal.run_terminal", side_effect=TerminalError("offline")):
            self.assertIsNone(
                probe(None, None, task, {"type": "command", "command": "true", "timeout": 3})
            )


@override_settings(PROXY_NETWORK="test")
class RecoveryTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            override_settings(LOCK_DIR=self.root, BUILD_LOG_DIR=self.root, READINESS_DIR=self.root)
        )
        FakeOrchestrator.reset()
        self.engine = FakeOrchestrator()
        self.addCleanup(FakeOrchestrator.reset)
        self.engine.set_swarm()
        self.engine.add_node("worker")
        self.enterContext(
            patch("apps.deployments.services.get_orchestrator", return_value=self.engine)
        )
        project = Project.objects.create(name="Project", slug="demo")
        scope = Environment.objects.create(name="Production", slug="production", project=project, private_network=False)
        registry = SourceConnection.objects.create(
            kind="registry", name="Registry", host="docker.io"
        )
        self.app = Application.objects.create(
            slug="api",
            scope=scope,
            connection=registry,
            image="nginx:stable",
            replicas=2,
            memory_mb=128,
            reserve_memory_mb=32,
        )
        self.app.domains.create(hostname="api.example.org")
        self.job = self.run_job()
        self.assertEqual(self.job.state, "submitted", self.job.error)
        self.runtime = ServiceRuntime.objects.get(application=self.app)
        self.live = self.engine.get_service(service_name(self.app))
        self.tasks = self.engine.service_tasks(self.live.id)
        self.url = f"/api/ui/v1/services/{self.app.pk}/"

    def run_job(self, operation="deploy"):
        job = Deployment.objects.create(
            application=self.app, operation=operation, spec=snapshot(self.app)
        )
        _run(job.pk)
        job.refresh_from_db()
        return job

    def inspect(self):
        inspect_service(self.app.pk, self.engine, set())
        self.runtime.refresh_from_db()

    def test_drift_is_repaired_from_applied_values_without_changing_operator_labels(self):
        self.app.replicas, self.app.memory_mb = 9, 512
        self.app.save()
        labels = {k: v for k, v in self.live.labels.items() if not k.endswith(".rule")}
        custom = {
            "custom": "keep",
            f"traefik.http.routers.{self.live.name}.middlewares": "operator",
        }
        self.engine.repair_service(self.live, replicas=1, labels={**labels, **custom}, limits={},
                                   reservations={"MemoryBytes": 16 * 1024**2})
        self.inspect()
        self.assertEqual(self.runtime.state, "repairing")
        updated = self.engine.get_service(self.live.id)
        self.assertEqual(updated.labels, {**self.live.labels, **custom})
        self.assertEqual(updated.limits, self.live.limits)
        self.assertEqual(updated.reservations, {"MemoryBytes": 32 * 1024**2})
        self.assertEqual(updated.replicas_desired, 2)
        self.inspect()
        self.inspect()
        self.assertEqual(self.runtime.state, "healthy")
        self.assertEqual(self.engine.get_service(self.live.id).version, updated.version)
        self.assertEqual(ClusterEvent.objects.filter(code="service.healthy").count(), 1)

    @patch("apps.deployments.reconciliation.notify.recovery_failed")
    def test_recurring_drift_does_not_report_healthy_or_repeat_notifications(self, notify):
        changed = replace(self.live, replicas_desired=1)
        with patch.object(self.engine, "repair_service") as repair:
            reconcile(self.runtime, self.engine, changed, set())
            reconcile(self.runtime, self.engine, self.live, set())
            self.assertEqual(self.runtime.state, "healthy")
            reconcile(self.runtime, self.engine, changed, set())
            self.assertEqual(self.runtime.state, "waiting")
            repair.assert_called_once()
        self.runtime.attempts, self.runtime.retry_at = 3, None
        for _ in range(2):
            reconcile(self.runtime, self.engine, changed, set())
        self.assertEqual(self.runtime.state, "blocked")
        notify.assert_called_once()

    def test_monitor_and_pause_do_not_write_or_resurrect_stopped_service(self):
        self.engine.repair_service(self.live, replicas=1, labels=self.live.labels, limits={})
        for policy in ("monitor", "paused"):
            ServiceRuntime.objects.update(policy=policy)
            self.inspect()
            self.assertEqual(self.engine.get_service(self.live.id).replicas_desired, 1)
        ServiceRuntime.objects.update(policy="automatic")
        self.assertEqual(self.run_job("stop").state, "submitted")
        self.inspect()
        self.assertTrue(self.runtime.stopped)
        self.assertEqual(self.engine.get_service(self.live.id).replicas_desired, 0)
        self.assertEqual(self.runtime.applied, self.job)

    def test_capacity_maintenance_rollout_and_revision_guardrails(self):
        for live, maintenance, state in [
            (replace(self.live, replicas_desired=0), set(), "stopped"),
            (replace(self.live, replicas_desired=3), {self.tasks[0].node_id}, "maintenance"),
            (replace(self.live, update_state="updating"), set(), "waiting"),
            (replace(self.live, labels={}), set(), "blocked"),
            (replace(self.live, image="unexpected"), set(), "revision"),
        ]:
            reconcile(self.runtime, self.engine, live, maintenance)
            self.assertEqual(self.runtime.state, state)
        task = replace(
            self.tasks[0], state="pending", error="no suitable node (insufficient resources)"
        )
        with patch.object(self.engine, "service_tasks", return_value=[task]):
            self.inspect()
        self.assertEqual(self.runtime.state, "capacity")
        self.assertIn("Node estimates", self.runtime.message)
        self.assertEqual(self.runtime.attempts, 0)

    def test_missing_service_requires_pinned_image_and_no_persistence(self):
        self.engine.remove_service(self.live.id)
        self.inspect()
        self.assertEqual(self.runtime.state, "missing")
        self.job.image = "nginx@sha256:" + "a" * 64
        self.job.spec["volumes"] = [{"type": "volume", "name": "data", "target": "/data"}]
        self.job.save()
        self.inspect()
        self.assertEqual(self.runtime.state, "missing")
        self.job.spec["volumes"] = []
        self.job.save()
        self.inspect()
        self.assertEqual(self.engine.get_service(self.live.name).image, self.job.image)

    def test_stale_operations_respect_file_lock_and_only_requeue_unclaimed_work(self):
        job = Deployment.objects.create(application=self.app, spec={})
        old = timezone.now() - timedelta(minutes=10)
        Deployment.objects.filter(pk=job.pk).update(updated_at=old)
        with patch("apps.deployments.queueing.enqueue_deployment") as enqueue:
            self.inspect()
            self.inspect()
            enqueue.assert_called_once()
        Deployment.objects.filter(pk=job.pk).update(updated_at=old, state="converging")
        with operation_lock(f"runtime-{self.app.pk}"):
            self.inspect()
        job.refresh_from_db()
        self.assertEqual(job.state, "converging")
        self.inspect()
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")
        self.assertEqual(self.runtime.applied, self.job)

    def test_readiness_publishes_only_healthy_addresses_without_restarting(self):
        checks = validate_probes({"readiness": {"type": "http", "port": 8080, "failures": 1}})
        self.job.spec["probes"] = checks
        spec = make_spec(self.job, self.job.image)
        tasks = [replace(t, addresses={"test": "10.0.0." + str(t.slot)}) for t in self.tasks]
        with patch(
            "apps.deployments.health.probe",
            side_effect=lambda engine, app, task, check, network: task.slot == 1,
        ):
            results = check_tasks(self.engine, self.app, spec, tasks, self.runtime, checks)
        self.assertFalse(any(needs_restart(r) for r in results.values()))
        path = self.root / f"service-{self.app.pk}.yml"
        routes = json.loads(path.read_text())["http"]["services"]
        self.assertEqual(
            list(routes.values())[0]["loadBalancer"]["servers"], [{"url": "http://10.0.0.1:8080"}]
        )
        check_tasks(self.engine, self.app, spec, [], self.runtime, checks)
        self.assertNotIn("10.0.0.1", path.read_text())

    @patch("apps.deployments.reconciliation.run_terminal", return_value={"exit_code": 0})
    @patch("apps.deployments.health.probe", return_value=False)
    def test_liveness_stops_one_task_with_backoff_and_finite_retries(self, probe, terminal):
        self.job.spec["probes"] = validate_probes(
            {"liveness": {"type": "tcp", "port": 80, "failures": 1}}
        )
        self.job.save()
        self.inspect()
        self.inspect()
        terminal.assert_called_once_with(
            self.engine, self.app, self.tasks[0].id, "replace", replace=True
        )
        for _ in range(3):
            ServiceRuntime.objects.update(retry_at=None)
            self.inspect()
        self.assertEqual(terminal.call_count, 3)
        self.assertEqual(self.runtime.state, "blocked")

    def test_liveness_delay_is_not_reported_as_healthy(self):
        self.job.spec["probes"] = validate_probes(
            {"liveness": {"type": "tcp", "port": 80, "delay": 60}}
        )
        self.job.save()
        with patch("apps.deployments.health.probe") as probe:
            self.inspect()
        probe.assert_not_called()
        self.assertEqual(self.runtime.state, "waiting")
        self.assertEqual(self.runtime.attempts, 0)

    def test_failed_rollout_withdraws_only_unverified_routes(self):
        checks = validate_probes({"readiness": {"type": "tcp", "port": 80}})
        self.job.spec["probes"] = checks
        labels = make_spec(self.job, self.job.image).labels
        path = self.root / f"service-{self.app.pk}.yml"
        readiness.publish(self.app.pk, labels, [], {})
        self.assertTrue(path.exists())
        readiness.retain_applied(self.app.pk, self.job.pk)
        self.assertTrue(path.exists())
        interrupted = Deployment.objects.create(
            application=self.app, spec=self.job.spec, state="converging"
        )
        readiness.publish(self.app.pk, make_spec(interrupted, self.job.image).labels, [], {})
        self.assertTrue(path.exists())
        Deployment.objects.filter(pk=interrupted.pk).update(
            updated_at=timezone.now() - timedelta(minutes=10)
        )
        self.inspect()
        self.assertFalse(path.exists())
        self.assertEqual(self.runtime.applied, self.job)

    def test_unhealthy_rollout_never_promotes_failed_revision(self):
        self.app.probes = validate_probes(
            {"startup": {"type": "command", "command": "false", "failures": 1}}
        )
        self.app.save()
        with patch("apps.deployments.health.probe", return_value=False):
            bad = self.run_job()
        self.assertEqual(bad.state, "failed")
        self.assertIn("threshold", bad.error)
        self.assertFalse((self.root / f"service-{self.app.pk}.yml").exists())
        self.runtime.refresh_from_db()
        self.assertEqual(self.runtime.applied, self.job)

    def test_cluster_changes_are_deduplicated(self):
        previous = {}
        check_nodes(self.engine, previous)
        self.engine.add_node("bad", state="down")
        check_nodes(self.engine, previous)
        check_nodes(self.engine, previous)
        self.assertEqual(ClusterEvent.objects.filter(code="node.down").count(), 1)
        self.engine.set_swarm(control_available=False)
        self.assertIsNone(check_nodes(self.engine, previous))
        self.engine.set_swarm()
        check_nodes(self.engine, previous)
        self.assertTrue(ClusterEvent.objects.filter(code="cluster.recovered").exists())

    def test_permissions_and_event_privacy(self):
        user = get_user_model().objects.create_user("viewer")
        self.client.force_login(user)
        policy = self.url + "reconciliation/"
        self.assertEqual(self.client.post(policy, {"policy": "paused"}).status_code, 403)
        hidden = Application.objects.create(
            slug="private", scope=self.app.scope, database_engine="postgres"
        )
        ClusterEvent.objects.create(
            application=hidden, message="sensitive", code="deployment.completed"
        )
        self.assertNotContains(self.client.get("/api/ui/v1/cluster/"), "sensitive")
        self.client.force_login(get_user_model().objects.create_superuser("operator"))
        self.assertEqual(self.client.post(policy, {"policy": "bad"}).status_code, 400)
        self.assertEqual(self.client.post(policy, {"policy": "paused"}).status_code, 200)
        data = self.client.get(self.url).json()
        self.assertEqual(data["runtime"]["policy"], "paused")
        self.assertEqual(data["events"][0]["code"], "recovery.policy")
        self.assertNotIn("spec", data["runtime"])

    def test_health_settings_roundtrip_encrypted_and_can_be_cleared(self):
        self.client.force_login(get_user_model().objects.create_superuser("admin"))
        url = self.url + "health/"
        command = "test -f /tmp/secret"
        for probes, status in [
            ({"startup": {"type": "tcp"}}, 400),
            ({"startup": {"type": "command", "command": command}}, 200),
            ({}, 200),
        ]:
            response = self.client.post(url, {"probes": probes}, content_type="application/json")
            self.assertEqual(response.status_code, status, response.content)
            if status == 200:
                self.assertEqual(
                    self.client.get(url).json()["settings"]["probes"], validate_probes(probes)
                )
                with connection.cursor() as cursor:
                    cursor.execute(
                        "SELECT probes FROM deployments_application WHERE id = %s", [self.app.pk]
                    )
                    self.assertNotIn(command, cursor.fetchone()[0])


class RecoveryMigration(TransactionTestCase):
    def test_existing_services_are_observed_without_applying_unsaved_changes(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        before = [("deployments", "0022_stacks")]
        try:
            executor.migrate(before)
            models = executor.loader.project_state(before).apps
            project = models.get_model("deployments", "Project").objects.create(
                name="Project", slug="p"
            )
            scope = models.get_model("deployments", "Environment").objects.create(
                name="Env", slug="e", project=project
            )
            app = models.get_model("deployments", "Application").objects.create(
                scope=scope, slug="old", replicas=5
            )
            jobs = models.get_model("deployments", "Deployment").objects
            applied = jobs.create(
                application=app, state="submitted", spec={"replicas": 2}, image="alpine"
            )
            jobs.create(application=app, state="submitted", operation="stop", spec={})
            jobs.create(application=app, state="failed", spec={"replicas": 5})
        finally:
            MigrationExecutor(connection).migrate(latest)
        runtime = ServiceRuntime.objects.get(application_id=app.pk)
        self.assertEqual(runtime.applied_id, applied.pk)
        self.assertTrue(runtime.stopped)
        self.assertEqual(runtime.policy, "monitor")
        self.assertEqual(runtime.application.replicas, 5)
        self.assertEqual(runtime.application.probes, {})
        self.assertFalse(runtime.application.scope.private_network)
        self.assertEqual(runtime.application.scope.admission, {})
        self.assertEqual(runtime.application.scope.admission_revision, 0)
        self.assertEqual(runtime.application.minimum_available, 0)
        self.assertEqual(runtime.scaling, {})
        self.assertEqual(runtime.application.deployments.count(), 3)
        self.assertEqual(runtime.applied.spec["replicas"], 2)
