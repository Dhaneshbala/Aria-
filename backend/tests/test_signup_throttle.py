"""Persistent signup throttle: restart survival and release semantics."""

from __future__ import annotations

import json
import stat

from services import signup_throttle


def test_signup_throttle_persists_and_releases(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setenv("ARIA_DATA_DIR", str(data))
    signup_throttle.reset()

    retry, first = signup_throttle.claim("203.0.113.9", 1)
    assert retry == 0
    assert first

    # No reset between calls: this is the restart-survival contract.
    retry, second = signup_throttle.claim("203.0.113.9", 1)
    assert retry > 0
    assert second is None

    path = data / "signup_claims.json"
    raw = json.loads(path.read_text())
    assert len(raw["203.0.113.9"]) == 1
    assert stat.S_IMODE(path.stat().st_mode) == 0o600

    signup_throttle.release("203.0.113.9", first)
    retry, replacement = signup_throttle.claim("203.0.113.9", 1)
    assert retry == 0
    assert replacement


def test_signup_throttle_scopes_by_ip_and_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_DATA_DIR", str(tmp_path / "data"))
    signup_throttle.reset()

    retry, _ = signup_throttle.claim("198.51.100.1", 0)
    assert retry == 0
    assert not (tmp_path / "data" / "signup_claims.json").exists()

    assert signup_throttle.claim("198.51.100.1", 1)[0] == 0
    assert signup_throttle.claim("198.51.100.1", 1)[0] > 0
    assert signup_throttle.claim("198.51.100.2", 1)[0] == 0


def test_corrupt_throttle_file_fails_open(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    (data / "signup_claims.json").write_text("{not json")
    monkeypatch.setenv("ARIA_DATA_DIR", str(data))

    retry, token = signup_throttle.claim("203.0.113.10", 1)

    assert retry == 0
    assert token
