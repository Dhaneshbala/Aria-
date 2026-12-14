"""Offline backups for the separate online instance.

The public backend must not expose ``/api/backup``: that surface lists,
downloads and restores archives, and the legacy endpoint also touches
backend-local files. Online operators instead run ``bin/aria-online backup``
on the Mac. This module snapshots ``app.db`` with SQLite's online backup API
(so a running backend is safe) and archives the rest of the data directory
with private permissions and a SHA-256 sidecar.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MANIFEST_NAME = "manifest.json"
ARCHIVE_PREFIX = "aria-online-"
ARCHIVE_SUFFIX = ".tar.gz"
HASH_SUFFIX = ".sha256"
DB_NAME = "app.db"
DB_SIDECARS = frozenset({DB_NAME, f"{DB_NAME}-wal", f"{DB_NAME}-shm"})


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sqlite_snapshot(source: Path, destination: Path) -> None:
    """Consistent copy even while the online backend is writing."""
    src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=30)
    try:
        dst = sqlite3.connect(destination)
        try:
            with dst:
                src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    destination.chmod(0o600)


def _safe_add(tar: tarfile.TarFile, path: Path, arcname: str) -> None:
    """Add one file/dir, stripping ownership and forcing private modes."""
    if not path.exists() or path.is_symlink():
        return

    def _filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        parts = Path(info.name).parts
        if info.name.startswith("/") or ".." in parts:
            return None
        info.uid = os.getuid()
        info.gid = os.getgid()
        info.uname = ""
        info.gname = ""
        info.mode = 0o600 if info.isfile() else 0o700
        return info

    tar.add(path, arcname=arcname, recursive=True, filter=_filter)


def _retention(backup_dir: Path, keep: int) -> None:
    archives = sorted(
        backup_dir.glob(f"{ARCHIVE_PREFIX}*{ARCHIVE_SUFFIX}"),
        key=lambda item: item.name,
        reverse=True,
    )
    for old in archives[max(1, keep) :]:
        try:
            old.unlink()
        except OSError:
            pass
        sidecar = old.with_name(old.name + HASH_SUFFIX)
        try:
            sidecar.unlink()
        except OSError:
            pass


def create_backup(
    data_dir: str | Path,
    backup_dir: str | Path,
    *,
    keep: int = 10,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Create a private online backup and return its verified metadata."""
    source = Path(data_dir).expanduser().resolve()
    target = Path(backup_dir).expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError(f"online data dir not found: {source}")
    if target == source or source in target.parents:
        raise ValueError("backup dir must be outside the online data dir")
    _private_dir(target)

    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    archive = target / f"{ARCHIVE_PREFIX}{stamp}{ARCHIVE_SUFFIX}"
    counter = 2
    while archive.exists():
        archive = target / f"{ARCHIVE_PREFIX}{stamp}-{counter}{ARCHIVE_SUFFIX}"
        counter += 1

    db_path = source / DB_NAME
    if not db_path.is_file():
        raise FileNotFoundError(f"online database not found: {db_path}")

    file_count = 0
    with tempfile.TemporaryDirectory(prefix=".aria-online-backup-", dir=target) as tmp:
        stage = Path(tmp)
        snapshot = stage / DB_NAME
        _sqlite_snapshot(db_path, snapshot)

        manifest = {
            "app": "aria",
            "kind": "online-backup",
            "created_at": (now or datetime.now(UTC)).astimezone(UTC).isoformat(),
            "source": str(source),
            "database": DB_NAME,
            "format": 1,
        }
        manifest_path = stage / MANIFEST_NAME
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
        manifest_path.chmod(0o600)

        try:
            with tarfile.open(archive, "w:gz", format=tarfile.PAX_FORMAT) as tar:
                tar.add(manifest_path, arcname=MANIFEST_NAME)
                tar.add(snapshot, arcname=DB_NAME)
                for child in sorted(source.iterdir(), key=lambda item: item.name):
                    if child.name in DB_SIDECARS or child.name == MANIFEST_NAME:
                        continue
                    _safe_add(tar, child, child.name)
                    if child.is_file():
                        file_count += 1
                    elif child.is_dir():
                        file_count += sum(
                            1 for item in child.rglob("*") if item.is_file()
                        )
        except Exception:
            archive.unlink(missing_ok=True)
            raise

    archive.chmod(0o600)
    digest = _sha256(archive)
    sidecar = archive.with_name(archive.name + HASH_SUFFIX)
    sidecar.write_text(f"{digest}  {archive.name}\n")
    sidecar.chmod(0o600)
    _retention(target, keep)

    return {
        "archive": str(archive),
        "sha256": digest,
        "bytes": archive.stat().st_size,
        "files": file_count + 2,  # manifest + database snapshot
        "created_at": stamp,
    }
