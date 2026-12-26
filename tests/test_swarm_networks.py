from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings

from apps.core.models import TeamMemberAccess, TeamRole
from apps.deployments.models import (
    Application,
    Deployment,
    Environment,
    Project,
    ServiceRuntime,
    SwarmNetwork,
)
from apps.deployments.networking import prepare, reconcile_networks
from apps.deployments.scheduling import network_name
from apps.deployments.services import DeploymentError, make_spec, rollback, service_name, snapshot
from orchestrator.errors import OrchestratorError
from orchestrator.fake import FakeOrchestrator
from orchestrator.swarm import SwarmOrchestrator

BASE = "/api/ui/v1/"


@override_settings(ORCHESTRATOR="orchestrator.fake:FakeOrchestrator")
class SwarmNetworks(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("owner"))
        self.engine = FakeOrchestrator()
        self.engine.reset()
        self.addCleanup(FakeOrchestrator.reset)
        self.a, self.b = [
            Environment.objects.create(
                project=Project.objects.create(name=name, slug=name.lower()),
                name="Staging",
                slug="staging",
            )
            for name in ["Metaview", "Prohub"]
        ]
        self.api = Application.objects.create(scope=self.a, slug="metaview-api", image="nginx")
        self.worker = Application.objects.create(scope=self.a, slug="worker-api", image="nginx")
        self.db = Application.objects.create(scope=self.b, slug="prohub-db", image="postgres")
        self.net = self.b.overlay

    def change(self, obj, action="attach", net=None, confirm=True):
        key = "services" if isinstance(obj, Application) else "environments"
        return self.client.post(
            f"{BASE}{key}/{obj.pk}/networks/",
            {"action": action, "network": (net or self.net).pk, "confirm": confirm},
            content_type="application/json",
        )

    def spec(self, app):
        return make_spec(Deployment(application=app, spec=snapshot(app)), app.image)

    def test_connected_scopes_independent_and_future(self):
        home, remote = network_name(self.a), network_name(self.b)
        self.assertEqual(self.spec(self.api).networks, (home,))
        self.assertEqual(self.spec(self.db).network_aliases, {remote: ("prohub-db",)})
        self.assertEqual(self.change(self.api).status_code, 202)
        self.assertEqual(self.change(self.api).status_code, 202)
        self.assertEqual(self.spec(self.api).networks, (home, remote))
        self.assertEqual(self.spec(self.worker).networks, (home,))
        self.assertEqual(self.change(self.a).status_code, 202)
        future = Application.objects.create(scope=self.a, slug="future", image="nginx")
        for app in (self.api, self.worker, future):
            self.assertEqual(self.spec(app).networks, (home, remote))
        effective = self.client.get(f"{BASE}services/{self.api.pk}/networks/effective/").json()
        self.assertEqual(len(effective["networks"]), 2)
        self.change(self.a, "detach")
        self.assertEqual(self.spec(self.worker).networks, (home,))
        self.assertEqual(self.spec(self.api).networks, (home, remote))
        self.change(self.api, "detach")
        self.assertEqual(self.spec(self.api).networks, (home,))

    def test_network_only_update_and_revocation_override_snapshot(self):
        app = self.api
        job = Deployment.objects.create(
            application=app, state="submitted", spec=snapshot(app), image="nginx"
        )
        runtime = ServiceRuntime.objects.create(application=app, applied=job)
        spec = make_spec(job, job.image)
        prepare(self.engine, app, spec)
        self.engine.create_service(spec)
        app.image = "unapplied-draft"
        app.save()
        for action, count in (("attach", 2), ("detach", 1)):
            self.assertEqual(self.change(app, action).status_code, 202)
            for status in ["rolling", "ready"]:
                runtime.refresh_from_db()
                live = self.engine.get_service(service_name(app))
                reconcile_networks(runtime, self.engine, live, False)
                runtime.refresh_from_db()
                self.assertEqual(runtime.network_state, status)
            live = self.engine.get_service(service_name(app))
            self.assertEqual(live.image, "nginx")
            self.assertEqual(len(live.network_ids), count)
            if count == 2:
                job.spec = snapshot(app)
        self.assertEqual(make_spec(job, "nginx").networks, (network_name(self.a),))

    def test_stopped_service_releases_overlay_without_starting(self):
        app = self.api
        self.change(app)
        job = Deployment.objects.create(
            application=app, state="submitted", spec=snapshot(app), image="nginx"
        )
        spec = make_spec(job, job.image)
        prepare(self.engine, app, spec)
        key = self.engine.create_service(spec)
        self.engine.change_service_state(key, stop=True, version=1)
        runtime = ServiceRuntime.objects.create(application=app, applied=job, stopped=True)
        self.assertEqual(self.change(app, "detach").status_code, 202)
        url = f"{BASE}services/{app.pk}/networks/"
        for status in ("pending", "rolling"):
            self.assertEqual(self.client.get(url).json()["services"][0]["status"], status)
            runtime.refresh_from_db()
            reconcile_networks(runtime, self.engine, self.engine.get_service(key), False)
        live = self.engine.get_service(key)
        self.assertEqual(len(live.network_ids), 1)
        self.assertEqual((live.replicas_running, live.replicas_desired), (0, 0))
        runtime.refresh_from_db()
        self.assertTrue(runtime.stopped)
        self.assertEqual(runtime.network_state, "ready")

    def test_protected_and_legacy_networks(self):
        self.assertEqual(self.change(self.b).status_code, 400)
        self.assertEqual(self.change(self.api, confirm=False).status_code, 400)
        self.a.private_network = False
        self.a.save()
        self.assertEqual(self.change(self.a).status_code, 400)
        self.assertEqual(self.client.delete(f"{BASE}networks/{self.net.pk}/").status_code, 404)
        for name in ("ingress", "proxy", "host"):
            self.assertEqual(self.client.post(BASE + "networks/", {"name": name}).status_code, 400)

    def test_custom_overlay_and_in_use_guard(self):
        url = BASE + "networks/"
        response = self.client.post(
            url,
            {"name": "shared", "encrypted": True, "subnet": "10.9.0.0/24"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 201, response.content)
        net = SwarmNetwork.objects.get(name="shared")
        self.assertTrue(net.docker_id)
        self.assertFalse(net.attachable)
        self.assertEqual(
            self.client.post(url, {"name": "overlap", "subnet": "10.9.0.0/25"}).status_code, 400
        )
        self.change(self.api, net=net)
        detail = f"{url}{net.pk}/"

        def remove():
            return self.client.delete(
                detail, {"confirm": "shared"}, content_type="application/json"
            )

        self.assertEqual(remove().status_code, 409)
        self.change(self.api, "detach", net)
        self.assertEqual(remove().status_code, 200)

    def test_member_cannot_bridge_unassigned_resources_or_bypass_override(self):
        user = get_user_model().objects.create_user("member", is_staff=True)
        self.client.force_login(user)
        self.assertEqual(self.client.get(BASE + "networks/").status_code, 403)
        access = TeamMemberAccess.objects.create(
            user=user,
            role=TeamRole.objects.create(name="Operator", slug="operator", permissions=["*"]),
            overrides={"networks.share": False},
        )
        self.assertEqual(self.change(self.api).status_code, 403)
        access.overrides = {}
        access.save()
        self.db.database_engine = "postgres"
        self.db.save()
        self.assertEqual(self.change(self.api).status_code, 403)
        self.assertNotContains(self.client.get(BASE + "networks/"), "prohub-db")
        self.db.assigned_members.add(user)
        self.assertEqual(self.change(self.api).status_code, 202)

    def test_active_deployment_blocks_membership_change(self):
        Deployment.objects.create(application=self.api, state="queued", spec={})
        self.assertEqual(self.change(self.a).status_code, 409)
        self.assertFalse(self.a.network_links.exists())

    def test_rollback_cannot_restore_a_removed_overlay(self):
        app = self.api
        home = self.a.overlay
        home.docker_id = "home"
        home.save()
        engine = Mock()
        engine.get_service.return_value = Mock(
            id="app",
            labels={"bumblecd.app-id": str(app.pk)},
            network_ids=("home",),
            previous_network_ids=("home", "revoked"),
        )
        engine.previous_service_labels.return_value = {}
        with patch("apps.deployments.services.get_orchestrator", return_value=engine):
            with self.assertRaisesMessage(DeploymentError, "different networks"):
                rollback(app)
        engine.rollback_service.assert_not_called()

    def test_service_creation_requires_confirmation_and_is_atomic(self):
        from apps.deployments.models import SourceConnection

        registry = SourceConnection.objects.create(kind="registry", name="Hub", host="docker.io")
        url = f"{BASE}panels/environments/{self.a.pk}/new/registry/"
        data = {
            "slug": "client",
            "image": "nginx",
            "replicas": "1",
            "port": "80",
            "connection": str(registry.pk),
            "networks": [str(self.net.pk)],
        }
        self.assertEqual(
            self.client.post(url, data, content_type="application/json").status_code, 400
        )
        self.assertFalse(self.a.services.filter(slug="client").exists())
        data["confirm_networks"] = "yes"
        self.assertEqual(
            self.client.post(url, data, content_type="application/json").status_code, 200
        )
        self.assertEqual(self.a.services.get(slug="client").network_links.get().network, self.net)

    def test_docker_keeps_existing_spec_and_guards_identity(self):
        engine = SwarmOrchestrator()
        engine._client = Mock()
        service = Mock(id="api", version=2)
        primary = {"Target": "a", "Aliases": ["api"]}
        spec = {
            "TaskTemplate": {"Networks": [primary], "ContainerSpec": {"Image": "pin"}},
            "Labels": {"route": "api"},
        }
        engine.client.services.get.return_value.attrs = {"Version": {"Index": 2}, "Spec": spec}
        engine.change_networks(service, "a", ["b"])
        posted = engine.api._post_json.call_args.kwargs
        self.assertEqual(posted["data"]["TaskTemplate"]["Networks"], [primary, {"Target": "b"}])
        self.assertEqual(posted["data"]["Labels"], {"route": "api"})
        self.assertEqual(posted["params"]["registryAuthFrom"], "spec")
        service.version = 1
        with self.assertRaises(OrchestratorError):
            engine.change_networks(service, "a", [])


class NetworkMigration(TransactionTestCase):
    def test_registers_private_overlays_without_redeploying_or_migrating_legacy(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        before = [("deployments", "0028_workload_operations")]
        try:
            executor.migrate(before)
            old = executor.loader.project_state(before).apps
            project = old.get_model("deployments", "Project").objects.create(name="App", slug="app")
            environments = old.get_model("deployments", "Environment").objects
            private = environments.create(name="New", slug="new", project=project)
            legacy = environments.create(
                name="Existing", slug="old", project=project, private_network=False
            )
            app = old.get_model("deployments", "Application").objects.create(
                scope=legacy, slug="unchanged", image="nginx", environment={"K": "preserved"}
            )
        finally:
            MigrationExecutor(connection).migrate(latest)
        self.assertTrue(SwarmNetwork.objects.filter(owner_id=private.pk, docker_id="").exists())
        self.assertFalse(SwarmNetwork.objects.filter(owner_id=legacy.pk).exists())
        self.assertEqual(Application.objects.get(pk=app.pk).environment, {"K": "preserved"})
        self.assertFalse(Deployment.objects.filter(application_id=app.pk).exists())
