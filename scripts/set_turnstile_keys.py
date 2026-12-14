#!/usr/bin/env python3
"""Save Cloudflare Turnstile keys to ~/.aria_online.env without echoing them.

Run this in your own terminal:

    cd /Users/Dhanesh/Projects/ARIA/aria-2
    python3 scripts/set_turnstile_keys.py

The prompt uses hidden input, so neither the site key nor the secret key is
printed, stored in shell history, or sent through chat. The script only
writes the local env file (mode 600) and enables open registration.
"""

from __future__ import annotations

import getpass
import os
import re
from pathlib import Path

KEY_RE = re.compile(r"^[0-9]x[0-9A-Za-z]+$")


def _env_path() -> Path:
    return Path(
        os.environ.get("ARIA_ONLINE_ENV_FILE", Path.home() / ".aria_online.env")
    ).expanduser()


def _prompt_key(label: str) -> str:
    while True:
        value = getpass.getpass(f"{label} (hidden): ").strip()
        if KEY_RE.match(value) and len(value) >= 18:
            return value
        print("That does not look like a Cloudflare Turnstile key. Try again.")


def _replace_or_append(lines: list[str], key: str, value: str) -> list[str]:
    prefix = f"{key}="
    found = False
    updated: list[str] = []
    for line in lines:
        if line.startswith(prefix):
            updated.append(f"{prefix}{value}")
            found = True
        else:
            updated.append(line)
    if not found:
        updated.append(f"{prefix}{value}")
    return updated


def _enable_open_registration(lines: list[str]) -> list[str]:
    prefix = "ARIA_OPEN_REGISTRATION="
    found = False
    updated: list[str] = []
    for line in lines:
        if line.startswith(prefix):
            updated.append(f"{prefix}1")
            found = True
        else:
            updated.append(line)
    if not found:
        updated.append(f"{prefix}1")
    return updated


def main() -> int:
    env_path = _env_path()
    if not env_path.is_file():
        print(f"Env file not found: {env_path}")
        return 1

    print(f"Saving to {env_path} (values will not be displayed).")
    site_key = _prompt_key("Turnstile Site Key")
    secret_key = _prompt_key("Turnstile Secret Key")

    lines = env_path.read_text().splitlines()
    lines = _replace_or_append(lines, "TURNSTILE_SITE_KEY", site_key)
    lines = _replace_or_append(lines, "TURNSTILE_SECRET_KEY", secret_key)
    lines = _enable_open_registration(lines)
    env_path.write_text("\n".join(lines) + "\n")
    env_path.chmod(0o600)

    print("Saved both keys locally and enabled open registration.")
    print("Reply 'keys saved' in chat; do not paste the keys here.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
