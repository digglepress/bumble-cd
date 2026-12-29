from django.core.management.base import BaseCommand, CommandError

from apps.deployments.external_secrets import refresh


class Command(BaseCommand):
    help = "Synchronize a configured external secret by shared setting ID."

    def add_arguments(self, parser):
        parser.add_argument("setting", type=int)

    def handle(self, *args, **options):
        status = refresh(options["setting"])
        if status in ("failed", "busy"):
            raise CommandError(f"Secret synchronization {status}. Check source configuration and access.")
        self.stdout.write(f"Secret {status}.")
