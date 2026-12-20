"""Queue a verified website image through the normal service deployment path."""

import re

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.core import audit
from apps.deployments.models import Application, Deployment
from apps.deployments.queueing import (
    DeploymentConflict,
    DeploymentQueueError,
    create_deployment,
    enqueue_deployment,
)

IMAGE = "ghcr.io/digglepress/bumblecd-website"


class Command(BaseCommand):
    help = "Publish a checked BumbleCD website digest to an opted-in website service."

    def add_arguments(self, parser):
        parser.add_argument("service_id", type=int)
        parser.add_argument("digest")

    def handle(self, *args, **options):
        digest = options["digest"]
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise CommandError("Expected a SHA-256 image digest.")
        try:
            with transaction.atomic():
                app = Application.objects.select_for_update().get(pk=options["service_id"])
                if (
                    app.image != f"{IMAGE}:live" or app.repository or app.engine
                    or not app.connection_id or app.connection.host != "ghcr.io"
                ):
                    raise CommandError("The service must use the BumbleCD website live image from GHCR.")
                if getattr(getattr(app, "runtime", None), "stopped", False):
                    return "Website is stopped."
                image = f"{IMAGE}@{digest}"
                # Do not repeatedly retry a failed build or undo a manual rollback.
                last = app.deployments.filter(operation=Deployment.Operation.DEPLOY).first()
                if last and last.spec.get("image") == image:
                    return "Website digest already attempted."
                # Pin only the snapshot. The saved :live source is the explicit opt-in.
                app.image = image
                job = create_deployment(app, Deployment.Operation.DEPLOY)
                audit.record(None, "website.publish", target=app, detail={"deployment_id": job.pk, "digest": digest})
                transaction.on_commit(lambda: enqueue_deployment(job))
        except Application.DoesNotExist as exc:
            raise CommandError("Unknown website service.") from exc
        except (DeploymentConflict, DeploymentQueueError) as exc:
            raise CommandError(str(exc) or "Website deployment busy.") from exc
        return f"Queued website deployment {job.pk}."
