"""Optional namespaced target for image-based multi-service Stacks."""

import base64
import copy
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import requests
from django.conf import settings


class KubernetesError(ValueError):
    pass


def targets():
    return {
        f"kubernetes:{name}": config for name, config in settings.KUBE_TARGETS.items()
        if re.fullmatch(r"[a-z][a-z0-9-]{0,39}", name)
    }


def destination(target):
    if target == "kubernetes":
        return dict(api=settings.KUBE_API, namespace=settings.KUBE_NAMESPACE,
                    token_file=settings.KUBE_TOKEN_FILE, ca_file=settings.KUBE_CA_FILE)
    config = targets().get(target)
    if not isinstance(config, dict) or not all(
        isinstance(config.get(key), str) and config[key] for key in ("api", "namespace", "token_file", "ca_file")
    ):
        raise KubernetesError("Check the named cluster and credential files.")
    return config


def placement(fleet, app, options, services, target):
    keys = {"near", "away", "spread", "gpu", "priority", "nodes"}
    if not isinstance(options, dict) or options.keys() - keys:
        raise KubernetesError("Unsupported placement options.")
    result = {}
    if "gpu" in options:
        count = options["gpu"]
        if type(count) is not int or not 1 <= count <= 64:
            raise KubernetesError("Request 1–64 GPUs.")
        app.kube_gpu = count
    if "nodes" in options:
        labels = options["nodes"]
        if (not isinstance(labels, dict) or not labels or any(
            not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,62}", k)
            or not isinstance(v, str) or not v for k, v in labels.items()
        )):
            raise KubernetesError("Provide node labels with string values.")
        result["nodeSelector"] = labels
    if "priority" in options:
        value = options["priority"]
        if not isinstance(value, str) or value not in target.get("priorities", []):
            raise KubernetesError("Select an allowed priority class for this target.")
        result["priorityClassName"] = value
    for key, field in (("near", "podAffinity"), ("away", "podAntiAffinity")):
        if key not in options:
            continue
        peer = options[key]
        if not isinstance(peer, str) or peer not in services or (key == "near" and peer == app.slug):
            raise KubernetesError("Use a valid Stack service for placement.")
        match = {"app.kubernetes.io/instance": f"wg-{fleet.pk}-{peer}",
                 "app.kubernetes.io/managed-by": settings.INSTALLATION_NAMESPACE}
        term = {"labelSelector": {"matchLabels": match}, "topologyKey": "kubernetes.io/hostname"}
        result.setdefault("affinity", {})[field] = {
            "preferredDuringSchedulingIgnoredDuringExecution": [{"weight": 100, "podAffinityTerm": term}]
        }
    if "spread" in options:
        if options["spread"] not in ("zone", "node"):
            raise KubernetesError("Spread across zone or node.")
        result["topologySpreadConstraints"] = [{
            "maxSkew": 1, "whenUnsatisfiable": "ScheduleAnyway",
            "topologyKey": "topology.kubernetes.io/zone" if options["spread"] == "zone" else "kubernetes.io/hostname",
            "labelSelector": {"matchLabels": {"app.kubernetes.io/instance": f"wg-{fleet.pk}-{app.slug}"}},
        }]
    return result


