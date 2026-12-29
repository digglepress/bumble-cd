"""Portable, offline recovery material. Never deploy or overwrite a running service."""

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.core import serializers
from django.core.management.base import BaseCommand, CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone

from apps.core import audit, crypto
from apps.core.backup_storage import download_file
from apps.core.backups import copy_database, dump_database, restore_drill
from apps.core.fields import EncryptedJSONField
from apps.deployments import database_backups, recovery, storage
from apps.deployments.models import (
    Application,
    Environment,
    Project,
    ServiceJob,
    SettingVersion,
    SharedSetting,
    StorageVolume,
    SwarmNetwork,
    TrafficSettings,
)


def project_fixture(objects):
    # Django's TextField serializer stringifies encrypted JSON. Preserve its original type.
    records = serializers.serialize("python", objects)
    for record, obj in zip(records, objects, strict=True):
        fields = record["fields"]
        for field in obj._meta.fields:
            if isinstance(field, EncryptedJSONField):
                fields[field.name] = getattr(obj, field.name)
        if isinstance(obj, Application):
            fields.update(connection=None, build_registry=None, backup_storage=None, database_webhook_digest="",
                          assigned_members=[], submodule_connections=[], tags=[])
        elif isinstance(obj, ServiceJob):
            fields.update(enabled=False, author=None)
        elif isinstance(obj, TrafficSettings):
            fields.update(secrets=[], status="")
        elif isinstance(obj, SwarmNetwork):
            fields.update(docker_id="")
        elif isinstance(obj, StorageVolume):
            fields.update(state="available")
        elif obj._meta.model_name in {"volumearchive", "databasebackuprun"}:
            fields.update(storage_connection=None, storage_key="")
    return crypto.encrypt(json.dumps(records, cls=DjangoJSONEncoder))


def copy_archive(root, row, path):
    dest = root / path.parent.name / path.name
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    if row.storage_key:
        if not row.storage_connection_id:
            raise CommandError("Restore the missing storage connection first.")
        download_file(row.storage_connection, row.storage_key, dest)
    else:
        with path.open("rb") as source, dest.open("xb") as stream:
            shutil.copyfileobj(source, stream)
    dest.chmod(0o600)
    verify(dest, row.size, row.checksum)
    return (dest.relative_to(root).as_posix(), row.size, row.checksum, row.created_at.isoformat())


def verify(path, size, checksum):
    if not size or path.is_symlink() or path.stat().st_size != size:
        raise CommandError("Unexpected archive size or path.")
    with path.open("rb") as stream:
        if storage.digest(stream) != checksum:
            raise CommandError("Archive checksum mismatch.")


def collect(root, project):
    root.mkdir(mode=0o700, exist_ok=False)
    rows = []
    if project:
        scopes = Environment.objects.filter(project=project)
        apps = Application.objects.filter(scope__project=project)
        objects = [project, *scopes, *SwarmNetwork.objects.filter(owner__in=scopes), *apps]
        shared = SharedSetting.objects.filter(bindings__service__in=apps).distinct()
        objects.extend(shared)
        for setting in shared:
            latest = SettingVersion.objects.filter(setting=setting).order_by("-pk").first()
            if latest:
                objects.append(latest)
        objects.extend(TrafficSettings.objects.filter(application__in=apps))
        objects.extend(ServiceJob.objects.filter(application__in=apps))
        if apps.filter(stateful_member__isnull=False).exists():
            raise CommandError("Use an installation bundle to preserve Stateful replica groups.")
        for app in apps:
            objects.extend(app.domains.all())
            objects.extend(app.bindings.all())
        objects.extend(StorageVolume.objects.filter(service__in=apps))
    else:
        apps = Application.objects.all()
        path = root / "control-plane.dump"
        dump_database(path)
        restore_drill(path)
        with path.open("rb") as stream:
            rows.append((path.name, path.stat().st_size, storage.digest(stream), timezone.now().isoformat()))
        config = None
    for app in apps.exclude(database_engine=""):
        backup = recovery.backups().filter(application=app, database_name="").order_by("-pk").first()
        if not backup:
            raise CommandError(f"Service #{app.pk} needs a full instance backup.")
        rows.append(copy_archive(root, backup, database_backups.archive_path(backup)))
        if project:
            objects.append(backup)
    volumes = StorageVolume.objects.all()
    if project:
        volumes = volumes.filter(service__in=apps)
    for volume in volumes:
        archive = volume.archives.exclude(checksum="").order_by("-pk").first()
        if not archive:
            raise CommandError(f"Volume #{volume.pk} needs a snapshot.")
        rows.append(copy_archive(root, archive, storage.archive_path(archive)))
        if project:
            objects.append(archive)
    if project:
        config = project_fixture(objects)
    payload = dict(version=1, project=project.pk if project else None, config=config, files=rows)
    # Only publish the authenticated inventory after every selected archive passed.
    (root / "inventory.enc").write_text(crypto.encrypt(json.dumps(payload)), encoding="ascii")
    audit.record(None, "recovery.export", detail={"project": payload["project"], "files": len(rows)})
    return rows


