"""Owner operations against enrolled database clusters. No user-supplied command text."""

import json
import re
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.core.locks import LockBusy, operation_lock
from config.huey import huey

from . import storage
from .models import ClusterReport
from .scheduling import PolicyError

ENGINES = {
    "postgres": "PostgreSQL · Patroni",
    "mysql": "MySQL · InnoDB Cluster",
    "mariadb": "MariaDB · Galera",
    "redis": "Redis · Sentinel",
    "mongodb": "MongoDB · Replica set",
    "clickhouse": "ClickHouse · Keeper",
}


def member(name, role, healthy, status, lag="", action=""):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,159}", name):
        raise PolicyError("Unexpected cluster member identifier.")
    return dict(
        name=name, role=role, healthy=bool(healthy), status=str(status)[:60], lag=lag, action=action
    )


def patroni(run, profile):
    cluster = profile["cluster"]
    rows = json.loads(run("patronictl", "list", cluster, "--format", "json"))
    leaders = [r for r in rows if r["Role"] == "Leader" and r["State"] == "running"]
    members = []
    for r in rows:
        role, state = r["Role"], r["State"]
        lag = r.get("Lag in MB", r.get("Lag in MiB"))
        candidate = role in ("Replica", "Sync Standby") and state == "streaming" and lag == 0
        action = "promote" if candidate and len(leaders) == 1 else ""
        members.append(
            member(
                r["Member"],
                role,
                state in ("running", "streaming"),
                state,
                f"{lag} MB" if lag is not None else "",
                action,
            )
        )
    return members


def mysql(run, profile):
    def query(script):
        return run(
            "mysqlsh", "--js", "--quiet-start=2", "--uri", profile["uri"], "--execute", script
        )

    raw = query("print(JSON.stringify(dba.getCluster().status().defaultReplicaSet))")
    group = json.loads(raw)
    online = group["status"] in {"OK", "OK_PARTIAL", "OK_NO_TOLERANCE", "OK_NO_TOLERANCE_PARTIAL"}
    output = []
    for name, node in group["topology"].items():
        role, status = node.get("memberRole", "unknown"), node["status"]
        action = ""
        if online and status == "ONLINE" and role == "SECONDARY" and group.get("primary"):
            action = "promote"
        if online and status in ("OFFLINE", "(MISSING)") and name in profile.get("rejoin", []):
            action = "rejoin"
        output.append(
            member(
                name,
                role,
                status == "ONLINE",
                status,
                str(node.get("replicationLag", ""))[:48],
                action,
            )
        )
    return output


def redis(run, profile):
    def sentinel(op):
        return run(
            "redis-cli",
            "-h",
            profile["host"],
            "-p",
            str(profile.get("port", 26379)),
            "--json",
            "SENTINEL",
            op,
            profile["cluster"],
        )

    def mapping(row):
        return row if isinstance(row, dict) else dict(zip(row[::2], row[1::2], strict=True))

    master = mapping(json.loads(sentinel("MASTER")))
    replicas = [mapping(r) for r in json.loads(sentinel("REPLICAS"))]

    def ready(node):
        return not set(node["flags"].split(",")) & {
            "s_down",
            "o_down",
            "disconnected",
            "failover_in_progress",
        }

    def name(node):
        return node["ip"] + ":" + str(node["port"])

    members = [
        member(
            name(r),
            "Replica",
            ready(r) and r.get("master-link-status") == "ok",
            r["flags"],
            str(r.get("master-link-down-time", "?")) + " ms disconnected",
        )
        for r in replicas
    ]
    quorum = sentinel("CKQUORUM").strip('"').startswith("OK")
    can_switch = quorum and ready(master) and any(m["healthy"] for m in members)
    return [
        member(
            name(master),
            "Primary",
            quorum and ready(master),
            master["flags"] if quorum else "No quorum",
            action="failover" if can_switch else "",
        ),
        *members,
    ]


def mongo(run, profile):
    # The client config selects a replica set, so commands follow the elected primary.
    raw = run(
        "mongosh",
        profile["uri"],
        "--quiet",
        "--eval",
        "print(JSON.stringify(rs.status().members.map(m=>({name:m.name,role:m.stateStr,up:m.health,time:m.optimeDate}))))",
    )
    rows = json.loads(raw)
    healthy = any(r["role"] == "SECONDARY" and r["up"] == 1 for r in rows)
    return [
        member(
            r["name"],
            r["role"],
            r["up"] == 1 and r["role"] in ("PRIMARY", "SECONDARY", "ARBITER"),
            "Online" if r["up"] == 1 else "Offline",
            r.get("time") or "",
            "step-down" if healthy and r["role"] == "PRIMARY" and r["up"] == 1 else "",
        )
        for r in rows
    ]


