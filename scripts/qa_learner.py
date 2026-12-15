#!/usr/bin/env python3
"""Run an isolated student session through the real ARIA UI.

This is the "learner" half of the QA loop. It starts a throwaway ARIA backend
with its own data directory and accounts database, then drives the built web
app in Chrome with Playwright:

- sign in (or create the persistent QA student on its first run)
- ask a study question in chat
- generate a quiz, answer questions, and file missed questions
- generate flashcards, review them, and send them to spaced repetition
- verify the spaced-repetition page renders the resulting state

It never points at the live online instance, the admin account, or the user's
real data. Reports and screenshots go under ``~/.aria_qa/learner/``.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# cspell:ignore caffeinate worktrees opencode NGROK signup
ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
PYTHON = ROOT / ".venv/bin/python"
if not PYTHON.exists():
    PYTHON = Path(sys.executable)
NODE = shutil.which("node") or "/opt/homebrew/bin/node"
NPM = shutil.which("npm") or "/usr/local/bin/npm"
QA_HOME = Path(
    os.environ.get("ARIA_QA_HOME", Path.home() / ".aria_qa")
).expanduser()
DATA_DIR = QA_HOME / "learner_data"
ARTIFACTS_ROOT = QA_HOME / "learner"
CREDENTIALS = QA_HOME / "learner_credentials.json"
ACCOUNT_MARKER = QA_HOME / "learner_account.json"
HISTORY = QA_HOME / "learner_history.jsonl"
RUN_LOCK = QA_HOME / "learner.lock"
SCREENSHOT_KEEP = 20


def _now() -> datetime:
    return datetime.now(UTC)


def _private_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _health(base_url: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{base_url}/api/health", timeout=5) as response:
        return json.loads(response.read(20_000).decode("utf-8", "replace"))


def _auth_config(base_url: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{base_url}/api/auth/config", timeout=5) as response:
        return json.loads(response.read(20_000).decode("utf-8", "replace"))


def _wait_for_backend(
    base_url: str, data_dir: Path, proc: subprocess.Popen[bytes], timeout: int = 120
) -> None:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"learner backend exited early with code {proc.returncode}"
            )
        try:
            health = _health(base_url)
            actual = Path(str(health.get("data_dir") or "")).expanduser().resolve()
            if actual != data_dir.resolve():
                raise RuntimeError(
                    f"learner health data_dir mismatch: {actual} != {data_dir}"
                )
            if not health.get("ollama"):
                raise RuntimeError(
                    "Ollama is unreachable; the learner needs the local model"
                )
            auth = _auth_config(base_url)
            if not auth.get("accounts_mode"):
                raise RuntimeError("learner backend is not in accounts mode")
            if auth.get("turnstile_site_key"):
                raise RuntimeError(
                    "learner backend unexpectedly has Turnstile enabled"
                )
            return
        except Exception as exc:
            last_error = str(exc)
            time.sleep(1)
    raise RuntimeError(f"learner backend did not become ready: {last_error}")


def _load_credentials() -> tuple[str, str, bool]:
    """Return email, password, first_run. Never logs the password."""
    first_run = not ACCOUNT_MARKER.is_file()
    if CREDENTIALS.is_file():
        try:
            payload = json.loads(CREDENTIALS.read_text(encoding="utf-8"))
            email = str(payload.get("email") or "").strip()
            password = str(payload.get("password") or "")
            if email and password:
                return email, password, first_run
        except (OSError, ValueError):
            pass
    email = "aria.qa.learner@example.com"
    password = "Aria-QA-" + secrets.token_hex(8) + "-9"
    _private_write(
        CREDENTIALS,
        json.dumps({"email": email, "password": password}, indent=2) + "\n",
    )
    return email, password, first_run


def _mark_account(email: str) -> None:
    _private_write(
        ACCOUNT_MARKER,
        json.dumps(
            {
                "email": email,
                "display_name": "QA Learner",
                "verified_at": _now().isoformat(),
            },
            indent=2,
        )
        + "\n",
    )


def _append_history(entry: dict[str, Any]) -> None:
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    os.chmod(HISTORY, 0o600)


def _prune_artifacts() -> None:
    try:
        runs = sorted(
            (path for path in ARTIFACTS_ROOT.iterdir() if path.is_dir()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for old in runs[SCREENSHOT_KEEP:]:
            shutil.rmtree(old, ignore_errors=True)
    except OSError:
        pass


def _read_result(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _summary(result: dict[str, Any] | None, node_output: str) -> str:
    if result is None:
        return "learner browser returned no result\n" + node_output[-4_000:]
    metrics = result.get("metrics") or {}
    steps = result.get("steps") or []
    lines = [f"Learner result: {'PASS' if result.get('ok') else 'FAIL'}"]
    lines.append(
        "Steps: " + ", ".join(
            f"{step.get('name', '?')}={'ok' if step.get('ok') else 'FAIL'}"
            for step in steps
        )
    )
    if metrics:
        lines.append(
            "Metrics: "
            + json.dumps(metrics, ensure_ascii=False, sort_keys=True)[:2_000]
        )
    if result.get("error"):
        lines.append("Error: " + str(result["error"])[:1_500])
    errors = result.get("errors") or []
    if errors:
        lines.append("Page errors: " + json.dumps(errors[:5], ensure_ascii=False)[:2_000])
    http_errors = result.get("http_errors") or []
    if http_errors:
        lines.append(
            "HTTP 5xx: " + json.dumps(http_errors[:5], ensure_ascii=False)[:2_000]
        )
    console_errors = result.get("console_errors") or []
    if console_errors:
        lines.append(
            "Console errors: "
            + json.dumps(console_errors[:5], ensure_ascii=False)[:2_000]
        )
    if result.get("screenshots"):
        lines.append("Screenshots: " + ", ".join(result["screenshots"][-5:]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reset",
        action="store_true",
        help="wipe the isolated learner data/account and start a new student",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="show the Chrome window instead of running headless",
    )
    args = parser.parse_args(argv)

    QA_HOME.mkdir(parents=True, exist_ok=True)
    os.chmod(QA_HOME, 0o700)
    ARTIFACTS_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(ARTIFACTS_ROOT, 0o700)
    if args.reset:
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        for path in (CREDENTIALS, ACCOUNT_MARKER):
            path.unlink(missing_ok=True)

    lock_handle = open(RUN_LOCK, "a+", encoding="utf-8")  # noqa: SIM115
    try:
        os.chmod(RUN_LOCK, 0o600)
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another learner session is already running")
            return 1

        email, password, first_run = _load_credentials()
        stamp = _now().strftime("%Y%m%d-%H%M%S")
        artifacts = ARTIFACTS_ROOT / stamp
        artifacts.mkdir(parents=True, exist_ok=True)
        os.chmod(artifacts, 0o700)
        result_path = artifacts / "result.json"
        backend_log_path = artifacts / "backend.log"
        started = time.monotonic()
        node_output = ""
        result: dict[str, Any] | None = None
        proc: subprocess.Popen[bytes] | None = None

        if not (FRONTEND / "dist/index.html").is_file():
            print("frontend/dist/index.html is missing; building it first")
            build = subprocess.run(
                [NPM, "run", "build"],
                cwd=FRONTEND,
                env={**os.environ, "CI": "1", "NO_COLOR": "1"},
                capture_output=True,
                text=True,
                timeout=900,
                check=False,
            )
            if build.returncode != 0:
                print((build.stdout or "")[-4_000:])
                print((build.stderr or "")[-4_000:])
                return 1

        try:
            port = _free_port()
            base_url = f"http://127.0.0.1:{port}"
            env = os.environ.copy()
            for key in (
                "TURNSTILE_SITE_KEY",
                "TURNSTILE_SECRET_KEY",
                "ARIA_API_TOKEN",
            ):
                env.pop(key, None)
            env.update(
                {
                    "ARIA_DATA_DIR": str(DATA_DIR),
                    "ARIA_SERVE_UI": "1",
                    "ARIA_AUTH_MODE": "accounts",
                    "ARIA_OPEN_REGISTRATION": "1",
                    "ARIA_LOCAL_TOOLS": "1",
                    "ARIA_SIGNUP_HOURLY_LIMIT": "0",
                    "ARIA_HOST": "127.0.0.1",
                    "ARIA_PORT": str(port),
                    "ARIA_WARM_EMBED": "1",
                    "ANONYMIZED_TELEMETRY": "0",
                    "PYTHONUNBUFFERED": "1",
                }
            )
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            os.chmod(DATA_DIR, 0o700)
            backend_log = backend_log_path.open("w", encoding="utf-8")
            os.chmod(backend_log_path, 0o600)
            proc = subprocess.Popen(
                [
                    str(PYTHON),
                    "-m",
                    "uvicorn",
                    "main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                ],
                cwd=BACKEND,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=backend_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            _wait_for_backend(base_url, DATA_DIR, proc)

            browser_env = os.environ.copy()
            browser_env.update(
                {
                    "ARIA_LEARNER_EMAIL": email,
                    "ARIA_LEARNER_PASSWORD": password,
                    "ARIA_LEARNER_FIRST_RUN": "1" if first_run else "0",
                    "ARIA_LEARNER_HEADED": "1" if args.headed else "0",
                }
            )
            node = subprocess.run(
                [
                    NODE,
                    "scripts/qa_learner_browser.mjs",
                    "--base-url",
                    base_url,
                    "--artifacts",
                    str(artifacts),
                    "--result",
                    str(result_path),
                ],
                cwd=FRONTEND,
                env=browser_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=1_800,
                check=False,
            )
            node_output = node.stdout or ""
            result = _read_result(result_path)
            ok = bool(result and result.get("ok") and node.returncode == 0)
            session_ok = bool(
                result
                and any(
                    step.get("name") == "open student session" and step.get("ok")
                    for step in result.get("steps", [])
                )
            )
            if ok or session_ok:
                # The account exists even if a later product workflow failed;
                # remember that so the next cycle signs in instead of trying to
                # create a duplicate and waiting through an expected 409.
                _mark_account(email)
            print(_summary(result, node_output))
            print(f"Artifacts: {artifacts}")
            print(f"Backend log: {backend_log_path}")
            if not ok:
                print(f"Browser exit code: {node.returncode}")
                if node_output:
                    print(node_output[-4_000:])
                if backend_log_path.is_file():
                    log_tail = backend_log_path.read_text(
                        encoding="utf-8", errors="replace"
                    )[-4_000:]
                    if log_tail:
                        print("Backend log tail:\n" + log_tail)
        except subprocess.TimeoutExpired:
            print("learner browser timed out after 30 minutes")
            result = _read_result(result_path)
            print(_summary(result, node_output))
            print(f"Artifacts: {artifacts}")
            ok = False
        except Exception as exc:
            print(f"learner setup failed: {type(exc).__name__}: {exc}")
            if backend_log_path.is_file():
                tail = backend_log_path.read_text(
                    encoding="utf-8", errors="replace"
                )[-4_000:]
                if tail:
                    print("Backend log tail:\n" + tail)
            ok = False
        finally:
            if proc is not None and proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    proc.terminate()
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        proc.kill()
                    proc.wait(timeout=5)
            if "backend_log" in locals():
                backend_log.close()

        duration = round(time.monotonic() - started, 1)
        _append_history(
            {
                "ts": _now().isoformat(),
                "ok": bool(ok),
                "duration_s": duration,
                "first_run": first_run,
                "artifacts": str(artifacts),
                "steps": (result or {}).get("steps", []),
                "metrics": (result or {}).get("metrics", {}),
            }
        )
        _prune_artifacts()
        print(f"Learner history: {HISTORY}")
        return 0 if ok else 1
    finally:
        fcntl.flock(lock_handle, fcntl.LOCK_UN)
        lock_handle.close()


if __name__ == "__main__":
    raise SystemExit(main())
