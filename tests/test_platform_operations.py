import hashlib
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from apps.deployments import database_backups, recovery
from apps.deployments.models import (
    ArchiveCheck,
    DatabaseBackupRun,
    Environment,
    Fleet,
    Incident,
    ServiceRuntime,
)
from apps.deployments.queueing import DeploymentConflict, create_deployment
from apps.deployments.reconciliation import report
from orchestrator import kubernetes
from tests.test_operations import OperationsFixture

YAML = """apiVersion: bumblecd.io/v1
kind: Stack
metadata: {name: web}
services:
  web: {image: nginx:alpine, port: 80}
"""
CONFIG = dict(api="https://east.example.org", namespace="demo", token_file="/token", ca_file="/ca")


class PlatformTests(OperationsFixture, TestCase):
    def test_rebalance_requires_skew_and_spare_budget_then_observes_cooldown(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments.maintenance import imbalance, rebalance
        from apps.deployments.models import Deployment
        from orchestrator.types import ServiceInfo, TaskInfo

        app = self.app
        applied = Deployment.objects.create(application=app, state="submitted", spec={})
        Deployment.objects.filter(pk=applied.pk).update(created_at=timezone.now() - timedelta(days=2))
        ServiceRuntime.objects.create(application=app, applied=applied, state="healthy")
        other = self.engine.add_node("new")
        live = ServiceInfo("s", "app", app.image, "replicated", 2, 2, rolling_stateless=True,
                           labels={"bumblecd.app-id": str(app.pk), "bumblecd.deployment-id": str(applied.pk)})
        tasks = [TaskInfo(str(i), "s", self.node.id, i, "running", "running") for i in (1, 2)]
        with (patch.object(self.engine, "get_service", return_value=live),
              patch.object(self.engine, "service_tasks", return_value=tasks)):
            app.minimum_available = 2
            self.assertIsNone(imbalance(self.engine, app))
            app.minimum_available = 1
            task = tasks.pop()
            tasks.append(TaskInfo("b", "s", other.id, 2, "running", "running"))
            self.assertIsNone(imbalance(self.engine, app))
            tasks[-1] = task
            pk = rebalance(self.engine, [app.pk])
            job = Deployment.objects.get(pk=pk)
            self.assertEqual(job.operation, "restart")
            self.assertEqual(job.spec["rebalance"]["revision"], applied.pk)
            Deployment.objects.filter(pk=pk).update(state="submitted")
            self.assertIsNone(rebalance(self.engine, [app.pk]))

    def test_restricted_swarm_profile_is_part_of_the_approved_revision(self):
        from apps.deployments.services import make_spec
        from orchestrator.convert import container_spec

        self.post("policies", "admission", id=self.env.pk, revision=0, hardened=True)
        with self.assertRaises(DeploymentConflict):
            create_deployment(self.app, "deploy")
        self.app.container_user = "1000"
        job = create_deployment(self.app, "deploy")
        config = container_spec(make_spec(job, self.app.image))
        self.assertTrue(config["ReadOnly"])
        self.assertEqual(config["CapabilityDrop"], ["ALL"])
        self.assertEqual(config["User"], "1000")

    def test_recovery_export_requires_verified_data_and_detects_tampering(self):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from django.core.management import CommandError

        from apps.core.crypto import decrypt
        from apps.deployments.management.commands.recovery_bundle import (
            collect,
            inspect,
            reconstruct,
        )

        with TemporaryDirectory() as directory, self.settings(DATA_DIR=Path(directory)):
            root = Path(directory) / "export"
            self.app.database_engine = "postgres"
            self.app.environment = {"TOKEN": "not-in-clear"}
            self.app.save()
            backup = DatabaseBackupRun.objects.create(application=self.app, state="ready", size=4,
                                                      checksum=hashlib.sha256(b"demo").hexdigest())
            path = database_backups.archive_path(backup)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"demo")
            collect(root, self.env.project)
            self.assertNotIn("not-in-clear", (root / "inventory.enc").read_text())
            self.assertEqual(len(inspect(root)), 1)
            dest = Path(directory) / "another-host"
            reconstruct(root, dest)
            with closing(sqlite3.connect(dest / "bumblecd.sqlite3")) as copy:
                token, = copy.execute("SELECT environment FROM deployments_application").fetchone()
                self.assertEqual(json.loads(decrypt(token.removeprefix("enc:v1:"))), self.app.environment)
                self.assertEqual(copy.execute("SELECT COUNT(*) FROM auth_user").fetchone(), (0,))
                self.assertEqual(copy.execute("SELECT storage_key FROM deployments_databasebackuprun").fetchone(), ("",))
            self.assertEqual((dest / "database-backups" / path.name).read_bytes(), b"demo")
            with self.assertRaises(FileExistsError):
                reconstruct(root, dest)
            from apps.core.backups import copy_database
            from apps.deployments.management.commands import recovery_bundle

            full = Path(directory) / "installation"
            with patch.object(recovery_bundle, "dump_database", lambda path: copy_database(dest / "bumblecd.sqlite3", path)):
                collect(full, None)
            second = Path(directory) / "second-host"
            reconstruct(full, second)
            self.assertTrue((second / "bumblecd.sqlite3").is_file())
            self.assertEqual((second / "database-backups" / path.name).read_bytes(), b"demo")
            (root / "database-backups" / path.name).write_bytes(b"test")
            with self.assertRaises(CommandError):
                inspect(root)

    def test_ha_standby_checks_lease_exclusion_and_takeover(self):
        from contextlib import contextmanager

        from apps.core import ha

        active = set()
        sessions = []

        @contextmanager
        def lease(name):
            if name in active:
                raise ha.LockBusy(name)
            active.add(name)
            try:
                yield lambda: sessions.append(name)
            finally:
                active.remove(name)

        with patch.object(ha, "operation_lock", lease):
            self.assertTrue(ha.election_drill())
        self.assertEqual(len(sessions), 2)
        self.assertEqual(sessions[0], sessions[1])
        self.assertNotIn("service-controller", sessions)
        with patch.object(ha, "operation_lock"):
            self.assertFalse(ha.election_drill())

    def test_ha_witness_checks_local_mount_and_never_exposes_secrets(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from apps.core import ha

        with (TemporaryDirectory() as tmp, self.settings(HA=True, DATA_DIR=Path(tmp), REDIS_URL="private"),
              patch.object(ha, "_last", None), patch.object(ha, "broker") as broker):
            ha.record("leader")
            client = broker.return_value
            key, payload = client.set.call_args.args
            client.scan_iter.return_value = [key]
            client.get.return_value = payload
            report = ha.status()
            self.assertTrue(report["workers"][0]["shared"])
            self.assertNotIn("private", str(report))
            self.assertNotIn("marker", str(report))
            with self.settings(DATA_DIR=Path(tmp) / "other"):
                self.assertFalse(ha.status()["workers"][0]["shared"])

    def test_peer_delegation_checks_target_member_and_review_actor(self):
        member = get_user_model().objects.create_user("delegate", is_staff=True)
        cfg = {"url": "https://peer.example", "token_file": "/mounted", "deploy": True,
               "members": {str(member.pk): "view"}}
        url = "/api/ui/v1/cluster/peers/"
        def send(**data):
            return self.client.post(url, data, content_type="application/json")

        with (self.settings(SWARM_TARGETS={"west": cfg}), patch("apps.deployments.remote.call") as call,
              patch("apps.deployments.remote.has_permission", return_value=True)):
            call.return_value = {"services": [dict(id=1, slug="app", project="demo", environment="testing",
                                                  image="nginx", replicas=1, latest_deployment=None)]}
            review = send(action="inspect", target="west").json()["services"][0]["review"]
            self.client.force_login(member)
            self.assertEqual(send(action="inspect", target="east").status_code, 403)
            self.assertNotIn("review", send(action="inspect", target="west").json()["services"][0])
            cfg["members"][str(member.pk)] = "deploy"
            self.assertEqual(send(action="deploy", review=review).status_code, 403)
            token = send(action="inspect", target="west").json()["services"][0]["review"]
            cfg["members"].clear()
            self.assertEqual(send(action="deploy", review=token).status_code, 403)
            self.assertEqual(call.call_count, 3)

    def test_worker_idle_window_resets_on_busy_or_missing_samples_and_checks_cloud_identity(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments import worker_pool
        from apps.deployments.scheduling import PolicyError
        from orchestrator.types import TaskInfo

        node = self.engine.add_node("idle", address="10.0.1.8", labels={
            "bumblecd.pool": "workers", "bumblecd.instance": "i-test", "bumblecd.disposable": "true",
        })
        start = timezone.now()

        def sample(minutes, busy=False):
            tasks = [TaskInfo("p", "x", node.id, 1, "running", "running")] if busy else []
            with patch.object(worker_pool.timezone, "now", return_value=start + timedelta(minutes=minutes)):
                return worker_pool.idle_candidate(self.engine, [node], tasks, 15)

        self.assertEqual(sample(0), "stable")
        self.assertEqual(sample(5, True), "stable")
        for minute in (10, 15, 30, 35, 40):
            self.assertEqual(sample(minute), "stable")
        self.assertEqual(sample(45), "drain:i-test")
        instance = dict(InstanceId="i-test", State={"Name": "running"}, PrivateIpAddress="10.0.1.9",
                        Tags=[{"Key": "aws:autoscaling:groupName", "Value": "workers"}])
        with patch.object(worker_pool.boto3, "client") as ec2:
            ec2.return_value.describe_instances.return_value = dict(Reservations=[dict(Instances=[instance])])
            config = {"group": "workers", "region": "test"}
            with self.assertRaises(PolicyError):
                worker_pool.verify_instance(self.engine, config, "i-test")
            instance["PrivateIpAddress"] = node.address
            self.assertEqual(worker_pool.verify_instance(self.engine, config, "i-test"), node)

    def test_worker_pool_caps_growth_and_only_retires_explicitly_drained_workers(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments import maintenance, worker_pool
        from apps.deployments.scheduling import PolicyError
        from orchestrator.types import ServiceInfo, TaskInfo

        config = dict(group="workers", cluster="fake-cluster-id", minimum=1, maximum=3, hourly_cents=10, budget_cents=20)
        group = dict(AutoScalingGroupName="workers", Tags=[dict(Key="bumblecd-pool", Value=config["cluster"])],
                     DesiredCapacity=2, MinSize=1, MaxSize=5, Instances=[
                         dict(InstanceId=i, HealthStatus="Healthy", LifecycleState="InService") for i in ["i-a", "i-b"]
                     ])
        for instance in ("i-a", "i-b"):
            node = self.engine.add_node(instance, labels={"bumblecd.pool": "workers", "bumblecd.instance": instance,
                                                         "bumblecd.retire": "true"})
        def propose():
            return worker_pool.proposal(self.engine, group, config)
        self.assertEqual(propose(), "stable")
        service = ServiceInfo("x", "web", "nginx", "replicated", 1, 0, labels={"bumblecd.managed": "true"})
        task = TaskInfo("p", "x", "", 1, "pending", "running", updated_at=timezone.now() - timedelta(minutes=5))
        with (patch.object(self.engine, "list_services", return_value=[service]),
              patch.object(self.engine, "active_tasks", return_value=[task])):
            self.assertEqual(propose(), "limited")
            config["budget_cents"] = 30
            self.assertEqual(propose(), "grow:3")
        maintenance.transition(self.engine, node.id, "drain")
        self.assertEqual(propose(), "retire:i-b")
        maintenance.transition(self.engine, node.id, "resume")
        self.assertEqual(propose(), "stable")
        with self.assertRaises(PolicyError):
            maintenance.transition(self.engine, self.engine.add_node("manager", role="manager").id, "drain")

    def test_alert_deduplication_maintenance_escalation_and_topology(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments import alerts, insights, telemetry

        now = timezone.now()
        for i in (30, 0):
            self.app.samples.create(collected_at=now - timedelta(seconds=i),
                                    data={"requests": 3, "errors": 20, "replicas": {"one": {"cpu": 12}}})
        rule = {"metric": "errors", "above": 5, "service": self.app.pk, "mute_hours_utc": [now.hour],
                "notify": [{"url": "https://example.org"}, {"after_minutes": 10}]}
        with patch.object(alerts, "deliver") as send:
            alerts.check("availability", rule, now)
            send.assert_not_called()
            rule["mute_hours_utc"] = []
            alerts.check("availability", rule, now)
            alerts.check("availability", rule, now)
            send.assert_called_once()
            incident = Incident.objects.get()
            self.assertEqual(incident.occurrences, 3)
            insights.track(ServiceRuntime.objects.create(application=self.app, state="healthy"), now)
            node = list(telemetry.topology(self.env.pk))[0]
            self.assertEqual((node["cpu"], node["failures"], node["domains"]), (12, 1, ["api.example.net"]))
            insights.acknowledge(incident.pk)
            with patch.object(alerts, "evaluate", return_value=20):
                alerts.check("availability", rule, now + timedelta(minutes=15))
            send.assert_called_once()
            rule["above"] = 22
            alerts.check("availability", rule, now)
            self.assertIsNotNone(Incident.objects.get().resolved_at)

    @override_settings(TELEMETRY={"loki": {"selector": '{job="web"}'}})
    def test_provider_queries_are_bounded_and_never_expose_span_attributes(self):
        from apps.deployments import telemetry

        with patch.object(telemetry, "read") as read:
            read.return_value = {"data": {"result": []}}
            telemetry.logs({"query": 'a" |= "b', "minutes": 5})
            self.assertEqual(read.call_args.args[2]["query"], r'{job="web"} |= "a\" |= \"b"')
            span = dict(name="GET", spanId="1", startTimeUnixNano="100", endTimeUnixNano="1000100",
                        attributes=["sensitive"])
            read.return_value = {"batches": [{"resource": {}, "scopeSpans": [{"spans": [span]}]}]}
            result = telemetry.trace("a" * 32)
            self.assertEqual(result[0]["duration"], 1)
            self.assertNotIn("sensitive", str(result))

    def test_pinned_image_checks_fail_closed_and_save_validated_sbom(self):
        from pathlib import Path
        from subprocess import CalledProcessError
        from tempfile import TemporaryDirectory

        from apps.deployments import image_checks
        from apps.deployments.scheduling import PolicyError

        policy = dict(scan=True, signed=True)
        image = "demo@sha256:" + "a" * 64
        with TemporaryDirectory() as tmp, self.settings(COSIGN_PUBLIC_KEY="/key", DATA_DIR=Path(tmp)):
            with self.assertRaises(PolicyError):
                image_checks.check(policy, {"image": "demo:latest"}, "demo:latest")
            with patch("subprocess.run", side_effect=CalledProcessError(1, "cosign")), self.assertRaises(PolicyError):
                image_checks.check(policy, {"image": image}, image)

            def run(argv, **kwargs):
                if argv[0] == "trivy":
                    Path(argv[-2]).write_text('{"bomFormat":"CycloneDX"}')
            with patch("subprocess.run", side_effect=run) as command:
                image_checks.check(policy, {"image": image}, image)
                self.assertEqual(command.call_count, 2)
            self.assertEqual(len(list(Path(tmp).rglob("*.cdx.json"))), 1)

    def test_git_repair_only_allows_opted_in_healthy_nonsecret_drift(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments import fleets

        self.post("stacks", "plan", scope=self.env.pk, target="swarm", yaml=YAML)
        plan = Fleet.objects.get().plans.get()
        self.post("stacks", "apply", id=plan.pk)
        plan.refresh_from_db()
        fleet = plan.fleet
        app = fleet.members.get()
        job = app.deployments.get()
        job.state = "submitted"
        job.save()
        ServiceRuntime.objects.update_or_create(application=app, defaults={"applied": job})
        app.port = 81
        app.save()
        plan.revision = fleet.revision = "a" * 40
        fleet.automatic = True
        plan.applied_at = timezone.now() - timedelta(hours=1)
        self.assertFalse(fleets.repairable(fleet, plan))
        with self.settings(GITOPS_REPAIR_FLEETS=[str(fleet.pk)]):
            self.assertTrue(fleets.repairable(fleet, plan))
            app.environment = {"TOKEN": "changed"}
            app.save()
            self.assertFalse(fleets.repairable(fleet, plan))

    def test_deployment_review_holds_worker_and_requires_single_decision(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments import guardrails, reconciliation, tasks

        self.post("policies", "admission", id=self.env.pk, revision=0, review=True)
        job = create_deployment(self.app, "deploy")
        self.assertEqual(job.approval, "pending")
        tasks._execute(job.pk)
        self.assertEqual(list(guardrails.reviews())[0]["id"], job.pk)
        self.post("policies", "reject", id=job.pk)
        self.post("policies", "approve", 400, id=job.pk)
        job.refresh_from_db()
        self.assertEqual(job.state, "failed")
        job = create_deployment(self.app, "deploy")
        job.created_at = job.updated_at = timezone.now() - timedelta(days=2)
        type(job).objects.filter(pk=job.pk).update(created_at=job.created_at, updated_at=job.updated_at)
        reconciliation.recover_job(job)
        job.refresh_from_db()
        self.assertEqual(job.approval, "expired")
        job = create_deployment(self.app, "deploy")
        with patch("apps.deployments.stacks.runs.enqueue") as send, self.captureOnCommitCallbacks(execute=True):
            self.post("policies", "approve", id=job.pk)
            self.post("policies", "approve", 400, id=job.pk)
        send.assert_called_once_with(job)
        self.assertEqual(list(guardrails.reviews()), [])

    @override_settings(KUBE_TARGETS={"east": CONFIG})
    def test_rejects_unapproved_class_hostname_and_invalid_placement(self):
        for extra in ("ingress: api.example.org", "placement: {gpu: -1}", "placement: {priority: system}",
                      "placement: {near: missing}", "batch: {deadline: -1}"):
            self.post("stacks", "plan", 400, scope=self.env.pk, target="kubernetes:east",
                      yaml=YAML.replace("port: 80", "port: 80, " + extra))

    def test_apply_plan_token_is_scoped_and_idempotent(self):
        from io import StringIO

        from django.core.management import call_command
        from django.core.management.base import CommandError
        from django.urls import reverse

        from apps.core.models import APIToken

        self.post("stacks", "plan", scope=self.env.pk, target="swarm", yaml=YAML)
        plan = Fleet.objects.get().plans.get()
        url = reverse("api:apply_plan", args=[plan.pk])
        with self.assertRaises(CommandError):
            call_command("create_api_token", "--name", "ci", "--scope", "apply-plan")
        output = StringIO()
        call_command("create_api_token", "--name", "ci", "--scope", "apply-plan",
                     "--plan", str(plan.pk), stdout=output)
        auth = {"Authorization": "Bearer " + output.getvalue().split()[-1]}
        other = reverse("api:apply_plan", args=[plan.pk + 1])
        self.assertEqual(self.client.post(other, headers=auth).status_code, 403)
        self.assertEqual(self.client.get(reverse("api:services"), headers=auth).status_code, 403)
        self.assertEqual(self.client.post(url, {"yaml": "override"}, headers=auth).status_code, 400)
        response = self.client.post(url, {}, headers=auth, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(response.json()["deployments"]), 1)
        self.assertEqual(self.client.post(url, headers=auth).json(), response.json())
        with self.assertRaises(CommandError):
            call_command("create_api_token", "--name", "ci", "--scope", "apply-plan", "--plan", str(plan.pk))
        cluster = reverse("api:cluster")
        self.assertEqual(self.client.get(cluster, headers=auth).status_code, 403)
        _, raw = APIToken.issue("cluster", ["cluster"])
        with patch("apps.deployments.automation.get_orchestrator", return_value=self.engine):
            result = self.client.get(cluster, headers={"Authorization": "Bearer " + raw}).json()
        self.assertEqual(result, {"nodes": 1, "ready": 1, "managers": 0, "services": 0, "converged": 0})

    def test_capacity_explains_placement_cap_and_live_reservations(self):
        from apps.deployments.scheduling import capacity_explanation
        from orchestrator.spec import Placement, Resources, ServiceSpec
        from orchestrator.types import TaskInfo

        nodes = [self.engine.add_node(f"spot-{i}", labels={"pool": "spot"}) for i in range(3)]
        tasks = [
            TaskInfo("t1", "target", nodes[0].id, 1, "running", "running"),
            TaskInfo("t2", "other", nodes[1].id, 1, "running", "running", reservations={"NanoCPUs": 4_000_000_000}),
            TaskInfo("t3", "other", nodes[2].id, 2, "running", "running", reservations={"MemoryBytes": 4096 * 2**20}),
        ]
        spec = ServiceSpec(name="api", image="alpine:3", resources=Resources(reserve_cpus=1, reserve_memory_mb=256),
                           placement=Placement(constraints=("node.labels.pool == spot",), max_per_node=1))
        with patch.object(self.engine, "active_tasks", return_value=tasks):
            message = capacity_explanation(self.engine, "target", spec)
        for reason in ("placement mismatch", "replica cap reached", "insufficient CPU", "insufficient memory"):
            self.assertIn("1 " + reason, message)

    def test_private_log_search(self):
        from django.db import connection

        self.post("logs", "save", status=400, name="Invalid", minutes=123)
        self.post("logs", "save", name="Timeouts", query="private-filter", scope=self.env.pk, minutes="60")
        self.post("logs", "save", status=409, name="Timeouts")
        url = self.url + "inspect/"
        row, = self.client.get(url).json()["searches"]
        self.assertEqual(row["query"], "private-filter")
        self.assertEqual(row["minutes"], 60)
        with connection.cursor() as cursor:
            cursor.execute("SELECT filters FROM deployments_savedlogsearch")
            encrypted, = cursor.fetchone()
            self.assertTrue(encrypted.startswith("enc:v1:"))
            self.assertNotIn("private-filter", encrypted)
        self.client.force_login(get_user_model().objects.create_superuser("other-owner"))
        self.assertEqual(self.client.get(url).json()["searches"], [])
        self.post("logs", "remove", status=404, id=row["id"])
        self.client.force_login(self.owner)
        self.post("logs", "remove", id=row["id"])
        self.assertEqual(self.client.get(url).json()["searches"], [])

    @override_settings(KUBE_TARGETS={"east": CONFIG})
    def test_kubernetes_resource_plan(self):
        manifest = YAML.split("  web:")[0] + """  web:
    image: nginx:alpine
    resources: {cpu: 250m}
    environment: {SECRET: not-displayed}
    config: {LOG_LEVEL: info}
    autoscaling: {minReplicas: 1, maxReplicas: 5, targetCPU: 75}
    allowFrom: [worker]
  worker:
    image: alpine:3
    storage: {path: /data, size: 5Gi}
    allowFrom: []
"""
        with patch.object(kubernetes, "submit") as submit:
            for raw in (
                manifest.replace("LOG_LEVEL", "SECRET"), manifest.replace("5Gi", "0Gi"),
                manifest.replace("/data", "/../data"), manifest.replace("[worker]", "[foreign]"),
                manifest.replace("minReplicas: 1", "minReplicas: 3"),
                manifest.replace("config:", "storage: {path: /db, size: 5Gi}\n    config:"),
            ):
                self.post("stacks", "plan", status=400, target="kubernetes:east", scope=self.env.pk, yaml=raw)
            self.post("stacks", "plan", status=400, target="swarm", scope=self.env.pk, yaml=manifest)
            submit.assert_not_called()
            self.post("stacks", "plan", target="kubernetes:east", scope=self.env.pk, yaml=manifest)
            fleet, apps = submit.call_args.args
            preview = fleet.plans.get().preview
            self.assertIn("HPA 1–5 at 75% CPU", preview[0]["resources"])
            self.assertIn("StatefulSet", preview[1]["resources"])
            self.assertNotIn("not-displayed", str(preview))
            policies = [p for _, kind, p in kubernetes.resources(fleet, apps[0]) if kind == "networkpolicies"]
            peer = policies[0]["spec"]["ingress"][0]["from"][0]
            self.assertEqual(peer["podSelector"]["matchLabels"]["app.kubernetes.io/instance"], f"wg-{fleet.pk}-worker")

    def test_provider_expiry_warns_before_deadline_and_refuses_expired_rotation(self):
        from datetime import timedelta

        from django.utils import timezone

        from apps.deployments import alerts, external_secrets
        from apps.deployments.models import SharedSetting

        now = timezone.now()
        item = SharedSetting.objects.create(name="KEY", scope="global", secret=True)
        item.versions.create(value="current")
        item.bindings.create(service=self.app, target="ACCESS")
        config = dict(name="KEY", scope="global", expiry_field="expires")
        rule = dict(metric="secret_days_left", service=self.app.pk, setting=item.pk, below=5)
        with self.settings(SECRET_SOURCES={str(item.pk): config}), patch.object(external_secrets, "read_source") as source:
            source.return_value = external_secrets.extract(config, {
                "field": "current", "expires": (now + timedelta(days=2)).isoformat(),
            }, "field")
            self.assertEqual(external_secrets.refresh(item.pk), "unchanged")
            alerts.check("expiry", rule, now)
            self.assertIn("below", Incident.objects.get().message)
            source.return_value = "unusable", now - timedelta(days=1)
            self.assertEqual(external_secrets.refresh(item.pk), "failed")
            self.assertEqual(item.versions.count(), 1)
            source.return_value = "fresh", now + timedelta(days=30)
            self.assertEqual(external_secrets.refresh(item.pk), "rotated")
            alerts.check("expiry", rule, now)
            self.assertIsNotNone(Incident.objects.get().resolved_at)

    def test_external_rotation_requires_an_existing_matching_secret(self):
        from apps.deployments import external_secrets
        from apps.deployments.models import SharedSetting

        item = SharedSetting.objects.create(name="TOKEN", scope="global", secret=True)
        item.versions.create(value="previous")
        source = {"name": "TOKEN", "scope": "global", "provider": "vault", "automatic": True}
        with (
            override_settings(SECRET_SOURCES={str(item.pk): source}),
            patch.object(external_secrets, "read_source", return_value="replacement") as read,
            patch.object(external_secrets, "refresh_task") as task,
        ):
            external_secrets.schedule_refresh.call_local()
            task.assert_called_once_with(item.pk)
            self.assertEqual(external_secrets.refresh(item.pk), "rotated")
            self.assertEqual(external_secrets.refresh(item.pk), "unchanged")
            self.assertNotIn(b"replacement", self.client.get(self.url).content)
            read.side_effect = ValueError("hidden credentials")
            self.assertEqual(external_secrets.refresh(item.pk), "failed")
            source["scope"] = "environment:300"
            self.assertEqual(external_secrets.refresh(item.pk), "failed")
            self.assertEqual(read.call_count, 3)
        self.assertEqual(item.versions.count(), 2)
        self.assertEqual(item.versions.latest("pk").value, "replacement")

    def test_external_rotation_skips_stopped_bindings_and_rolls_back_on_conflict(self):
        from apps.deployments import external_secrets
        from apps.deployments.models import Application, Deployment, SharedSetting

        item = SharedSetting.objects.create(name="TOKEN", scope="global", secret=True)
        item.versions.create(value="previous")
        stopped = Application.objects.create(scope=self.env, slug="stopped", image="nginx:alpine", port=80,
                                             connection=self.registry)
        for service in (self.app, stopped):
            item.bindings.create(service=service, target="TOKEN")
            last = Deployment.objects.create(application=service, state="submitted", spec={}, operation="deploy")
            ServiceRuntime.objects.create(application=service, applied=last, stopped=service == stopped)
        source = {"name": "TOKEN", "scope": "global", "provider": "vault", "deploy": True}
        with (
            override_settings(SECRET_SOURCES={str(item.pk): source}),
            patch.object(external_secrets, "read_source", side_effect=["first", "second"]),
            patch("apps.deployments.stacks.runs.enqueue") as enqueue,
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.assertEqual(external_secrets.refresh(item.pk), "rotated")
            enqueue.assert_not_called()
            self.assertEqual(external_secrets.refresh(item.pk), "failed")
        enqueue.assert_called_once()
        job = Deployment.objects.get(state="queued")
        self.assertEqual(job.application, self.app)
        self.assertEqual(job.spec["shared"][0]["value"], "first")
        self.assertEqual(item.versions.latest("pk").value, "first")
        self.assertEqual(item.versions.count(), 2)

    def test_external_provider_contracts(self):
        from apps.deployments import external_secrets

        token = self.folder / "token"
        token.write_text("demo")
        config = dict(url="https://secrets.example.org", token_file=str(token))
        with patch.object(external_secrets.requests, "Session") as session:
            get = session.return_value.__enter__.return_value.get
            get.return_value.status_code = 200
            get.return_value.json.return_value = {"data": {"data": {"field": "value"}}}
            vault = dict(config, provider="vault", mount="secret", path="test/api", field="field")
            self.assertEqual(external_secrets.read_source(vault), "value")
            self.assertEqual(get.call_args.args[0], config["url"] + "/v1/secret/data/test/api")
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            infisical = dict(config, provider="infisical", key="KEY", environment="test", project_id="demo")
            get.return_value.json.return_value = {"secret": {"secretValueHidden": False, "secretValue": "secret"}}
            self.assertEqual(external_secrets.read_source(infisical), "secret")
            get.return_value.json.return_value["secret"]["secretValueHidden"] = True
            with self.assertRaisesRegex(ValueError, "masked"):
                external_secrets.read_source(infisical)
        with patch("boto3.client") as boto:
            read = boto.return_value.__enter__.return_value.get_secret_value
            read.return_value = {"SecretString": '{"key":"value"}'}
            config = dict(provider="aws", secret_id="id", region="us-east-1", field="key")
            self.assertEqual(external_secrets.read_source(config), "value")
            read.assert_called_once_with(SecretId="id")

    @override_settings(SWARM_TARGETS={"west": {"url": "https://west.example", "token_file": "/token", "deploy": True}})
    def test_remote_requires_recent_review_and_explicit_deploy_access(self):
        service = {"id": 4, "slug": "orders", "project": "shop", "environment": "production", "replicas": 2,
                   "image": "example/image:1", "latest_deployment": None}
        with patch("apps.deployments.remote.call") as call:
            call.return_value = {"services": [service]}
            result = self.client.post(self.url + "inspect/", {"report": "remote", "target": "west"},
                                      content_type="application/json")
            review = result.json()["services"][0]["review"]
            self.assertNotIn(b"/token", result.content)
            self.post("remote", "deploy", 400, review=review + "-edited")
            with override_settings(SWARM_TARGETS={"west": {"url": "https://west.example", "token_file": "/token"}}):
                self.post("remote", "deploy", 400, review=review)
            self.assertEqual(call.call_count, 1)
            call.return_value = {"service": dict(service, replicas=5)}
            self.post("remote", "deploy", 400, review=review)
            call.side_effect = [{"service": service}, {"deployment": {"id": 9}}]
            self.post("remote", "deploy", review=review)
            self.assertEqual(call.call_args.args[2], "services/4/deploy")
            self.assertTrue(call.call_args.kwargs["deploy"])

    def test_recent_structured_search(self):
        from django.utils import timezone

        from apps.deployments.insights import matching_lines

        hit = timezone.now().isoformat() + ' {"level":"WARN","message":"Timeout"}'
        text = "\n".join([hit, "2020-01-01T12:00:00Z " + hit.split(" ", 1)[1], 'invalid', hit.replace("WARN", "DEBUG")])
        self.assertEqual(list(matching_lines(text, "timeout", 5, "warning")), [hit])
        self.assertEqual(len(list(matching_lines(text, "", 0, ""))), 4)

    def test_stack_environment_overrides_select_only_the_explicit_destination(self):
        from apps.deployments import fleets
        from apps.deployments.scheduling import PolicyError

        raw = YAML + """environments:
  test/test:
    web: {replicas: 2}
  test/qa:
    web: {replicas: 3}
"""
        self.post("stacks", "plan", scope=self.env.pk, yaml=raw)
        plan = Fleet.objects.get().plans.get()
        self.post("stacks", "apply", id=plan.pk)
        self.assertEqual(self.env.services.get(slug="web").replicas, 2)
        other = Environment.objects.create(project=self.env.project, slug="qa", name="QA")
        self.post("stacks", "promote", scope=other.pk, target="swarm", id=plan.pk)
        pending = other.fleets.get().plans.get()
        other.slug = "renamed"
        other.save()
        with self.assertRaises(PolicyError):
            fleets.apply_plan(pending)
        other.slug = "qa"
        other.save()
        self.post("stacks", "apply", id=pending.pk)
        self.assertEqual(other.services.get(slug="web").replicas, 3)
        with self.assertRaises(PolicyError):
            fleets.parse(raw.replace("web: {replicas: 3}", "missing: {}"))
        with self.assertRaises(PolicyError):
            fleets.for_scope(fleets.parse(raw.replace("test/qa", "another/qa")), other)

    def test_drift_redacts_values_and_replan_does_not_deploy(self):
        self.post("stacks", "plan", scope=self.env.pk, yaml=YAML)
        plan = Fleet.objects.get().plans.get()
        self.post("stacks", "apply", id=plan.pk)
        self.assertEqual(self.client.get(self.url).json()["stacks"][0]["drift"], [])
        app = self.env.services.get(slug="web")
        app.environment = {"KEY": "private-value"}
        app.save()
        response = self.client.get(self.url)
        self.assertNotIn(b"private-value", response.content)
        self.assertEqual(response.json()["stacks"][0]["drift"], [{"name": "web", "fields": ["environment"]}])
        self.post("stacks", "replan", id=plan.pk)
        self.assertEqual(app.deployments.count(), 1)
        self.assertIsNone(plan.fleet.plans.latest("id").applied_at)

    def test_restricted_kubernetes_container(self):
        from apps.deployments.fleets import configure_image

        fleet = Fleet.objects.create(name="web", scope=self.env)
        configure_image(self.app, {"image": "nginx", "user": 1001, "restricted": True}, True)
        payload = list(kubernetes.resources(fleet, self.app))[-1][2]
        profile = payload["spec"]["template"]["spec"]["containers"][0]["securityContext"]
        self.assertEqual(profile["runAsUser"], 1001)
        self.assertEqual(profile["capabilities"]["drop"], ["ALL"])
        self.assertTrue(profile["readOnlyRootFilesystem"])

    def test_owner_only(self):
        self.client.force_login(get_user_model().objects.create_user("member", is_staff=True))
        self.assertEqual(self.client.get(self.url + "inspect/").status_code, 403)
        self.post("policies", "budget", 403, id=self.app.pk, minimum=2)
        self.assertEqual(self.client.post(self.url + "inspect/", {"report": "logs"}).status_code, 403)

    def test_enforces_admission_and_revision(self):
        self.post("policies", "admission", id=self.env.pk, revision=0, memory=True, health=True,
                  registries="docker.io", nonroot=True)
        self.post("policies", "admission", 400, id=self.env.pk, revision=0)
        with self.assertRaisesRegex(DeploymentConflict, "health"):
            create_deployment(self.app, "deploy")
        self.app.healthcheck = "true"
        with self.assertRaisesRegex(DeploymentConflict, "memory"):
            create_deployment(self.app, "deploy")
        self.app.memory_mb = 128
        with self.assertRaisesRegex(DeploymentConflict, "UID"):
            create_deployment(self.app, "deploy")
        self.app.container_user = "1000"
        self.app.image = "other.example.org/api:test"
        with self.assertRaisesRegex(DeploymentConflict, "registry"):
            create_deployment(self.app, "deploy")
        self.app.image = "nginx:stable"
        self.assertTrue(create_deployment(self.app, "deploy").pk)
        self.post("policies", "budget", id=self.app.pk, minimum=1)
        self.assertEqual(self.client.get(self.url + "inspect/").json()["budgets"][0]["minimum_available"], 1)

    def test_incident_and_recovery(self):
        runtime = ServiceRuntime.objects.create(application=self.app)
        with patch("apps.deployments.reconciliation.notify.recovery_failed"):
            report(runtime, "failed", "First error", "error")
            report(runtime, "failed", "Second error", "error")
        row = Incident.objects.get()
        self.assertEqual(row.occurrences, 2)
        self.post("incidents", "acknowledge", id=row.pk)
        self.post("incidents", "acknowledge", 400, id=row.pk)
        report(runtime, "healthy", "Back online")
        row.refresh_from_db()
        self.assertIsNotNone(row.resolved_at)
        self.assertIsNotNone(row.acknowledged_at)
        self.assertTrue(self.client.post(self.url + "inspect/", {"report": "timeline", "id": row.pk},
                                         content_type="application/json").json()["events"])

    def test_verify_backup_without_restoring(self):
        backup = DatabaseBackupRun.objects.create(application=self.app, state="ready", size=4,
                                                  checksum=hashlib.sha256(b"test").hexdigest())
        path = database_backups.archive_path(backup)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"test")
        self.post("recovery", "verify", kind="database", id=backup.pk)
        row = ArchiveCheck.objects.get()
        recovery.verify_archive.call_local(row.pk, row.generation)
        row.refresh_from_db()
        self.assertEqual(row.state, "verified")
        path.write_bytes(b"oops")
        self.post("recovery", "verify", kind="database", id=backup.pk)
        recovery.verify_archive.call_local(row.pk, row.generation + 1)
        row.refresh_from_db()
        self.assertEqual(row.state, "failed")
        self.assertEqual(path.read_bytes(), b"oops")

    @override_settings(KUBE_TARGETS={"east": CONFIG})
    def test_kubernetes_observation_requires_applied_member_and_scrubs_values(self):
        data = dict(report="kubernetes", service="web", pod="one")
        with patch.object(kubernetes, "submit"), patch.object(kubernetes, "observe") as observe:
            raw = YAML.replace("port: 80", "port: 80, environment: {TOKEN: secret-value}")
            self.post("stacks", "plan", target="kubernetes:east", scope=self.env.pk, yaml=raw)
            plan = Fleet.objects.get().plans.get()
            data["fleet"] = plan.fleet_id
            path = self.url + "inspect/"
            self.assertEqual(self.client.post(path, data, content_type="application/json").status_code, 400)
            self.post("stacks", "apply", id=plan.pk)
            self.assertEqual(self.client.post(path, dict(data, service="other"), content_type="application/json").status_code, 400)
            observe.assert_not_called()
            observe.return_value = {"log": "error secret-value"}
            result = self.client.post(path, data, content_type="application/json")
            self.assertEqual(result.json(), {"log": "error ••••"})
            self.assertEqual(result["Cache-Control"], "no-store")

    @override_settings(KUBE_TARGETS={"east": CONFIG})
    def test_named_cluster_is_pinned_and_promotion_needs_a_new_apply(self):
        with patch.object(kubernetes, "submit") as submit:
            self.post("stacks", "plan", target="kubernetes:east", scope=self.env.pk, yaml=YAML)
            plan = Fleet.objects.get().plans.get()
            with override_settings(KUBE_TARGETS={"east": dict(CONFIG, namespace="changed")}):
                self.post("stacks", "apply", 400, id=plan.pk)
            self.post("stacks", "apply", id=plan.pk)
            self.assertEqual(submit.call_args.kwargs, {"target": "kubernetes:east", "preview": False})
            other = Environment.objects.create(project=self.env.project, slug="qa", name="QA")
            self.post("stacks", "promote", scope=other.pk, target="swarm", id=plan.pk)
            self.assertIsNone(other.fleets.get().plans.get().applied_at)
            self.assertFalse(other.services.exists())
