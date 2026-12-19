from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.core.access import create_role
from apps.core.models import AuditEvent, TeamMemberAccess
from apps.deployments.jobs import cron_match, resource_name, schedule_job, sweep
from apps.deployments.models import (
    Application,
    Deployment,
    Environment,
    Project,
    ServiceJob,
    ServiceJobRun,
    SourceConnection,
)
from apps.deployments.scheduling import usage
from apps.deployments.services import service_name, snapshot
from apps.deployments.tasks import _run
from orchestrator.convert import create_kwargs
from orchestrator.errors import OrchestratorError
from orchestrator.fake import FakeOrchestrator
from orchestrator.swarm import SwarmOrchestrator


class JobTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(LOCK_DIR=root, BUILD_LOG_DIR=root, READINESS_DIR=""))
        FakeOrchestrator.reset()
        self.engine = FakeOrchestrator()
        self.addCleanup(FakeOrchestrator.reset)
        self.engine.set_swarm()
        self.engine.add_node("worker")
        self.enterContext(
            patch("apps.deployments.services.get_orchestrator", return_value=self.engine)
        )
        self.scope = Environment.objects.create(
            name="Staging",
            slug="staging",
            project=Project.objects.create(name="App", slug="app"),
        )
        self.app = Application.objects.create(
            scope=self.scope,
            slug="api",
            image="alpine:3.22",
            memory_mb=64,
            environment={"MODE": "applied"},
            replicas=2,
            connection=SourceConnection.objects.create(
                kind="registry", name="Hub", host="docker.io"
            ),
        )
        self.app.domains.create(hostname="api.example.org")
        self.deployment = Deployment.objects.create(application=self.app, spec=snapshot(self.app))
        _run(self.deployment.pk)
        self.deployment.refresh_from_db()
        self.assertEqual(self.deployment.state, "submitted", self.deployment.error)
        self.user = get_user_model().objects.create_superuser("owner")
        self.client.force_login(self.user)
        self.url = f"/api/ui/v1/services/{self.app.pk}/jobs/"
        self.payload = {
            "name": "report",
            "command": "echo unique-private-text",
            "timeout": 300,
            "schedule": "",
        }

    def post(self, action, status=200, **fields):
        response = self.client.post(
            self.url, {"action": action, **fields}, content_type="application/json"
        )
        self.assertEqual(response.status_code, status, response.content)
        return response.json()

    def create(self, **changes):
        pk = self.post("create", **{**self.payload, **changes})["id"]
        return ServiceJob.objects.get(pk=pk)

    def start(self):
        job = self.create()
        pk = self.post("run", id=job.pk, revision=1)["run"]
        return ServiceJobRun.objects.get(pk=pk)

    def test_job_is_one_isolated_task_from_applied_deployment(self):
        self.app.environment = {"MODE": "draft"}
        self.app.save()
        run = self.start()
        sweep(self.engine)
        service = self.engine.get_service(resource_name(run))
        spec = self.engine.services[service.id]["spec"]
        payload = create_kwargs(spec)
        self.assertEqual(
            payload["mode"], {"ReplicatedJob": {"MaxConcurrent": 1, "TotalCompletions": 1}}
        )
        self.assertNotIn("update_config", payload)
        self.assertEqual(payload["task_template"]["RestartPolicy"]["Condition"], "none")
        self.assertEqual(spec.env["MODE"], "applied")
        self.assertEqual(spec.networks, (self.deployment.spec["network"],))
        self.assertFalse(spec.mounts or spec.network_aliases or spec.ports or spec.healthcheck)
        self.assertEqual(spec.labels["traefik.enable"], "false")
        self.assertEqual(spec.command, ("/bin/sh", "-c"))
        self.assertEqual(spec.args, (self.payload["command"],))
        self.assertEqual(spec.resources.memory_mb, 64)
        sweep(self.engine)
        run.refresh_from_db()
        self.assertEqual(run.state, "running")
        self.assertEqual(self.engine.get_service(service_name(self.app)).replicas_desired, 2)

    def test_failed_task_retains_encrypted_history_and_exit_code_after_delete(self):
        run = self.start()
        sweep(self.engine)
        self.engine.log_lines[resource_name(run)] = ["private-output"]
        task = SwarmOrchestrator._parse_tasks(
            [{"Status": {"State": "failed", "ContainerStatus": {"ExitCode": 7}}}]
        )[0]
        with patch.object(self.engine, "service_tasks", return_value=[task]):
            sweep(self.engine)
        self.assertIsNone(self.engine.get_service(resource_name(run)))
        self.post("delete", id=run.job_id, revision=1)
        row = self.client.get(self.url).json()["runs"][0]
        self.assertEqual((row["state"], row["exit_code"], row["job_id"]), ("failed", 7, None))
        self.assertNotIn("output", row)
        self.assertEqual(self.client.get(f"{self.url}{run.pk}/").json()["output"], "private-output")
        with connection.cursor() as cursor:
            cursor.execute("SELECT command, output FROM deployments_servicejobrun")
            for value in cursor.fetchone():
                self.assertTrue(value.startswith("enc:v1:"))
        self.assertNotIn("unique-private-text", str(list(AuditEvent.objects.values())))
        self.assertNotIn("private-output", str(list(self.app.events.values())))

    def test_completion_survives_cleanup_failure_and_restarts_without_replay(self):
        run = self.start()
        sweep(self.engine)
        service = self.engine.get_service(resource_name(run))
        task = replace(self.engine.service_tasks(service.id)[0], state="complete", exit_code=0)
        with (
            patch.object(self.engine, "service_tasks", return_value=[task]),
            patch.object(self.engine, "remove_service", side_effect=OrchestratorError("offline")),
        ):
            sweep(self.engine)
        self.assertEqual(usage(self.scope)["memory_mb"], 192)
        self.engine.remove_service(service.id)
        sweep(self.engine)
        run.refresh_from_db()
        self.assertEqual(run.state, "succeeded")
        self.assertEqual(usage(self.scope)["memory_mb"], 128)

    def test_schedule_runs_once_per_minute_and_skips_overlaps(self):
        job = self.create(schedule="* * * * *")
        slot = job.last_slot + timedelta(minutes=1)
        for offset in [0, 0, 1]:
            schedule_job(job.pk, self.scope.pk, slot + timedelta(minutes=offset))
        self.assertEqual(list(job.runs.values_list("state", flat=True)), ["skipped", "queued"])
        self.post("pause", id=job.pk, revision=1)
        schedule_job(job.pk, self.scope.pk, slot + timedelta(minutes=2))
        self.assertEqual(job.runs.count(), 2)
        self.post("resume", id=job.pk, revision=2)
        self.post("update", id=job.pk, revision=3, **{**self.payload, "command": "echo changed"})
        self.assertEqual(job.runs.get(state="queued").command, self.payload["command"])

    def test_input_validation_and_stale_changes(self):
        for schedule in ["0 5", "*/0 * * * *", "65 * * * *", "* junk * * *"]:
            self.post("create", 400, **{**self.payload, "schedule": schedule})
        self.post("create", 400, **{**self.payload, "command": "  "})
        self.post("create", 400, **{**self.payload, "timeout": 9})
        job = self.create()
        self.post("create", 409, **self.payload)
        self.post("update", 409, revision=0, id=job.pk, **self.payload)
        self.assertTrue(cron_match("*/5 4 * * *")(timezone.now().replace(hour=4, minute=15)))
        self.assertFalse(cron_match("*/5 4 * * *")(timezone.now().replace(hour=4, minute=16)))

    def test_quota_conflict_duplicate_run_and_cancellation(self):
        job = self.create()
        self.scope.max_memory_mb = 150
        self.scope.save()
        self.post("run", 409, id=job.pk, revision=1)
        self.scope.max_memory_mb = 192
        self.scope.save()
        pk = self.post("run", id=job.pk, revision=1)["run"]
        self.post("run", 409, id=job.pk, revision=1)
        self.post("delete", 409, id=job.pk, revision=1)
        self.post("cancel", id=pk)
        sweep(self.engine)
        self.assertEqual(job.runs.get().state, "cancelled")
        self.assertEqual(usage(self.scope)["memory_mb"], 128)

    def test_timeout_and_foreign_service_protection(self):
        run = self.start()
        sweep(self.engine)
        ServiceJobRun.objects.update(started_at=timezone.now() - timedelta(hours=1))
        sweep(self.engine)
        run.refresh_from_db()
        self.assertEqual(run.state, "timed_out")
        second = self.post("run", id=run.job_id, revision=1)["run"]
        second = ServiceJobRun.objects.get(pk=second)
        spec = self.engine.services[self.engine.get_service(service_name(self.app)).id]["spec"]
        self.engine.create_service(replace(spec, name=resource_name(second)))
        sweep(self.engine)
        second.refresh_from_db()
        self.assertEqual(second.state, "failed")
        self.assertIsNotNone(self.engine.get_service(resource_name(second)))

    def test_stopped_service_blocks_jobs(self):
        self.app.runtime.stopped = True
        self.app.runtime.save()
        job = self.create()
        self.post("run", 409, id=job.pk, revision=1)
        self.assertIn("Deploy", self.client.get(self.url).json()["blocked"])

    def test_permission_revocation_stops_dispatch_and_hides_output(self):
        operator = get_user_model().objects.create_user("operator", is_staff=True)
        self.client.force_login(operator)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        role = create_role(
            "Operator", "", ["services.view", "services.manage_jobs", "services.use_terminal"]
        )
        access = TeamMemberAccess.objects.create(user=operator, role=role)
        run = self.start()
        access.overrides = {"services.use_terminal": False}
        access.save()
        self.post("create", 403, **self.payload)
        self.assertEqual(self.client.get(f"{self.url}{run.pk}/").status_code, 403)
        sweep(self.engine)
        run.refresh_from_db()
        self.assertEqual(run.state, "cancelled")
        self.assertIsNone(self.engine.get_service(resource_name(run)))

    def test_managed_instances_are_excluded(self):
        self.app.database_engine = "postgres"
        self.app.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.get(f"/apps/{self.app.pk}/jobs/").status_code, 404)
