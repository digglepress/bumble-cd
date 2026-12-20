from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from apps.core.models import AuditEvent
from apps.deployments.management.commands.publish_website import IMAGE
from apps.deployments.models import (
    Application,
    Deployment,
    Environment,
    Project,
    ServiceRuntime,
    SourceConnection,
)


class WebsitePublicationTests(TestCase):
    digest = "sha256:" + "1" * 64

    def setUp(self):
        project = Project.objects.create(name="Site", slug="site")
        environment = Environment.objects.create(project=project, name="Public", slug="public")
        registry = SourceConnection.objects.create(name="GHCR", kind="registry", host="ghcr.io")
        self.app = Application.objects.create(
            scope=environment, slug="docs", image=IMAGE + ":live", connection=registry, port=8080,
        )

    def publish(self, digest=None):
        call_command("publish_website", self.app.pk, digest or self.digest, stdout=StringIO())

    @patch("apps.deployments.management.commands.publish_website.enqueue_deployment")
    def test_pins_snapshot_only_and_deduplicates_after_failure(self, enqueue):
        with self.captureOnCommitCallbacks(execute=True):
            self.publish()
            enqueue.assert_not_called()
        job = Deployment.objects.get()
        enqueue.assert_called_once_with(job)
        self.assertEqual(job.spec["image"], f"{IMAGE}@{self.digest}")
        self.app.refresh_from_db()
        self.assertEqual(self.app.image, IMAGE + ":live")
        self.assertTrue(AuditEvent.objects.filter(action="website.publish").exists())
        job.state = Deployment.State.FAILED
        job.save()
        self.publish()
        self.assertEqual(Deployment.objects.count(), 1)
        self.publish("sha256:" + "a" * 64)
        self.assertEqual(Deployment.objects.count(), 2)

    def test_rejects_other_targets_and_invalid_digest(self):
        with self.assertRaises(CommandError):
            self.publish("latest")
        self.app.image = "nginx:alpine"
        self.app.save()
        with self.assertRaises(CommandError):
            self.publish()
        self.assertFalse(Deployment.objects.exists())

    def test_preserves_stopped_service(self):
        ServiceRuntime.objects.create(application=self.app, stopped=True)
        self.publish()
        self.assertFalse(Deployment.objects.exists())
