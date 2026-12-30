import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, call, patch

from deploy import safe_upgrade as safe

SERVICE = "abcdef123456"
LABELS = SERVICE + '789 {"waggle.managed":"true","traefik.http.routers.foo.rule":"Host(`api.example.com`)"}'


class UpgradeTests(TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        root = Path(work.name)
        deploy = root / "deploy"
        deploy.mkdir()
        self.state = root / ".upgrade/status/state"
        self.state.parent.mkdir(parents=True)
        self.env = deploy / ".env"
        self.original = b"BUMBLECD_IMAGE=old\nBUMBLECD_CADDY_EDGE=1\nKEY=x=y\n"
        self.env.write_bytes(self.original)
        (deploy / ".env.example").write_bytes(b"KEY=other\nMISSING=default\n")
        for mock in (
            patch.object(safe, "DEPLOY", deploy),
            patch.object(safe, "ticks", return_value=(120, 40)),
            patch.object(safe, "memory", return_value=(952, 320)),
            patch.dict(safe.os.environ, BUMBLECD_UPGRADE_MANAGED="1"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.engine = safe.Upgrade(self.env, "old", "new", "v2.0.0")
        self.guard = self.engine.guard

    def test_resource_and_concurrency_adaptation(self):
        self.assertTrue(self.guard.small)
        with patch.object(safe.os, "cpu_count", return_value=4):
            self.guard.adapt(4096, 1500)
            self.assertFalse(self.guard.small)
            self.guard.adapt(4096, 310)
            self.assertTrue(self.guard.small)
        self.assertIn("CPU", safe.pressure((0, 0), (200, 12), 952, 400))
        self.assertIn("memory", safe.pressure((0, 0), (200, 100), 952, 80))
        with patch.object(Path, "exists", return_value=True), patch.object(
            Path, "read_text", return_value="some avg10=0.0\nfull avg10=7.25 avg60=1.2"
        ):
            self.assertIn("memory pressure", safe.pressure((0, 0), (200, 100), 952, 400))

    def test_swarm_and_disk_fail_closed(self):
        with patch.object(safe, "output", side_effect=subprocess.TimeoutExpired("docker", 10)):
            self.assertIn("failed", self.guard.sample())
        with patch.object(safe.shutil, "disk_usage", return_value=MagicMock(free=0)), patch.object(
            safe, "output", side_effect=["manager Ready Active", ""]
        ):
            self.assertIn("disk", self.guard.sample())

    def test_swarm_node_health_ignores_drained_nodes_but_detects_loss(self):
        with patch.object(safe, "output", side_effect=[
            "a Ready Active\nb Ready Active\nc Down Drain", "a Ready Active\nb Down Active",
            "a Ready Active", "a Ready Active\nb Ready Active",
        ]):
            self.assertFalse(self.guard.membership())
            self.assertIn("not ready", self.guard.membership())
            self.assertIn("membership", self.guard.membership())
            self.assertFalse(self.guard.membership())

    def test_monitor_newly_active_legacy_service_and_detect_replica_loss(self):
        with patch.object(safe, "output", side_effect=[
            SERVICE + " 0/0", SERVICE + " 1/1", LABELS,
            SERVICE + " 0/1", SERVICE + " 1/0", "", SERVICE + " 1/1",
        ]), patch.object(safe, "probe", return_value=(404, 0.1)) as probe:
            self.assertFalse(self.guard.workloads())
            probe.assert_not_called()
            self.assertFalse(self.guard.workloads())
            probe.assert_called_once_with(("api.example.com", "/", True))
            self.assertIn("replica", self.guard.workloads())
            self.assertIn("replica", self.guard.workloads())
            self.assertIn("replica", self.guard.workloads())
            self.assertFalse(self.guard.workloads())

    def test_initial_unhealthy_replica_blocks_and_unrelated_service_is_ignored(self):
        with patch.object(safe, "output", side_effect=[
            SERVICE + " 0/1", LABELS, SERVICE + " 0/1", SERVICE + "789 {}",
        ]):
            self.assertIn("replica", self.guard.workloads())
            self.assertFalse(self.guard.workloads())

    def test_probes_pin_to_loopback_and_never_follow_redirects(self):
        labels = {
            "traefik.http.routers.r.rule": "(Host(`a.example.org`) || Host(`b.example.org`)) && Path(`/api`)",
            "traefik.http.routers.r.tls": "true",
        }
        self.assertEqual(safe.routes(labels, False), {
            ("a.example.org", "/api", True), ("b.example.org", "/api", True),
        })
        with patch.object(safe, "output", return_value="303 0.23") as run:
            self.assertEqual(safe.probe(("a.example.org", "/api", True)), (303, 0.23))
            args = run.call_args.args
            self.assertIn("a.example.org:443:127.0.0.1", args)
            self.assertIn("--noproxy", args)
            self.assertNotIn("--location", args)
            self.assertEqual(args[-1], "https://a.example.org/api")

    def test_latency_and_http_regressions_with_a_normal_404(self):
        route = ("api.example.com", "/", True)
        self.assertFalse(self.guard.evaluate(route, 404, 0.1))
        for code, duration in [(404, 1.2), (503, 0.1), (200, 0.05), (408, 0.1), (429, 0.1)]:
            self.assertTrue(self.guard.evaluate(route, code, duration))
        self.assertFalse(self.guard.evaluate(route, 404, 0.2))

    def test_pause_recovers_after_two_consecutive_healthy_samples(self):
        with patch.object(self.guard, "sample", side_effect=["slow", "", "slow", "", ""]) as sample, patch.object(
            safe.time, "sleep"
        ) as sleep:
            statuses = []
            sleep.side_effect = lambda _: statuses.append(self.state.read_text()) if self.state.exists() else None
            self.assertTrue(self.engine.checkpoint("backup"))
            self.assertEqual(sample.call_count, 5)
            self.assertEqual(set(statuses), {"paused v2.0.0\n"})
            self.assertEqual(self.state.read_text(), "running v2.0.0\n")

    def test_sustained_degradation_defers_without_any_work(self):
        with patch.object(self.guard, "sample", return_value="overloaded"), patch.object(
            safe.time, "monotonic", side_effect=[0, 0, 1, 121]
        ), patch.object(safe.time, "sleep"), patch.object(self.engine, "monitored") as work:
            self.assertEqual(self.engine.run(), safe.DEFERRED)
            work.assert_not_called()
            self.assertEqual(self.env.read_bytes(), self.original)

    def test_cancel_only_pull_and_never_interrupt_migrations(self):
        for pull in (True, False):
            with patch.object(self.guard, "sample", return_value="slow"), patch.object(
                subprocess, "Popen"
            ) as popen:
                command = popen.return_value.__enter__.return_value
                command.wait.side_effect = [subprocess.TimeoutExpired("docker", 4)] * 2 + [0]
                self.assertEqual(self.engine.monitored(["docker"], pull=pull), not pull)
                self.assertEqual(command.terminate.called, pull)

    def test_pressure_only_when_replica_route_and_disk_checks_pass(self):
        with patch.object(safe, "pressure", return_value="CPU"), patch.object(
            self.guard, "membership", return_value=""
        ), patch.object(self.guard, "workloads", side_effect=["", "HTTP 503", ""]), patch.object(
            safe.shutil, "disk_usage", return_value=MagicMock(free=1024 * safe.MIB)
        ) as disk:
            self.assertEqual(self.guard.sample(), "CPU")
            self.assertTrue(self.guard.resource_pressure)
            self.assertEqual(self.guard.sample(), "HTTP 503")
            self.assertFalse(self.guard.resource_pressure)
            disk.return_value.free = 1
            self.assertIn("disk", self.guard.sample())
            self.assertFalse(self.guard.resource_pressure)

    def test_pressure_slows_one_layer_until_two_consecutive_good_samples(self):
        child, limiter = MagicMock(), MagicMock(scope="unpack.scope")
        child.wait.side_effect = [subprocess.TimeoutExpired("docker", 6)] * 6 + [0]
        self.guard.resource_pressure = True
        with patch.object(self.guard, "sample", side_effect=["CPU", "memory", "", "io", "", ""]):
            self.assertTrue(self.engine.watch_pull(child, limiter))
        self.assertEqual(limiter.adjust.call_args_list, [
            call("unpack.scope", True), call("unpack.scope", False),
        ])
        child.terminate.assert_not_called()
        self.assertEqual(self.state.read_text(), "running v2.0.0\n")

    def test_lost_quota_deadline_and_application_failure_keep_cancellation(self):
        for case in ("lost", "deadline", "route", "unsupported"):
            with self.subTest(case=case):
                child, limiter = MagicMock(), MagicMock(scope="unpack.scope")
                child.wait.side_effect = [subprocess.TimeoutExpired("docker", 6)] * 2 + [0]
                self.guard.resource_pressure = case != "route"
                limiter.limited.return_value = case != "lost"
                limiter.adjust.return_value = case != "unsupported"
                with patch.object(self.guard, "sample", return_value="bad"), patch.object(
                    safe.time, "monotonic", side_effect=[0, 1, 121]
                ):
                    self.assertFalse(self.engine.watch_pull(child, limiter))
                child.terminate.assert_called_once()
                if case == "route":
                    limiter.adjust.assert_not_called()

    def test_limit_only_pulls_on_small_hosts(self):
        with patch.object(safe.Extraction, "prepare") as prepare, patch.object(
            subprocess, "Popen"
        ) as popen:
            popen.return_value.__enter__.return_value.wait.return_value = 0
            self.engine.monitored(["backup"])
            self.guard.small = False
            self.engine.monitored(["pull"], pull=True)
            prepare.assert_not_called()
            self.guard.small = True
            self.engine.monitored(["pull"], pull=True)
            prepare.assert_called_once_with("new", 952)
            prepare.return_value.__exit__.assert_called_once()

    def test_slow_layers_complete_in_one_pull_while_checks_continue(self):
        child, limiter = MagicMock(), MagicMock()
        samples = [(t, "a", "first", t * 1000) for t in range(0, 1020, 60)]
        samples += [(t, "b", "second", (t - 1020) * 500) for t in range(1020, 2220, 60)]
        limiter.progress.side_effect = [s[1:] for s in samples]
        child.wait.side_effect = [subprocess.TimeoutExpired("docker", 6)] * len(samples) + [0]
        with patch.object(self.guard, "sample", return_value="") as sample, patch.object(
            safe.time, "monotonic", side_effect=[0, *(s[0] for s in samples)]
        ):
            self.engine.pull_budget = safe.PullBudget()
            self.assertTrue(self.engine.watch_pull(child, limiter))
            self.assertEqual(sample.call_count, len(samples))
            self.assertGreater(self.engine.pull_budget.deadline, 37 * 60)
            child.terminate.assert_not_called()

    def test_retry_and_stalled_worker_cannot_renew_or_revive_deadline(self):
        limiter = MagicMock()
        with patch.object(safe.time, "monotonic") as clock:
            clock.return_value = 0
            budget = safe.PullBudget()
            for now, scope, count in [(1050, "one", 1), (1100, "one", 100), (1150, "one", 100),
                                      (1200, "retry", 5), (1300, "retry", 99)]:
                clock.return_value = now
                limiter.progress.return_value = (scope, "layer", count)
                self.assertFalse(budget.expired(limiter))
            self.assertEqual(budget.deadline, 1400)
            clock.return_value = 1390
            limiter.progress.return_value = None
            self.assertFalse(budget.expired(limiter))
            clock.return_value = 1400
            limiter.progress.return_value = ("retry", "layer", 101)
            self.assertTrue(budget.expired(limiter))
            self.assertEqual(budget.deadline, 1400)

    def test_progress_cannot_exceed_shared_hour_or_bypass_workload_checks(self):
        for unhealthy in (False, True):
            with self.subTest(unhealthy=unhealthy), patch.object(safe.time, "monotonic") as clock, patch.object(
                self.guard, "sample", return_value="HTTP 503" if unhealthy else ""
            ):
                times = list(range(900, 1001 if unhealthy else 3601, 100))
                clock.side_effect = [0, *times]
                self.engine.pull_budget = safe.PullBudget()
                child, limiter = MagicMock(), MagicMock()
                limiter.progress.side_effect = [("scope", "layer", t) for t in times]
                child.wait.side_effect = [subprocess.TimeoutExpired("docker", 6)] * len(times) + [-1]
                self.assertFalse(self.engine.watch_pull(child, limiter))
                child.terminate.assert_called_once()
                self.assertEqual(clock.call_count, len(times) + 1)
                self.assertEqual(self.engine.pull_budget.deadline, 1300 if unhealthy else 3600)

    def test_agent_leaves_time_for_recovery_after_longest_pull(self):
        agent = (Path(safe.__file__).parent / "upgrade-agent.sh").read_text()
        minutes = int(agent.split("TimeoutStartSec=")[1].split("min")[0])
        self.assertGreaterEqual(minutes * 60, safe.PullBudget.MAXIMUM + 20 * 60)

    def test_pull_budget_defers_before_replacement(self):
        with patch.object(self.engine, "checkpoint", return_value=True), patch.object(
            safe.time, "monotonic", side_effect=[0, 1, 1201, 1202]
        ), patch.object(subprocess, "Popen") as popen:
            child = popen.return_value.__enter__.return_value
            child.wait.side_effect = [subprocess.TimeoutExpired("docker", 6), 0]
            self.assertEqual(self.engine.run(), safe.DEFERRED)
            child.terminate.assert_called_once()
            popen.assert_called_once()
            self.assertEqual(self.env.read_bytes(), self.original)

    def test_never_replace_before_backup_and_final_gate(self):
        with patch.object(self.engine, "checkpoint", side_effect=[True, True, False]), patch.object(
            self.engine, "monitored", return_value=True
        ) as work, patch.object(safe, "output"), patch.object(self.engine, "start") as start:
            self.assertEqual(self.engine.run(), safe.DEFERRED)
            self.assertIn("backup_data", work.call_args.args[0][-1])
            self.assertEqual(self.env.read_bytes(), self.original)
            start.assert_not_called()

    def test_backup_failure_blocks_replacement(self):
        with patch.object(self.engine, "checkpoint", return_value=True), patch.object(
            self.engine, "monitored", side_effect=[True, False]
        ), patch.object(safe, "output"), self.assertRaisesRegex(RuntimeError, "backup failed"):
            self.engine.run()
        self.assertEqual(self.env.read_bytes(), self.original)

    def test_failed_control_plane_restores_original_configuration(self):
        with patch.object(self.engine, "checkpoint", return_value=True), patch.object(
            self.engine, "monitored", return_value=True
        ), patch.object(safe, "output"), patch.object(self.engine, "start", side_effect=[False, True]) as start:
            with self.assertRaisesRegex(RuntimeError, "rolled back"):
                self.engine.run()
            self.assertEqual([c.args[0] for c in start.call_args_list], ["new", "old"])
            self.assertEqual(self.env.read_bytes(), self.original)

    def test_redirect_and_stopped_worker_fail_readiness(self):
        with patch.object(safe, "output", side_effect=["302", "200", "", "200", "worker-id"]):
            self.assertFalse(self.engine.ready())
            self.assertFalse(self.engine.ready())
            self.assertTrue(self.engine.ready())

    def test_post_check_failure_keeps_healthy_control_plane_and_backup(self):
        with patch.object(self.engine, "checkpoint", side_effect=[True, True, True, False]), patch.object(
            self.engine, "monitored", return_value=True
        ), patch.object(safe, "output", return_value="200"), patch.object(self.engine, "start", return_value=True) as start:
            self.assertEqual(self.engine.run(), safe.ATTENTION)
            start.assert_called_once_with("new")
            self.assertEqual(next(self.env.parent.glob(".env.bak-*")).read_bytes(), self.original)
            self.assertIn("BUMBLECD_IMAGE=new", self.env.read_text())
            self.assertIn("MISSING=default", self.env.read_text())
            self.assertIn("KEY=x=y", self.env.read_text())
