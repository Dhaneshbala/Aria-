"""Idempotent bootstrap for the online instance's first superadmin.

The launcher calls this before starting uvicorn. It reads
``ARIA_ONLINE_ADMIN_USER`` / ``ARIA_ONLINE_ADMIN_PASSWORD`` from the
environment and creates the first superadmin through the same accounts
core used by ``tools.superadmin`` — never through an HTTP endpoint.

Safety rules:

- accounts mode only; local mode is a no-op.
- if an active admin/superadmin already exists, leave it untouched
  (re-runs are safe, and the password in the env file is never applied
  to an existing account);
- if the username exists as a student (or a suspended/deleted account),
  refuse instead of silently promoting it;
- a new admin needs a strong password (10+ chars, letters and digits).
- the password is never printed or logged.

Run directly (the launcher does this for you):

    ARIA_DATA_DIR=~/.aria_data_online python scripts/online_bootstrap.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def plan_bootstrap(
    existing: dict[str, Any] | None, username: str, password: str
) -> tuple[str, str]:
    """Decide what to do without touching the database.

    Returns ``(action, message)`` where action is ``skip``, ``create`` or
    ``error``. Kept pure so tests can cover every branch.
    """
    from services import accounts

    if existing is not None:
        role = str(existing.get("role", "?"))
        status = str(existing.get("status", "?"))
        if role in ("admin", "superadmin") and status == "active":
            return (
                "skip",
                (
                    f"Admin '{username}' already exists "
                    f"(id={existing.get('id')}, role={role}); leaving it unchanged."
                ),
            )
        return (
            "error",
            (
                f"'{username}' already exists with role={role}, status={status}. "
                "Refusing to promote or overwrite it automatically. Choose another "
                "ARIA_ONLINE_ADMIN_USER, or use backend/tools/superadmin.py deliberately."
            ),
        )

    problem = accounts.validate_username(username) or accounts.validate_password(
        password
    )
    if problem:
        return (
            "error",
            (
                f"Cannot create the online admin: {problem} "
                "Set ARIA_ONLINE_ADMIN_PASSWORD to a strong password "
                "(10+ characters, letters and digits)."
            ),
        )
    return "create", f"Creating online superadmin '{username}'."


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    if args:
        print("usage: python scripts/online_bootstrap.py", file=sys.stderr)
        return 2

    if os.environ.get("ARIA_AUTH_MODE", "local").strip().lower() != "accounts":
        print("ARIA_AUTH_MODE is not accounts — no online admin bootstrap needed.")
        return 0

    from services import accounts, audit

    accounts._init_schema()
    audit._init_schema()

    username = (
        os.environ.get("ARIA_ONLINE_ADMIN_USER", "admin").strip().lower() or "admin"
    )
    password = os.environ.get("ARIA_ONLINE_ADMIN_PASSWORD", "")
    existing = accounts.get_user_by_username(username)
    action, message = plan_bootstrap(existing, username, password)

    if action == "skip":
        print(message)
        return 0
    if action == "error":
        print(f"ERROR: {message}", file=sys.stderr)
        return 2

    user = accounts.bootstrap_superadmin(username, password)
    audit.log(
        user["id"],
        username,
        "superadmin_bootstrap",
        target=f"user:{user['id']}",
        outcome="ok",
        meta={"source": "online_launcher"},
    )
    print(f"OK: online superadmin '{username}' created (id={user['id']}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
