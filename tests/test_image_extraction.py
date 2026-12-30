import hashlib
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from deploy import image_extraction as extraction


class ExtractionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.service = self.root / "containerd.service"
        self.service.mkdir()
        (self.service / "cgroup.procs").write_text("12\n34\n")
        (self.root / "uptime").write_text("10.0 0.0")
        (self.root / "12/fd").mkdir(parents=True)
        (self.root / "12/fd/5").touch()
        (self.root / "12/comm").write_text("containerd")
        for mock in (
            patch.multiple(extraction, PROC=self.root, SLICE=self.root, SERVICE=self.service, BLOBS=self.root),
            patch.object(os, "sysconf", return_value=100, create=True),
            patch.object(os, "geteuid", return_value=0, create=True),
            patch.object(extraction.platform, "machine", return_value="x86_64"),
            patch.object(extraction.shutil, "which", return_value="available"),
            patch.dict(os.environ, DOCKER_HOST="unix:///var/run/docker.sock", DOCKER_CONTEXT="default"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        first = "sha256:" + "a" * 64
        second = "sha256:" + "b" * 64
        self.chain = "sha256:" + hashlib.sha256(f"{first} {second}".encode()).hexdigest()
        self.blob = "d" * 64
        self.config = self.metadata({"rootfs": {"diff_ids": [first, second]}})
        self.manifest = self.metadata({
            "config": {"digest": self.config},
            "layers": [{"digest": "sha256:" + "c" * 64}, {"digest": "sha256:" + self.blob}],
        })
        self.digest = self.metadata({"manifests": [
            {"platform": {"os": "linux", "architecture": "arm64"}, "digest": first},
            {"platform": {"os": "linux", "architecture": "amd64"}, "digest": self.manifest},
        ]})
        self.image = "example.com/bumblecd@" + self.digest
        self.limiter = extraction.Extraction(self.digest, "12", 10000)

    def metadata(self, obj):
        raw = json.dumps(obj).encode()
        digest = hashlib.sha256(raw).hexdigest()
        (self.root / digest).write_bytes(raw)
        return "sha256:" + digest

    def test_missing_tools_remote_daemon_and_unpinned_images_are_ignored(self):
        prepare = extraction.Extraction.prepare
        with patch.object(extraction, "command", side_effect=lambda cmd, *_: "default" if cmd == "docker" else "12"):
            self.assertIsNone(prepare("registry/image:tag", 1024))
            for total in (952, 1024, 1535):
                self.assertEqual(prepare(self.image, total).quota, 2000)
            for total in (1536, 1900):
                self.assertEqual(prepare(self.image, total).quota, 30000)
            with patch.dict(os.environ, DOCKER_HOST="tcp://elsewhere"):
                self.assertIsNone(prepare(self.image, 952))
            with patch.object(extraction.shutil, "which", return_value=None):
                self.assertIsNone(prepare(self.image, 952))

    def test_manifest_chain_is_verified_and_selects_host_architecture(self):
        for digest in (self.digest, self.manifest):
            self.assertEqual(extraction.layer_chains(digest)[self.chain], self.blob)
        (self.root / self.config[7:]).write_text("{}")
        with self.assertRaisesRegex(ValueError, "Unverified"):
            extraction.layer_chains(self.digest)
        with self.assertRaises(ValueError):
            extraction.metadata("../../other")

    def test_snapshot_must_be_unique(self):
        row = f"extract-foo {self.chain} sha256:parent Active\n"
        unrelated = "workload sha256:parent Active\n"
        with patch.object(extraction, "command", side_effect=[row + unrelated, row * 2, unrelated]):
            self.assertEqual(extraction.extract_chain(), self.chain)
            self.assertIsNone(extraction.extract_chain())
            self.assertIsNone(extraction.extract_chain())

    def test_snapshot_timeout_retries_with_fresh_identity_and_fractional_quota(self):
        row = f"extract-foo {self.chain} sha256:parent Active\n"
        answers = ["default", "12", subprocess.TimeoutExpired("ctr", 12), row]
        with patch.object(subprocess, "check_output", side_effect=answers) as command, patch.object(
            extraction, "workers", side_effect=[[("34", 1100)], [("56", 1200)], [("56", 1200)]]
        ), patch.object(os, "readlink", return_value=str(self.root / self.blob)), patch.object(
            extraction, "systemd"
        ) as systemd, patch("builtins.print") as log:
            limiter = extraction.Extraction.prepare(self.image, 952)
            with patch.object(limiter.stop, "wait", side_effect=[False, False, True]):
                limiter.observe()
            self.assertEqual([c.kwargs["timeout"] for c in command.call_args_list], [3, 3, 12, 12])
            systemd.assert_called_once_with(
                "StartTransientUnit", "ssa(sv)a(sa(sv))", "bumblecd-unpack-56-1200.scope",
                "fail", "2", "PIDs", "au", "1", "56", "CPUQuotaPerSecUSec", "t", "2000", "0",
            )
            self.assertIn("0.2% of one CPU", log.call_args.args[0])

    def test_layer_must_still_be_open_after_lookup(self):
        with patch.object(extraction, "workers", return_value=[("34", 1100)]), patch.object(
            extraction, "extract_chain", return_value=self.chain
        ), patch.object(os, "readlink", side_effect=[str(self.root / self.blob), "other"]), patch.object(
            extraction, "systemd"
        ) as systemd:
            self.limiter.attach()
            systemd.assert_not_called()

    def test_smallest_managers_keep_verified_quota_through_pressure_and_recovery(self):
        limiter = extraction.Extraction(self.digest, "12", 2000)
        scope = limiter.scope = "example.scope"
        setting = self.root / scope / "cpu.max"
        setting.parent.mkdir()
        setting.write_text("1000 500000")
        with patch.object(extraction, "systemd") as systemd:
            self.assertTrue(limiter.adjust(scope, True))
            self.assertTrue(limiter.adjust(scope, False))
            setting.write_text("1000 100000")
            self.assertFalse(limiter.adjust(scope, True))
            systemd.assert_not_called()

    def test_worker_must_be_containerd_child_and_real_decompressor(self):
        task = self.root / "34"
        task.mkdir()
        (task / "comm").write_text("unpigz\n")
        (task / "stat").write_text("34 (unpigz) R 12 " + "0 " * 17 + "1020")
        with patch.object(Path, "resolve", return_value=Path("/usr/bin/pigz")) as executable:
            self.assertEqual(extraction.workers("12"), [("34", 1020)])
            self.assertEqual(extraction.workers("13"), [])
            executable.return_value = Path("/usr/bin/other")
            self.assertEqual(extraction.workers("12"), [])
            (task / "comm").unlink()
            self.assertEqual(extraction.workers("12"), [])

    def test_worker_identity_and_open_layer_rechecked_before_scoping(self):
        candidate = [("34", 1100)]
        blob = str(self.root / self.blob)
        with patch.object(extraction, "workers") as workers, patch.object(
            extraction, "extract_chain"
        ) as current, patch.object(os, "readlink", return_value=blob) as link, patch.object(
            extraction, "systemd"
        ) as systemd:
            current.return_value = self.chain
            for values in ([], candidate * 2, [("34", 900)]):
                workers.return_value = values
                self.limiter.attach()
            workers.return_value = candidate
            current.return_value = "other"
            self.limiter.attach()
            current.return_value = self.chain
            link.return_value = "other"
            self.limiter.attach()
            link.return_value = blob
            workers.side_effect = [candidate, [("34", 1200)]]
            self.limiter.attach()
            systemd.assert_not_called()
            workers.side_effect = None
            self.limiter.attach()
            systemd.assert_called_once_with(
                "StartTransientUnit", "ssa(sv)a(sa(sv))", "bumblecd-unpack-34-1100.scope",
                "fail", "2", "PIDs", "au", "1", "34", "CPUQuotaPerSecUSec", "t", "10000", "0",
            )

    def test_progress_requires_live_scoped_worker_and_output_counter(self):
        self.assertIsNone(self.limiter.progress())
        with patch.object(extraction, "workers", return_value=[("34", 1100)]), patch.object(
            extraction, "extract_chain", return_value=self.chain
        ), patch.object(os, "readlink", return_value=str(self.root / self.blob)), patch.object(
            extraction, "systemd"
        ):
            self.limiter.attach()
        task = self.root / "34"
        task.mkdir()
        scope = self.root / self.limiter.scope
        scope.mkdir()
        stat = "34 (unpigz) R 12 " + "0 " * 17 + "1100"
        (task / "stat").write_text(stat)
        (scope / "cpu.max").write_text("1000 500000")
        (scope / "cgroup.procs").write_text("34\n")
        self.assertIsNone(self.limiter.progress())
        (task / "io").write_text("rchar: 88\nwchar: 4096\nwrite_bytes: 0\n")
        self.assertEqual(self.limiter.progress(), (self.limiter.scope, self.chain, 4096))
        for path, data in (
            (task / "io", "wchar: invalid"),
            (task / "stat", stat.replace("1100", "1200")),
            (scope / "cpu.max", "max 100000"),
            (scope / "cgroup.procs", "34\n56\n"),
        ):
            with self.subTest(path=path):
                original = path.read_text()
                path.write_text(data)
                self.assertIsNone(self.limiter.progress())
                path.write_text(original)

    def test_only_verified_live_quota_extends_pressure_window(self):
        scope = self.limiter.scope = "example.scope"
        setting = self.root / scope / "cpu.max"
        setting.parent.mkdir()
        with patch.object(extraction, "systemd") as systemd:
            for value in ("max 100000", "invalid", "3000 100000"):
                setting.write_text(value)
                self.assertFalse(self.limiter.adjust(scope, True))
            systemd.assert_not_called()
            setting.write_text("1000 100000")
            self.assertFalse(self.limiter.adjust(scope, True))  # requested but unapplied
            systemd.side_effect = lambda *_: setting.write_text("1000 500000")
            self.assertTrue(self.limiter.adjust(scope, True))
            systemd.side_effect = subprocess.TimeoutExpired("busctl", 3)
            self.assertFalse(self.limiter.adjust(scope, False))
            setting.unlink()
            self.assertFalse(self.limiter.limited(scope, 10000))
