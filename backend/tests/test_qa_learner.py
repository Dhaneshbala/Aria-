"""Tests for the isolated learner session launcher (no browser/backend boot)."""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "qa_learner.py"
spec = importlib.util.spec_from_file_location("aria_qa_learner", SCRIPT)
assert spec is not None and spec.loader is not None
learner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = learner
spec.loader.exec_module(learner)


def test_free_port_is_loopback_and_in_range() -> None:
    port = learner._free_port()
    assert 0 < port < 65_536


def test_summary_surfaces_metrics_and_failures() -> None:
    result = {
        "ok": False,
        "steps": [{"name": "study with ARIA", "ok": True}],
        "metrics": {"quiz_answered": 3, "flashcards_reviewed": 5},
        "error": "quiz did not render",
        "screenshots": ["/tmp/learner/chat.png"],
    }
    text = learner._summary(result, "")
    assert "Learner result: FAIL" in text
    assert "quiz_answered" in text
    assert "quiz did not render" in text
    assert "chat.png" in text


def test_credentials_are_private_and_do_not_appear_in_summary(
    tmp_path: Path, monkeypatch
) -> None:
    credentials = tmp_path / "credentials.json"
    marker = tmp_path / "account.json"
    monkeypatch.setattr(learner, "QA_HOME", tmp_path)
    monkeypatch.setattr(learner, "CREDENTIALS", credentials)
    monkeypatch.setattr(learner, "ACCOUNT_MARKER", marker)

    email, password, first_run = learner._load_credentials()
    assert first_run is True
    assert email == "aria.qa.learner@example.com"
    assert len(password) >= 10
    assert credentials.is_file()
    assert stat.S_IMODE(credentials.stat().st_mode) == 0o600

    payload = json.loads(credentials.read_text(encoding="utf-8"))
    assert payload["password"] == password
    result = {"ok": True, "steps": [], "metrics": {}}
    assert password not in learner._summary(result, "")

    learner._mark_account(email)
    assert marker.is_file()
    assert stat.S_IMODE(marker.stat().st_mode) == 0o600
    assert password not in marker.read_text(encoding="utf-8")
