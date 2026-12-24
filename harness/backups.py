"""Backups of the local JSON stores (v0.20.0).

Belay keeps everything as JSON files in the per-OS data dir
(approvals, memory, schedules, MCP servers, escalations, sweep).
There was no backup: one bad write, one bad restore, one bad
binary could take the whole queue. Now a timestamped zip of the
stores lives in `backups/` under the data dir, the last 7 are
kept, and a restore never overwrites the current stores without
taking a safety backup first.

Design is boring on purpose: the backup format is a plain zip of
bare filenames (no directories, no .env, no secrets), the
timestamp is in the filename so a backup is identifiable without
opening it, and a backup never fails a run: the automatic hooks
use try_backup_now, which logs and continues on any error.
"""

from __future__ import annotations

import os
import re
import zipfile
from datetime import datetime

from .paths import data_dir

BACKUP_PREFIX = "belay-backup-"
BACKUP_SUFFIX = ".zip"
KEEP_BACKUPS = 7

_FILENAME_RE = re.compile(r"^belay-backup-(\d{8})-(\d{6})(\d{6})?\.zip$")


class BackupError(Exception):
    """A backup or restore that could not be done safely."""


def _backups_dir(directory: str) -> str:
    return os.path.join(directory, "backups")


def _store_files(directory: str) -> list[str]:
    """The JSON stores in the data dir, by name. Only top-level
    *.json files: the backups/ subdirectory is never included, and
    .env (which can hold secrets) is never backed up."""
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    return sorted(
        name
        for name in names
        if name.endswith((".json", ".jsonl"))
        and os.path.isfile(os.path.join(directory, name))
    )


def _backup_name(when: datetime | None = None) -> str:
    # Microseconds in the stamp: two backups in the same second
    # must never clobber each other (a restore takes a safety
    # backup of the very file it is about to read back).
    stamp = (when or datetime.now()).strftime("%Y%m%d-%H%M%S%f")
    return "%s%s%s" % (BACKUP_PREFIX, stamp, BACKUP_SUFFIX)


def _parse_timestamp(name: str) -> datetime | None:
    """The timestamp embedded in a backup filename, else None."""
    match = _FILENAME_RE.match(name)
    if not match:
        return None
    try:
        base = datetime.strptime(
            match.group(1) + match.group(2), "%Y%m%d%H%M%S"
        )
        micros = int(match.group(3)) if match.group(3) else 0
        return base.replace(microsecond=micros)
    except ValueError:
        return None


def _prune(directory: str, keep: int = KEEP_BACKUPS) -> list[str]:
    """Drop all but the newest `keep` backups. Returns the paths
    removed. A file that is not a Belay backup is never touched."""
    backups = list_backups(directory)
    removed = []
    for path, _timestamp, _size in backups[keep:]:
        try:
            os.unlink(path)
            removed.append(path)
        except OSError:
            pass
    return removed


def backup_now(data_dir_path: str | None = None) -> str | None:
    """Create a timestamped backup of the data dir's JSON stores.
    Returns the backup path, or None when there is nothing to back
    up (no stores on disk). Raises BackupError when the backup
    cannot be written. Callers that must never fail use
    try_backup_now instead."""
    directory = data_dir_path or data_dir()
    stores = _store_files(directory)
    if not stores:
        return None
    backups = _backups_dir(directory)
    os.makedirs(backups, exist_ok=True)
    path = os.path.join(backups, _backup_name())
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in stores:
                zf.write(os.path.join(directory, name), arcname=name)
    except OSError as exc:
        raise BackupError("Could not write backup %s: %s" % (path, exc)) from exc
    _prune(directory)
    return path


def try_backup_now(data_dir_path: str | None = None) -> str | None:
    """backup_now, but a backup must never fail a run: on any error
    the reason is printed and None is returned. The automatic hooks
    (staged update swap, demo clear) use this."""
    try:
        return backup_now(data_dir_path)
    except Exception as exc:  # noqa: BLE001 - any failure is non-fatal
        print("Backup failed (%s); continuing without one." % exc)
        return None


def list_backups(data_dir_path: str | None = None) -> list[tuple[str, datetime | None, int]]:
    """All backups in the data dir, newest first: (path, timestamp,
    size in bytes). The timestamp comes from the filename; a file
    that does not match the naming pattern is listed last with a
    None timestamp, never hidden."""
    directory = data_dir_path or data_dir()
    backups = _backups_dir(directory)
    try:
        names = os.listdir(backups)
    except OSError:
        return []
    entries = []
    for name in names:
        path = os.path.join(backups, name)
        if not os.path.isfile(path):
            continue
        entries.append(
            (_parse_timestamp(name), path, os.path.getsize(path))
        )
    dated = sorted(
        (item for item in entries if item[0] is not None),
        key=lambda item: item[0],
        reverse=True,
    )
    undated = [item for item in entries if item[0] is None]
    return [(path, stamp, size) for stamp, path, size in dated + undated]


def restore_backup(backup_path: str, data_dir_path: str | None = None) -> str | None:
    """Restore a backup into the data dir. Returns the path of the
    safety backup taken of the current stores first, or None when
    there were no current stores to protect. Refuses to overwrite
    when the current stores exist and the safety backup fails: a
    restore never destroys the only copy. Only top-level *.json
    members are restored; anything else in the zip (directories,
    absolute paths, .. entries) is ignored."""
    directory = data_dir_path or data_dir()
    if not os.path.isfile(backup_path):
        raise BackupError("No backup at %s." % backup_path)
    try:
        with zipfile.ZipFile(backup_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise BackupError(
                    "Backup %s is corrupt (bad member %s)." % (backup_path, bad)
                )
            members = [
                info
                for info in zf.infolist()
                if info.filename.endswith((".json", ".jsonl"))
                and "/" not in info.filename.rstrip("/")
                and not info.filename.startswith(("/", ".."))
                and not info.is_dir()
            ]
            if not members:
                raise BackupError(
                    "Backup %s holds no JSON stores." % backup_path
                )
    except zipfile.BadZipFile as exc:
        raise BackupError("Backup %s is not a zip file." % backup_path) from exc
    safety = None
    if _store_files(directory):
        try:
            safety = backup_now(directory)
        except BackupError:
            safety = None
        if safety is None:
            raise BackupError(
                "Refusing to restore: the current stores could not "
                "be backed up first, and the restore would destroy "
                "the only copy."
            )
    # Re-read the members from a fresh open: the safety backup just
    # taken could otherwise have replaced this file, and ZipInfo
    # objects from the first open would no longer match its bytes.
    with zipfile.ZipFile(backup_path, "r") as zf:
        members = [
            info
            for info in zf.infolist()
            if info.filename.endswith((".json", ".jsonl"))
            and "/" not in info.filename.rstrip("/")
            and not info.filename.startswith(("/", ".."))
            and not info.is_dir()
        ]
        for info in members:
            zf.extract(info, path=directory)
    return safety
