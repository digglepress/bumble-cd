"""Use the real HTTP API, isolated test database, and a non-executing deployment queue."""
import os
import subprocess
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.core.management import call_command
from django.test import LiveServerTestCase

from apps.deployments.models import Fleet
from tests.test_operations import OperationsFixture
from tests.test_platform_operations import YAML


@skipUnless(os.getenv("BUMBLECD_TEST_PULUMI_PYTHON"), "Requires the isolated Pulumi environment and Go")
class ProviderTests(OperationsFixture, LiveServerTestCase):
    host = "127.0.0.1"

    def test_providers_share_a_receipt(self):
        self.post("stacks", "plan", scope=self.env.pk, target="swarm", yaml=YAML)
        plan = Fleet.objects.get().plans.get()
        out = StringIO()
        call_command("create_api_token", "--name", "ci", "--scope", "apply-plan", "--plan", str(plan.pk), stdout=out)
        env = dict(os.environ, BUMBLECD_TEST_API=self.live_server_url, BUMBLECD_URL=self.live_server_url,
                   BUMBLECD_TOKEN=out.getvalue().split()[-1], BUMBLECD_TEST_PLAN=str(plan.pk))
        with patch("apps.deployments.stacks.runs.enqueue") as enqueue:
            subprocess.run(["go", "test", "-count=1", "-run", "^TestDjangoPlan$"], cwd="integrations/terraform",
                           env=env, check=True, timeout=120)
            test = """
import os
from integrations.pulumi.bumblecd_plan import PlanProvider
props = dict(dashboard=os.environ['BUMBLECD_URL'], plan_id=int(os.environ['BUMBLECD_TEST_PLAN']))
receipt = PlanProvider().create(props)
assert len(receipt.outs['deployments']) == 1 and receipt.outs['applied_at']
"""
            subprocess.run([env["BUMBLECD_TEST_PULUMI_PYTHON"], "-c", test], env=env, check=True, timeout=60)
            enqueue.assert_called_once()
        plan.refresh_from_db()
        self.assertEqual(len(plan.deployments), 1)
