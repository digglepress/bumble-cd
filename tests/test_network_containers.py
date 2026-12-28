"""Opt-in network checks with isolated containers. Set BUMBLECD_TEST_PROXIES=1."""

import json
import os
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import patch
from uuid import uuid4

import requests
from django.test import SimpleTestCase

from apps.deployments import traffic
from apps.deployments.traffic_api import Gateway, parse, validate_gateway
from deploy.network_agent import render


def docker(*args, stdin=None):
    return subprocess.check_output(["docker", *args], input=stdin, timeout=120).decode().strip()


@skipUnless(os.environ.get("BUMBLECD_TEST_PROXIES") == "1", "Requires Docker with Linux containers")
class ContainerNetworkTests(SimpleTestCase):
    def test_firewall_in_container_namespace(self):
        rules = render([dict(mode="allow", addresses=["127.0.0.1"], ports=[8080])])
        docker(
            "run",
            "--rm",
            "-i",
            "--cap-add",
            "NET_ADMIN",
            "alpine:3.22",
            "sh",
            "-ec",
            """cat >/tmp/rules
apk add --no-cache nftables busybox-extras
nft -f /tmp/rules
nft -f /tmp/rules
busybox-extras httpd -p 8080 -h /tmp
busybox-extras httpd -p 8081 -h /tmp
wget -T2 -qO- http://127.0.0.1:8080/rules
if wget -T2 -qO- http://127.0.0.1:8081/rules; then exit 2; fi
nft flush table ip bumblecd
wget -T2 -qO- http://127.0.0.1:8081/rules""",
            stdin=rules.encode(),
        )

    def test_http_routing(self):
        network = "traffic-test-" + uuid4().hex[:12]
        docker("network", "create", network)
        self.addCleanup(docker, "network", "rm", network)

        def start(*args, files=None):
            container = docker("create", "--network", network, *args)
            self.addCleanup(docker, "rm", "-f", container)
            if files:
                docker("cp", folder, container + ":" + files)
            docker("start", container)
            return container

        def url(container, port):
            return docker("port", container, str(port)).splitlines()[0]

        def fetch(url, **kwargs):
            for _ in range(25):
                try:
                    response = requests.get(url, timeout=3, **kwargs)
                    if response.status_code != 404:
                        return response
                except requests.ConnectionError:
                    pass
                time.sleep(0.2)
            self.fail("Endpoint did not become ready")

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            server = start("traefik/whoami:v1.11")
            ip = docker(
                "inspect",
                "--format",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                server,
            )
            alias = "test.internal"
            cert, key = traffic.issue(alias)
            (directory / "tls.pem").write_bytes((cert + key).encode())
            g = parse(
                Gateway,
                dict(
                    rate=50,
                    breaker=True,
                    username="tester",
                    password="example-password",
                    response={"X-Test": "ok"},
                    limit=100,
                    maintenance=True,
                ),
            )
            validate_gateway(g, {})
            app = SimpleNamespace(pk=1)
            row = SimpleNamespace(
                application=app, private=dict(sticky=True, tls=True, weight=0), gateway=g
            )
            config = traffic.haproxy(row, [ip + ":80"], [])
            (directory / "haproxy.cfg").write_bytes(config.encode())
            proxy = start(
                "--network-alias",
                traffic.proxy_name(1),
                "--user",
                "99:99",
                "-p",
                "127.0.0.1::8443",
                "--entrypoint",
                "haproxy",
                traffic.PROXY_IMAGE,
                "-W",
                "-db",
                "-f",
                "/run/secrets/haproxy.cfg",
                files="/run/secrets",
            )
            import socket
            import ssl

            port = int(url(proxy, 8443).split(":")[-1])
            context = ssl.create_default_context(cadata=cert)
            for _ in range(30):
                try:
                    with (
                        socket.create_connection(("127.0.0.1", port), timeout=3) as raw,
                        context.wrap_socket(raw, server_hostname=alias) as client,
                    ):
                        client.sendall(b"GET / HTTP/1.1\r\nHost: test\r\nConnection: close\r\n\r\n")
                        result = client.recv(4096)
                        if b"200 OK" in result:
                            self.assertIn(b"BUMBLECD_ROUTE", result)
                            break
                except OSError:
                    pass
                time.sleep(0.2)
            else:
                self.fail(docker("logs", proxy))
            labels = {"traefik.http.routers.test.service": "test"}
            traffic.bind(labels, app, row)
            routes = traffic.gateway_file(None, row, labels)
            shadow = start(
                "alpine:3.22",
                "sh",
                "-ec",
                "printf 'HTTP/1.1 200 OK\\r\\nContent-Length: 0\\r\\n\\r\\n' | nc -l -p 8090",
            )
            ip_shadow = docker(
                "inspect",
                "--format",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                shadow,
            )
            mirror = SimpleNamespace(
                application=SimpleNamespace(pk=2),
                gateway=parse(
                    Gateway,
                    {
                        "mirror": 3,
                        "percent": 100,
                        "request": {"X-Trace": "mirror-test"},
                    },
                ),
            )
            routed = {"traefik.http.routers.sample.service": "original@file"}
            traffic.bind(routed, mirror.application, mirror)
            with (
                patch.object(traffic, "peers", return_value=app),
                patch.object(traffic, "endpoints", return_value=[ip_shadow + ":8090"]),
            ):
                mirror_routes = traffic.gateway_file(None, mirror, routed)
            for key in ("services", "middlewares"):
                routes["http"][key].update(mirror_routes["http"][key])
            routes["http"]["services"]["original"] = {
                "loadBalancer": {"servers": [{"url": "http://" + ip}]}
            }
            routes["http"]["routers"] = {
                "sample": {
                    "rule": "Path(\x60/sample\x60)",
                    "priority": 100,
                    "service": "gateway-2-sample",
                    "middlewares": ["gateway-2"],
                },
                "test": {
                    "rule": "PathPrefix(\x60/\x60)",
                    "service": "gateway-1-test",
                    "middlewares": ["gateway-1"],
                },
            }
            (directory / "routes.yml").write_text(json.dumps(routes))
            edge = start(
                "-p",
                "127.0.0.1::8000",
                "traefik:v3.6",
                "--entrypoints.web.address=:8000",
                "--providers.file.filename=/test/routes.yml",
                files="/test",
            )
            path = "http://" + url(edge, 8000)
            self.assertEqual(fetch(path).status_code, 401)
            response = fetch(path, auth=("tester", "example-password"))
            self.assertEqual(response.status_code, 503)
            self.assertIn("Maintenance", response.text)
            self.assertEqual(response.headers["X-Test"], "ok")
            self.assertIn("X-Trace: mirror-test", fetch(path + "/sample").text)
            for _ in range(10):
                if "GET /sample" in docker("logs", shadow):
                    break
                time.sleep(0.2)
            else:
                self.fail("No mirrored request received")
