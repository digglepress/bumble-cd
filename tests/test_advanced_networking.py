import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase, override_settings

from apps.deployments import firewall, traffic
from apps.deployments.models import (
    Application,
    Deployment,
    Environment,
    NetworkPolicy,
    PolicyAgent,
    Project,
    ServiceRuntime,
    TrafficSettings,
)
from apps.deployments.scheduling import network_name
from apps.deployments.services import make_spec, service_name, snapshot
from deploy.network_agent import render
from orchestrator.fake import FakeOrchestrator
from orchestrator.types import ServiceInfo, TaskInfo

BASE = "/api/ui/v1/"
POLICIES = BASE + "networks/policies/"


@override_settings(ORCHESTRATOR="orchestrator.fake:FakeOrchestrator")
class NetworkingTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("owner"))
        self.engine = FakeOrchestrator()
        self.engine.reset()
        self.addCleanup(FakeOrchestrator.reset)
        project = Project.objects.create(name="App", slug="app")
        self.env = Environment.objects.create(project=project, name="Production", slug="production")
        self.app, self.peer = [
            Application.objects.create(scope=self.env, slug=name, image="nginx")
            for name in ("website", "worker")
        ]
        self.url = f"{BASE}services/{self.app.pk}/traffic/"
        self.group = dict(
            name="Web",
            direction="out",
            targets=[f"s:{self.app.pk}"],
            rules=[dict(peer="*", action="allow", port=8080)],
        )

    def save(self, section, values, rev=0):
        return self.client.post(
            self.url,
            dict(section=section, settings=values, revision=rev),
            content_type="application/json",
        )

    def test_policy(self):
        doc = dict(revision=0, groups=[self.group])
        self.assertEqual(
            self.client.post(POLICIES, doc, content_type="application/json").status_code, 200
        )
        self.assertEqual(
            self.client.post(POLICIES, doc, content_type="application/json").status_code, 409
        )
        doc["groups"][0]["targets"] = ["s:99999"]
        self.assertEqual(
            self.client.post(POLICIES, doc, content_type="application/json").status_code, 400
        )
        self.assertEqual(NetworkPolicy.objects.get().revision, 1)

    def test_invalid_second_rule_is_a_validation_error(self):
        self.group["rules"].append({"action": "deny", "peer": "*", "port": 65536})
        response = self.client.post(
            POLICIES, {"revision": 0, "groups": [self.group]}, content_type="application/json"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("port", response.json()["detail"])

    def test_agent_is_node_scoped(self):
        self.client = Client(enforce_csrf_checks=True)
        endpoint = BASE + "networks/agent/node1/"
        agent = PolicyAgent.objects.create(
            node="node1", token_hash=hashlib.sha256(b"secret").hexdigest()
        )

        def send(token, url=endpoint):
            return self.client.post(
                url,
                dict(applied="", failed=False),
                content_type="application/json",
                HTTP_AUTHORIZATION="Bearer " + token,
            )

        self.assertEqual(send("bad").status_code, 403)
        self.assertEqual(send("secret", endpoint.replace("node1", "node2")).status_code, 403)
        result = send("secret")
        self.assertEqual(result.status_code, 200)
        agent.refresh_from_db()
        self.assertEqual(agent.desired, result.json()["digest"])
        self.assertNotEqual(agent.desired, agent.applied)

    def test_policy_program(self):
        engine = Mock()
        engine.list_services.return_value = [
            ServiceInfo(
                str(a.pk),
                service_name(a),
                "nginx",
                "replicated",
                1,
                1,
                labels={"bumblecd.app-id": str(a.pk), "bumblecd.managed": "true"},
                network_ids=("overlay",),
                virtual_ips={"overlay": f"10.0.0.{i}"},
            )
            for i, a in enumerate([self.app, self.peer], 1)
        ]
        engine.active_tasks.return_value = [
            TaskInfo(
                "t",
                str(a.pk),
                f"node{i}",
                1,
                "running",
                "running",
                container_id="a" * 64,
                addresses={"home": f"10.0.1.{i}"},
            )
            for i, a in enumerate([self.app, self.peer], 1)
        ]
        plan = firewall.plan(engine, "node1", NetworkPolicy(groups=[self.group]))
        rules = plan["tasks"]["a" * 64]
        self.assertEqual(
            rules, [{"addresses": ["10.0.0.2", "10.0.1.2"], "mode": "allow", "ports": [8080]}]
        )
        self.assertIn("th dport { 8080 } accept", render(rules))
        self.assertIn("} drop", render(rules))
        with self.assertRaises(ValueError):
            render([{**rules[0], "ports": ["1; flush ruleset"]}])
        incoming = dict(
            name="API",
            direction="in",
            targets=[f"e:{self.env.pk}"],
            rules=[dict(peer="*", action="deny", port=8080)],
        )
        self.assertEqual(
            firewall.decision([incoming, self.group], self.app, self.peer),
            {"mode": "allow", "ports": []},
        )

    def test_access(self):
        self.client.force_login(get_user_model().objects.create_user("user", is_staff=True))
        self.assertIn(self.client.get(self.url).status_code, [403, 404])
        self.assertEqual(self.client.get(POLICIES).status_code, 403)
        self.assertIn(self.save("gateway", {"rate": 3}).status_code, [403, 404])

    def test_validation(self):
        for data in [
            {"request": {"Host": "bad"}},
            {"allow": ["bad"]},
            {"response": {"X-Test": "bad\r\nvalue"}},
            {"mirror": self.peer.pk},
            {"username": "user"},
            {"mirror": self.app.pk, "confirmed": True},
            {"rate": -1},
        ]:
            self.assertEqual(self.save("gateway", data).status_code, 400, data)
        for data in [
            {"alias": "google.com"},
            {"alias": "web.internal"},
            {"alias": "app.internal", "weight": 30},
            {"alias": "app.internal", "alternate": 555, "weight": 10},
        ]:
            self.assertEqual(self.save("private", data).status_code, 400)
        self.assertFalse(TrafficSettings.objects.exists())

    def test_private_and_gateway_lifecycle(self):
        app = self.app
        job = Deployment.objects.create(
            application=app,
            state="submitted",
            image=app.image,
            spec={**snapshot(app), "domains": ["test.example.org"]},
        )
        ServiceRuntime.objects.create(application=app, applied=job)
        spec = make_spec(job, app.image)
        self.engine.create_service(spec)
        private = dict(
            alias="website.internal", tls=True, sticky=True, alternate=self.peer.pk, weight=25
        )
        result = self.save("private", private)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertIn("BEGIN CERTIFICATE", result.json()["certificate"])
        self.assertNotIn("PRIVATE KEY", str(result.content))
        self.assertEqual(self.save("private", private).status_code, 409)
        self.assertEqual(
            self.client.post(
                self.url.replace(f"/{app.pk}/", f"/{self.peer.pk}/"),
                dict(section="private", settings={"alias": private["alias"]}, revision=0),
                content_type="application/json",
            ).status_code,
            400,
        )
        g = dict(
            maintenance=True,
            rate=3,
            username="me",
            password="test-password-123",
            deny=["192.0.2.0/24"],
        )
        result = self.save("gateway", g, 1)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertNotIn("password", str(result.content))
        self.assertNotIn("auth", result.json()["gateway"])
        with connection.cursor() as cur:
            cur.execute("select gateway,private_key from deployments_trafficsettings")
            stored = str(cur.fetchone())
            self.assertNotIn("maintenance", stored)
            self.assertNotIn("PRIVATE KEY", stored)

        def sync():
            runtime = ServiceRuntime.objects.select_related("application__traffic", "applied").get(
                application=app
            )
            runtime.applied.application = runtime.application
            traffic.reconcile(self.engine, runtime, self.engine.get_service(spec.name))

        with TemporaryDirectory() as d, override_settings(READINESS_DIR=d):
            sync()
            sync()
            row = TrafficSettings.objects.get()
            self.assertEqual(row.status, "Configured")
            labels = self.engine.get_service(spec.name).labels
            self.assertIn(f"gateway-{app.pk}@file", labels.values())
            self.assertNotIn("password", str(labels))
            path = Path(d) / f"gateway-{app.pk}.yml"
            self.assertIn("basicAuth", str(json.loads(path.read_text())))
            self.assertIsNotNone(self.engine.get_service(traffic.proxy_name(app.pk)))
            self.assertEqual(self.save("gateway", {}, 2).status_code, 200)
            self.assertEqual(self.save("private", {}, 3).status_code, 200)
            sync()
            self.assertFalse(path.exists())
            self.assertIsNone(self.engine.get_service(traffic.proxy_name(app.pk)))
            self.assertEqual(self.engine.get_service(spec.name).labels, spec.labels)

    def test_network_overlap(self):
        self.assertEqual(traffic.ranges(["192.0.2.0/24"], ["192.0.2.128/25"]), ["192.0.2.0/25"])
        self.assertEqual(traffic.ranges(["192.0.2.0/24"], ["192.0.0.0/8"]), [])

    def test_gateway_client_identity(self):
        self.assertEqual(
            self.save("gateway", {"allow": ["192.0.2.0/24"], "rate": 2}).status_code, 200
        )
        settings = TrafficSettings.objects.get().gateway
        with override_settings(CADDY_EDGE=True):
            ip, limit = traffic.middleware(settings)
            self.assertEqual(ip["ipAllowList"]["ipStrategy"], {"depth": 1})
            self.assertEqual(limit["rateLimit"]["sourceCriterion"]["ipStrategy"], {"depth": 1})
        with override_settings(CADDY_EDGE=False):
            ip, limit = traffic.middleware(settings)
            self.assertNotIn("ipStrategy", ip["ipAllowList"])
            self.assertNotIn("sourceCriterion", limit["rateLimit"])

    def test_mirror_preserves_ready_backend(self):
        from apps.deployments.readiness import endpoints

        mirror = {"mirror": self.peer.pk, "percent": 10, "confirmed": True}
        self.assertEqual(self.save("gateway", mirror).status_code, 200)
        job = Deployment.objects.create(
            application=self.app,
            state="submitted",
            image="nginx",
            spec={
                **snapshot(self.app),
                "domains": ["web.example.org"],
                "probes": {"readiness": {}},
            },
        )
        labels = make_spec(job, job.image).labels
        ready = next(iter(dict(endpoints(labels))))
        row = TrafficSettings.objects.get()
        routes = traffic.gateway_file(self.engine, row, labels)["http"]["services"]
        mirror = next(service["mirroring"] for service in routes.values() if "mirroring" in service)
        self.assertEqual(mirror["service"], ready + "@file")
        self.assertEqual(mirror["mirrors"], [])
        self.assertFalse(mirror["mirrorBody"])

    def test_weighting_and_rotation(self):
        data = {
            "alias": "frontend.internal",
            "tls": True,
            "sticky": True,
            "alternate": self.peer.pk,
            "weight": 20,
        }
        cert = self.save("private", data).json()["certificate"]
        self.assertEqual(self.save("private", data, 1).json()["certificate"], cert)
        self.assertNotEqual(
            self.save("private", {**data, "renew": True}, 2).json()["certificate"], cert
        )
        config = traffic.haproxy(
            TrafficSettings.objects.get(), ["10.0.0.1:80", "10.0.0.2:80"], ["10.0.0.3:80"]
        )
        self.assertEqual(config.count("weight 256"), 2)
        self.assertIn("weight 128", config)

    def test_exclude_unready_task(self):
        job = Deployment.objects.create(
            application=self.app,
            state="submitted",
            image="nginx",
            spec={**snapshot(self.app), "probes": {"readiness": {}}},
        )
        runtime = ServiceRuntime.objects.create(application=self.app, applied=job)
        engine = Mock()
        engine.get_service.return_value = Mock(
            id="app", image="nginx", labels=make_spec(job, "nginx").labels
        )
        engine.get_service.return_value.name = service_name(self.app)
        engine.service_tasks.return_value = [
            TaskInfo(
                "task",
                "app",
                "node",
                1,
                "running",
                "running",
                addresses={network_name(self.env): "10.2.3.4"},
            )
        ]
        self.assertEqual(traffic.endpoints(engine, self.app), [])
        runtime.replicas = {"task": {"readiness": {"state": "passed"}}}
        self.assertEqual(traffic.endpoints(engine, self.app), ["10.2.3.4:" + str(job.spec["port"])])
