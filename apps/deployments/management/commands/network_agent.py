import hashlib
import secrets

from django.core.management.base import BaseCommand, CommandError

from apps.core.orchestration import get_orchestrator
from apps.deployments.models import PolicyAgent


class Command(BaseCommand):
    help = "Issue or revoke the node-specific token for a BumbleCD firewall agent."

    def add_arguments(self, parser):
        parser.add_argument("node")
        parser.add_argument("--revoke", action="store_true")

    def handle(self, node, revoke, **options):
        if revoke:
            PolicyAgent.objects.filter(node=node).delete()
            return
        if node not in {item.id for item in get_orchestrator().list_nodes()}:
            raise CommandError("Use a full node ID from this Swarm.")
        token = secrets.token_urlsafe(40)
        PolicyAgent.objects.update_or_create(
            node=node,
            defaults={
                "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                "seen": None,
                "applied": "",
                "desired": "",
            },
        )
        self.stdout.write(token)