def configure(fleet, app, item, policy, services, target="kubernetes"):
    """Validate the optional cluster-only settings before contacting the target."""
    name = f"wg-{fleet.pk}-{app.slug}"
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]", name):
        raise KubernetesError("Use a shorter DNS-compatible service name.")
    cluster = destination(target)
    app.kube_placement = placement(fleet, app, item.get("placement", {}), services, cluster)
    app.kube_constraints = item.get("placement", {})
    if "batch" in item:
        batch = item["batch"]
        if (not isinstance(batch, dict) or batch.keys() - {"schedule", "retries", "deadline", "suspend"}
                or item.keys() & {"ingress", "health", "replicas", "storage", "autoscaling", "port"}):
            raise KubernetesError("Batch workloads cannot have replicas, storage, HTTP settings or autoscaling.")
        if "schedule" in batch and (
            len(name) > 52 or not isinstance(batch["schedule"], str) or len(batch["schedule"].split()) != 5
        ):
            raise KubernetesError("Provide a five-field UTC schedule and a resource name up to 52 characters.")
        if "suspend" in batch and ("schedule" not in batch or type(batch["suspend"]) is not bool):
            raise KubernetesError("Only scheduled jobs can be suspended.")
        for key, low, high in (("retries", 0, 10), ("deadline", 1, 86400)):
            if key in batch and (type(batch[key]) is not int or not low <= batch[key] <= high):
                raise KubernetesError("Check job retry and deadline limits.")
        app.kube_batch = batch
    if "ingress" in item:
        from apps.deployments.domains import normalize_hostname

        host = normalize_hostname(item["ingress"])
        suffix = cluster.get("ingress_suffix")
        if (not suffix or host.partition(".")[2] != suffix or not cluster.get("tls_secret")
                or not cluster.get("ingress_class") or "allowFrom" in item):
            raise KubernetesError("Choose an approved ingress domain without a pod-only ingress policy.")
        app.kube_route = {"host": host, "tls": cluster["tls_secret"], "class": cluster["ingress_class"]}
    config = item.get("config", {})
    if not isinstance(config, dict) or any(
        not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", key)
        or key in app.environment or not isinstance(value, str) or "\0" in value or "{{" in value
        for key, value in config.items()
    ):
        raise KubernetesError("Use unique, non-secret string settings in config.")
    if "allowFrom" in item:
        sources = item["allowFrom"]
        if not isinstance(sources, list) or any(
            not isinstance(source, str) or source not in services for source in sources
        ):
            raise KubernetesError("List only service names in this Stack under allowFrom.")
        app.kube_ingress = sorted(set(sources))
    if "storage" in item:
        storage = item["storage"]
        if (
            not isinstance(storage, dict) or set(storage) != {"path", "size"}
            or not isinstance(storage["path"], str)
            or not re.fullmatch(r"(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)+", storage["path"])
            or not isinstance(storage["size"], str)
            or not re.fullmatch(r"[1-9][0-9]{0,4}Gi", storage["size"])
        ):
            raise KubernetesError("Provide an absolute storage path and a size such as 5Gi.")
        if policy:
            raise KubernetesError("Scale persistent workloads explicitly.")
        app.kube_storage = storage
    if policy and not (policy["cpu"] and 1 <= policy["minimum"] <= app.replicas <= policy["maximum"]):
        raise KubernetesError("Choose a CPU target and an initial replica count within the HPA range.")
    app.kube_scaling = policy
    app.kube_config = config


def summary(app):
    result = ["Secret"]
    if hasattr(app, "kube_batch"):
        result.append("CronJob " + app.kube_batch["schedule"] + " UTC" if "schedule" in app.kube_batch else "Job")
    else:
        result.append("Service")
    if route := getattr(app, "kube_route", None):
        result.append("Ingress " + route["host"] + " via " + route["class"] + " / " + route["tls"])
    if getattr(app, "kube_placement", None):
        result.append("Placement " + json.dumps(app.kube_constraints, sort_keys=True))
    if getattr(app, "kube_gpu", None):
        result.append(f"{app.kube_gpu} NVIDIA GPU per pod")
    if storage := getattr(app, "kube_storage", None):
        result.extend(["StatefulSet", f"{storage['size']} per replica at {storage['path']}"])
    elif not hasattr(app, "kube_batch"):
        result.append("Deployment")
    if getattr(app, "kube_config", None):
        result.append("ConfigMap")
    if hasattr(app, "kube_ingress"):
        result.append("Ingress from " + (", ".join(app.kube_ingress) or "no pods"))
    if scale := getattr(app, "kube_scaling", None):
        result.append(f"HPA {scale['minimum']}–{scale['maximum']} at {scale['cpu']}% CPU")
    return result


