from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.deployments import workloads
from apps.deployments.models import Application, Deployment, Environment, Project, SourceConnection
from apps.deployments.queueing import create_deployment
from apps.deployments.reconciliation import inspect_service
from apps.deployments.scheduling import usage
from apps.deployments.services import service_name
from apps.deployments.tasks import _run
from orchestrator.fake import FakeOrchestrator
from orchestrator.spec import ServiceSpec


class WorkloadTests(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(LOCK_DIR=root, BUILD_LOG_DIR=root, READINESS_DIR=""))
        FakeOrchestrator.reset()
        self.addCleanup(FakeOrchestrator.reset)
        self.engine = FakeOrchestrator()
        self.engine.set_swarm()
        self.engine.add_node("worker")
        for module in ["services", "workload_api", "service_deletion"]:
            self.enterContext(
                patch(f"apps.deployments.{module}.get_orchestrator", return_value=self.engine)
            )
        self.scope = Environment.objects.create(
            name="A", slug="a", project=Project.objects.create(name="A", slug="a")
        )
        self.registry = SourceConnection.objects.create(
            kind="registry", name="Docker", host="docker.io", credential="private", username="user"
        )
        self.app = self.new("api")
        self.client.force_login(get_user_model().objects.create_superuser("owner"))
        self.url = f"/api/ui/v1/services/{self.app.pk}/workload/"
        self.created = []
        tasks = self.engine.service_tasks
        create = self.engine.create_service
        self.fail = set()

        def create_step(spec):
            self.created.append(spec)
            return create(spec)

        def task_state(sid):
            spec = self.engine.services[sid]["spec"]
            result = tasks(sid)
            if spec.single_run:
                return [
                    replace(
                        t,
                        state="complete",
                        exit_code=int(spec.labels["bumblecd.component"] in self.fail),
                    )
                    for t in result
                ]
            return result

        self.enterContext(patch.object(self.engine, "create_service", side_effect=create_step))
        self.enterContext(patch.object(self.engine, "service_tasks", side_effect=task_state))

    def new(self, name):
        return Application.objects.create(
            slug=name,
            scope=self.scope,
            image="alpine:3.22",
            connection=self.registry,
            environment={"KEY": "secret-value"},
            memory_mb=64,
            cpu_millicores=100,
        )

    def save(self, *steps, deps=(), app=None, status=200, **extra):
        app = app or self.app
        response = self.client.post(
            f"/api/ui/v1/services/{app.pk}/workload/",
            {
                "steps": [
                    dict(name=s.replace("_", "-"), phase=s, command="echo private-command")
                    if isinstance(s, str)
                    else s
                    for s in steps
                ],
                "dependencies": [{"service": pk} for pk in deps],
                "revision": app.workload_revision,
                **extra,
            },
            content_type="application/json",
        )
        self.assertEqual(response.status_code, status, response.content)
        app.refresh_from_db()
        return response

    def run_job(self, app=None, operation="deploy", target=None, expected="submitted"):
        job = create_deployment(app or self.app, operation, target=target)
        _run(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, expected, job.error)
        return job

    def test_encrypted_snapshot_order_isolation_and_logs(self):
        self.save(
            "post_deploy",
            dict(phase="companion", name="redis", image="redis:8"),
            dict(
                phase="pre_deploy", name="migrate", command="echo private-command", inherit_env=True
            ),
            "init",
        )
        job = create_deployment(self.app, "deploy")
        self.save()
        _run(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "submitted", job.error)
        self.assertEqual(
            [s.labels.get("bumblecd.component", "main") for s in self.created],
            ["init", "migrate", "redis", "main", "post-deploy"],
        )
        init, migrate, redis, main, post = self.created
        self.assertEqual(migrate.env, self.app.environment)
        self.assertTrue(init.single_run and post.single_run)
        self.assertFalse(redis.registry_auth)
        self.assertFalse(redis.env)
        self.assertFalse(redis.mounts or redis.ports or redis.network_aliases)
        self.assertEqual(redis.networks, main.networks[:1])
        self.assertEqual(redis.resources.memory_mb, 128)
        self.assertEqual(len(self.engine.services), 2)
        self.engine.set_logs(redis.name, ["secret-value hello"])
        result = self.client.get(self.url + "redis/logs/")
        self.assertNotContains(result, "secret-value")
        self.assertContains(result, "hello")
        with connection.cursor() as cursor:
            cursor.execute("select spec from deployments_deployment where id=%s", [job.pk])
            self.assertNotIn("private-command", cursor.fetchone()[0])
        self.assertTrue(self.client.get(self.url).json()["pending"])

    def test_health_gate_releases_worker_and_rechecks_live_dependency(self):
        db = self.new("db")
        self.save(deps=[db.pk])
        with patch("apps.deployments.tasks.deploy_application.schedule") as retry:
            job = self.run_job(expected="queued")
            retry.assert_called_once()
            self.assertFalse(self.created)
            self.run_job(db)
            _run(job.pk)
            self.assertEqual(retry.call_count, 2)
            inspect_service(db.pk, self.engine, set())
            _run(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "submitted", job.error)
        self.engine.set_running(service_name(db), 0)
        bad = create_deployment(self.app, "deploy")
        Deployment.objects.filter(pk=bad.pk).update(created_at=timezone.now() - timedelta(hours=1))
        _run(bad.pk)
        bad.refresh_from_db()
        self.assertIn("Dependency timeout", bad.error)

    def test_permission_scope_cycle_quota_and_concurrency(self):
        self.assertContains(self.client.get(f"/apps/{self.app.pk}/workload/"), "workload")
        other = self.new("other")
        self.save(deps=[self.app.pk], status=409)
        self.save(deps=[other.pk])
        self.save(app=other, deps=[self.app.pk], status=409)
        self.save(revision=0, status=409)
        other.scope = Environment.objects.create(slug="b", name="B", project=self.scope.project)
        other.save()
        self.save(deps=[other.pk], status=409)
        self.save("init", "init", status=400)
        self.save(dict(phase="init", name="setup"), status=400)
        self.save(dict(phase="companion", name="side", shared_volume="/host"), status=409)
        self.save("companion", "pre_stop", "init")
        self.assertEqual(usage(self.scope)["services"], 3)
        self.assertEqual(usage(self.scope)["memory_mb"], 320)
        self.scope.max_services = 2
        self.scope.save()
        self.save("companion", "init", status=409)
        self.client.force_login(get_user_model().objects.create_user("operator", is_staff=True))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.save(status=403)

    def test_failure_policies_cleanup_and_previous_revision(self):
        self.save("companion", "pre_stop")
        original = self.run_job()
        self.fail.add("init")
        self.save("init")
        self.run_job(expected="failed")
        self.assertEqual(len(self.engine.services), 2)
        self.assertEqual(self.app.runtime.applied_id, original.pk)
        self.save(dict(phase="init", name="init", command="false", failure="continue"))
        self.run_job()
        self.assertEqual(len(self.engine.services), 1)
        self.run_job(operation="rollback", target=original)
        self.assertEqual(len(self.engine.services), 2)
        self.run_job(operation="restart")
        self.run_job(operation="stop")
        self.assertEqual(self.created[-1].labels["bumblecd.component"], "pre-stop")
        self.assertEqual(len(self.engine.services), 1)

    def test_companion_recovery_does_not_repeat_init_and_ignores_foreign_services(self):
        self.save("init", "companion")
        self.run_job()
        name = workloads.address(self.app.pk, "companion")
        self.engine.remove_service(name)
        inspect_service(self.app.pk, self.engine, set())
        self.assertIsNotNone(self.engine.get_service(name))
        self.assertEqual(sum(s.single_run for s in self.created), 1)
        self.engine.remove_service(name)
        sid = self.engine.create_service(ServiceSpec(name=name, image="busybox"))
        self.run_job(expected="failed")
        self.assertEqual(self.engine.get_service(name).id, sid)

    def test_failed_post_deploy_removes_new_group_and_rollback_uses_target(self):
        self.save("companion", "post_deploy", "rollback")
        self.fail.add("post-deploy")
        self.run_job(expected="failed")
        self.assertFalse(self.engine.services)
        self.fail.clear()
        previous = self.run_job()
        self.save()
        self.run_job()
        self.run_job(operation="rollback", target=previous)
        self.assertIn("rollback", [s.labels.get("bumblecd.component") for s in self.created])

    def test_shared_volume_is_verified_and_pinned(self):
        self.app.storage.create(
            name="cache", source="owned-disk", node="worker-node", target="/data"
        )
        self.save(dict(phase="companion", name="sync", shared_volume="/data"))
        with patch("apps.deployments.storage.verify_volume") as verify:
            self.run_job()
        verify.assert_called_once_with("worker-node", "owned-disk")
        side, primary = self.created
        self.assertEqual(side.mounts, primary.mounts)
        self.assertIn("node.id == worker-node", side.placement.constraints)

    def test_standard_rollback_restores_previous_group(self):
        self.save("companion", "rollback")
        first = self.run_job()
        self.save()
        self.run_job()
        rollback = self.run_job(operation="rollback")
        self.assertEqual(rollback.rollback_target_id, first.pk)
        self.assertEqual(len(self.engine.services), 2)

    def test_cleanup_interrupted_checks_ownership(self):
        self.save("init")
        job = create_deployment(self.app, "deploy")
        spec = workloads.component(
            job, ServiceSpec(name="api", image=self.app.image), workloads.steps(job, "init")[0]
        )
        self.engine.create_service(spec)
        other = replace(spec, name=spec.name + "-other", labels={})
        self.engine.create_service(other)
        workloads.cleanup_interrupted(self.engine, job)
        self.assertIsNone(self.engine.get_service(spec.name))
        self.assertIsNotNone(self.engine.get_service(other.name))

    def test_timeout_is_bounded_and_steps_cleaned_up(self):
        self.save("init")
        with patch("apps.deployments.workloads.time", monotonic=iter([0, 200]).__next__):
            result = self.run_job(expected="failed")
        self.assertIn("timed out", result.error)
        self.assertFalse(self.engine.services)
