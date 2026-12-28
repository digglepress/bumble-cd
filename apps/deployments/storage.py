"""Owner-managed volumes. Only copy offline data and never overwrite a volume."""

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

import paramiko
from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from huey import crontab

from apps.core.backup_storage import download_file, upload_file
from apps.core.locks import operation_lock
from apps.core.orchestration import get_orchestrator
from apps.servers.models import Server
from config.huey import huey
from provisioning.ssh import load_private_key

from .models import ACTIVE_DEPLOYMENT_STATES, Application, BackupStorageConnection, StorageVolume
from .scheduling import PolicyError, check_quota, lock_scope
from .shared import path_valid
from .terminal import PinnedHostKey


def docker(node, *args, source=None, destination=None):
    swarm = get_orchestrator().swarm_info()
    if not swarm or not swarm.control_available:
        raise PolicyError("A Swarm manager is required.")
    if swarm.node_id == node:
        result = subprocess.run(
            ["docker", *args],
            check=True,
            timeout=3600,
            stdin=source or subprocess.DEVNULL,
            stdout=destination or subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        return result.stdout
    server = Server.objects.filter(
        cluster_id=swarm.cluster_id, swarm_node_id=node, is_local=False, ssh_key__isnull=False
    ).first()
    if not server or not server.ssh_host_key:
        raise PolicyError("The worker needs a pinned administrative SSH connection.")
    with paramiko.SSHClient() as client:
        client.set_missing_host_key_policy(PinnedHostKey(server.ssh_host_key))
        client.connect(
            server.address,
            port=server.ssh_port,
            username=server.ssh_user,
            pkey=load_private_key(server.ssh_key.private_key),
            allow_agent=False,
            look_for_keys=False,
            timeout=8,
            auth_timeout=8,
            banner_timeout=8,
        )
        prefix = [] if server.ssh_user == "root" else ["sudo", "-n"]
        stdin, stdout, _ = client.exec_command(
            shlex.join([*prefix, "docker", *args]) + " 2>/dev/null", timeout=300
        )
        if source:
            shutil.copyfileobj(source, stdin)
            stdin.flush()
        stdin.channel.shutdown_write()
        if destination:
            shutil.copyfileobj(stdout, destination)
            result = None
        else:
            result = stdout.read()
        if stdout.channel.recv_exit_status() != 0:
            raise PolicyError("The remote volume operation failed.")
        return result


def verify(node):
    if docker(node, "info", "--format", "{{.Swarm.NodeID}}").decode().strip() != node:
        raise PolicyError("The Docker node identity changed.")


def accessible_nodes():
    """Only place new disks where the worker can verify and provision storage."""
    swarm = get_orchestrator().swarm_info()
    if not swarm or not swarm.control_available:
        return set()
    remote = (
        Server.objects.filter(cluster_id=swarm.cluster_id, is_local=False, ssh_key__isnull=False)
        .exclude(ssh_host_key="")
        .values_list("swarm_node_id", flat=True)
    )
    return {swarm.node_id, *remote}


def storage_classes():
    for name in dict.fromkeys(settings.VOLUME_DRIVERS):
        profile = settings.VOLUME_PROFILES.get(name, {})
        plugin = profile.get("driver", name)
        options = profile.get("options", {})
        yield dict(
            name=name,
            backend=profile.get("backend", options.get("type", plugin)),
            sized=any("{size_gib}" in value for value in options.values()),
        )


def capacity(driver, requested):
    item = next((v for v in storage_classes() if v["name"] == driver), None)
    if not item:
        raise PolicyError("Unknown storage class.")
    if not item["sized"]:
        if requested not in (None, ""):
            raise PolicyError("This storage class does not support a capacity request.")
        return {}
    if not re.fullmatch(r"[1-9][0-9]{0,5}", str(requested)):
        raise PolicyError("Specify the requested storage capacity in whole GiB.")
    return {"size_gib": int(requested)}


def provision(node, driver, size_gib=None):
    capacity(driver, size_gib)
    verify(node)
    # Only the operator may define driver options. Never accept them from a form.
    if driver not in settings.VOLUME_DRIVERS:
        raise PolicyError("Select an installed storage driver.")
    source = f"{settings.OBJECT_PREFIX}-volume-{uuid.uuid4().hex}"
    profile = settings.VOLUME_PROFILES.get(driver, {})
    plugin = profile.get("driver", driver)
    options = profile.get("options", {})
    if (
        plugin == "local"
        and options
        and (
            options.get("type") not in {"nfs", "nfs4"}
            or "{volume}" not in options.get("device", "")
        )
    ):
        raise PolicyError("NFS profiles require a separate export directory per volume.")
    flags = []
    for key, value in options.items():
        flags.extend(
            [
                "--opt",
                key + "=" + value.replace("{volume}", source).replace("{size_gib}", str(size_gib)),
            ]
        )
    docker(
        node,
        "volume",
        "create",
        "--driver",
        plugin,
        *flags,
        "--label",
        "bumblecd.volume=" + source,
        source,
    )
    return source


def verify_volume(node, name):
    verify(node)
    lookup = '{{or (index .Labels "bumblecd.volume") (index .Labels "waggle.volume")}}'
    label = docker(node, "volume", "inspect", "--format", lookup, name)
    if label.decode().strip() != name:
        raise PolicyError("Volume ownership could not be verified.")


def helper(node, name, *args, source=None, destination=None):
    verify_volume(node, name)
    mount = f"type=volume,source={name},target=/data,volume-nocopy"
    return docker(
        node,
        "run",
        "--rm",
        "--network",
        "none",
        "--read-only",
        "-i",
        "--mount",
        mount if source else mount + ",readonly",
        "alpine:3.22",
        *args,
        source=source,
        destination=destination,
    )


def archive_path(row):
    root = Path(settings.DATA_DIR) / "volume-archives"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root / (row.token.hex + ".tgz")


def digest(stream):
    stream.seek(0)
    result = hashlib.file_digest(stream, "sha256").hexdigest()
    stream.seek(0)
    return result


def archive(volume, connection=None):
    row = volume.archives.model(volume=volume)
    path = archive_path(row)
    with os.fdopen(
        os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600), "w+b"
    ) as stream:
        helper(
            volume.node, volume.source, "tar", "-czf", "-", "-C", "/data", ".", destination=stream
        )
        stream.flush()
        row.size = os.fstat(stream.fileno()).st_size
        row.checksum = digest(stream)
        row.save()
    if connection:
        row.storage_key = upload_file(connection, path, f"volumes/{volume.pk}/{path.name}")
        row.storage_connection = connection
        row.save(update_fields=["storage_key", "storage_connection"])
    return row


