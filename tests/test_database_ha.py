import json
from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.deployments import database_ha as ha
from apps.deployments.models import ClusterReport
from apps.deployments.scheduling import PolicyError
from tests.test_operations import OperationsFixture

PROFILE = {
    "node": "manager",
    "engine": "postgres",
    "container": "admin",
    "cluster": "test",
    "allow_changes": True,
}
PATRONI = [
    {"Member": "pg-0", "Role": "Leader", "State": "running"},
    {"Member": "pg-1", "Role": "Replica", "State": "streaming", "Lag in MB": 0},
]


@override_settings(DATABASE_CLUSTERS={"data": PROFILE})
class ClusterTests(OperationsFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(ha.storage, "verify"))
        self.enterContext(
            patch.object(ha, "inspect_cluster", side_effect=ha.inspect_cluster.call_local)
        )
        self.inspect = b"a" * 64 + b" data"
        self.rows = json.dumps(PATRONI).encode()
        self.docker = self.enterContext(patch.object(ha.storage, "docker"))

    def request(self, action="inspect", revision=0, status=200, **data):
        with self.captureOnCommitCallbacks(execute=True):
            self.post("clusters", action, status, name="data", revision=revision, **data)

    def test_switchover_requires_confirmation_fresh_report_and_verified_client(self):
        self.docker.side_effect = [
            self.inspect,
            self.rows,
            self.inspect,
            self.rows,
            b"OK",
            self.rows,
        ]
        self.request()
        self.request("promote", 1, 400, target="pg-1")
        self.request("promote", 1, 400, target="pg-0", confirm="data")
        self.request("promote", 1, target="pg-1", confirm="data")
        self.docker.assert_any_call(
            "manager",
            "exec",
            "a" * 64,
            "patronictl",
            "switchover",
            "test",
            "--leader",
            "pg-0",
            "--candidate",
            "pg-1",
            "--force",
        )
        self.request("promote", 1, 400, target="pg-1", confirm="data")
        ClusterReport.objects.update(checked=timezone.now() - timedelta(minutes=2))
        self.request("promote", 2, 400, target="pg-1", confirm="data")
        self.assertFalse(self.client.get(self.url).json()["clusters"][0]["fresh"])

    def test_topology_change_aborts_before_command_and_hides_errors(self):
        changed = [PATRONI[0], {**PATRONI[1], "Lag in MB": 5}]
        self.docker.side_effect = [
            self.inspect,
            self.rows,
            self.inspect,
            json.dumps(changed).encode(),
            RuntimeError("raw password"),
        ]
        self.request()
        self.request("promote", 1, target="pg-1", confirm="data")
        self.assertEqual(self.docker.call_count, 4)
        self.assertEqual(ClusterReport.objects.get().state, "failed")
        self.request(revision=2)
        self.assertNotIn(b"raw password", self.client.get(self.url).content)

    def test_read_only_and_owner_only(self):
        self.assertFalse(
            ha.probe(Mock(return_value=self.rows), {**PROFILE, "allow_changes": False})[1]["action"]
        )
        self.client.force_login(get_user_model().objects.create_user("reader"))
        self.request(status=403)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.docker.assert_not_called()

    def test_sentinel_quorum_and_replica_connectivity(self):
        master = '{"ip":"redis","port":6379,"flags":"master"}'
        replicas = '[["ip","copy","port",6379,"flags","slave","master-link-status","ok"]]'
        profile = {**PROFILE, "engine": "redis", "host": "monitor"}
        for reply, expected in [('"-NOQUORUM"', ""), ('"OK 3 usable Sentinels"', "failover")]:
            run = Mock(side_effect=[master, replicas, reply])
            self.assertEqual(ha.probe(run, profile)[0]["action"], expected)

    def test_innodb_rejoin_requires_explicit_allowlist(self):
        profile = {**PROFILE, "engine": "mysql", "uri": "client@mysql"}
        run = Mock(
            return_value=json.dumps(
                {
                    "status": "OK_PARTIAL",
                    "primary": "main:3306",
                    "topology": {
                        "other:3306": {"memberRole": "SECONDARY", "status": "ONLINE"},
                        "lost:3306": {"status": "OFFLINE"},
                    },
                }
            )
        )
        self.assertEqual([m["action"] for m in ha.probe(run, profile)], ["promote", ""])
        self.assertEqual(ha.probe(run, {**profile, "rejoin": ["lost:3306"]})[1]["action"], "rejoin")

    def test_galera_clickhouse_and_mongo(self):
        profile = {**PROFILE, "hosts": ["db"]}
        run = Mock(
            return_value="wsrep_ready\tON\nwsrep_cluster_status\tNon-Primary\nwsrep_local_state_comment\tSynced\nwsrep_local_recv_queue\t0"
        )
        self.assertFalse(ha.probe(run, {**profile, "engine": "mariadb"})[0]["healthy"])
        run.return_value = json.dumps(
            dict(
                database="test",
                table="events",
                is_readonly=0,
                is_session_expired=0,
                queue_size=2,
                absolute_delay=3,
            )
        )
        ch = {**profile, "engine": "clickhouse"}
        rows = ha.probe(run, ch)
        ha.execute(run, ch, rows, "db:test.events", "sync")
        self.assertEqual(run.call_args.args[-1], "SYSTEM SYNC REPLICA test.events")
        with self.assertRaises(PolicyError):
            ha.execute(run, ch, rows, "db:other.events", "sync")
        run.return_value = (
            '[{"name":"db","role":"PRIMARY","up":1},{"name":"copy","role":"SECONDARY","up":1}]'
        )
        self.assertEqual(
            ha.probe(run, {**profile, "engine": "mongodb", "uri": "mongodb://db"})[0]["action"],
            "step-down",
        )
