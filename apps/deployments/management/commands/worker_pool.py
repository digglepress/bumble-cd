from django.core.management.base import BaseCommand, CommandError

from apps.deployments.worker_pool import reconcile


class Command(BaseCommand):
    help = "Review a worker pool proposal. Supply the exact proposal with --confirm to apply it."

    def add_arguments(self, parser):
        parser.add_argument("--confirm")

    def handle(self, confirm, **options):
        try:
            return reconcile(confirm)
        except Exception as exc:
            raise CommandError("Unable to reconcile worker pool. Check settings, cluster and pool state.") from exc
