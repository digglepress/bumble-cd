from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.access import create_role
from apps.core.models import TeamMemberAccess
from apps.deployments.models import (
    Application,
    Deployment,
    Environment,
    Project,
    ResourceSample,
    SourceConnection,
)
from apps.deployments.monitoring import parse_stats, sample, traffic, traffic_counters
from apps.deployments.reconciliation import inspect_service
from apps.deployments.scheduling import usage
from apps.deployments.services import service_name, snapshot
from apps.deployments.tasks import _run
from orchestrator.fake import FakeOrchestrator

CID = "a" * 64
READING = f"""cpu 120 0 30 840 10 0 0 0
MemTotal: 1048576 kB
MemAvailable: 262144 kB
overlay 2048000 1024000 1024000 50% /
{CID}|45.50%|28MiB / 100MiB|12kB / 0B
"""


class MonitoringTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(LOCK_DIR=root, BUILD_LOG_DIR=root, READINESS_DIR=""))
        FakeOrchestrator.reset()
        self.engine = FakeOrchestrator()
        self.addCleanup(FakeOrchestrator.reset)
        self.engine.set_swarm()
        self.worker = self.engine.add_node("worker")
        self.enterContext(
            patch("apps.deployments.services.get_orchestrator", return_value=self.engine)
        )
        project = Project.objects.create(name="Example", slug="example")
        self.scope = Environment.objects.create(
            name="Demo", slug="demo", project=project, private_network=False
        )
        registry = SourceConnection.objects.create(
            kind="registry", name="Registry", host="docker.io"
        )
        self.app = Application.objects.create(
            slug="api",
            scope=self.scope,
            connection=registry,
            image="nginx:stable",
            cpu_millicores=500,
            memory_mb=100,
            replicas=2,
        )
        self.job = Deployment.objects.create(
            application=self.app, operation="deploy", spec=snapshot(self.app)
        )
        _run(self.job.pk)
        self.runtime = self.app.runtime
        self.live = self.engine.get_service(service_name(self.app))
        self.url = f"/api/ui/v1/services/{self.app.pk}/"
        self.client.force_login(get_user_model().objects.create_superuser("admin"))

    def policy(self, status=200, **overrides):
        response = self.client.post(
            self.url + "scaling/",
            {
                "revision": 1,
                "automatic": True,
                "cpu": 70,
                "memory": 80,
                **overrides,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, status, response.content)
        self.runtime.refresh_from_db()

    def readings(self, cpu=20, memory=10, *, ago=0, skip=0):
        tasks = self.engine.service_tasks(self.live.id)[skip:]
        ResourceSample.objects.create(
            collected_at=timezone.now() - timedelta(seconds=ago),
            application=self.app,
            data={
                "replicas": {t.id: {"cpu": cpu, "memory": memory, "slot": t.slot} for t in tasks},
                "deployment": str(self.job.pk),
                "desired": 2,
            },
        )

    def inspect(self):
        inspect_service(self.app.pk, self.engine, set())
        self.runtime.refresh_from_db()
        return self.engine.get_service(self.live.name).replicas_desired

    def elapsed(self):
        self.runtime.scaled_at = timezone.now() - timedelta(minutes=10)
        self.runtime.save(update_fields=["scaled_at"])

    def test_manual_by_default_and_runtime_target_is_independent_of_draft(self):
        self.readings(500)
        self.assertEqual(self.inspect(), 2)
        self.policy(automatic=False, replicas=3)
        self.assertEqual(self.inspect(), 3)
        self.assertEqual(self.inspect(), 3)
        self.app.refresh_from_db()
        self.assertEqual(self.app.replicas, 2)
        self.assertEqual(usage(self.scope)["memory_mb"], 300)
        self.assertEqual(self.runtime.applied.spec["replicas"], 2)

    def test_queue_signal_sleeps_wakes_and_does_not_guess_on_stale_data(self):
        from apps.core.models import APIToken
        from apps.deployments.models import DemandSignal

        self.policy(minimum=0, cpu=None, memory=None, metric="redis", target=100, stabilization=60)
        _, raw = APIToken.issue("gauge", ["signal", f"service:{self.app.pk}"])
        url = f"/api/v1/services/{self.app.pk}/signal"

        def send(value):
            response = self.client.post(
                url, {"metric": "redis", "value": value}, content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + raw,
            )
            self.assertEqual(response.status_code, 202, response.content)

        self.elapsed()
        self.assertEqual(self.inspect(), 2)
        send(0)
        self.assertEqual(self.inspect(), 1)
        self.elapsed()
        self.assertEqual(self.inspect(), 1)
        DemandSignal.objects.update(idle_since=timezone.now() - timedelta(minutes=3))
        self.assertEqual(self.inspect(), 0)
        self.assertEqual(self.client.get(self.url + "scaling/").json()["replicas"], 0)
        self.elapsed()
        self.assertEqual(self.inspect(), 0)
        send(350)
        self.assertEqual(self.inspect(), 2)
        self.elapsed()
        DemandSignal.objects.update(observed=timezone.now() - timedelta(minutes=4))
        self.assertEqual(self.inspect(), 2)

    def test_requests_and_schedule(self):
        from apps.deployments.scaling import floor

        self.policy(cpu=None, memory=None, metric="requests", target=50)
        self.elapsed()
        self.readings()
        row = self.app.samples.latest("pk")
        row.data["requests"] = 180
        row.save()
        self.assertEqual(self.inspect(), 4)
        schedule = dict(minimum=0, scheduled=5, schedule="22:00-06:00")
        for hour, expected in ((22, 5), (0, 5), (6, 0), (20, 0)):
            self.assertEqual(floor(schedule, timezone.now().replace(hour=hour, minute=0)), expected)

    def test_manual_token_scale_cannot_override_automatic_or_target_a_different_service(self):
        from apps.core.models import APIToken

        _, token = APIToken.issue("cli", ["scale", "read", f"service:{self.app.pk}"])
        auth = {"HTTP_AUTHORIZATION": "Bearer " + token}
        other = Application.objects.create(scope=self.scope, slug="other", image="nginx")
        rows = self.client.get("/api/v1/services/", **auth).json()["services"]
        self.assertEqual([r["id"] for r in rows], [self.app.pk])
        for pk, status in ((other.pk, 404), (self.app.pk, 200)):
            result = self.client.post(f"/api/v1/services/{pk}/scale", {"replicas": 3},
                                      content_type="application/json", **auth)
            self.assertEqual(result.status_code, status)
        self.assertEqual(self.inspect(), 3)
        self.policy(revision=2)
        self.assertEqual(self.client.post(f"/api/v1/services/{self.app.pk}/scale", {"replicas": 3},
                                         content_type="application/json", **auth).status_code, 409)

    def test_maintenance_budget(self):
        from apps.deployments.guardrails import require_budget
        from orchestrator.errors import OrchestratorError

        node = self.engine.service_tasks(self.live.id)[0].node_id
        self.app.minimum_available = 2
        self.app.save()
        with self.assertRaises(OrchestratorError):
            require_budget(self.engine, node)
        self.app.minimum_available = 0
        self.app.save()
        require_budget(self.engine, node)

    def test_draining_nodes_and_failed_probes_cannot_count_toward_budget(self):
        from apps.deployments.guardrails import capacity, maintenance

        second = self.engine.add_node("second")
        first, other = self.engine.service_tasks(self.live.id)
        self.assertEqual(second.id, other.node_id)
        self.app.minimum_available = 1
        self.app.save()
        self.assertFalse(maintenance(self.engine, first.node_id)[0]["blocked"])
        impact = capacity(self.engine, first.node_id)
        self.assertEqual(impact["affected"][0]["count"], 1)
        self.assertEqual(impact["nodes"], 1)
        self.engine.update_node(second.id, availability="drain")
        self.assertTrue(maintenance(self.engine, first.node_id)[0]["blocked"])
        self.engine.update_node(second.id, availability="active")
        self.job.spec = {**self.job.spec, "probes": {"readiness": {"type": "tcp"}}}
        self.job.save(update_fields=["spec"])
        self.runtime.replicas = {other.id: {"readiness": {"state": "failed"}}}
        self.runtime.save(update_fields=["replicas"])
        self.assertTrue(maintenance(self.engine, first.node_id)[0]["blocked"])

    def test_quota_accounts_for_old_count_until_scale_down_converges(self):
        self.policy(automatic=False, replicas=4)
        self.assertEqual(self.inspect(), 4)
        self.policy(automatic=False, replicas=2, revision=2)
        self.assertEqual(usage(self.scope)["memory_mb"], 400)
        self.assertEqual(self.inspect(), 2)
        self.assertEqual(self.inspect(), 2)
        self.assertEqual(usage(self.scope)["memory_mb"], 200)

    def test_scales_up_after_cooldown_and_preserves_target_on_reconciliation(self):
        self.policy()
        self.readings(500)
        self.assertEqual(self.inspect(), 2)
        self.elapsed()
        self.assertEqual(self.inspect(), 3)
        self.assertEqual(self.inspect(), 3)
        self.assertEqual(self.app.events.filter(code="scaling.automatic").count(), 1)
        self.policy(409)

    def test_memory_demand_wins_and_step_caps_growth(self):
        self.policy(memory=20, step=1)
        self.readings(5, 95)
        self.elapsed()
        self.assertEqual(self.inspect(), 3)

    def test_scale_down_needs_complete_unbroken_low_window(self):
        self.policy(stabilization=120)
        self.elapsed()
        self.readings(ago=121)
        self.readings()
        self.assertEqual(self.inspect(), 2)
        self.readings(ago=60)
        self.assertEqual(self.inspect(), 1)
        self.assertEqual(self.inspect(), 1)

    def test_stale_incomplete_or_wrong_task_metrics_cannot_trigger_scaling(self):
        self.policy()
        self.elapsed()
        self.readings(500, ago=90)
        self.assertEqual(self.inspect(), 2)
        self.readings(500, skip=1)
        self.assertEqual(self.inspect(), 2)
        self.readings(500)
        latest = self.app.samples.latest("collected_at")
        latest.data["deployment"] = "987"
        latest.save()
        self.assertEqual(self.inspect(), 2)

    def test_environment_quota_blocks_automatic_and_manual_growth(self):
        self.scope.max_memory_mb = 200
        self.scope.save()
        self.policy(400, automatic=False, replicas=3)
        self.policy()
        self.elapsed()
        self.readings(500)
        self.assertEqual(self.inspect(), 2)
        self.assertIn("quota", self.runtime.scaling_status)
        self.assertEqual(self.app.events.filter(code="scaling.blocked").count(), 1)

    def test_recovery_mode_and_stopped_or_persistent_workloads_are_respected(self):
        self.policy(400, minimum=6)
        self.policy(400, cpu=None, memory=None)
        self.policy()
        self.elapsed()
        self.readings(500)
        self.runtime.policy = "monitor"
        self.runtime.save()
        self.assertEqual(self.inspect(), 2)
        self.policy(409, revision=2)
        self.runtime.policy = "automatic"
        self.runtime.stopped = True
        self.runtime.save()
        self.assertEqual(self.inspect(), 2)
        self.runtime.stopped = False
        self.runtime.save()
        self.app.volumes = [{"name": "db", "target": "/data"}]
        self.app.save()
        self.policy(400, revision=2)
        self.assertEqual(self.inspect(), 2)

    def test_member_cannot_change_scaling_or_read_cluster_metrics_without_access(self):
        user = get_user_model().objects.create_user("staff", is_staff=True)
        self.client.force_login(user)
        self.policy(403)
        role = create_role("Observers", permissions=["services.view"])
        TeamMemberAccess.objects.create(user=user, role=role)
        self.policy(403)
        self.assertEqual(self.client.get(self.url + "monitoring/").status_code, 200)
        self.assertEqual(self.client.get("/api/ui/v1/monitoring/").status_code, 403)

    def test_deploy_replaces_manual_target_without_rewriting_saved_settings(self):
        self.policy(automatic=False, replicas=4)
        self.assertEqual(self.inspect(), 4)
        new = Deployment.objects.create(application=self.app, spec=snapshot(self.app))
        self.policy(409, revision=2)
        _run(new.pk)
        self.runtime.refresh_from_db()
        self.assertEqual(self.runtime.applied_id, new.pk)
        self.assertIsNone(self.runtime.target_replicas)
        self.assertEqual(self.inspect(), 2)
        self.assertEqual(self.runtime.scaling_revision, 3)

    def test_automatic_policy_survives_deployment_but_cannot_use_removed_limits(self):
        self.policy()
        self.app.cpu_millicores = None
        self.app.save()
        job = Deployment.objects.create(application=self.app, spec=snapshot(self.app))
        _run(job.pk)
        self.runtime.refresh_from_db()
        self.elapsed()
        self.assertEqual(self.inspect(), 2)
        self.assertIn("CPU limit", self.runtime.scaling_status)
        self.policy(400, revision=3)
        self.policy(revision=3, cpu=None)

    def test_disconnected_worker_is_missing_not_zero(self):
        from apps.deployments.terminal import TerminalError

        with patch("apps.deployments.monitoring.node_stats", side_effect=TerminalError()):
            sample(self.engine)
        result = self.client.get(self.url + "monitoring/").json()
        self.assertIsNone(result["history"][0]["cpu"])
        self.assertIsNone(result["history"][0]["memory"])
        self.assertNotIn("cpu", result["replicas"][0])

    def test_individual_permission_override_disables_scaling(self):
        role = create_role("Scaler", permissions=["services.view", "services.scale"])
        user = get_user_model().objects.create_user("operator", is_staff=True)
        member = TeamMemberAccess.objects.create(user=user, role=role)
        self.client.force_login(user)
        self.policy()
        member.overrides = {"services.scale": False}
        member.save()
        self.policy(403, revision=2)
        self.assertFalse(self.client.get(self.url + "scaling/").json()["can_manage"])

    def test_collects_node_and_replica_history_without_exposing_raw_identity(self):
        host, rows = parse_stats(READING)
        self.assertEqual(host["disk"], 1000)
        self.assertEqual(rows[CID]["rx"], 12000)
        tasks = [replace(t, container_id=CID) for t in self.engine.service_tasks(self.live.id)]
        with (
            patch.object(self.engine, "active_tasks", return_value=tasks),
            patch("apps.deployments.monitoring.node_stats", return_value=READING),
        ):
            sample(self.engine)
        cluster = self.client.get("/api/ui/v1/monitoring/").json()
        self.assertEqual(cluster["nodes"][0]["memory"], 768)
        response = self.client.get(self.url + "monitoring/")
        self.assertNotContains(response, CID)
        self.assertEqual(response.json()["history"][0]["cpu"], 910)
        self.assertEqual(len(response.json()["replicas"]), 2)
        self.assertEqual(self.client.get(self.url + "monitoring/?window=invalid").status_code, 400)

    def test_edge_rates_ignore_other_services_and_handle_reset(self):
        text = """
traefik_service_requests_total{code="200",method="GET",protocol="http",service="api@swarm"} 90
traefik_service_requests_total{code="500",method="GET",protocol="http",service="api@swarm"} 10
traefik_service_requests_total{code="200",service="other@swarm"} 7000
traefik_service_request_duration_seconds_sum{code="200",service="api@swarm"} 2
"""
        counters = traffic_counters(text)
        result = traffic(counters, {"api@swarm"}, {"counters": [0, 0, 0]}, 20)
        self.assertEqual((result["requests"], result["errors"], result["latency"]), (5, 10, 20))
        self.assertNotIn("requests", traffic({}, {"api@swarm"}, result, 30))