def multi_primary(run, profile):
    output = []
    for host in profile["hosts"]:
        if profile["engine"] == "mariadb":
            raw = run(
                "mariadb",
                "--host",
                host,
                "-BN",
                "-e",
                "SHOW GLOBAL STATUS WHERE Variable_name IN ('wsrep_ready','wsrep_cluster_status','wsrep_local_state_comment','wsrep_local_recv_queue')",
            )
            fields = dict(line.split("\t", 1) for line in raw.splitlines())
            state = fields["wsrep_local_state_comment"]
            healthy = (
                fields["wsrep_ready"] == "ON"
                and fields["wsrep_cluster_status"] == "Primary"
                and state == "Synced"
            )
            output.append(
                member(
                    host,
                    "Galera member",
                    healthy,
                    state,
                    fields["wsrep_local_recv_queue"] + " queued",
                )
            )
        else:
            raw = run(
                "clickhouse-client",
                "--host",
                host,
                "--query",
                "SELECT database,table,is_readonly,is_session_expired,absolute_delay,queue_size FROM system.replicas FORMAT JSONEachRow",
            )
            tables = [json.loads(line) for line in raw.splitlines() if line]
            if not tables:
                output.append(member(host, "Keeper", False, "No replicated tables"))
            for row in tables:
                healthy = not (row["is_readonly"] or row["is_session_expired"])
                name = f"{host}:{row['database']}.{row['table']}"
                output.append(
                    member(
                        name,
                        "Replicated table",
                        healthy,
                        f"{row['queue_size']} queued" if healthy else "Read only or session lost",
                        f"{row['absolute_delay']} s",
                        "sync" if healthy and row["queue_size"] else "",
                    )
                )
    return output


def probe(run, profile):
    if profile["engine"] in ("mongodb", "mysql"):
        # Never pass an embedded password or options containing secrets on a command line.
        uri = profile["uri"].split("://", 1)[-1]
        if "?" in uri or ("@" in uri and ":" in uri.split("@", 1)[0]):
            raise PolicyError("Configure credentials inside the trusted client.")
    adapter = {
        "postgres": patroni,
        "mysql": mysql,
        "redis": redis,
        "mongodb": mongo,
        "clickhouse": multi_primary,
        "mariadb": multi_primary,
    }[profile["engine"]]
    members = adapter(run, profile)
    if not members or len({r["name"] for r in members}) != len(members):
        raise PolicyError("No unambiguous topology was reported.")
    if profile.get("allow_changes") is not True:
        for row in members:
            row["action"] = ""
    return members


def execute(run, profile, rows, target, action):
    if not action or not any(r["name"] == target and r["action"] == action for r in rows):
        raise PolicyError("The selected operation is no longer safe.")
    engine = profile["engine"]
    if engine == "postgres":
        leader = next(r["name"] for r in rows if r["role"] == "Leader")
        run(
            "patronictl",
            "switchover",
            profile["cluster"],
            "--leader",
            leader,
            "--candidate",
            target,
            "--force",
        )
    elif engine == "mysql":
        method = "setPrimaryInstance" if action == "promote" else "rejoinInstance"
        run(
            "mysqlsh",
            "--js",
            "--quiet-start=2",
            "--uri",
            profile["uri"],
            "--execute",
            f"dba.getCluster().{method}({json.dumps(target)})",
        )
    elif engine == "mongodb":
        run("mongosh", profile["uri"], "--quiet", "--eval", "rs.stepDown(60, 10)")
    elif engine == "redis":
        reply = run(
            "redis-cli",
            "-h",
            profile["host"],
            "-p",
            str(profile.get("port", 26379)),
            "SENTINEL",
            "FAILOVER",
            profile["cluster"],
        )
        if reply.strip() != "OK":
            raise PolicyError("Sentinel declined the request.")
    elif engine == "clickhouse":
        host, table = target.rsplit(":", 1)
        if host not in profile["hosts"] or not re.fullmatch(r"\w+\.\w+", table):
            raise PolicyError("Unsupported table identifier.")
        run("clickhouse-client", "--host", host, "--query", "SYSTEM SYNC REPLICA " + table)


