#!/usr/bin/env python3
"""Run one ARIA quality-assurance cycle.

This is a regression/training loop over the real repository: health checks,
backend tests, frontend tests, lint, a real student session through the built
UI, and periodic full-suite/build checks. When a code check fails it can ask
OpenCode to fix the failure in an isolated git worktree, but it never merges,
pushes, or deploys that branch.

Runs are serialized with a lock so a slow full-suite run cannot overlap the
next 30-minute launchd invocation.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

# cspell:ignore autofix worktree worktrees opencode NGROK

logger = logging.getLogger("aria.qa")

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
PYTHON = ROOT / ".venv/bin/python"
if not PYTHON.exists():
    PYTHON = Path(sys.executable)
NPM = shutil.which("npm") or "/usr/local/bin/npm"
OPENCODE = shutil.which("opencode") or "/opt/homebrew/bin/opencode"
STATE_DIR = Path(
    os.environ.get("ARIA_QA_HOME", Path.home() / ".aria_qa")
).expanduser()
REPORTS_DIR = STATE_DIR / "reports"
WORKTREES_DIR = STATE_DIR / "worktrees"
LOCK_FILE = STATE_DIR / "run.lock"
LOG_FILE = STATE_DIR / "qa.log"
STATE_FILE = STATE_DIR / "state.json"
LATEST_REPORT = REPORTS_DIR / "latest.md"
FULL_EVERY = max(1, int(os.environ.get("ARIA_QA_FULL_EVERY", "4")))
DEFAULT_MODEL = os.environ.get(
    "ARIA_QA_MODEL", "opencode/deepseek-v4.1-flash-free"
)
FOCUSED_TESTS = [
    "tests/test_agent_tasks.py",
    "tests/test_cli.py",
    "tests/test_cli_auth.py",
    "tests/test_computer_use_router.py",
    "tests/test_computer_use_service.py",
    "tests/test_online_auth.py",
    "tests/test_online_backup.py",
    "tests/test_online_guard.py",
    "tests/test_online_chat_limits.py",
    "tests/test_online_quota.py",
    "tests/test_qa_agent.py",
    "tests/test_qa_learner.py",
    "tests/test_quiz_stream.py",
    "tests/test_signup_throttle.py",
    "tests/test_serve_ui.py",
    "tests/test_aria_window.py",
    "tests/test_accounts_rbac.py",
    "tests/test_stage3_hardening.py",
    "tests/test_token_gate.py",
]


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    duration: float
    fixable: bool = True
    category: str = "code"


def _now() -> datetime:
    """Use the Mac's local timezone in reports and filenames."""

    return datetime.now().astimezone()


