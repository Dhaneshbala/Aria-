"""Session-token storage for the ARIA CLI.

Accounts-mode backends require a bearer token on almost every call. The CLI
stores one small token in ``~/.aria_cli_token`` (mode 0600), never in the
repository and never in shell history. ``ARIA_API_TOKEN`` overrides the file,
and ``ARIA_CLI_TOKEN_FILE`` lets tests point at a temporary path.
"""

from __future__ import annotations

import os
from pathlib import Path

TOKEN_ENV = "ARIA_API_TOKEN"


def token_path() -> Path:
    override = os.environ.get("ARIA_CLI_TOKEN_FILE")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".aria_cli_token"


def load_token() -> str:
    """Environment token first, then the stored token (empty if neither)."""
    from_env = os.environ.get(TOKEN_ENV, "").strip()
    if from_env:
        return from_env
    try:
        return token_path().read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def save_token(token: str) -> Path:
    """Atomically write a token with owner-only permissions."""
    value = str(token or "").strip()
    if not value:
        raise ValueError("cannot store an empty token")
    path = token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(value + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    return path


def clear_token() -> bool:
    """Delete the stored token; True if one existed."""
    try:
        token_path().unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
