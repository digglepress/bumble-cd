import json
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.deployments.models import Application, Deployment, Environment, Project, SourceConnection
from apps.deployments.services import DeploymentError, build_image, make_spec, snapshot
from orchestrator.convert import container_spec


class DockerSettingsTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_user("operator", is_staff=True))
        project = Project.objects.create(name="Project", slug="project")
        self.environment = Environment.objects.create(project=project, name="Staging", slug="staging")
        self.registry = SourceConnection.objects.create(kind="registry", name="Docker Hub", host="docker.io")
        self.git = SourceConnection.objects.create(kind="git", name="GitHub", host="github.com")

    def test_image_services_save_runtime_overrides_in_the_deployment(self):
        url = reverse("deployments:new", args=[self.environment.pk, "registry"])
        page = self.client.get(f"/api/ui/v1/panels/environments/{self.environment.pk}/new/registry/")
        self.assertContains(page, "Docker settings")
        self.assertNotContains(page, "Build directory")
        response = self.client.post(url, {
            "slug": "web", "connection": self.registry.pk, "image": "nginx:stable",
            "port": 8080, "replicas": 1, "container_command": 'app --name "two words"',
            "container_entrypoint": '["/usr/bin/env"]', "container_workdir": "/srv/app/",
            "container_user": "1000:1000", "container_init": "on",
        })
        self.assertEqual(response.status_code, 302)
        app = Application.objects.get(slug="web")
        self.assertEqual(app.container_command, ["app", "--name", "two words"])
        spec = make_spec(Deployment(application=app, spec=snapshot(app)), app.image)
        payload = container_spec(spec)
        self.assertEqual(payload["Command"], ["/usr/bin/env"])
        self.assertEqual(payload["Args"], ["app", "--name", "two words"])
        self.assertEqual(payload["Dir"], "/srv/app")
        self.assertEqual(payload["User"], "1000:1000")
        self.assertTrue(payload["Init"])

    def test_git_service_form_groups_every_field_once_on_create_and_edit(self):
        app = Application.objects.create(
            scope=self.environment, slug="worker", connection=self.git, repository="https://github.com/team/worker.git",
        )
        for path in (f"environments/{self.environment.pk}/new/git/", f"services/{app.pk}/edit/"):
            with self.subTest(path=path):
                form = self.client.get("/api/ui/v1/panels/" + path).json()["sections"][0]
                groups = {group["title"]: group["names"] for group in form["groups"]}
                self.assertCountEqual(
                    [name for names in groups.values() for name in names], [field["name"] for field in form["fields"]],
                )
                self.assertEqual(groups["Service configuration"][:3], ["connection", "repository", "git_branch"])
                self.assertEqual(groups["Service configuration"][-1], "submodule_connections")
                self.assertEqual(groups["Docker settings"][-1], "container_init")
                for field in ("build_registry", "build_context", "dockerfile", "build_target", "container_command",
                              "container_entrypoint", "container_workdir", "container_user", "memory_mb", "cpu_millicores"):
                    self.assertIn(field, groups["Docker settings"])

    @override_settings(REGISTRY_HOST="registry.example.org")
    def test_git_build_uses_the_selected_directory_and_dockerfile(self):
        url = reverse("deployments:new", args=[self.environment.pk, "git"])
        response = self.client.post(url, {
            "slug": "worker", "connection": self.git.pk,
            "repository": "https://github.com/team/project.git", "revision": "a" * 40,
            "port": 8080, "replicas": 1, "build_context": "services/worker", "dockerfile": "Prod.Dockerfile",
        })
        self.assertEqual(response.status_code, 302)
        app = Application.objects.get(slug="worker")
        job = Deployment.objects.create(application=app, spec=snapshot(app))

        def fake_checkout(directory, *args, **kwargs):
            context = directory / "services" / "worker"
            context.mkdir(parents=True)
            (context / "Prod.Dockerfile").write_text("FROM scratch\n")

        def fake_build(command, **kwargs):
            context = Path(command[-1])
            self.assertEqual(context.parts[-2:], ("services", "worker"))
            self.assertEqual(Path(command[command.index("--file") + 1]), context / "Prod.Dockerfile")
            metadata = Path(command[command.index("--metadata-file") + 1])
            metadata.write_text(json.dumps({"containerimage.digest": "sha256:" + "a" * 64}))

        with patch("apps.deployments.services.checkout", side_effect=fake_checkout), \
                patch("apps.deployments.services.run_build", side_effect=fake_build):
            self.assertIn("@sha256:", build_image(job, self.git))
            job.spec["dockerfile"] = "Missing.Dockerfile"
            with self.assertRaisesRegex(DeploymentError, "Dockerfile does not exist"):
                build_image(job, self.git)

    def test_build_paths_and_runtime_overrides_are_validated(self):
        url = f"/api/ui/v1/panels/environments/{self.environment.pk}/new/git/"
        response = self.client.post(url, {
            "slug": "worker", "connection": str(self.git.pk),
            "repository": "https://github.com/team/project.git", "revision": "a" * 40,
            "port": "8080", "replicas": "1", "build_context": "services/../outside",
            "dockerfile": "/etc/Dockerfile", "container_workdir": "../app", "container_command": "[42]",
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        errors = {field["name"]: field["errors"] for field in response.json()["sections"][0]["fields"]}
        for field in ("build_context", "dockerfile", "container_workdir", "container_command"):
            self.assertTrue(errors[field], field)
        self.assertFalse(Application.objects.exists())
