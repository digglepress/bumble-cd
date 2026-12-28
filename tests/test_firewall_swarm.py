"""Opt-in, disposable nested Swarm. Never address the host's Swarm."""

import json
import os
import subprocess
import time
from pathlib import Path
from unittest import skipUnless
from unittest.mock import Mock
from uuid import uuid4

from django.test import TestCase

from apps.deployments import firewall
from apps.deployments.models import Application, Environment, NetworkPolicy, Project
from apps.deployments.services import service_name
from orchestrator.swarm import SwarmOrchestrator
from tests.test_network_containers import docker


@skipUnless(os.environ.get("BUMBLECD_TEST_FIREWALL_SWARM") == "1", "Requires privileged local DinD")
class FirewallSwarmTests(TestCase):
    def test_agent_filters_swarm_vip_and_direct_task(self):
        net = "bc-firewall-" + uuid4().hex[:12]
        docker("network", "create", net)
        self.addCleanup(docker, "network", "rm", net)

        def start():
            node = docker(
                "run",
                "-d",
                "--network",
                net,
                "--privileged",
                "--entrypoint",
                "dockerd",
                "docker:28.5.2-dind",
                "--host=unix:///var/run/docker.sock",
                "--storage-driver=vfs",
            )
            self.addCleanup(docker, "rm", "-fv", node)
            return node

        def run(*args, stdin=None, node=None):
            return docker("exec", "-i", node or manager, *args, stdin=stdin)

        manager, source, dest = start(), start(), start()
        for node in (manager, source, dest):
            run(
                "sh",
                "-ec",
                "for i in $(seq 1 30); do docker info >/dev/null 2>&1 && exit 0; sleep 1; done; exit 1",
                node=node,
            )
        run("docker", "swarm", "init", "--advertise-addr", "eth0")
        token = run("docker", "swarm", "join-token", "-q", "worker")
        address = run("docker", "info", "--format", "{{.Swarm.NodeAddr}}")
        for node in (source, dest):
            run(
                "sh",
                "-ec",
                'read -r token; docker swarm join --advertise-addr eth0 --token "$token" "$1"',
                "sh",
                address + ":2377",
                stdin=(token + "\n").encode(),
                node=node,
            )
        run("apk", "add", "--no-cache", "python3", "nftables", "util-linux", node=source)
        agent = Path(__file__).resolve().parents[1] / "deploy" / "network_agent.py"
        run("sh", "-ec", "cat > /tmp/network_agent.py", stdin=agent.read_bytes(), node=source)
        run("docker", "network", "create", "--driver", "overlay", "test-net")
        project = Project.objects.create(name="App", slug="app")
        env = Environment.objects.create(project=project, name="Production", slug="production")

        def deploy(node, slug, image, *cmd):
            app = Application.objects.create(scope=env, slug=slug, image=image)
            images = subprocess.check_output(["docker", "save", image], timeout=90)
            run("docker", "load", stdin=images, node=node)
            node_id = run("docker", "info", "--format", "{{.Swarm.NodeID}}", node=node)
            run(
                "docker",
                "service",
                "create",
                "--no-resolve-image",
                "--detach",
                "--name",
                service_name(app),
                "--constraint",
                "node.id==" + node_id,
                "--network",
                "test-net",
                "--container-label",
                "bumblecd.managed=true",
                "--label",
                "bumblecd.managed=true",
                "--label",
                "bumblecd.app-id=" + str(app.pk),
                image,
                *cmd,
            )
            return app, node_id

        target, _ = deploy(dest, "target", "traefik/whoami:v1.11")
        caller, node_id = deploy(source, "caller", "alpine:3.22", "sleep", "300")
        engine = Mock()
        for _ in range(40):
            services = []
            tasks = []
            for app in (target, caller):
                live = json.loads(run("docker", "service", "inspect", service_name(app)))[0]
                services.append(SwarmOrchestrator._service_info(live))
                ids = run(
                    "docker",
                    "service",
                    "ps",
                    "-q",
                    "--no-trunc",
                    "--filter",
                    "desired-state=running",
                    service_name(app),
                ).split()
                if ids:
                    tasks.extend(
                        SwarmOrchestrator._parse_tasks(
                            json.loads(run("docker", "inspect", "--type", "task", *ids))
                        )
                    )
            if len(tasks) == 2 and all(t.is_running for t in tasks):
                break
            time.sleep(1)
        else:
            self.fail("Timed out waiting for the two Swarm services")
        engine.list_services.return_value = services
        engine.active_tasks.return_value = tasks
        vip = next(iter(services[0].virtual_ips.values()))
        direct = tasks[0].addresses["test-net"]
        container = tasks[1].container_id

        def probe(ip):
            return run(
                "docker",
                "exec",
                container,
                "sh",
                "-c",
                "wget -T 2 -qO- http://" + ip + "/ || echo blocked",
                node=source,
            )

        def apply(groups):
            result = firewall.plan(engine, node_id, NetworkPolicy(groups=groups))
            self.assertEqual(list(result["tasks"]), [container])
            run(
                "python3",
                "-c",
                "import sys,json; sys.path.insert(0,'/tmp'); import network_agent; network_agent.install(sys.argv[1],json.load(sys.stdin))",
                container,
                stdin=json.dumps(result["tasks"][container]).encode(),
                node=source,
            )

        for addr in [vip, direct]:
            self.assertIn("Hostname:", probe(addr))
        apply(
            [
                {
                    "name": "Inbound",
                    "direction": "in",
                    "targets": [f"s:{target.pk}"],
                    "rules": [{"action": "deny", "peer": f"s:{caller.pk}", "port": 80}],
                }
            ]
        )
        for addr in [vip, direct]:
            self.assertEqual(probe(addr), "blocked")
        apply([])
        self.assertIn("Hostname:", probe(vip))