def clone(row, node, driver, size_gib=None):
    with TemporaryDirectory(dir=archive_path(row).parent) as tmp:
        path = archive_path(row)
        if not path.exists() and row.storage_connection_id:
            path = Path(tmp) / "snapshot.tgz"
            download_file(row.storage_connection, row.storage_key, path)
        with path.open("rb") as stream:
            if digest(stream) != row.checksum:
                raise PolicyError("Archive checksum mismatch.")
            name = provision(node, driver, size_gib)
            helper(node, name, "tar", "-xzf", "-", "-C", "/data", source=stream)
            return name


def unconfirmed_stop(app):
    last = app.deployments.order_by("-pk").first()
    return last and last.operation == "stop" and last.state != "submitted"


def failed_writer(app):
    """Even a failed first rollout can leave a task writing to its disk."""
    from .services import owned_service

    last = app.deployments.order_by("-pk").first()
    if last and last.state == "failed":
        live = owned_service(get_orchestrator(), app)
        return bool(live and (live.replicas_desired or live.replicas_running))
    return False


def offline(app):
    scope = lock_scope(app.scope_id)
    runtime = getattr(app, "runtime", None)
    if (
        (runtime and runtime.applied_id and not runtime.stopped)
        or (runtime and runtime.stopped and unconfirmed_stop(app))
        or (not runtime and app.deployments.filter(state="submitted").exists())
        or app.deployments.filter(state__in=ACTIVE_DEPLOYMENT_STATES).exists()
        or app.rollouts.filter(finished=False).exists()
        or app.job_runs.filter(finished_at=None).exists()
        or failed_writer(app)
    ):
        raise PolicyError("Stop the service and finish active operations first.")
    return scope


