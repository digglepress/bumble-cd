"""Review and deploy digest-pinned PR images on a dedicated Kubernetes preview cluster."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

OWNER = "bumblecd.io/preview"


def identity(repository, number):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repository) or not 1 <= number <= 2**31 - 1:
        raise ValueError("Specify a repository and a pull request number.")
    key = hashlib.sha256(repository.lower().encode()).hexdigest()[:16]
    return f"pr-{number}-{key}"


def manifests(config, ns):
    domain = config["domain"]
    if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}", domain):
        raise ValueError("Use a dedicated DNS suffix.")
    host = ns + "." + domain
    components = config["services"]
    if "web" not in components or not 1 <= len(components) <= 8:
        raise ValueError("Use a web component and at most seven dependencies.")
    objects = []

    def add(kind, name, spec, version="v1"):
        objects.append(dict(apiVersion=version, kind=kind, metadata={
            "name": name, "namespace": ns, "labels": {OWNER: ns},
        }, spec=spec))

    add("ResourceQuota", "limits", {"hard": {"pods": "18", "limits.cpu": "9", "limits.memory": "9Gi"}})
    dns = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
           "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}
    ingress = {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": config["ingress_namespace"]}}}
    local = {"podSelector": {}}
    add("NetworkPolicy", "isolate", {
        "podSelector": {}, "policyTypes": ["Ingress", "Egress"], "ingress": [{"from": [local]}],
        "egress": [{"to": [local]}, {"to": [dns], "ports": [{"port": 53, "protocol": p} for p in ["UDP", "TCP"]]}],
    }, "networking.k8s.io/v1")
    for name, item in components.items():
        if not re.fullmatch("[a-z][a-z0-9-]{0,30}", name) or name.endswith("-"):
            raise ValueError("Use short DNS names for components.")
        image, port = item["image"], item["port"]
        if not re.fullmatch(r"[a-z0-9.-]+/[a-z0-9._/-]+@sha256:[a-f0-9]{64}", image):
            raise ValueError("Use an immutable registry image digest for each service.")
        if type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("Use a non-privileged container port.")
        labels = {OWNER: ns, "app": name}
        limits = {"cpu": "500m", "memory": "512Mi", "ephemeral-storage": "512Mi"}
        container = dict(name="main", image=image, ports=[{"containerPort": port}],
                         resources={"limits": limits, "requests": {"cpu": "50m", "memory": "64Mi"}},
                         readinessProbe={"tcpSocket": {"port": port}, "periodSeconds": 3},
                         securityContext={"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}})
        if "args" in item:
            args = item["args"]
            if (not isinstance(args, list) or len(args) > 32
                    or not all(isinstance(arg, str) and len(arg) <= 512 and "\x00" not in arg for arg in args)):
                raise ValueError("Use up to 32 short container arguments.")
            container["args"] = args
        pod = dict(automountServiceAccountToken=False, containers=[container], securityContext={
            "runAsNonRoot": True, "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"},
        })
        add("Deployment", name, {"replicas": 1, "selector": {"matchLabels": labels},
                                 "template": {"metadata": {"labels": labels}, "spec": pod}}, "apps/v1")
        add("Service", name, {"selector": labels, "ports": [{"port": port, "targetPort": port}]})
        if name == "web":
            add("NetworkPolicy", "web", {"podSelector": {"matchLabels": labels}, "policyTypes": ["Ingress"],
                                        "ingress": [{"from": [ingress], "ports": [{"port": port}]}]}, "networking.k8s.io/v1")
    backend = {"service": {"name": "web", "port": {"number": components["web"]["port"]}}}
    add("Ingress", "web", {
        "ingressClassName": config["ingress_class"], "tls": [{"hosts": [host]}],
        "rules": [{"host": host, "http": {"paths": [{"path": "/", "pathType": "Prefix", "backend": backend}]}}],
    }, "networking.k8s.io/v1")
    objects.sort(key=lambda row: row["kind"] not in {"ResourceQuota", "NetworkPolicy"})
    return "https://" + host, {"apiVersion": "v1", "kind": "List", "items": objects}


def preview(mode, context, repository, number, config=None):
    ns = identity(repository, number)
    base = ["kubectl", "--context", context, "--namespace", ns]
    if not context or context.startswith("-"):
        raise ValueError("A dedicated Kubernetes context is required.")

    def execute(*args, body=None):
        return subprocess.check_output([*base, *args], input=json.dumps(body).encode() if body else None,
                                       timeout=210).decode()

    if mode == "close":
        execute("delete", "namespace", "--field-selector=metadata.name=" + ns, "-l", OWNER + "=" + ns,
                "--ignore-not-found", "--wait=false")
        return f"Closed preview for #{number}."
    url, payload = manifests(config, ns)
    summary = [f"Preview for #{number} · {url}"] + [
        f"{key} · {row['image']} · {row['port']}" for key, row in config["services"].items()
    ]
    if mode == "plan":
        return "\n".join(summary)
    record = execute("get", "namespace", ns, "--ignore-not-found", "-o", "json")
    labels = {OWNER: ns, "pod-security.kubernetes.io/enforce": "restricted"}
    if record.strip():
        metadata = json.loads(record)["metadata"]
        if metadata.get("deletionTimestamp") or not labels.items() <= metadata.get("labels", {}).items():
            raise ValueError("Namespace is terminating or not an isolated BumbleCD preview.")
    else:
        execute("create", "-f", "-", body=dict(apiVersion="v1", kind="Namespace", metadata=dict(name=ns, labels=labels)))
    execute("apply", "--server-side", "--dry-run=server", "-f", "-", body=payload)
    execute("apply", "--server-side", "-f", "-", body=payload)
    for name in config["services"]:
        execute("rollout", "status", "deployment/" + name, "--timeout=180s")
    code = subprocess.check_output(["curl", "--proto", "=https", "--fail", "--silent", "--show-error",
                                    "--max-time", "15", "--retry", "3", "--output", os.devnull,
                                    "--write-out", "%{http_code}", url + "/"], timeout=90)
    if not re.fullmatch(rb"2[0-9]{2}", code):
        raise ValueError("Preview did not return a successful HTTPS response.")
    return "\n".join([*summary, "Rollouts and HTTP smoke test passed."])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["plan", "apply", "close"])
    parser.add_argument("--context", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--number", type=int, required=True)
    parser.add_argument("--config", type=Path)
    args = parser.parse_args()
    try:
        config = json.loads(args.config.read_text(encoding="utf-8")) if args.config else None
        print(preview(args.mode, args.context, args.repository, args.number, config))
    except (OSError, TypeError, KeyError, ValueError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
