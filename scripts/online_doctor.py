#!/usr/bin/env python3
"""Non-secret health and safety checks for the separate ARIA online instance."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path

PASS = "✓"
WARN = "!"
FAIL = "✗"
OFF_VALUES = {"0", "false", "off", "no"}
BLOCKED_PATHS = (
    "/api/computer/status",
    "/api/agent-tasks",
    "/api/system/health",
    "/api/backup/list",
)


class Report:
    def __init__(self) -> None:
        self.passes = 0
        self.warnings = 0
        self.failures = 0

    def ok(self, message: str) -> None:
        self.passes += 1
        print(f"  {PASS} {message}")

    def warn(self, message: str) -> None:
        self.warnings += 1
        print(f"  {WARN} {message}")

    def fail(self, message: str) -> None:
        self.failures += 1
        print(f"  {FAIL} {message}")


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = os.path.expandvars(value.strip())
    return values


def fetch(url: str, *, timeout: float = 5.0, headers: dict[str, str] | None = None):
    request = urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(request, timeout=timeout)


def check_http(
    report: Report, url: str, expected: int, label: str, headers=None
) -> None:
    try:
        with fetch(url, headers=headers) as response:
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    except Exception as exc:
        report.fail(f"{label}: {type(exc).__name__}")
        return
    if status == expected:
        report.ok(f"{label}: HTTP {status}")
    else:
        report.fail(f"{label}: expected {expected}, got {status}")


def check_env_file(report: Report, path: Path) -> dict[str, str]:
    if not path.is_file():
        report.fail(f"env file missing: {path}")
        return {}
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode in (0o400, 0o600):
        report.ok(f"env file mode: {mode:o}")
    else:
        report.fail(f"env file mode {mode:o}; run: chmod 600 {path}")
    try:
        return read_env(path)
    except OSError as exc:
        report.fail(f"env file unreadable: {exc}")
        return {}


def check_flags(report: Report, env: dict[str, str]) -> None:
    if env.get("ARIA_AUTH_MODE", "local").strip().lower() == "accounts":
        report.ok("auth mode: accounts")
    else:
        report.fail("auth mode must be accounts for the public instance")

    for key in ("ARIA_LOCAL_TOOLS", "ARIA_COMPUTER_DISABLED"):
        value = env.get(key, "").strip().lower()
        if key == "ARIA_LOCAL_TOOLS" and value in OFF_VALUES:
            report.ok(f"{key}: off")
        elif key != "ARIA_LOCAL_TOOLS" and value not in {"", "0", "false", "off", "no"}:
            report.ok(f"{key}: disabled")
        else:
            report.fail(f"{key} is not safe for the online instance")
    if env.get("ARIA_COMPUTER_USE_DISABLED", "").strip().lower() not in {
        "",
        "0",
        "false",
        "off",
        "no",
    }:
        report.ok("ARIA_COMPUTER_USE_DISABLED: disabled")
    else:
        report.fail("ARIA_COMPUTER_USE_DISABLED is not safe for the online instance")

    open_registration = (
        env.get("ARIA_OPEN_REGISTRATION", "1").strip().lower() not in OFF_VALUES
    )
    keys_present = bool(env.get("TURNSTILE_SITE_KEY")) and bool(
        env.get("TURNSTILE_SECRET_KEY")
    )
    if open_registration and not keys_present:
        report.fail("registration is open without both Turnstile keys")
    elif open_registration:
        report.ok("open registration is Turnstile-protected")
    else:
        report.ok("open registration is closed")


def check_data(report: Report, env: dict[str, str]) -> None:
    data = Path(env.get("ARIA_DATA_DIR", "~/.aria_data_online")).expanduser()
    local = (Path.home() / ".aria_data").resolve()
    if data.resolve() == local:
        report.fail("online ARIA_DATA_DIR equals the local app data dir")
        return
    if not data.is_dir():
        report.fail(f"online data dir missing: {data}")
        return
    report.ok(f"online data dir: {data}")
    db = data / "app.db"
    if not db.is_file():
        report.fail(f"online database missing: {db}")
    else:
        try:
            with sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10) as conn:
                integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
                if integrity != "ok":
                    report.fail(f"SQLite quick_check: {integrity}")
                else:
                    report.ok("SQLite quick_check: ok")
                admin = env.get("ARIA_ONLINE_ADMIN_USER", "admin")
                row = conn.execute(
                    "SELECT 1 FROM users WHERE username = ? AND role = 'superadmin'"
                    " AND status = 'active'",
                    (admin,),
                ).fetchone()
                if row:
                    report.ok("online superadmin exists")
                else:
                    report.fail("online superadmin account is missing")
        except sqlite3.Error as exc:
            report.fail(f"SQLite check failed: {exc}")

    try:
        free_gib = shutil.disk_usage(data).free / 1024**3
        if free_gib < 0.25:
            report.fail(f"disk free: {free_gib:.2f} GiB")
        elif free_gib < 1:
            report.warn(f"disk free: {free_gib:.2f} GiB")
        else:
            report.ok(f"disk free: {free_gib:.1f} GiB")
    except OSError as exc:
        report.warn(f"disk check unavailable: {exc}")

    backup_dir = Path(
        env.get("ARIA_ONLINE_BACKUP_DIR", "~/.aria_backups/online")
    ).expanduser()
    archives = sorted(backup_dir.glob("aria-online-*.tar.gz"))
    if not archives:
        report.warn("no online backup found; run bin/aria-online backup")
        return
    newest = max(archives, key=lambda item: item.stat().st_mtime)
    age_days = (time.time() - newest.stat().st_mtime) / 86400
    if age_days > 7:
        report.warn(f"newest online backup is {age_days:.1f} days old")
    else:
        report.ok(f"newest online backup is {age_days:.1f} days old")


def check_runtime(report: Report, env: dict[str, str]) -> None:
    port = env.get("ARIA_ONLINE_PORT", "8001")
    local = f"http://127.0.0.1:{port}"
    check_http(report, f"{local}/api/health", 200, "local health")
    check_http(report, f"{local}/api/auth/config", 200, "auth config")
    for path in BLOCKED_PATHS:
        check_http(report, local + path, 403, f"blocked {path}")

    for key, label in (
        ("ARIA_MAIN_MODEL", "main model"),
        ("ARIA_EMBED_MODEL", "embedding model"),
        ("OLLAMA_URL", "Ollama URL"),
    ):
        if env.get(key):
            report.ok(f"{label} configured")
        else:
            report.warn(f"{label} is unset")

    quota_hourly = env.get("ARIA_CHAT_HOURLY_QUOTA", "").strip()
    quota_daily = env.get("ARIA_CHAT_DAILY_QUOTA", "").strip()
    if quota_hourly == "0" and quota_daily == "0":
        report.warn("both chat quotas are disabled")
    else:
        report.ok("chat quotas configured")

    if env.get("ARIA_ONLINE_MAX_CONCURRENT", "") in {"", "1"}:
        report.ok("one-generation cap configured")
    else:
        report.warn("ARIA_ONLINE_MAX_CONCURRENT is not 1; check model memory")

    domain = env.get("NGROK_DOMAIN", "").strip()
    if domain:
        check_http(
            report,
            f"https://{domain}/api/health",
            200,
            "public tunnel health",
            headers={"ngrok-skip-browser-warning": "true"},
        )
    else:
        report.warn("NGROK_DOMAIN is unset; public tunnel not checked")
    if not env.get("NGROK_AUTHTOKEN"):
        report.warn("NGROK_AUTHTOKEN is unset; using global ngrok config")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check the separate ARIA online instance"
    )
    parser.add_argument(
        "--env",
        default=str(Path.home() / ".aria_online.env"),
        help="online env file",
    )
    args = parser.parse_args()
    report = Report()
    env = check_env_file(report, Path(args.env).expanduser())
    if env:
        check_flags(report, env)
        check_data(report, env)
        check_runtime(report, env)
    print(
        f"\n{report.passes} passed, {report.warnings} warnings, {report.failures} failed"
    )
    return 1 if report.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
