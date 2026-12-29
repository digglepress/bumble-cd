"""Pulumi dynamic provider for immutable BumbleCD plan receipts."""

from pulumi import Input, Output, ResourceOptions
from pulumi.dynamic import CreateResult, DiffResult, Resource, ResourceProvider


class PlanProvider(ResourceProvider):
    def create(self, props):
        # Never capture the token in the serialized provider or resource state.
        from cli.bumblecd import Client, origin

        plan = props["plan_id"]
        if isinstance(plan, bool) or not isinstance(plan, (float, int)) or plan != int(plan) or plan < 1:
            raise ValueError("Choose a positive plan ID.")
        client = Client.from_environment()
        if client.base != origin(props["dashboard"]) + "/api/v1/":
            raise ValueError("BUMBLECD_URL must match the reviewed dashboard.")
        receipt = client.apply_plan(int(plan))
        if receipt["id"] != plan or not receipt["applied_at"]:
            raise ValueError("Unexpected BumbleCD receipt.")
        return CreateResult(f"{client.base}stack-plans/{int(plan)}", {
            "plan_id": plan, "dashboard": props["dashboard"],
            "applied_at": receipt["applied_at"], "deployments": receipt["deployments"],
        })

    def diff(self, resource_id, olds, news):
        changed = [key for key in ("plan_id", "dashboard") if olds.get(key) != news.get(key)]
        return DiffResult(changes=bool(changed), replaces=changed)

    def delete(self, resource_id, props):
        # Forgetting an execution receipt must never destroy a running service.
        return None


class StackPlan(Resource):
    applied_at: Output[str]
    deployments: Output[list[int]]

    def __init__(self, name: str, dashboard: Input[str], plan_id: Input[int], opts: ResourceOptions | None = None):
        super().__init__(PlanProvider(), name, {
            "dashboard": dashboard, "plan_id": plan_id, "applied_at": None, "deployments": None,
        }, opts)