def resources(fleet, app, namespace=None):
    name = f"wg-{fleet.pk}-{app.slug}"
    labels = {"app.kubernetes.io/instance": name, "app.kubernetes.io/managed-by": settings.INSTALLATION_NAMESPACE}
    meta = {"name": name, "labels": labels, "namespace": namespace or settings.KUBE_NAMESPACE}
    storage = getattr(app, "kube_storage", None)
    scale = getattr(app, "kube_scaling", None)
    config = getattr(app, "kube_config", {})
    limits = {}
    if getattr(app, "kube_gpu", None):
        limits["nvidia.com/gpu"] = str(app.kube_gpu)
    if app.memory_mb:
        limits["memory"] = f"{app.memory_mb}Mi"
    if app.cpu_millicores:
        limits["cpu"] = f"{app.cpu_millicores}m"
    container = dict(
        name="main",
        image=app.image,
        ports=[dict(containerPort=app.port)],
        resources={"limits": limits},
        envFrom=[{"secretRef": {"name": name}}],
    )
    if app.container_command:
        container["args"] = app.container_command
    if scale:
        container["resources"]["requests"] = {"cpu": limits["cpu"]}
    if storage:
        container["volumeMounts"] = [{"name": "data", "mountPath": storage["path"]}]
    if config:
        container["envFrom"].append({"configMapRef": {"name": name}})
    if app.container_user:
        container["securityContext"] = {"runAsUser": int(app.container_user), "runAsNonRoot": True}
    if getattr(app, "restricted", False):
        container["securityContext"].update(
            allowPrivilegeEscalation=False, readOnlyRootFilesystem=True,
            capabilities={"drop": ["ALL"]}, seccompProfile={"type": "RuntimeDefault"},
        )
    for kind, probe in app.probes.items():
        if kind != "readiness" and probe["successes"] != 1:
            raise KubernetesError("Startup and liveness checks require one success.")
        check = dict(
            timeoutSeconds=probe["timeout"],
            initialDelaySeconds=probe["delay"],
            periodSeconds=probe["interval"],
            failureThreshold=probe["failures"],
            successThreshold=probe["successes"],
        )
        if probe["type"] == "command":
            check["exec"] = {"command": ["/bin/sh", "-c", probe["command"]]}
        elif probe["type"] == "tcp":
            check["tcpSocket"] = {"port": probe["port"]}
        else:
            check["httpGet"] = {
                "port": probe["port"],
                "path": probe["path"],
                "scheme": probe["type"].upper(),
            }
            if probe.get("host"):
                check["httpGet"]["httpHeaders"] = [{"name": "Host", "value": probe["host"]}]
        container[kind + "Probe"] = check
    secret = {k: base64.b64encode(v.encode()).decode() for k, v in app.environment.items()}
    annotations = {}
    if scale:
        annotations["bumblecd.io/hpa"] = "true"
    if hasattr(app, "kube_ingress"):
        annotations["bumblecd.io/ingress-policy"] = "true"
    batch = getattr(app, "kube_batch", None)
    kind = ("CronJob" if "schedule" in batch else "Job") if batch is not None else (
        "StatefulSet" if storage else "Deployment"
    )
    if batch is None:
        yield "api/v1", "services", dict(
            apiVersion="v1", kind="Service", metadata=dict(meta, annotations=annotations),
            spec=dict(**({"clusterIP": "None"} if storage else {}),
                      selector=labels, ports=[dict(name="http", port=app.port, targetPort=app.port)]),
        )
    if route := getattr(app, "kube_route", None):
        backend = {"service": {"name": name, "port": {"number": app.port}}}
        paths = [{"path": "/", "pathType": "Prefix", "backend": backend}]
        yield "apis/networking.k8s.io/v1", "ingresses", dict(
            apiVersion="networking.k8s.io/v1", kind="Ingress", metadata=meta.copy(),
            spec=dict(ingressClassName=route["class"],
                      tls=[{"hosts": [route["host"]], "secretName": route["tls"]}],
                      rules=[{"host": route["host"], "http": {"paths": paths}}]),
        )
    if hasattr(app, "kube_ingress"):
        peers = [
            {"podSelector": {"matchLabels": {**labels, "app.kubernetes.io/instance": f"wg-{fleet.pk}-{slug}"}}}
            for slug in app.kube_ingress
        ]
        rules = [{"from": peers, "ports": [{"protocol": "TCP", "port": app.port}]}] if peers else []
        yield "apis/networking.k8s.io/v1", "networkpolicies", dict(
            apiVersion="networking.k8s.io/v1", kind="NetworkPolicy", metadata=meta.copy(),
            spec=dict(podSelector={"matchLabels": labels}, policyTypes=["Ingress"], ingress=rules),
        )
    yield "api/v1", "secrets", dict(
        apiVersion="v1", kind="Secret", metadata=dict(meta, annotations={
            "bumblecd.io/workload": kind, "bumblecd.io/public": str(bool(getattr(app, "kube_route", None))),
        }), type="Opaque", data=secret,
    )
    if config:
        yield "api/v1", "configmaps", dict(
            apiVersion="v1", kind="ConfigMap", metadata=meta.copy(), data=config.copy(),
        )
    revision = hashlib.sha256(json.dumps([secret, config] if config else secret, sort_keys=True).encode()).hexdigest()
    pod = dict(
        metadata=dict(labels=labels, annotations={f"{settings.INSTALLATION_NAMESPACE}.io/revision": revision}),
        spec=dict(automountServiceAccountToken=False, containers=[container], **copy.deepcopy(getattr(app, "kube_placement", {}))),
    )
    if batch is not None:
        container.pop("ports")
        pod["spec"]["restartPolicy"] = "Never"
        job = dict(template=pod, backoffLimit=batch.get("retries", 0), activeDeadlineSeconds=batch.get("deadline", 1800))
        if kind == "CronJob":
            job = dict(schedule=batch["schedule"], timeZone="Etc/UTC", suspend=batch.get("suspend", False),
                       concurrencyPolicy="Forbid", successfulJobsHistoryLimit=2, failedJobsHistoryLimit=2,
                       jobTemplate={"spec": job})
        yield "apis/batch/v1", kind.lower() + "s", dict(apiVersion="batch/v1", kind=kind, metadata=meta.copy(), spec=job)
        return
    spec = dict(replicas=app.replicas, selector={"matchLabels": labels}, template=pod)
    if storage:
        spec["serviceName"] = name
        spec["volumeClaimTemplates"] = [dict(
            metadata={"name": "data", "labels": labels},
            spec={"accessModes": ["ReadWriteOnce"], "resources": {"requests": {"storage": storage["size"]}}},
        )]
    yield "apis/apps/v1", kind.lower() + "s", dict(
        apiVersion="apps/v1", kind=kind, metadata=meta.copy(), spec=spec,
    )
    if scale:
        yield "apis/autoscaling/v2", "horizontalpodautoscalers", dict(
            apiVersion="autoscaling/v2", kind="HorizontalPodAutoscaler", metadata=meta.copy(),
            spec=dict(
                minReplicas=scale["minimum"], maxReplicas=scale["maximum"],
                scaleTargetRef={"apiVersion": "apps/v1", "kind": kind, "name": name},
                metrics=[{"type": "Resource", "resource": {
                    "name": "cpu", "target": {"type": "Utilization", "averageUtilization": scale["cpu"]},
                }}],
            ),
        )


