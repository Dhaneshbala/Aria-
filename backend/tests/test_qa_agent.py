"""Tests for the scheduled ARIA QA supervisor."""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "qa_agent.py"
spec = importlib.util.spec_from_file_location("aria_qa_agent", SCRIPT)
assert spec is not None and spec.loader is not None
qa = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = qa
spec.loader.exec_module(qa)


def test_trim_removes_nul_and_caps_output() -> None:
    assert qa._trim("ok\x00") == "ok"
    trimmed = qa._trim("x" * 20, limit=10)
    assert trimmed.startswith("x" * 10)
    assert "truncated" in trimmed


def test_run_check_reports_success_and_failure() -> None:
    ok = qa.run_check("ok", ["/bin/sh", "-c", "printf hello"])
    assert ok.ok is True
    assert ok.detail == "hello"
    assert ok.category == "code"

    failed = qa.run_check("fail", ["/bin/sh", "-c", "printf nope >&2; exit 7"])
    assert failed.ok is False
    assert "nope" in failed.detail


def test_report_is_green_when_all_checks_pass() -> None:
    started = datetime(2026, 1, 1, tzinfo=UTC)
    checks = [qa.Check("unit", True, "all good", 1.25)]
    status, report = qa._report_text(
        run_no=7,
        started=started,
        finished=started,
        checks=checks,
        dirty=False,
        fixer=None,
    )
    assert status == "GREEN"
    assert "**GREEN**" in report
    assert "No isolated fix was attempted." in report
    assert "never merged, pushed, or deployed" in report


def test_report_includes_learner_session_even_when_green() -> None:
    started = datetime(2026, 1, 1, tzinfo=UTC)
    checks = [
        qa.Check(
            "learner app simulation",
            True,
            'Learner result: PASS\nMetrics: {"quiz_answered": 3}',
            12.0,
            category="product",
        )
    ]
    status, report = qa._report_text(
        run_no=9,
        started=started,
        finished=started,
        checks=checks,
        dirty=False,
        fixer=None,
    )
    assert status == "GREEN"
    assert "## Learner session" in report
    assert "quiz_answered" in report


def test_report_includes_failure_and_fixer_branch() -> None:
    started = datetime(2026, 1, 1, tzinfo=UTC)
    checks = [
        qa.Check("unit", True, "ok", 1.0),
        qa.Check("broken test", False, "AssertionError: boom", 2.0),
    ]
    status, report = qa._report_text(
        run_no=8,
        started=started,
        finished=started,
        checks=checks,
        dirty=False,
        fixer={
            "status": "ok",
            "branch": "qa/auto-test",
            "worktree": "/tmp/aria-qa-test",
            "summary": "fixed it",
        },
    )
    assert status == "RED"
    assert "AssertionError: boom" in report
    assert "qa/auto-test" in report
    assert "fixed it" in report


def test_private_files_are_mode_600(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "report.md"
    qa._write_private(target, "safe")
    assert target.read_text(encoding="utf-8") == "safe"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_health_check_expands_home_in_expected_data_dir(
    monkeypatch,
) -> None:
    expected = str(Path.home() / ".aria_data_online")

    class FakeResponse:
        status = 200

        def read(self, _limit: int) -> bytes:
            return json.dumps({"status": "ok", "data_dir": expected}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        qa.urllib.request,
        "urlopen",
        lambda _request, timeout: FakeResponse(),
    )
    check = qa._http_health(
        "health",
        "http://example.invalid/api/health",
        "$HOME/.aria_data_online",
    )
    assert check.ok is True
    assert expected in check.detail