def _runtime_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault(
        "PATH",
        "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
    )
    env.setdefault("HOME", str(Path.home()))
    env["CI"] = "1"
    env["NO_COLOR"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _trim(text: str, limit: int = 12_000) -> str:
    text = (text or "").replace("\x00", "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... [{len(text) - limit} bytes truncated]"


def run_check(
    name: str,
    command: list[str],
    *,
    cwd: Path = ROOT,
    timeout: int = 600,
    fixable: bool = True,
    category: str = "code",
) -> Check:
    started = time.monotonic()
    logger.info("check: %s", name)
    try:
        proc = subprocess.run(
            command,
            cwd=str(cwd),
            env=_runtime_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        output = _trim(proc.stdout or "")
        ok = proc.returncode == 0
    except subprocess.TimeoutExpired as exc:
        output = _trim(
            f"Timed out after {timeout}s\n{exc.stdout or ''}\n{exc.stderr or ''}"
        )
        ok = False
    except FileNotFoundError as exc:
        output = f"Command not found: {exc}"
        ok = False
    except Exception as exc:  # pragma: no cover - defensive supervisor path
        output = f"Check crashed: {exc}"
        ok = False
    duration = time.monotonic() - started
    if ok:
        logger.info("pass: %s (%.1fs)", name, duration)
    else:
        logger.warning("FAIL: %s (%.1fs)", name, duration)
        logger.warning("%s", output[-2_000:])
    return Check(name, ok, output, duration, fixable, category)


def _read_online_env() -> dict[str, str]:
    path = Path.home() / ".aria_online.env"
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    try:
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    except OSError:
        return {}
    return values


def _http_health(name: str, url: str, expected_data_dir: str | None) -> Check:
    started = time.monotonic()
    logger.info("check: %s", name)
    try:
        req = urllib.request.Request(
            url,
            headers={"ngrok-skip-browser-warning": "true"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=20) as response:
            body = response.read(8_000).decode("utf-8", "replace")
            status = response.status
        payload: dict[str, Any] = json.loads(body)
        ok = status == 200 and payload.get("status") == "ok"
        detail = json.dumps(payload, indent=2)[:4_000]
        if ok and expected_data_dir:
            actual = str(payload.get("data_dir") or "")
            expected = Path(
                os.path.expandvars(os.path.expanduser(expected_data_dir))
            ).resolve()
            if Path(actual).expanduser().resolve() != expected:
                ok = False
                detail += (
                    f"\nExpected data_dir={expected_data_dir}, got {actual}"
                )
    except Exception as exc:
        ok = False
        detail = f"{type(exc).__name__}: {exc}"
    duration = time.monotonic() - started
    if ok:
        logger.info("pass: %s (%.1fs)", name, duration)
    else:
        logger.warning("FAIL: %s (%.1fs): %s", name, duration, detail)
    return Check(name, ok, detail, duration, False, "infra")


def _checks(run_no: int, *, learner: bool = True) -> list[Check]:
    online_env = _read_online_env()
    port = online_env.get("ARIA_ONLINE_PORT", "8002")
    data_dir = online_env.get(
        "ARIA_DATA_DIR", str(Path.home() / ".aria_data_online")
    )
    domain = online_env.get("NGROK_DOMAIN", "").strip()
    deep = run_no % FULL_EVERY == 0

    checks = [
        run_check(
            "git status",
            ["git", "status", "--porcelain"],
            timeout=30,
            fixable=False,
            category="repo",
        ),
        run_check(
            "backend lint",
            [str(PYTHON), "-m", "ruff", "check", "."],
            cwd=BACKEND,
            timeout=180,
        ),
        run_check(
            "qa supervisor lint",
            [
                str(PYTHON),
                "-m",
                "ruff",
                "check",
                "scripts/qa_agent.py",
                "scripts/qa_learner.py",
                "backend/tests/test_qa_agent.py",
                "backend/tests/test_qa_learner.py",
            ],
            timeout=60,
        ),
        run_check(
            "backend focused tests",
            [str(PYTHON), "-m", "pytest", "-q", *FOCUSED_TESTS],
            cwd=BACKEND,
            timeout=900,
        ),
        run_check(
            "frontend tests",
            [NPM, "test", "--", "--reporter=dot"],
            cwd=FRONTEND,
            timeout=300,
        ),
        run_check(
            "frontend lint",
            [NPM, "run", "lint"],
            cwd=FRONTEND,
            timeout=300,
        ),
        run_check(
            "online status",
            [str(ROOT / "bin/aria-online"), "status"],
            timeout=60,
            fixable=False,
            category="infra",
        ),
        run_check(
            "online doctor",
            [str(ROOT / "bin/aria-online"), "doctor"],
            timeout=240,
            fixable=False,
            category="infra",
        ),
        _http_health(
            "local online health",
            f"http://127.0.0.1:{port}/api/health",
            data_dir,
        ),
    ]
    if domain:
        checks.append(
            _http_health(
                "public tunnel health",
                f"https://{domain}/api/health",
                data_dir,
            )
        )
    if learner:
        checks.append(
            run_check(
                "learner app simulation",
                [str(PYTHON), "scripts/qa_learner.py"],
                timeout=1_800,
                category="product",
            )
        )
    if deep:
        checks.extend(
            [
                run_check(
                    "full backend suite",
                    [str(PYTHON), "-m", "pytest", "-q"],
                    cwd=BACKEND,
                    timeout=1_800,
                ),
                run_check(
                    "frontend production build",
                    [NPM, "run", "build"],
                    cwd=FRONTEND,
                    timeout=900,
                ),
                run_check(
                    "desktop bundle report",
                    [
                        "/usr/bin/env",
                        "ARIA_WINDOW_REPORT=1",
                        str(PYTHON),
                        "backend/aria_window.py",
                    ],
                    timeout=180,
                ),
            ]
        )
    return checks


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)


def _load_state() -> dict[str, Any]:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    _write_private(STATE_FILE, json.dumps(state, indent=2) + "\n")


def _report_text(
    run_no: int,
    started: datetime,
    finished: datetime,
    checks: list[Check],
    dirty: bool,
    fixer: dict[str, Any] | None,
) -> tuple[str, str]:
    failures = [check for check in checks if not check.ok]
    status = "RED" if failures else "GREEN"
    lines = [
        "# ARIA QA report",
        "",
        f"- Run: `{run_no}`",
        f"- Started: `{started.isoformat()}`",
        f"- Finished: `{finished.isoformat()}`",
        f"- Result: **{status}**",
        f"- Checks: `{len(checks) - len(failures)}/{len(checks)}` passed",
        "",
        "## Checks",
        "",
        "| Check | Result | Time |",
        "| --- | --- | --- |",
    ]
    for check in checks:
        outcome = "PASS" if check.ok else "**FAIL**"
        lines.append(f"| {check.name} | {outcome} | {check.duration:.1f}s |")
    for check in checks:
        if check.name == "learner app simulation":
            lines.extend(
                [
                    "",
                    "## Learner session",
                    "",
                    "The isolated student app session reported:",
                    "",
                    "```text",
                    check.detail[-6_000:] or "(no output)",
                    "```",
                ]
            )
            break
    if dirty:
        lines.extend(
            [
                "",
                "## Primary checkout",
                "",
                "The primary checkout has uncommitted files. Auto-fix was skipped.",
            ]
        )
    if failures:
        lines.extend(["", "## Failure details", ""])
        for check in failures:
            lines.extend(
                [
                    f"### {check.name}",
                    "",
                    "```text",
                    check.detail or "(no output)",
                    "```",
                    "",
                ]
            )
    lines.extend(["", "## Fixer", ""])
    if fixer is None:
        lines.append("No isolated fix was attempted.")
    else:
        lines.append(
            f"- Result: **{fixer.get('status', 'unknown')}**\n"
            f"- Branch: `{fixer.get('branch', 'n/a')}`\n"
            f"- Worktree: `{fixer.get('worktree', 'n/a')}`"
        )
        if fixer.get("summary"):
            lines.extend(["", str(fixer["summary"])[:8_000]])
    lines.extend(
        [
            "",
            "## Policy",
            "",
            (
                "Automatic fixes happen only in an isolated git worktree/branch. "
                "They are never merged, pushed, or deployed by this agent."
            ),
            "",
        ]
    )
    return status, "\n".join(lines)


def _notify(status: str, passed: int, failed: int) -> None:
    osascript = shutil.which("osascript")
    if not osascript:
        return
    message = (
        f"{status}: {passed} passed, {failed} failed. "
        f"Report: {LATEST_REPORT}"
    )
    message = message.replace("\\", "").replace('"', "'")[:200]
    try:
        subprocess.run(
            [osascript, "-e", f'display notification "{message}" with title "ARIA QA"'],
            timeout=10,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        logger.debug("desktop notification failed", exc_info=True)


def _make_worktree(run_no: int) -> tuple[Path, str] | None:
    stamp = _now().strftime("%Y%m%d-%H%M%S")
    branch = f"qa/auto-{stamp}-{run_no}"
    path = WORKTREES_DIR / f"run-{run_no}-{stamp}"
    path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "worktree", "add", "-b", branch, str(path), "HEAD"],
        cwd=str(ROOT),
        env=_runtime_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0:
        logger.error("worktree creation failed: %s", proc.stdout)
        return None
    return path, branch


def _run_fixer(run_no: int, checks: list[Check]) -> dict[str, Any] | None:
    failures = [check for check in checks if not check.ok and check.fixable]
    if not failures:
        return None
    if not Path(OPENCODE).exists():
        return {
            "status": "skipped",
            "summary": f"opencode not found at {OPENCODE}",
        }
    created = _make_worktree(run_no)
    if created is None:
        return {
            "status": "failed",
            "summary": "Could not create isolated worktree; see qa.log.",
        }
    worktree, branch = created
    failure_text = "\n\n".join(
        f"### {check.name}\n{check.detail[-6_000:]}"
        for check in failures
    )
    prompt = f"""You are the ARIA QA fixer, running unattended.

Work only inside this isolated worktree:
{worktree}

Never read, print, copy, or modify secrets, .env files, credentials, online
data, launchd configuration, or anything outside this worktree. Never push,
merge, rebase, deploy, or switch branches. The live ARIA instance must remain
untouched.

A QA run found these failures:

{failure_text}

Diagnose the root cause, reproduce with the relevant test, add a regression
test if appropriate, make the smallest correct fix, and rerun the relevant
tests. If everything passes, commit the changes on the current branch with a
clear message beginning `fix(qa):`. If you cannot fix it safely, make no
changes and explain why. Do not merge the branch.
"""
    logger.info("fixer: starting %s in %s", branch, worktree)
    try:
        proc = subprocess.run(
            [
                OPENCODE,
                "run",
                "--auto",
                "--model",
                DEFAULT_MODEL,
                "--title",
                f"ARIA QA fix run {run_no}",
                prompt,
            ],
            cwd=str(worktree),
            env=_runtime_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=1_800,
            check=False,
        )
        output = _trim(proc.stdout or "")
    except subprocess.TimeoutExpired as exc:
        output = _trim(f"Fixer timed out after 30 minutes\n{exc.stdout or ''}")
        proc = None
    except Exception as exc:
        output = f"Fixer crashed: {exc}"
        proc = None

    status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(worktree),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=False,
    )
    log = subprocess.run(
        ["git", "log", "-1", "--oneline"],
        cwd=str(worktree),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=False,
    )
    dirty = bool(status.stdout.strip())
    fixer_status = "ok" if proc is not None and proc.returncode == 0 else "failed"
    if dirty:
        fixer_status = "uncommitted changes"
    summary = "\n\n".join(
        part
        for part in (
            f"Latest commit: `{log.stdout.strip()}`",
            f"Uncommitted files: `{status.stdout.strip()}`" if dirty else "",
            "```text\n" + output[-8_000:] + "\n```" if output else "",
        )
        if part
    )
    return {
        "status": fixer_status,
        "branch": branch,
        "worktree": str(worktree),
        "summary": summary,
    }


def _dirty_primary() -> bool:
    proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=False,
    )
    return bool(proc.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--no-fix",
        action="store_true",
        help="run checks and report, but never launch the OpenCode fixer",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="force the deep checks (full backend suite, build, desktop report)",
    )
    parser.add_argument(
        "--no-learner",
        action="store_true",
        help="skip the isolated student app simulation",
    )
    args = parser.parse_args(argv)

    STATE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    try:
        os.chmod(LOG_FILE, 0o600)
    except OSError:
        pass

    # Closed in `finally` after the advisory lock is released.
    lock_handle = open(LOCK_FILE, "a+", encoding="utf-8")  # noqa: SIM115
    try:
        os.chmod(LOCK_FILE, 0o600)
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            logger.info("previous QA cycle still running; skipping this launch")
            return 0

        state = _load_state()
        run_no = int(state.get("runs", 0)) + 1
        if args.full and run_no % FULL_EVERY != 0:
            run_no += FULL_EVERY - (run_no % FULL_EVERY)
        started = _now()
        logger.info("starting QA run %s", run_no)
        checks = _checks(run_no, learner=not args.no_learner)
        dirty = _dirty_primary()
        fixer = None
        if not args.no_fix and not dirty:
            fixer = _run_fixer(run_no, checks)
        elif dirty:
            logger.info("primary checkout dirty; skipping fixer")
            fixer = {
                "status": "skipped",
                "summary": "Primary checkout is dirty; auto-fix is unsafe.",
            }

        finished = _now()
        status, report = _report_text(
            run_no, started, finished, checks, dirty, fixer
        )
        report_path = REPORTS_DIR / f"run-{run_no:04d}-{finished:%Y%m%d-%H%M%S}.md"
        _write_private(report_path, report)
        _write_private(LATEST_REPORT, report)
        failures = [check for check in checks if not check.ok]
        _save_state(
            {
                "runs": run_no,
                "last_started": started.isoformat(),
                "last_finished": finished.isoformat(),
                "last_status": status,
                "last_passed": len(checks) - len(failures),
                "last_failed": len(failures),
                "last_report": str(report_path),
            }
        )
        _notify(status, len(checks) - len(failures), len(failures))
        logger.info(
            "finished QA run %s: %s (%s/%s passed); report=%s",
            run_no,
            status,
            len(checks) - len(failures),
            len(checks),
            report_path,
        )
        return 0
    finally:
        fcntl.flock(lock_handle, fcntl.LOCK_UN)
        lock_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