def inventory_for(root):
    inventory = json.loads(crypto.decrypt((root / "inventory.enc").read_text(encoding="ascii")))
    if inventory["version"] != 1:
        raise CommandError("Unknown recovery bundle version.")
    for name, size, checksum, _ in inventory["files"]:
        path = root / name
        if (not re.fullmatch(r"(?:control-plane\.dump|volume-archives/[a-f0-9]{32}\.tgz|database-backups/\d+-\d+\.dump)", name)
                or path.parent.is_symlink()):
            raise CommandError("Invalid recovery path.")
        verify(path, size, checksum)
        if name == "control-plane.dump":
            restore_drill(path)
    return inventory


def inspect(root):
    return inventory_for(root)["files"]


def reconstruct(root, destination, remap=None):
    """Assemble offline. Publish the SQLite database last, never replace an existing directory."""
    inventory = inventory_for(root)
    rows = inventory["files"]
    destination.mkdir(mode=0o700, exist_ok=False)
    with TemporaryDirectory(dir=destination) as tmp:
        base = Path(tmp)
        db = base / "bumblecd.sqlite3"
        if inventory["project"]:
            # Migrations and fixture loading must never touch the active installation.
            env = dict(os.environ, DJANGO_SETTINGS_MODULE="config.settings.dev", BUMBLECD_DATA_DIR=str(base.resolve()),
                       BUMBLECD_DATABASE_URL="", BUMBLECD_HA="0", BUMBLECD_REDIS_URL="",
                       BUMBLECD_SECRET_KEY=settings.SECRET_KEY, BUMBLECD_SECRET_KEYS=",".join(settings.SECRET_KEYS),
                       PYTHONIOENCODING="utf-8")
            fixture = crypto.decrypt(inventory["config"]).encode()
            for args, data in [(["migrate", "--noinput"], b""), (["loaddata", "--format=json", "-"], fixture)]:
                subprocess.run([sys.executable, str(settings.BASE_DIR / "manage.py"), *args], env=env,
                               input=data, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               check=True, timeout=600)
        else:
            source = root / "control-plane.dump"
            if not any(name == source.name for name, *_ in rows):
                raise CommandError("Missing control-plane backup.")
            with source.open("rb") as stream:
                if stream.read(16) != b"SQLite format 3\0":
                    raise CommandError("Use pg_restore into an isolated PostgreSQL database.")
            copy_database(source, db, restore=True)
        db.chmod(0o600)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("UPDATE deployments_serviceruntime SET policy='paused'")
            conn.execute("UPDATE deployments_fleet SET automatic=0")
            conn.execute("UPDATE deployments_servicejob SET enabled=0")
            conn.execute("UPDATE deployments_databasebackupschedule SET enabled=0")
            conn.execute("DELETE FROM django_session")
            if remap is not None:
                remap_cluster(conn, remap)
            for name, size, checksum, _ in rows:
                if name == "control-plane.dump":
                    continue
                target = destination / name
                target.parent.mkdir(mode=0o700, exist_ok=True)
                with (root / name).open("rb") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                target.chmod(0o600)
                verify(target, size, checksum)
                if name.startswith("database-backups/"):
                    app, pk = target.stem.split("-")
                    changed = conn.execute(
                        "UPDATE deployments_databasebackuprun SET storage_key='', storage_connection_id=NULL "
                        "WHERE application_id=? AND id=? AND size=? AND checksum=?", (app, pk, size, checksum))
                else:
                    changed = conn.execute(
                        "UPDATE deployments_volumearchive SET storage_key='', storage_connection_id=NULL "
                        "WHERE token=? AND size=? AND checksum=?", (target.stem, size, checksum))
                if changed.rowcount != 1:
                    raise CommandError("Archive does not match the restored catalog. Export again.")
            if conn.execute("PRAGMA foreign_key_check").fetchone() or conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise CommandError("Restored catalog failed integrity checks.")
        os.link(db, destination / db.name)
    return rows


