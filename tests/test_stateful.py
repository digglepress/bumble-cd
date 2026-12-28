from unittest.mock import patch

from django.test import TestCase, override_settings

from apps.deployments import stateful, storage
from apps.deployments.models import BackupStorageConnection, Deployment, StatefulSet, StorageVolume
from apps.deployments.queueing import DeploymentConflict, create_deployment
from apps.deployments.reconciliation import inspect_service
from apps.deployments.scheduling import PolicyError
from apps.deployments.services import service_name
from apps.deployments.tasks import _run
from tests.test_operations import OperationsFixture


class StatefulTests(OperationsFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.accessible = self.enterContext(
            patch.object(storage, "accessible_nodes", side_effect=lambda: set(self.engine.nodes))
        )
        self.enterContext(
            patch("apps.deployments.services.get_orchestrator", return_value=self.engine)
        )
        self.enterContext(patch("apps.deployments.storage.verify_volume"))
        self.enterContext(
            patch.object(storage, "transfer", side_effect=storage.transfer.call_local)
        )
        self.enterContext(
            patch.object(storage, "provision", side_effect=["disk0", "disk1", "disk2"])
        )
        self.enterContext(
            patch.object(stateful, "enqueue_deployment", side_effect=lambda job: _run(job.pk))
        )

    def create(self, status=200):
        with self.captureOnCommitCallbacks(execute=True):
            self.post(
                "stateful",
                "create",
                status,
                scope=self.env.pk,
                name="index",
                registry=self.registry.pk,
                image="nginx:alpine",
                driver="local",
                target="/data",
                replicas=2,
                port=80,
                environment="TOKEN=hidden",
            )

    def tick(self, group):
        with self.captureOnCommitCallbacks(execute=True):
            stateful.tick(group.pk)
        group.refresh_from_db()

    def test_order_readiness_and_retained_identity(self):
        self.engine.add_node("two")
        self.create()
        group = StatefulSet.objects.get()
        a, b = group.members.all()
        self.assertNotEqual(a.volume.node, b.volume.node)
        self.assertEqual(a.service.slug, "index-0")
        self.assertNotIn(b"hidden", self.client.get(self.url).content)
        self.tick(group)
        self.assertEqual(group.pending.application_id, a.service_id)
        self.assertEqual(group.pending.state, "submitted", group.pending.error)
        self.tick(group)
        self.assertFalse(b.service.deployments.exists())
        inspect_service(a.service_id, self.engine, set())
        self.tick(group)
        self.assertEqual(group.pending.application_id, b.service_id)
        inspect_service(b.service_id, self.engine, set())
        self.tick(group)
        self.assertEqual(group.state, "ready")
        live = self.engine.get_service(service_name(b.service))
        spec = self.engine.services[live.id]["spec"]
        self.assertEqual(spec.env["BUMBLECD_REPLICA_ORDINAL"], "1")
        self.assertIn("index-1", spec.network_aliases[spec.networks[0]])
        self.assertEqual(spec.mounts[0].source, "disk1")
        with self.assertRaises(DeploymentConflict):
            create_deployment(a.service, "stop")
        self.post("volumes", "detach", 400, id=b.volume.pk, generation=1)
        self.post("stateful", "scale", id=group.pk, revision=1, replicas=0)
        self.tick(group)
        self.assertEqual(group.pending.application_id, b.service_id)
        self.tick(group)
        self.assertEqual(group.pending.application_id, a.service_id)
        self.tick(group)
        self.assertEqual(group.state, "stopped")
        self.post("stateful", "scale", 400, id=group.pk, revision=1, replicas=1)
        self.post("stateful", "scale", id=group.pk, revision=2, replicas=1)
        self.tick(group)
        self.assertEqual(group.pending.spec["storage"][0]["source"], "disk0")
        self.assertEqual(StorageVolume.objects.count(), 2)

    def test_requires_access_to_storage_nodes(self):
        self.accessible.side_effect = lambda: set()
        self.create(400)
        storage.provision.assert_not_called()

    def test_rejects_excess_quota_before_provisioning(self):
        self.env.max_volumes = 1
        self.env.save()
        self.create(400)
        storage.provision.assert_not_called()
        self.assertFalse(StatefulSet.objects.exists())

    def test_ungroup_requires_stopped_set_and_preserves_data(self):
        self.create()
        group = StatefulSet.objects.get()
        self.post("stateful", "ungroup", 400, id=group.pk, revision=1, confirm=group.name)
        StorageVolume.objects.update(state="failed")
        self.tick(group)
        self.post("stateful", "scale", id=group.pk, revision=1, replicas=0)
        self.tick(group)
        self.post("stateful", "ungroup", 400, id=group.pk, revision=2, confirm="wrong")
        self.post("stateful", "ungroup", id=group.pk, revision=2, confirm=group.name)
        self.assertFalse(StatefulSet.objects.exists())
        self.assertEqual(StorageVolume.objects.filter(service__scope=self.env).count(), 2)

    def test_provision_failure_halts_group(self):
        self.create()
        group = StatefulSet.objects.get()
        StorageVolume.objects.update(state="failed")
        self.tick(group)
        self.assertEqual(group.state, "failed")
        self.assertFalse(Deployment.objects.exists())


class StorageTests(OperationsFixture, TestCase):
    def test_recovery_fetches_missing_archive_without_overwriting_existing_disk(self):
        vol = StorageVolume.objects.create(
            service=self.app,
            target="/files",
            name="files",
            node=self.node.id,
            driver="local",
            source="original",
        )
        destination = BackupStorageConnection.objects.create(name="backup", bucket="copies")
        with (
            patch.object(
                storage,
                "helper",
                side_effect=lambda *args, destination: destination.write(b"archive"),
            ),
            patch.object(storage, "upload_file", return_value="remote"),
        ):
            row = storage.archive(vol, destination)
        storage.archive_path(row).unlink()
        with (
            patch.object(
                storage, "download_file", side_effect=lambda c, k, p: p.write_bytes(b"archive")
            ) as download,
            patch.object(storage, "provision", return_value="new"),
            patch.object(storage, "helper") as unpack,
            patch.object(storage, "transfer", side_effect=storage.transfer.call_local),
            self.captureOnCommitCallbacks(execute=True),
        ):
            self.post(
                "volumes",
                "recover",
                id=vol.pk,
                generation=1,
                node=self.node.id,
                name="kept",
                archive=row.pk,
            )
        self.assertEqual(download.call_args.args[:2], (destination, "remote"))
        self.assertEqual(unpack.call_args.args[:2], (self.node.id, "new"))
        vol.refresh_from_db()
        self.assertEqual((vol.source, vol.service, vol.generation), ("new", self.app, 2))
        kept = StorageVolume.objects.get(name="kept")
        self.assertEqual(kept.source, "original")
        self.assertIsNone(kept.service)

    def test_opt_in_capacity_checks_preserve_requested_size_and_skip_stale_generation(self):
        vol = StorageVolume.objects.create(
            name="files", node=self.node.id, driver="local", source="disk", options={"size_gib": 5}
        )
        with patch.object(storage, "sample_capacity") as sample:
            storage.monitor_capacity.call_local()
            sample.assert_not_called()
            self.post("volumes", "monitor", id=vol.pk, generation=1)
            storage.monitor_capacity.call_local()
            sample.assert_called_once_with(vol.pk, 1)
        with patch.object(
            storage, "helper", side_effect=[b"4 /data", b"fs 128 4 124 3% /data"]
        ) as helper:
            storage.sample_capacity.call_local(vol.pk, 2)
            helper.assert_not_called()
            storage.sample_capacity.call_local(vol.pk, 1)
        vol.refresh_from_db()
        self.assertEqual(vol.usage_bytes, 4096)
        self.assertEqual(vol.options["capacity_bytes"], 131072)
        self.assertEqual(vol.options["size_gib"], 5)
        self.post("volumes", "unmonitor", id=vol.pk, generation=1)
        with patch.object(storage, "helper") as helper:
            storage.sample_capacity.call_local(vol.pk, 1)
            helper.assert_not_called()

    @override_settings(
        VOLUME_DRIVERS=["ceph"],
        VOLUME_PROFILES={"ceph": {"driver": "rbd", "options": {"size": "{size_gib}G"}}},
    )
    def test_expand_retains_old_source_and_s3_recovery(self):
        vol = StorageVolume.objects.create(
            name="original", node=self.node.id, driver="ceph", source="old", options={"size_gib": 2}
        )
        self.post(
            "volumes",
            "expand",
            400,
            id=vol.pk,
            generation=1,
            node=vol.node,
            name="copy",
            size_gib=1,
        )
        with patch.object(storage, "verify"), patch.object(storage, "docker") as docker:
            storage.provision(vol.node, "ceph", 3)
            self.assertIn("size=3G", docker.call_args.args)
        dest = BackupStorageConnection.objects.create(name="external", bucket="copies")
        with (
            patch.object(
                storage, "helper", side_effect=lambda *args, destination: destination.write(b"copy")
            ),
            patch.object(storage, "upload_file", return_value="key"),
        ):
            row = storage.archive(vol, dest)
        storage.archive_path(row).unlink()
        with patch.object(
            storage, "download_file", side_effect=lambda c, k, p: p.write_bytes(b"bad")
        ):
            with self.assertRaises(PolicyError):
                storage.clone(row, vol.node, "ceph", 2)
        with (
            patch.object(storage, "transfer", side_effect=storage.transfer.call_local),
            patch.object(storage, "archive", return_value=row),
            patch.object(storage, "clone", return_value="new"),
        ):
            with self.captureOnCommitCallbacks(execute=True):
                self.post(
                    "volumes",
                    "expand",
                    id=vol.pk,
                    generation=1,
                    node=vol.node,
                    name="copy",
                    size_gib=4,
                )
        vol.refresh_from_db()
        self.assertEqual(vol.options["size_gib"], 4)
        self.assertEqual(StorageVolume.objects.get(name="copy").source, "old")
