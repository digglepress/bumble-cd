"""Verify saved archives outside the web process, without restoring or overwriting data."""

from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.core.backup_storage import BackupStorageError, download_file
from apps.core.models import ControlPlaneBackupSchedule
from config.huey import huey

from . import database_backups, storage
from .models import ArchiveCheck, DatabaseBackupRun, VolumeArchive
from .scheduling import PolicyError


def backups():
    return DatabaseBackupRun.objects.filter(state="ready", source=None).exclude(checksum="")


def dashboard():
    entries = []
    for kind, records in (
        ("database", backups().select_related("application")),
        ("volume", VolumeArchive.objects.select_related("volume").exclude(checksum="")),
    ):
        for row in records.select_related("archivecheck").order_by("-id")[:50]:
            check = getattr(row, "archivecheck", None)
            entries.append(dict(
                kind=kind, id=row.pk, name=row.application.slug if kind == "database" else row.volume.name,
                size=row.size, created=row.created_at, remote=bool(row.storage_key),
                status=check.state if check else "unchecked", message=check.message if check else "",
                checked=check.updated_at if check else None,
            ))
    schedule = ControlPlaneBackupSchedule.objects.values(
        "next_run", "last_success_at", "last_drill", "last_error"
    ).first()
    if schedule:
        last = schedule["last_success_at"]
        schedule["rpo_hours"] = settings.RECOVERY_POINT_HOURS
        schedule["overdue"] = not last or last < timezone.now() - timedelta(hours=settings.RECOVERY_POINT_HOURS)
        schedule["target_seconds"] = settings.RECOVERY_TIME_SECONDS
        schedule["last_drill"] = schedule["last_drill"] or None
    return dict(archives=sorted(entries, key=lambda row: row["created"], reverse=True), schedule=schedule)


def verify(row, local):
    with TemporaryDirectory() as directory:
        if row.storage_key:
            if not row.storage_connection_id:
                raise PolicyError("Archive destination unavailable.")
            path = Path(directory) / "archive"
            download_file(row.storage_connection, row.storage_key, path)
        else:
            path = local
        with path.open("rb") as stream:
            if not row.size or path.stat().st_size != row.size or storage.digest(stream) != row.checksum:
                raise PolicyError("Archive size or checksum mismatch.")


@huey.task()
def verify_archive(pk, generation):
    rows = ArchiveCheck.objects.filter(pk=pk, generation=generation)
    if not rows.filter(state="queued").update(state="running", updated_at=timezone.now()):
        return
    check = rows.select_related("volume", "database").first()
    if not check:
        return
    try:
        if check.volume_id:
            verify(check.volume, storage.archive_path(check.volume))
        else:
            verify(check.database, database_backups.archive_path(check.database))
        state, message = "verified", "Size and SHA-256 match."
    except PolicyError as exc:
        state, message = "failed", str(exc)
    except (OSError, BackupStorageError):
        state, message = "failed", "Cannot read the archive. Check storage and access."
    rows.update(state=state, message=message, updated_at=timezone.now())


def enqueue(pk, generation):
    try:
        verify_archive(pk, generation)
    except Exception:
        ArchiveCheck.objects.filter(pk=pk, generation=generation, state="queued").update(
            state="failed", message="Worker unavailable.", updated_at=timezone.now(),
        )


@transaction.atomic
def request_check(kind, pk):
    if kind not in ("database", "volume"):
        raise PolicyError("Select an archive.")
    row = get_object_or_404(backups() if kind == "database" else VolumeArchive, pk=pk)
    check, created = ArchiveCheck.objects.select_for_update().get_or_create(**{kind: row})
    if not created and check.state in ("queued", "running") and check.updated_at > timezone.now() - timedelta(hours=1):
        raise PolicyError("Verification is already running.")
    check.state, check.message = "queued", ""
    check.generation += 1
    check.save()
    transaction.on_commit(lambda: enqueue(check.pk, check.generation))
    return "Archive verification queued."