def remap_cluster(conn, mapping):
    """Map all placements simultaneously. Never import the old cluster's node credentials."""
    if (not isinstance(mapping, dict) or len(set(mapping.values())) != len(mapping)
            or not all(re.fullmatch("[a-z0-9]{25}", node) for node in [*mapping, *mapping.values()])):
        raise CommandError("Supply a one-to-one mapping of old to new Swarm node IDs.")
    conn.execute("CREATE TEMP TABLE node_map(old TEXT PRIMARY KEY, new TEXT UNIQUE)")
    conn.executemany("INSERT INTO node_map VALUES (?,?)", mapping.items())
    for table, column in (("deployments_application", "database_node_id"), ("deployments_storagevolume", "node")):
        if conn.execute(f"SELECT 1 FROM {table} WHERE {column} != '' AND {column} NOT IN (SELECT old FROM node_map)").fetchone():
            raise CommandError("Map every pinned database and volume node before reconstruction.")
        conn.execute(f"UPDATE {table} SET {column}=(SELECT new FROM node_map WHERE old={column}) WHERE {column} != ''")
    conn.execute("UPDATE deployments_swarmnetwork SET docker_id=''")
    conn.execute("DELETE FROM deployments_terminalaccess")
    conn.execute("UPDATE servers_server SET swarm_node_id='', cluster_id='', ssh_key_id=NULL, is_local=0")


def receive(stream, directory, mapping):
    """Receive a transfer on the replacement server. Only authenticated inventory paths are read."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        header = stream.readline(16 * 1024 * 1024)
        if not header.endswith(b"\n"):
            raise CommandError("Invalid recovery inventory.")
        (root / "inventory.enc").write_bytes(header.strip())
        inventory = json.loads(crypto.decrypt(header.strip().decode("ascii")))
        for name, size, *_ in inventory["files"]:
            if not re.fullmatch(r"(?:control-plane\.dump|volume-archives/[a-f0-9]{32}\.tgz|database-backups/\d+-\d+\.dump)", name):
                raise CommandError("Invalid transfer path.")
            path = root / name
            path.parent.mkdir(exist_ok=True)
            with path.open("xb") as out:
                while size > 0:
                    chunk = stream.read(min(size, 1024 * 1024))
                    if not chunk:
                        raise CommandError("Incomplete transfer.")
                    out.write(chunk)
                    size -= len(chunk)
        return reconstruct(root, directory, mapping)


class Command(BaseCommand):
    help = "Write or verify an offline recovery bundle on a private encrypted filesystem."

    def add_arguments(self, parser):
        parser.add_argument("directory", type=Path)
        action = parser.add_mutually_exclusive_group(required=True)
        action.add_argument("--project", type=int)
        action.add_argument("--installation", action="store_true")
        action.add_argument("--verify", action="store_true")
        action.add_argument("--send", action="store_true")
        action.add_argument("--receive", action="store_true")
        parser.add_argument("--node-map", type=Path)
        action.add_argument("--reconstruct", type=Path, metavar="NEW_DIRECTORY")

    def handle(self, directory, project, verify, **options):
        try:
            mapping = json.loads(options["node_map"].read_text()) if options.get("node_map") else None
            if options.get("send"):
                if sys.stdout.isatty():
                    raise CommandError("Pipe the transfer over a secure connection.")
                rows = inspect(directory)
                sys.stdout.buffer.write((directory / "inventory.enc").read_bytes() + b"\n")
                for name, *_ in rows:
                    with (directory / name).open("rb") as archive:
                        shutil.copyfileobj(archive, sys.stdout.buffer)
                return
            if options.get("receive"):
                if mapping is None:
                    raise CommandError("Provide --node-map on the receiving server.")
                rows = receive(sys.stdin.buffer, directory, mapping)
            elif options.get("reconstruct"):
                rows = reconstruct(directory, options["reconstruct"], mapping)
            elif verify:
                rows = inspect(directory)
            else:
                scope = Project.objects.get(pk=project) if project is not None else None
                rows = collect(directory, scope)
        except CommandError:
            raise
        except Exception as exc:
            raise CommandError("Recovery bundle unavailable. Check archives, permissions and the installation key.") from exc
        return json.dumps([{"file": name, "bytes": size, "created": created}
                           for name, size, _, created in rows], indent=2)
