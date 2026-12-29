"""Run with python -m unittest integrations.pulumi.provider_test."""

from unittest import TestCase
from unittest.mock import patch

from .bumblecd_plan import PlanProvider


class ProviderTests(TestCase):
    def test_receipt(self):
        provider = PlanProvider()
        inputs = {"dashboard": "https://test.example", "plan_id": 9}
        with patch("cli.bumblecd.Client.from_environment") as factory:
            client = factory.return_value
            client.base = "https://other.example/api/v1/"
            with self.assertRaises(ValueError):
                provider.create(inputs)
            client.apply_plan.assert_not_called()
            client.base = "https://test.example/api/v1/"
            client.apply_plan.return_value = {"id": 9, "applied_at": "ok", "deployments": [1, 2]}
            result = provider.create(inputs)
            self.assertEqual(result.outs["deployments"], [1, 2])
            self.assertFalse(provider.diff(result.id, result.outs, inputs).changes)
            self.assertTrue(provider.diff(result.id, result.outs, dict(inputs, plan_id=11)).changes)
            provider.delete(result.id, result.outs)
            client.apply_plan.assert_called_once_with(9)