def measure(volume):
    volume.usage_bytes = (
        int(helper(volume.node, volume.source, "du", "-sk", "/data").split()[0]) * 1024
    )
    capacity_kib = (
        helper(volume.node, volume.source, "df", "-Pk", "/data").splitlines()[-1].split()[1]
    )
    volume.options = {
        **volume.options,
        "capacity_bytes": int(capacity_kib) * 1024,
        "measured_at": timezone.now().isoformat(),
    }


@huey.periodic_task(crontab(minute="17"))
def monitor_capacity():
    for volume in StorageVolume.objects.filter(state="available").iterator():
        if volume.options.get("monitor"):
            sample_capacity(volume.pk, volume.generation)


@huey.task()
def sample_capacity(pk, generation):
    # Read only. A concurrent move or manual operation supersedes this sample.
    volumes = StorageVolume.objects.filter(pk=pk, generation=generation, state="available")
    volume = volumes.first()
    if volume and volume.options.get("monitor"):
        measure(volume)
        volumes.filter(updated_at=volume.updated_at).update(
            options=volume.options, usage_bytes=volume.usage_bytes
        )


@huey.task()
def transfer(pk, action, generation, node, name, archive_id, size=None, destination=None):
    with operation_lock(f"storage-{pk}"):
        volume = StorageVolume.objects.get(pk=pk)
        if volume.generation != generation or volume.state != action:
            return
        try:
            if action == "create":
                volume.source = provision(
                    volume.node, volume.driver, volume.options.get("size_gib")
                )
            elif action == "measure":
                measure(volume)
            elif action == "restore":
                row = volume.archives.get(pk=archive_id)
                StorageVolume.objects.create(
                    name=name,
                    node=node,
                    driver=volume.driver,
                    options=capacity(volume.driver, volume.options.get("size_gib")),
                    source=clone(row, node, volume.driver, volume.options.get("size_gib")),
                )
            else:
                if action == "recover":
                    row = volume.archives.get(pk=archive_id)
                else:
                    row = (
                        archive(volume, BackupStorageConnection.objects.get(pk=destination))
                        if destination
                        else archive(volume)
                    )
                if action in ("migrate", "expand", "recover"):
                    requested = size if action == "expand" else volume.options.get("size_gib")
                    new_source = clone(row, node, volume.driver, requested)
                    with transaction.atomic():
                        previous = dict(
                            source=volume.source,
                            node=volume.node,
                            driver=volume.driver,
                            options=volume.options,
                            usage_bytes=volume.usage_bytes,
                        )
                        volume.source, volume.node = new_source, node
                        volume.generation += 1
                        volume.options = capacity(volume.driver, requested)
                        if previous["options"].pop("monitor", False):
                            volume.options["monitor"] = True
                        volume.usage_bytes = None
                        volume.save(
                            update_fields=["source", "node", "generation", "options", "usage_bytes"]
                        )
                        StorageVolume.objects.create(name=name, **previous)
            volume.state = "available"
            volume.save(update_fields=["source", "usage_bytes", "options", "state", "updated_at"])
        except Exception:
            StorageVolume.objects.filter(pk=pk).update(state="failed")
            raise


def enqueue(volume, action, node="", name="", archive_id=None, size=None, destination=None):
    try:
        transfer(volume.pk, action, volume.generation, node, name, archive_id, size, destination)
    except Exception:
        StorageVolume.objects.filter(pk=volume.pk, state=action).update(state="failed")


def valid_name(name):
    if (
        not re.fullmatch("[a-z0-9][a-z0-9-]{0,59}", name)
        or StorageVolume.objects.filter(name=name).exists()
    ):
        raise PolicyError("Choose a unique lowercase volume name.")


