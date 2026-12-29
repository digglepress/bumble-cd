"""Audited, namespaced tools for installed Kubernetes targets."""
import json
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db.models import Max

from apps.core import audit
from apps.core.access import has_permission, is_owner
from orchestrator import kubernetes as kube

from . import fleets
from .models import FleetPlan

ACTIONS = ("view", "logs", "terminal", "rollback", "helm")


def grants(user, target):
    cfg = kube.destination(target)
    enabled = {"view", "logs"} | set(cfg.get("tools", []))
    member = cfg.get("members", {}).get(str(user.pk), [])
    owner = is_owner(user)
    return [key for key in ACTIONS if key in enabled and (
        owner or (key in member and has_permission(user, "kubernetes." + key))
    )]


def catalog(user):
    result = {}
    for target in (["kubernetes"] if settings.KUBE_API else []) + list(kube.targets()):
        try:
            actions = grants(user, target)
        except kube.KubernetesError:
            continue
        if "view" not in actions:
            continue
        cfg = kube.destination(target)
        result[target] = dict(target=target, actions=actions, workloads=[],
                              charts=sorted(cfg.get("charts", {})) if "helm" in actions else [])
    if not result:
        return []
    # Decode each applied definition only once, regardless of the number of clusters.
    latest = FleetPlan.objects.filter(applied_at__isnull=False).values("fleet_id").annotate(pk_max=Max("id"))
    plans = FleetPlan.objects.filter(pk__in=latest.values("pk_max")).only("manifest", "preview", "fleet_id")
    for plan in plans.order_by("fleet_id").iterator(chunk_size=100):
        target = plan.manifest.get("target")
        if target not in result:
            continue
        cfg = kube.destination(target)
        if plan.manifest.get("destination") == [cfg["api"], cfg["namespace"]]:
            result[target]["workloads"].extend(dict(fleet=plan.fleet_id, service=r["name"]) for r in plan.preview)
    return list(result.values())


def capture(argv, directory, env):
    """Drain a noisy terminal continuously while retaining only the first 32 KiB."""
    data = bytearray()
    with subprocess.Popen(argv, cwd=directory, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        def drain():
            while chunk := proc.stdout.read(8192):
                data.extend(chunk[:32768 - len(data)])

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            if proc.wait(timeout=45):
                raise kube.KubernetesError("Cluster command failed. Inspect workload state before retrying.")
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        finally:
            reader.join()
    return data.decode("utf8", "replace")


def invoke(cfg, tool, args):
    ns = cfg["namespace"]
    url = urlsplit(cfg["api"])
    if (url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment
            or not re.fullmatch("[a-z0-9-]{1,63}", ns)):
        raise kube.KubernetesError("Check the cluster address and namespace.")
    binary = shutil.which(tool)
    if not binary:
        raise kube.KubernetesError(f"Install {tool} in the dashboard image first.")
    try:
        with TemporaryDirectory() as directory:
            config = Path(directory) / "config"
            config.write_text(json.dumps(dict(
                apiVersion="v1", kind="Config", **{"current-context": "local"},
                contexts=[dict(name="local", context=dict(cluster="local", user="local", namespace=ns))],
                clusters=[dict(name="local", cluster={"server": cfg["api"],
                                                      "certificate-authority": str(Path(cfg["ca_file"]).resolve())})],
                users=[dict(name="local", user={"tokenFile": str(Path(cfg["token_file"]).resolve())})],
            )))
            config.chmod(0o600)
            env = dict(HOME=directory, KUBECONFIG=str(config), PATH=os.environ["PATH"])
            if "SYSTEMROOT" in os.environ:
                env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            return capture([binary, "--namespace", ns, *args], directory, env)
    except (OSError, subprocess.SubprocessError) as exc:
        raise kube.KubernetesError("Command failed or timed out. Inspect cluster status before retrying.") from exc


def operate(request):
    data = request.data
    action, target = data["operation"], data["target"]
    cfg = kube.destination(target)
    access = grants(request.user, target)
    if "view" not in access or action not in access:
        raise PermissionDenied
    if action in ("helm", "rollback", "terminal") and data.get("confirmed") is not True:
        raise kube.KubernetesError("Confirm the cluster action.")
    if action == "helm":
        chart = data["chart"]
        if not re.fullmatch("[a-z][a-z0-9-]{0,48}", chart):
            raise ValueError
        path = Path(cfg["charts"][chart])
        if not path.is_absolute() or not path.is_dir():
            raise kube.KubernetesError("Mount an approved local chart directory.")
        audit.record(request, "cluster.helm", detail=dict(target=target, chart=chart))
        revision = data.get("revision")
        if revision:
            args = ["rollback", chart, revision_number(revision)]
        else:
            args = ["upgrade", "--install", chart, str(path)]
        invoke(cfg, "helm", args + ["--no-hooks", "--timeout", "35s"])
        return dict(output="Helm operation submitted.")
    plan = FleetPlan.objects.filter(fleet_id=int(data["fleet"]), applied_at__isnull=False).order_by("-pk").first()
    service = data["service"]
    if (not plan or plan.manifest["target"] != target or not any(r["name"] == service for r in plan.preview)):
        raise PermissionDenied
    item = fleets.for_scope(fleets.parse(plan.manifest["yaml"]), plan.fleet.scope)["services"][service]
    kind = "statefulset" if item.get("storage") else "deployment"
    if "batch" in item:
        kind = "cronjob" if "schedule" in item["batch"] else "job"
    name = f"wg-{plan.fleet_id}-{service}"
    audit.record(request, "cluster." + action, target=plan.fleet, detail=dict(target=target, service=service))
    pod = data["pod"] if action in ("logs", "terminal") else None
    result = kube.observe(target, plan.manifest.get("destination"), name, kind, pod if action == "logs" else None)
    if action == "view":
        return dict(output=json.dumps(result, indent=2), pods=[p["name"] for p in result["pods"]])
    if action == "rollback":
        if kind not in ("deployment", "statefulset") or plan.fleet.automatic:
            raise kube.KubernetesError("Pause automatic reconciliation and select a rollout workload.")
        output = invoke(cfg, "kubectl", ["rollout", "undo", kind + "/" + name,
                                         "--to-revision=" + revision_number(data["revision"])])
    elif action == "terminal":
        if (not re.fullmatch("[a-z0-9][a-z0-9.-]{0,252}", pod)
                or pod not in [p["name"] for p in result["pods"] if p["phase"] == "Running"]):
            raise kube.KubernetesError("Select a running workload pod.")
        cmd = data["command"]
        if not isinstance(cmd, str) or not 0 < len(cmd.strip()) <= 2048:
            raise ValueError
        output = invoke(cfg, "kubectl", ["exec", pod, "-c", "main", "--", "/bin/sh", "-c", cmd])
    else:
        output = result["log"]
    for secret in item.get("environment", {}).values():
        if secret:
            output = output.replace(str(secret), "••••")
    return dict(output=output or "Done.")


def revision_number(value):
    if not re.fullmatch("[1-9][0-9]{0,8}", str(value)):
        raise kube.KubernetesError("Select a positive revision.")
    return str(value)
