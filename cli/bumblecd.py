"""BumbleCD v1 Python client and CLI. Only the Python standard library is needed."""

import argparse
import json
import os
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def origin(url):
    parts = urlsplit(url)
    local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parts.hostname or parts.username is not None or parts.path not in ("", "/")
            or parts.query or parts.fragment or "\\" in url
            or parts.scheme not in (("http", "https") if local else ("https",))):
        raise ValueError("Provide an HTTPS origin, or a loopback address for local testing.")
    return url.rstrip("/")


def fetch(url, token, data=None):
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data, allow_nan=False).encode()
    request = Request(url, data=body, headers=headers)
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as reply:
            return json.load(reply)
    except HTTPError as exc:
        with exc:
            try:
                error = json.loads(exc.read(4096))
            except ValueError:
                error = None
            detail = (error.get("detail") or error.get("error")) if isinstance(error, dict) else None
            raise ValueError(f"HTTP {exc.code} · {detail or exc.reason}") from None


class Client:
    def __init__(self, url, token):
        self.base = origin(url) + "/api/v1/"
        if not token:
            raise ValueError("Set a BumbleCD API token.")
        self.token = token

    @classmethod
    def from_environment(cls, context=None):
        if context and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", context):
            raise ValueError("Choose a context with letters, digits and underscores.")
        prefix = "BUMBLECD_" + (context.upper() + "_" if context else "")
        return cls(os.getenv(prefix + "URL", ""), os.getenv(prefix + "TOKEN", ""))

    def cluster_status(self):
        return fetch(self.base + "cluster", self.token)

    def apply_plan(self, plan_id):
        if type(plan_id) is not int or plan_id < 1:
            raise ValueError("Expected a positive Stack plan ID.")
        return fetch(self.base + f"stack-plans/{plan_id}/apply", self.token, {})

    def services(self, project=None, environment=None):
        params = {k: v for k, v in {"project": project, "environment": environment}.items() if v}
        while True:
            page = fetch(self.base + "services/?" + urlencode(params), self.token)
            yield from page["services"]
            if not page.get("after"):
                break
            if page["after"] <= params.get("after", 0):
                raise ValueError("Invalid pagination cursor.")
            params["after"] = page["after"]

    def service(self, pk):
        return fetch(f"{self.base}services/{int(pk)}/", self.token)

    def deployment(self, pk):
        return fetch(f"{self.base}deployments/{int(pk)}/", self.token)

    def deploy(self, pk):
        return fetch(f"{self.base}services/{int(pk)}/deploy", self.token, {})

    def rollback(self, pk, deployment_id=None):
        data = {"deployment_id": int(deployment_id)} if deployment_id is not None else {}
        return fetch(f"{self.base}services/{int(pk)}/rollback", self.token, data)

    def scale(self, pk, replicas):
        return fetch(f"{self.base}services/{int(pk)}/scale", self.token, {"replicas": replicas})

    def signal(self, pk, metric, value):
        return fetch(f"{self.base}services/{int(pk)}/signal", self.token, {"metric": metric, "value": value})

    def logs(self, pk):
        return fetch(f"{self.base}services/{int(pk)}/logs", self.token)["logs"]

    def follow(self, pk):
        """Poll timestamped tails. Emit only the portion after the last overlapping window."""
        previous = []
        while True:
            current = self.logs(pk).splitlines()
            overlap = min(len(previous), len(current))
            while overlap and previous[-overlap:] != current[:overlap]:
                overlap -= 1
            yield from current[overlap:]
            previous = current
            time.sleep(5)

    def wait(self, pk, timeout):
        deadline = time.monotonic() + timeout
        while True:
            job = self.deployment(pk)["deployment"]
            if job["state"] in ("failed", "submitted", "cancelled"):
                return job
            if time.monotonic() >= deadline:
                raise TimeoutError("Deployment is still pending.")
            time.sleep(3)


def run(args):
    client = Client.from_environment(args.context)
    command = args.command
    if command == "cluster":
        return client.cluster_status()
    if command == "stack":
        return client.apply_plan(args.id)
    if command == "login":
        return fetch(client.base + "me", client.token)
    if command in ("projects", "services"):
        rows = list(client.services(args.project, args.environment))
        return sorted({r["project"] for r in rows}) if command == "projects" else rows
    if command == "signal":
        return client.signal(args.id, args.metric, args.value)
    if command == "scale":
        return client.scale(args.id, args.replicas)
    if command == "logs":
        if args.follow:
            for line in client.follow(args.id):
                print(line, flush=True)
            return None
        return client.logs(args.id)
    if command in ("deploy", "rollback"):
        result = client.deploy(args.id) if command == "deploy" else client.rollback(args.id, args.deployment)
        if args.wait:
            job = client.wait(result["deployment"]["id"], args.wait)
            if job["state"] != "submitted":
                raise ValueError(f"Deployment {job['id']} ended in {job['state']}.")
            return job
        return result
    return getattr(client, command)(args.id)


def main():
    parser = argparse.ArgumentParser(prog="bumblecd")
    parser.add_argument("--context", help="Use BUMBLECD_<CONTEXT>_URL and BUMBLECD_<CONTEXT>_TOKEN")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login", help="Validate credentials from the environment")
    commands.add_parser("cluster").add_argument("operation", choices=["status"])
    stack = commands.add_parser("stack")
    stack.add_argument("operation", choices=["apply"])
    stack.add_argument("id", type=int, help="Reviewed Stack plan ID")
    for name in ("services", "projects"):
        sub = commands.add_parser(name)
        sub.add_argument("list", nargs="?", choices=["list"])
        sub.add_argument("--project")
        sub.add_argument("--environment")
    for name in ("service", "deployment", "deploy", "logs", "scale", "rollback", "signal"):
        sub = commands.add_parser(name)
        sub.add_argument("id", type=int)
        if name in ("deploy", "rollback"):
            sub.add_argument("--wait", type=int, metavar="SECONDS")
        if name == "rollback":
            sub.add_argument("--deployment", type=int)
        if name == "scale":
            sub.add_argument("--replicas", type=int, required=True)
        if name == "logs":
            sub.add_argument("--follow", action="store_true", help="Print new lines from the recent log tail every 5 seconds")
        if name == "signal":
            sub.add_argument("metric", choices=["redis", "rabbitmq", "connections", "custom"])
            sub.add_argument("value", type=float)
    try:
        result = run(parser.parse_args())
        if result is not None:
            print(result if isinstance(result, str) else json.dumps(result, indent=2))
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