@transaction.atomic
def change(data):
    action = data["action"]
    name, node = data.get("name", ""), data.get("node", "")
    size = destination = None
    if action in ("create", "restore", "migrate", "expand", "recover"):
        valid_name(name)
        if not node or not any(
            n.id == node and n.is_ready for n in get_orchestrator().list_nodes()
        ):
            raise PolicyError("Select a ready node.")
    if action == "create":
        driver = data.get("driver", "local")
        if driver not in settings.VOLUME_DRIVERS:
            raise PolicyError("Unknown storage driver.")
        volume = StorageVolume.objects.create(
            name=name,
            node=node,
            driver=driver,
            options=capacity(driver, data.get("size_gib")),
            source="pending-" + uuid.uuid4().hex,
        )
    else:
        volume = get_object_or_404(StorageVolume.objects.select_for_update(), pk=data["id"])
        if volume.generation != data["generation"] or volume.state not in ("available", "failed"):
            raise PolicyError("Volume changed or busy. Refresh the page.")
        if volume.source.startswith("pending-"):
            if action != "retry":
                raise PolicyError("Retry provisioning first.")
            action = "create"
        if action == "retry":
            raise PolicyError("Repeat the failed operation instead.")
        if action in ("monitor", "unmonitor"):
            volume.options = {**volume.options, "monitor": action == "monitor"}
            volume.save(update_fields=["options", "updated_at"])
            return "Capacity monitoring updated."
        if action == "recover" and (
            not volume.service_id
            or (node != volume.node and volume.service.storage.exclude(pk=volume.pk).exists())
        ):
            raise PolicyError(
                "Recover an attached volume on a node compatible with all of its mounts."
            )
        if hasattr(volume, "stateful_member"):
            if action == "detach" or volume.stateful_member.group.state == "applying":
                raise PolicyError(
                    "Stateful replica storage must stay attached. Finish pending operations first."
                )
        if action == "expand":
            size = capacity(volume.driver, data.get("size_gib")).get("size_gib")
            if not size or size <= volume.options.get("size_gib", 0) or node != volume.node:
                raise PolicyError("Choose a larger capacity on the same storage node.")
        if action == "snapshot" and data.get("destination"):
            destination = get_object_or_404(BackupStorageConnection, pk=data["destination"]).pk
        if volume.service_id and action not in ("measure", "restore"):
            offline(volume.service)
    if action in ("attach", "detach"):
        if action == "attach":
            app = get_object_or_404(
                Application, pk=data["service"], template_key="", database_engine=""
            )
            scope = offline(app)
            target = data["target"]
            if (
                volume.service_id
                or hasattr(app, "stateful_member")
                or app.global_mode
                or app.replicas != 1
                or app.storage.exclude(node=volume.node).exists()
                or not path_valid(target)
                or app.storage.filter(target=target).exists()
                or any(m.get("target") == target for m in app.volumes)
            ):
                raise PolicyError(
                    "Select an unused path on a single-replica service on the same node."
                )
            volume.service, volume.target = app, target
        else:
            volume.service, volume.target = None, ""
        volume.generation += 1
        volume.save()
        if action == "attach":
            check_quota(scope)
        return "Attachment updated. Deploy the service to use the new configuration."
    if action == "migrate" and (
        node == volume.node
        or (volume.service_id and volume.service.storage.exclude(pk=volume.pk).exists())
    ):
        raise PolicyError("Choose another node and detach other volumes before moving.")
    if action in ("restore", "recover"):
        get_object_or_404(volume.archives, pk=data["archive"])
    if action not in ("create", "restore", "measure", "snapshot", "migrate", "expand", "recover"):
        raise PolicyError("Unknown volume operation.")
    volume.state = action
    volume.save()

    transaction.on_commit(
        lambda: enqueue(volume, action, node, name, data.get("archive"), size, destination)
    )
    return "Volume operation queued. Refresh to check progress."
