import json
import os

from django.core.management.base import BaseCommand, CommandError

from apps.core.locks import LockBusy
from apps.core.orchestration import get_orchestrator
from apps.deployments.maintenance import automate, drained, preflight, transition
from apps.deployments.scheduling import PolicyError
from orchestrator.errors import OrchestratorError


class Command(BaseCommand):
    help = "Check a registered worker, drain it, check convergence, or resume after maintenance."

    def add_arguments(self, parser):
        parser.add_argument("node")
        parser.add_argument("action", choices=["plan", "drain", "status", "resume", "maintain"])
        parser.add_argument("--rebalance", action="store_true")
        parser.add_argument("--confirm")

    def handle(self, node, action, confirm, **options):
        try:
            engine = get_orchestrator()
            if action == "plan":
                return json.dumps(preflight(engine, node), indent=2)
            if action == "status":
                if not drained(engine, node):
                    raise CommandError("Worker is not fully drained or workloads are still converging.")
                return "Worker drained and workloads converged."
            if confirm != node:
                raise CommandError("Confirm with --confirm NODE_ID.")
            if action == "maintain":
                job = automate(engine, node, os.getenv("BUMBLECD_MAINTENANCE_HOOK"), rebalance_after=options["rebalance"])
                return "Maintenance complete." + (f" Rebalance job #{job}." if job else "")
            transition(engine, node, action)
            return "Availability updated. Verify convergence before continuing."
        except (PolicyError, OrchestratorError, LockBusy) as exc:
            raise CommandError(str(exc)) from exc
