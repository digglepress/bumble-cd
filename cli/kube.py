"""Operator tools for a named local context. Kubernetes RBAC authorizes every operation."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


def name(value):
    if not re.fullmatch("[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?", value):
        raise argparse.ArgumentTypeError("Expected a Kubernetes resource name.")
    return value


def workload(value):
    kind, _, key = value.partition("/")
    if kind not in {"deployment", "statefulset"}:
        raise argparse.ArgumentTypeError("Use deployment/NAME or statefulset/NAME.")
    return kind + "/" + name(key)


def run(args):
    if not args.context.strip() or args.context.startswith("-"):
        raise ValueError("Specify an explicit context.")
    base = ["kubectl", "--context", args.context, "--namespace", args.namespace]
    cmd = args.command
    if cmd == "events":
        extra = ["events", "--types=Warning,Normal"]
    elif cmd == "status":
        extra = ["rollout", "status", args.workload, "--timeout=180s"]
    elif cmd == "history":
        extra = ["rollout", "history", args.workload]
    elif cmd == "rollback":
        if args.revision < 1 or args.confirm != args.workload:
            raise ValueError("Confirm the workload name and a positive revision.")
        subprocess.run([*base, "rollout", "undo", args.workload, "--to-revision=" + str(args.revision)], check=True)
        extra = ["rollout", "status", args.workload, "--timeout=180s"]
    elif cmd == "logs":
        extra = ["logs", args.pod, "-c", args.container, "--timestamps", "--tail=200"]
        if args.follow:
            extra.append("--follow")
    elif cmd == "terminal":
        extra = ["exec", "-it", args.pod, "-c", args.container, "--", "/bin/sh"]
    elif cmd == "helm":
        if args.confirm and args.confirm != args.release:
            raise ValueError("Confirm the release name.")
        base = ["helm", "upgrade", "--install", args.release, str(args.chart.resolve(strict=True)),
                "--kube-context", args.context, "--namespace", args.namespace]
        extra = ["--wait", "--timeout", "5m"] if args.confirm else ["--dry-run=server", "--hide-secret"]
        if args.values:
            extra += ["--values", str(args.values.resolve(strict=True))]
    else:
        extra = ["get", "deployment,statefulset,service,ingress,job,cronjob,hpa,pvc", "-o", "json"]
        listing = json.loads(subprocess.check_output([*base, *extra], timeout=30))
        for obj in listing["items"]:
            status = obj.get("status", {})
            print(obj["kind"], obj["metadata"]["name"],
                  json.dumps({k: status[k] for k in ("readyReplicas", "updatedReplicas", "phase",
                                                   "active", "failed", "succeeded") if k in status}))
        return
    subprocess.run([*base, *extra], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--namespace", type=name, required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for key in ("list", "events", "status", "rollback", "history", "logs", "terminal", "helm"):
        sub = commands.add_parser(key)
        if key in ("status", "history", "rollback"):
            sub.add_argument("workload", type=workload)
        if key in ("logs", "terminal"):
            sub.add_argument("pod", type=name)
            sub.add_argument("--container", type=name, default="main")
        if key == "logs":
            sub.add_argument("--follow", action="store_true")
        if key == "rollback":
            sub.add_argument("--revision", required=True, type=int)
            sub.add_argument("--confirm", required=True)
        if key == "helm":
            sub.add_argument("release", type=name)
            sub.add_argument("chart", type=Path)
            sub.add_argument("--values", type=Path)
            sub.add_argument("--confirm")
    try:
        run(parser.parse_args())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
