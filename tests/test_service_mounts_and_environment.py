from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from apps.deployments.models import Application, Deployment, Environment, Project, SourceConnection
from apps.deployments.services import make_spec, snapshot
from orchestrator.convert import container_spec


def mounts_data(rows, initial=0):
    data = {"mounts-TOTAL_FORMS": len(rows), "mounts-INITIAL_FORMS": initial}
    for index, row in enumerate(rows):
        data.update({f"mounts-{index}-{name}": value for name, value in row.items()})
    return data


class ServiceMountsAndEnvironmentTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("operator", is_staff=True))
        project = Project.objects.create(name="Project", slug="project")
        self.scope = Environment.objects.create(project=project, name="Staging", slug="staging")
        self.registry = SourceConnection.objects.create(name="Docker Hub", host="docker.io", kind="registry")
        self.new = reverse("deployments:new", args=[self.scope.pk, "registry"])
        self.panel = f"/api/ui/v1/panels/environments/{self.scope.pk}/new/registry/"
        self.service = {"slug": "web", "connection": self.registry.pk, "image": "nginx:stable",
                        "port": 8080, "replicas": 1}

    def test_create_service_with_mount_types_and_environment(self):
        panel = self.client.get(self.panel).json()
        self.assertTrue(panel["mount_fields"])
        form = panel["sections"][0]
        self.assertIn("Environment variables", {group["title"] for group in form["groups"]})
        self.assertNotIn("volumes", {field["name"] for field in form["fields"]})
        response = self.client.post(self.new, {
            **self.service,
            **mounts_data([
                {"type": "volume", "name": "data", "target": "/data", "driver": "local"},
                {"type": "bind", "source": "/srv/input", "target": "/input", "read_only": "on"},
                {"type": "tmpfs", "size_mb": 64, "target": "/cache"},
            ]),
            "variables-TOTAL_FORMS": 1, "variables-INITIAL_FORMS": 0,
            "variables-0-name": "MODE", "variables-0-value": "literal $VALUE",
        })
        self.assertEqual(response.status_code, 302)
        app = Application.objects.get()
        payload = container_spec(make_spec(Deployment(application=app, spec=snapshot(app)), app.image))
        named, bind, temporary = payload["Mounts"]
        self.assertTrue(named["Source"].endswith("-data"))
        self.assertEqual(named["VolumeOptions"]["DriverConfig"], {"Name": "local"})
        self.assertEqual(bind, {"Type": "bind", "Source": "/srv/input", "Target": "/input", "ReadOnly": True})
        self.assertEqual(temporary["TmpfsOptions"]["SizeBytes"], 64 * 1024 * 1024)
        self.assertNotIn("Source", temporary)
        self.assertEqual(payload["Env"], ["MODE=literal $VALUE"])
        self.assertNotIn("Secrets", payload)

    def test_manage_existing_volume_and_remove_it_without_changing_history(self):
        app = Application.objects.create(scope=self.scope, connection=self.registry, slug="web", image="nginx:stable",
                                         volumes=[{"name": "data", "target": "/data", "read_only": False}])
        previous = Deployment.objects.create(application=app, spec=snapshot(app))
        api = f"/api/ui/v1/services/{app.pk}/volumes/"
        self.assertEqual(self.client.get(api).json()["mounts"][0]["target"], "/data")
        version = app.updated_at.isoformat()
        mounts = [
            {"type": "volume", "name": "data", "target": "/new-data", "read_only": True},
            {"type": "tmpfs", "target": "/cache"},
        ]
        def save(items, revision):
            return self.client.post(api, {"mounts": items, "version": revision}, content_type="application/json")

        self.assertEqual(save(mounts, version).status_code, 200)
        app.refresh_from_db()
        self.assertEqual([entry["target"] for entry in app.volumes], ["/new-data", "/cache"])
        self.assertEqual(save(mounts[1:], version).status_code, 409)
        app.refresh_from_db()
        self.assertEqual(len(app.volumes), 2)
        self.assertEqual(save(mounts[1:], app.updated_at.isoformat()).status_code, 200)
        app.refresh_from_db()
        previous.refresh_from_db()
        self.assertEqual([entry["target"] for entry in app.volumes], ["/cache"])
        self.assertEqual(previous.spec["volumes"], [{"name": "data", "target": "/data", "read_only": False}])

    def test_rejects_duplicate_targets_and_invalid_bind_paths_on_create(self):
        response = self.client.post(self.panel, {
            **self.service, **mounts_data([
                {"type": "volume", "name": "one", "target": "/data"},
                {"type": "volume", "name": "two", "target": "/data"},
            ]),
        })
        self.assertContains(response, "Each mount needs a unique container path.", status_code=400)
        response = self.client.post(self.panel, {
            **self.service, **mounts_data([{"type": "bind", "source": "../host", "target": "/data"}]),
        })
        self.assertContains(response, "Enter an absolute path on the host.", status_code=400)
        self.assertFalse(Application.objects.exists())

    def test_variables_tab_keeps_existing_values(self):
        app = Application.objects.create(scope=self.scope, connection=self.registry, slug="web", image="nginx:stable",
                                         environment={"MODE": "current"})
        url = reverse("deployments:variables", args=[app.pk]) + "?mode=text"
        self.assertEqual(self.client.post(url, {
            "variables": "MODE=current",
        }).status_code, 302)
        app.refresh_from_db()
        self.assertEqual(app.environment, {"MODE": "current"})
        self.client.post(url, {"variables": "MODE=updated"})
        app.refresh_from_db()
        self.assertEqual(app.environment, {"MODE": "updated"})
