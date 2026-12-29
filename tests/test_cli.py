import io
from unittest import TestCase
from unittest.mock import patch

from cli import bumblecd, collect, kube, preview


def preview_config():
    component = {"port": 8080, "image": "registry.example/app@sha256:" + "a" * 64}
    return dict(domain="reviews.example.org", ingress_namespace="edge", ingress_class="nginx",
                services=dict(web=component, api=component))


class PreviewTests(TestCase):
    def test_cold_start_over_http(self):
        from concurrent.futures import ThreadPoolExecutor
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from threading import Event, Thread
        from urllib.request import ProxyHandler, build_opener

        from cli.wake import Gate, Handler

        demanded, ready, stop = Event(), Event(), Event()

        class Readiness(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response_only(204 if ready.is_set() else 503)
                self.end_headers()

        class Signals:
            def signal(self, service, metric, value):
                if (service, metric, value) == (1, "custom", 1):
                    demanded.set()

        with ThreadingHTTPServer(("127.0.0.1", 0), Readiness) as backend, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as edge:
            gate = edge.gate = Gate(Signals(), 1, f"http://127.0.0.1:{backend.server_port}/ready")
            for server in (backend, edge):
                Thread(target=server.serve_forever, daemon=True).start()
            worker = Thread(target=gate.run, args=(stop,), daemon=True)
            worker.start()
            try:
                with ThreadPoolExecutor(1) as clients:
                    opener = build_opener(ProxyHandler({}))
                    request = clients.submit(opener.open, f"http://127.0.0.1:{edge.server_port}/wake", timeout=8)
                    self.assertTrue(demanded.wait(4))
                    self.assertFalse(request.done())
                    ready.set()
                    with request.result(timeout=6) as result:
                        self.assertEqual(result.status, 204)
            finally:
                stop.set()
                gate.wake.set()
                worker.join(3)
                edge.shutdown()
                backend.shutdown()

    def test_gate_never_releases_a_request_before_readiness(self):
        from cli.wake import Gate

        gate = Gate(None, 12, "http://api:8000/ready")
        self.assertFalse(gate.wait(0))
        self.assertTrue(gate.wake.is_set())
        gate.ready.set()
        self.assertTrue(gate.wait(0))
        with self.assertRaises(ValueError):
            Gate(None, 12, "file:///etc/passwd")

    @patch("subprocess.check_output")
    def test_preview_smoke_check_rejects_redirects(self, call):
        def command(args, **kwargs):
            return b"302" if args[0] == "curl" else b""
        call.side_effect = command
        with self.assertRaisesRegex(ValueError, "successful HTTPS"):
            preview.preview("apply", "dev", "example/demo", 52, preview_config())

    @patch("subprocess.check_output")
    def test_preview_isolation(self, call):
        args = ("dev", "example/demo", 52)
        ns = preview.identity("example/demo", 52)
        self.assertIn(ns, preview.preview("plan", *args, preview_config()))
        call.assert_not_called()
        call.return_value = b'{"metadata":{"labels":{}}}'
        with self.assertRaises(ValueError):
            preview.preview("apply", *args, preview_config())
        call.assert_called_once()
        preview.preview("close", *args)
        cmd = call.call_args.args[0]
        self.assertIn(preview.OWNER + "=" + ns, cmd)
        self.assertIn("--field-selector=metadata.name=" + ns, cmd)
        config = preview_config()
        config["services"]["web"]["image"] = "example/app:latest"
        with self.assertRaises(ValueError):
            preview.preview("plan", *args, config)

    @patch("subprocess.run")
    def test_kube_operator_confirmations(self, execute):
        from argparse import Namespace
        from pathlib import Path

        args = Namespace(context="lab", namespace="test", command="rollback", workload="deployment/demo",
                         confirm="", revision=2)
        with self.assertRaises(ValueError):
            kube.run(args)
        execute.assert_not_called()
        args.confirm = args.workload
        kube.run(args)
        self.assertIn("--to-revision=2", execute.call_args_list[0].args[0])
        self.assertIn("status", execute.call_args.args[0])
        kube.run(Namespace(context="lab", namespace="test", command="helm", confirm="", release="demo",
                           chart=Path.cwd(), values=None))
        self.assertIn("--dry-run=server", execute.call_args.args[0])


class ClientTests(TestCase):
    def setUp(self):
        self.client = bumblecd.Client("https://demo.example/", "private")

    def test_refuses_cleartext_redirects_and_incorrect_context(self):
        for url in ("http://example.org", "https://user@example.org", "https://demo.example/path"):
            with self.assertRaises(ValueError):
                bumblecd.Client(url, "private")
        self.assertIsNone(bumblecd.NoRedirect().redirect_request())
        with patch.dict("os.environ", {"BUMBLECD_URL": "https://example.org", "BUMBLECD_TOKEN": "default"}, clear=True):
            with self.assertRaises(ValueError):
                bumblecd.Client.from_environment("unknown")

    def test_paginates_and_filters(self):
        with patch.object(bumblecd, "fetch", side_effect=[
            {"services": [{"id": 1}], "after": 1}, {"services": [{"id": 2}]},
        ]) as fetch:
            self.assertEqual(list(self.client.services(project="a/b")), [{"id": 1}, {"id": 2}])
            fetch.assert_called_with("https://demo.example/api/v1/services/?project=a%2Fb&after=1", "private")

    def test_follow_skips_overlap_and_handles_rotation(self):
        with (
            patch.object(self.client, "logs", side_effect=["a\nb", "a\nb", "b\nc", "d"]),
            patch.object(bumblecd.time, "sleep"),
        ):
            stream = self.client.follow(5)
            self.assertEqual([next(stream) for _ in range(4)], ["a", "b", "c", "d"])

    def test_automation_calls(self):
        with patch.object(bumblecd, "fetch") as fetch:
            self.client.cluster_status()
            fetch.assert_called_with("https://demo.example/api/v1/cluster", "private")
            self.client.apply_plan(12)
            fetch.assert_called_with("https://demo.example/api/v1/stack-plans/12/apply", "private", {})
            with self.assertRaises(ValueError):
                self.client.apply_plan(0)
            for name, args, body in [
                ("deploy", [], {}), ("rollback", [3], {"deployment_id": 3}),
                ("scale", [2], {"replicas": 2}), ("signal", ["redis", 7], {"metric": "redis", "value": 7}),
            ]:
                getattr(self.client, name)(4, *args)
                fetch.assert_called_with("https://demo.example/api/v1/services/4/" + name, "private", body)
            fetch.return_value = {"logs": "output"}
            self.assertEqual(self.client.logs(4), "output")
            fetch.return_value = {"deployment": {"state": "failed"}}
            self.assertEqual(self.client.wait(1, 2)["state"], "failed")

    @patch.dict("os.environ", {"PROMETHEUS_URL": "https://metrics.example"})
    def test_prometheus_never_treats_missing_data_as_idle(self):
        with patch.object(collect, "fetch") as fetch:
            for rows in ([], [{"value": [0, "NaN"]}], [{"value": [0, "1"]}] * 2):
                fetch.return_value = {"status": "success", "data": {"resultType": "vector", "result": rows}}
                with self.assertRaises(ValueError):
                    collect.prometheus("jobs")
            fetch.return_value = {"status": "success", "data": {"resultType": "scalar", "result": [0, "5"]}}
            self.assertEqual(collect.prometheus("jobs"), 5)

    @patch.dict("os.environ", {"RABBITMQ_URL": "https://rabbit.example", "RABBITMQ_USER": "demo", "RABBITMQ_PASSWORD": "secret"})
    def test_rabbit_queue_url_and_count(self):
        with patch.object(collect, "build_opener") as opener:
            client = opener.return_value
            client.open.return_value = io.BytesIO(b'{"messages": 42}')
            self.assertEqual(collect.rabbitmq("jobs/abc"), 42)
            request = client.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://rabbit.example/api/queues/%2F/jobs%2Fabc")