def submit(fleet, apps, *, preview, target="kubernetes"):
    config = destination(target)
    api = urlsplit(config["api"])
    namespace = config["namespace"]
    if (
        api.scheme != "https"
        or not api.hostname
        or api.username
        or api.query
        or api.fragment
        or not re.fullmatch("[a-z0-9-]{1,63}", namespace)
    ):
        raise KubernetesError("Configure the Kubernetes HTTPS API and namespace first.")
    try:
        with requests.Session() as client:
            client.trust_env = False
            client.verify = config["ca_file"]
            client.headers["Authorization"] = (
                "Bearer " + Path(config["token_file"]).read_text().strip()
            )
            for app in apps:
                for group, plural, payload in resources(fleet, app, namespace):
                    meta = payload["metadata"]
                    path = (
                        f"{config['api'].rstrip('/')}/{group}/namespaces/{namespace}/{plural}"
                    )
                    current = client.get(
                        path + "/" + meta["name"], allow_redirects=False, timeout=10
                    )
                    params = {"fieldManager": settings.INSTALLATION_NAMESPACE}
                    if preview:
                        params["dryRun"] = "All"
                    if current.status_code == 404:
                        response = client.post(
                            path, json=payload, params=params, allow_redirects=False, timeout=10
                        )
                    elif current.status_code == 200:
                        live = current.json()
                        existing = live["metadata"]
                        if any(
                            existing.get("labels", {}).get(k) != v
                            for k, v in meta["labels"].items()
                        ):
                            raise KubernetesError("A resource name belongs to another workload.")
                        # Merge-patch with a version precondition preserves server-assigned
                        # fields (e.g. clusterIP). Arrays replace in full, maps need explicit
                        # deletions. Never force ownership over a concurrent API change.
                        meta["resourceVersion"] = existing["resourceVersion"]
                        if plural == "secrets":
                            old = existing.get("annotations", {})
                            current_kind = old.get("bumblecd.io/workload")
                            new_kind = meta["annotations"]["bumblecd.io/workload"]
                            if (current_kind and current_kind != new_kind) or (not current_kind and new_kind in ("Job", "CronJob")):
                                raise KubernetesError("Use a new service name to change the workload type.")
                            if old.get("bumblecd.io/public") == "True" and meta["annotations"]["bumblecd.io/public"] != "True":
                                raise KubernetesError("Retain the Ingress or retire it explicitly on the cluster.")
                        if plural in ("deployments", "statefulsets", "cronjobs"):
                            spec, previous = payload["spec"], live["spec"]
                            if plural == "cronjobs":
                                spec, previous = spec["jobTemplate"]["spec"], previous["jobTemplate"]["spec"]
                            changes = spec["template"]["spec"]
                            for field in ("nodeSelector", "affinity", "topologySpreadConstraints", "priorityClassName"):
                                if field in previous["template"]["spec"]:
                                    changes.setdefault(field, None)
                            for key in ("nodeSelector", "affinity"):
                                if changes.get(key):
                                    for entry in previous["template"]["spec"].get(key, {}):
                                        changes[key].setdefault(entry, None)
                        if plural == "services":
                            if (live["spec"].get("clusterIP") == "None") != ("clusterIP" in payload["spec"]):
                                raise KubernetesError("Use a new service name to change the workload type.")
                            for key in ("bumblecd.io/hpa", "bumblecd.io/ingress-policy"):
                                if existing.get("annotations", {}).get(key) and key not in meta["annotations"]:
                                    raise KubernetesError("Keep configured autoscaling and ingress policies in the manifest.")
                        if plural == "deployments" and getattr(app, "kube_scaling", None):
                            # Leave the live scale under the HPA's control during updates.
                            payload["spec"].pop("replicas")
                        if plural in ("secrets", "configmaps"):
                            for key in live.get("data", {}).keys() - payload["data"].keys():
                                payload["data"][key] = None
                        response = client.patch(
                            path + "/" + meta["name"],
                            data=json.dumps(payload),
                            params=params,
                            headers={"Content-Type": "application/merge-patch+json"},
                            allow_redirects=False,
                            timeout=10,
                        )
                    else:
                        raise KubernetesError("Cannot read the target namespace.")
                    if response.status_code not in (200, 201):
                        raise KubernetesError(
                            f"Kubernetes declined {plural} ({response.status_code}). Review access and retry the plan."
                        )
    except (requests.RequestException, OSError, KeyError) as exc:
        raise KubernetesError("Cannot reach the configured Kubernetes API.") from exc


