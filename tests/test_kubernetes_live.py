"""Explicitly opt in to a disposable, API-only K3s server. Never use local kubeconfig."""

import json
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from uuid import uuid4

from django.test import SimpleTestCase, override_settings

from apps.deployments.models import Application, Fleet
from apps.deployments.probes import validate_probes
from orchestrator import kubernetes

IMAGE = "rancher/k3s:v1.32.5-k3s1"


def docker(*args):
    return subprocess.check_output(["docker", *args], timeout=120, stderr=subprocess.PIPE)


@skipUnless(os.environ.get("BUMBLECD_TEST_K3S") == "1", "Opt in to the disposable K3s API test")
class KubernetesLiveTests(SimpleTestCase):
    def test_create_and_update(self):
        name = "wg-api-" + uuid4().hex[:10]
        server = (
            docker(
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "--label",
                "io.bumblecd.lab=" + name,
                "-p",
                "127.0.0.1::6443",
                "--memory",
                "1200m",
                IMAGE,
                "server",
                "--disable-agent",
                "--disable=traefik,metrics-server,local-storage,coredns,servicelb",
                "--disable-network-policy",
                "--tls-san",
                "127.0.0.1",
            )
            .decode()
            .strip()
        )
        self.addCleanup(docker, "stop", "-t", "10", server)

        def kubectl(*args):
            return docker("exec", server, "kubectl", "-n", "bumblecd", *args)

        for _ in range(45):
            time.sleep(1)
            try:
                if kubectl("get", "--raw=/readyz").strip() == b"ok":
                    break
            except subprocess.CalledProcessError:
                continue
        else:
            self.fail("K3s did not start")
        port = docker("port", server, "6443/tcp").decode().strip().split(":")[-1]
        kubectl("create", "namespace", "bumblecd")
        from cli.preview import manifests
        from tests.test_cli import preview_config

        _, objects = manifests(preview_config(), "bumblecd")
        subprocess.run(["docker", "exec", "-i", server, "kubectl", "apply", "--server-side", "--dry-run=server",
                        "-f", "-"], input=json.dumps(objects).encode(), check=True, timeout=60)
        kubectl("create", "serviceaccount", "bumblecd")
        kubectl(
            "create",
            "role",
            "operator",
            "--verb=get,create,patch",
            "--resource=secrets,services,deployments.apps,statefulsets.apps,configmaps,"
            "networkpolicies.networking.k8s.io,horizontalpodautoscalers.autoscaling,"
            "jobs.batch,cronjobs.batch,ingresses.networking.k8s.io",
        )
        kubectl(
            "create", "rolebinding", "operator", "--role=operator", "--serviceaccount=bumblecd:bumblecd"
        )
        kubectl("create", "role", "observer", "--verb=list", "--resource=pods,events")
        kubectl("create", "rolebinding", "observer", "--role=observer", "--serviceaccount=bumblecd:bumblecd")
        root = Path(self.enterContext(TemporaryDirectory()))
        token = root / "token"
        ca = root / "ca.pem"
        token.write_bytes(kubectl("create", "token", "bumblecd", "--duration=10m"))
        ca.write_bytes(
            docker("exec", server, "cat", "/var/lib/rancher/k3s/server/tls/server-ca.crt")
        )
        self.enterContext(
            override_settings(
                KUBE_API=f"https://127.0.0.1:{port}",
                KUBE_NAMESPACE="bumblecd",
                KUBE_TOKEN_FILE=token,
                KUBE_CA_FILE=str(ca),
            )
        )
        fleet = Fleet(pk=1)
        app = Application(
            slug="web",
            image="nginx:alpine",
            port=80,
            replicas=2,
            memory_mb=64,
            cpu_millicores=250,
            environment={"MODE": "test", "RETIRED": "old"},
            probes=validate_probes({"readiness": {"type": "http", "port": 80, "path": "/"}}),
        )
        kubernetes.submit(fleet, [app], preview=True)
        self.assertFalse(kubectl("get", "deployment", "-o", "name").strip())
        kubernetes.submit(fleet, [app], preview=False)
        resource = "wg-1-web"
        template = json.loads(kubectl("get", "deployment", resource, "-o", "json"))["spec"][
            "template"
        ]
        self.assertEqual(template["spec"]["containers"][0]["readinessProbe"]["httpGet"]["port"], 80)
        app.environment = {"MODE": "new"}
        app.replicas = 3
        app.probes = {}
        app.container_user = "1001"
        app.restricted = True
        east = dict(api=f"https://127.0.0.1:{port}", namespace="bumblecd", token_file=str(token), ca_file=str(ca))
        with override_settings(KUBE_TARGETS={"east": east}):
            kubernetes.submit(fleet, [app], preview=True, target="kubernetes:east")
            kubernetes.submit(fleet, [app], preview=False, target="kubernetes:east")
        spec = json.loads(kubectl("get", "deployment", resource, "-o", "json"))["spec"]
        profile = spec["template"]["spec"]["containers"][0]["securityContext"]
        self.assertEqual(profile["runAsUser"], 1001)
        self.assertTrue(profile["readOnlyRootFilesystem"])
        self.assertEqual(spec["replicas"], 3)
        self.assertNotEqual(
            template["metadata"]["annotations"], spec["template"]["metadata"]["annotations"]
        )
        self.assertNotIn("readinessProbe", spec["template"]["spec"]["containers"][0])
        self.assertEqual(
            set(json.loads(kubectl("get", "secret", resource, "-o", "json"))["data"]), {"MODE"}
        )
        self.assertEqual(
            json.loads(kubectl("get", "service", resource, "-o", "json"))["spec"]["ports"][0][
                "port"
            ],
            80,
        )
        app.kube_config = {"LOG_LEVEL": "info", "REMOVE": "yes"}
        app.kube_ingress = ["worker"]
        app.kube_scaling = {"minimum": 2, "maximum": 5, "cpu": 70}
        worker = Application(slug="worker", image="alpine:3", port=9090, replicas=1)
        worker.kube_storage = {"path": "/data", "size": "2Gi"}
        worker.kube_ingress = []
        kubernetes.submit(fleet, [app, worker], preview=True)
        self.assertFalse(kubectl("get", "statefulsets", "-o", "name").strip())
        kubernetes.submit(fleet, [app, worker], preview=False)
        app.kube_config = {"LOG_LEVEL": "warn"}
        app.replicas = 2
        worker.replicas = 2
        kubernetes.submit(fleet, [app, worker], preview=False)

        def get(kind, name=resource):
            return json.loads(kubectl("get", kind, name, "-o", "json"))

        self.assertEqual(get("configmap")["data"], app.kube_config)
        self.assertEqual(get("deployment")["spec"]["replicas"], 3)
        self.assertEqual(get("hpa")["spec"]["maxReplicas"], 5)
        self.assertEqual(get("service", "wg-1-worker")["spec"]["clusterIP"], "None")
        self.assertFalse(get("networkpolicy", "wg-1-worker")["spec"].get("ingress"))
        self.assertEqual(get("networkpolicy")["spec"]["ingress"][0]["ports"][0]["port"], 80)
        stateful = get("statefulset", "wg-1-worker")["spec"]
        self.assertEqual(stateful["replicas"], 2)
        claim = stateful["volumeClaimTemplates"][0]["spec"]
        self.assertEqual(claim["resources"]["requests"]["storage"], "2Gi")
        batch = Application(slug="index", image="alpine:3", replicas=1)
        cron = Application(slug="report", image="alpine:3", replicas=1)
        public = Application(slug="public", image="nginx:alpine", port=8080, replicas=1)
        east.update(ingress_suffix="example.org", tls_secret="public-cert", ingress_class="nginx")
        items = [batch, cron, public]
        with override_settings(KUBE_TARGETS={"east": east}):
            for service, item in zip(items, (
                {"batch": {"deadline": 50}},
                {"batch": {"schedule": "0 4 * * *"}},
                {"ingress": "api.example.org", "placement": {"nodes": {"disk": "ssd"}, "gpu": 1,
                                                              "spread": "zone", "away": "public"}},
            ), strict=True):
                kubernetes.configure(fleet, service, item, {}, ["public", "index", "report"], "kubernetes:east")
            kubernetes.submit(fleet, items, preview=True, target="kubernetes:east")
            kubernetes.submit(fleet, items, preview=False, target="kubernetes:east")
            cron.kube_batch["suspend"] = True
            for kind, slug in (("job", "index"), ("cronjob", "report"), ("deployment", "public")):
                observed = kubernetes.observe("kubernetes:east", [east["api"], east["namespace"]],
                                              "wg-1-" + slug, kind)
                self.assertIn("pods", observed)
                self.assertIn("events", observed)
            with self.assertRaises(kubernetes.KubernetesError):
                kubernetes.observe("kubernetes:east", [east["api"], east["namespace"]],
                                   "wg-1-public", "deployment", "unrelated")
            kubernetes.submit(fleet, items, preview=True, target="kubernetes:east")
            kubernetes.submit(fleet, items, preview=False, target="kubernetes:east")
        self.assertTrue(get("cronjob", "wg-1-report")["spec"]["suspend"])
        self.assertEqual(get("job", "wg-1-index")["spec"]["activeDeadlineSeconds"], 50)
        self.assertEqual(get("ingress", "wg-1-public")["spec"]["rules"][0]["host"], "api.example.org")
        pod = get("deployment", "wg-1-public")["spec"]["template"]["spec"]
        self.assertIn("podAntiAffinity", pod["affinity"])
        self.assertEqual(pod["containers"][0]["resources"]["limits"]["nvidia.com/gpu"], "1")
        del worker.kube_storage
        with self.assertRaisesRegex(kubernetes.KubernetesError, "workload type"):
            kubernetes.submit(fleet, [worker], preview=True)
        app.kube_scaling = {}
        with self.assertRaisesRegex(kubernetes.KubernetesError, "autoscaling"):
            kubernetes.submit(fleet, [app], preview=True)