def topology(rows):
    return sorted((m["name"], m["role"], m["healthy"], m["action"]) for m in rows)


@huey.task()
def inspect_cluster(name, revision, action, target):
    with operation_lock("db-cluster-" + name):
        report = ClusterReport.objects.filter(name=name, revision=revision, state="queued").first()
        if not report:
            return
        if not ClusterReport.objects.filter(pk=report.pk, state="queued", revision=revision).update(
            state="running", updated_at=timezone.now()
        ):
            return
        try:
            profile = settings.DATABASE_CLUSTERS[name]
            node = profile["node"]
            storage.verify(node)
            # Resolve the exact labelled admin container once. A replacement must be rechecked.
            raw = storage.docker(
                node,
                "container",
                "inspect",
                "--format",
                '{{.Id}} {{index .Config.Labels "bumblecd.cluster-client"}}',
                profile["container"],
            )
            container, label = raw.decode().strip().split()
            if label != name or not re.fullmatch("[0-9a-f]{64}", container):
                raise PolicyError("The administration client identity changed.")

            def run(*args):
                return storage.docker(node, "exec", container, *args).decode().strip()

            members = probe(run, profile)
            if action != "inspect":
                if topology(members) != topology(report.members) or not fresh(report):
                    raise PolicyError("Topology changed or expired. Inspect again.")
                execute(run, profile, members, target, action)
                members = probe(run, profile)
            report.members = members
            report.checked = timezone.now()
            report.state = "healthy" if all(r["healthy"] for r in members) else "degraded"
            report.message = (
                "Topology refreshed."
                if action == "inspect"
                else "Command accepted. Inspect again to verify convergence."
            )
        except Exception:
            # Never return raw command output, driver exceptions or credentials.
            report.state = "failed"
            report.message = "Could not verify this operation. Check the cluster client and inspect again before retrying."
        ClusterReport.objects.filter(pk=report.pk, revision=revision, state="running").update(
            members=report.members,
            checked=report.checked,
            state=report.state,
            message=report.message,
            updated_at=timezone.now(),
        )


def fresh(report):
    return report.checked and report.checked >= timezone.now() - timedelta(seconds=90)


def stalled(report):
    return report.state in ("queued", "running") and report.updated_at < timezone.now() - timedelta(
        minutes=10
    )


def listing():
    reports = {r.name: r for r in ClusterReport.objects.all()}
    for name, profile in settings.DATABASE_CLUSTERS.items():
        report = reports.get(name) or ClusterReport(name=name)
        if not isinstance(profile, dict) or profile.get("engine") not in ENGINES:
            continue
        yield dict(
            name=name,
            engine=ENGINES[profile["engine"]],
            revision=report.revision,
            state="stalled" if stalled(report) else report.state,
            checked=report.checked,
            message=report.message,
            members=report.members,
            fresh=profile.get("allow_changes") is True
            and bool(fresh(report))
            and report.state in ("healthy", "degraded"),
        )


@transaction.atomic
def change(data):
    name, action = data["name"], data["action"]
    target = data.get("target", "")
    if name not in settings.DATABASE_CLUSTERS or not re.fullmatch("[a-z0-9-]{1,64}", name):
        raise PolicyError("Choose a registered database cluster.")
    report, _ = ClusterReport.objects.select_for_update().get_or_create(name=name)
    if action == "inspect" and stalled(report):
        try:
            with operation_lock("db-cluster-" + name):
                report.state = "failed"
        except LockBusy as exc:
            raise PolicyError("This cluster operation is still running.") from exc
    if report.revision != data["revision"] or report.state in ("queued", "running"):
        raise PolicyError("Wait for the active operation and refresh.")
    if action != "inspect" and (
        not action
        or settings.DATABASE_CLUSTERS[name].get("allow_changes") is not True
        or report.state not in ("healthy", "degraded")
        or not fresh(report)
        or data.get("confirm") != name
        or not any(m["name"] == target and m["action"] == action for m in report.members)
    ):
        raise PolicyError("Inspect the cluster and confirm an available action.")
    report.revision += 1
    report.state = "queued"
    report.message = "Waiting for the cluster client."
    report.save()

    def dispatch():
        try:
            inspect_cluster(name, report.revision, action, target)
        except Exception:
            ClusterReport.objects.filter(
                pk=report.pk, revision=report.revision, state="queued"
            ).update(state="failed", message="Check the worker queue.")

    transaction.on_commit(dispatch)
    return "Cluster operation queued."