def observe(target, pinned, name, kind, pod=None):
    """Read only the selected managed workload. Never return pod specs or environment data."""
    config = destination(target)
    api = urlsplit(config["api"])
    ns = config["namespace"]
    if (pinned != [config["api"], ns] or api.scheme != "https" or not api.hostname or api.username
            or api.query or api.fragment or not re.fullmatch("[a-z0-9-]{1,63}", ns)
            or not re.fullmatch("[a-z0-9-]{1,63}", name) or not config.get("ca_file")):
        raise KubernetesError("Review the target identity and CA before reading workloads.")
    kinds = {"deployment": "apps", "statefulset": "apps", "job": "batch", "cronjob": "batch"}
    labels = {"app.kubernetes.io/instance": name, "app.kubernetes.io/managed-by": settings.INSTALLATION_NAMESPACE}
    base = config["api"].rstrip("/")
    core = f"{base}/api/v1/namespaces/{ns}"
    try:
        with requests.Session() as client:
            client.trust_env = False
            client.verify = config["ca_file"]
            client.headers["Authorization"] = "Bearer " + Path(config["token_file"]).read_text().strip()

            def read(url, **params):
                response = client.get(url, params=params, timeout=(3, 6), allow_redirects=False)
                if response.status_code != 200:
                    raise KubernetesError("Cannot read workload. Check the namespace, resource and read permissions.")
                return response

            route = f"{base}/apis/{kinds[kind]}/v1/namespaces/{ns}/{kind}s/{name}"
            current = read(route).json()
            meta = current["metadata"]
            if not labels.items() <= meta["labels"].items():
                raise KubernetesError("Workload ownership changed.")
            status = current.get("status", {})
            summary = {key: status[key] for key in (
                "updatedReplicas", "readyReplicas", "availableReplicas", "failed", "succeeded",
                "lastScheduleTime", "lastSuccessfulTime", "currentRevision", "updateRevision",
            ) if key in status}
            if kind in ("deployment", "statefulset"):
                summary["desired"] = current["spec"]["replicas"]
                summary["observed"] = status.get("observedGeneration", 0) >= meta["generation"]
            else:
                summary["active"] = len(status.get("active", [])) if kind == "cronjob" else status.get("active", 0)
            selector = ",".join(f"{k}={v}" for k, v in labels.items())
            group = read(core + "/pods", labelSelector=selector, limit=100).json()
            pods = []
            for item in group["items"]:
                info = item["metadata"]
                if not labels.items() <= info.get("labels", {}).items():
                    continue
                state = item.get("status", {})
                pods.append(dict(name=info["name"], phase=state.get("phase", "Pending"),
                                 restarts=sum(c["restartCount"] for c in state.get("containerStatuses", []))))
            if pod is not None:
                if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", pod) or pod not in {p["name"] for p in pods}:
                    raise KubernetesError("Select a current pod from this workload.")
                return dict(log=read(core + "/pods/" + pod + "/log", container="main", tailLines=100,
                                     limitBytes=32000, timestamps="true").text[-32000:])
            events = read(core + "/events", fieldSelector="involvedObject.uid=" + meta["uid"], limit=30).json()
            return dict(metrics=summary, pods=pods, more=bool(group.get("metadata", {}).get("continue")),
                        events=[dict(reason=e["reason"], level=e.get("type", "Normal"),
                                     time=e.get("lastTimestamp") or e.get("eventTime") or e["metadata"]["creationTimestamp"])
                                for e in events["items"]])
    except (requests.RequestException, KeyError, OSError, ValueError, TypeError) as exc:
        if isinstance(exc, KubernetesError):
            raise
        raise KubernetesError("Kubernetes status unavailable. Check API connectivity and read permissions.") from exc
