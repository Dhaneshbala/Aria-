"""Offline online-instance backups: snapshot, privacy, retention."""

from __future__ import annotations

import sqlite3
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from services.online_backup import create_backup


def _seed_data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "online-data"
    (data / "users" / "student").mkdir(parents=True)
    (data / "users" / "student" / "profile.json").write_text('{"grade": 10}\n')
    with sqlite3.connect(data / "app.db") as conn:
        conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
        conn.execute("INSERT INTO users (username) VALUES ('student')")
    return data


def test_backup_snapshots_database_and_private_files(tmp_path):
    data = _seed_data_dir(tmp_path)
    out = tmp_path / "backups"

    result = create_backup(
        data,
        out,
        keep=2,
        now=datetime(2026, 12, 14, 12, 0, tzinfo=UTC),
    )
    archive = Path(result["archive"])
    sidecar = archive.with_name(archive.name + ".sha256")

    assert archive.is_file()
    assert sidecar.is_file()
    assert result["files"] >= 3
    assert archive.stat().st_mode & 0o777 == 0o600
    assert sidecar.stat().st_mode & 0o777 == 0o600
    assert result["sha256"] in sidecar.read_text()

    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
        assert "manifest.json" in names
        assert "app.db" in names
        assert "users/student/profile.json" in names
        snapshot = tar.extractfile("app.db")
        assert snapshot is not None
        snapshot_path = tmp_path / "snapshot.db"
        snapshot_path.write_bytes(snapshot.read())
    with sqlite3.connect(snapshot_path) as conn:
        assert conn.execute("SELECT username FROM users").fetchone() == ("student",)


def test_backup_retention_keeps_newest_archives(tmp_path):
    data = _seed_data_dir(tmp_path)
    out = tmp_path / "backups"

    for hour in range(3):
        create_backup(
            data,
            out,
            keep=2,
            now=datetime(2026, 12, 14, hour, 0, tzinfo=UTC),
        )

    assert len(list(out.glob("aria-online-*.tar.gz"))) == 2
    assert len(list(out.glob("aria-online-*.tar.gz.sha256"))) == 2


def test_backup_refuses_output_inside_data_dir(tmp_path):
    data = _seed_data_dir(tmp_path)
    with pytest.raises(ValueError, match="outside"):
        create_backup(data, data / "backups")
