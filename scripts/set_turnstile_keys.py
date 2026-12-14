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
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

# Real Turnstile secret keys can contain "-" and "_" in addition to letters
# and digits (a strict alphanumeric check is a known false rejection).
KEY_RE = re.compile(r"^[0-9A-Za-z_-]{20,100}$")
SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def _env_path() -> Path:
    return Path(
        os.environ.get("ARIA_ONLINE_ENV_FILE", Path.home() / ".aria_online.env")
    ).expanduser()


def _prompt_key(label: str) -> str:
    while True:
        value = getpass.getpass(f"{label} (hidden): ").strip()
        if KEY_RE.match(value):
            return value
        print(
            f"Received {len(value)} characters. Expected 20-100 letters/digits, "
            "with - or _ allowed. Copy the key from the Cloudflare widget."
        )


def _secret_is_recognised(secret: str) -> bool:
    """Ask Cloudflare whether the secret exists, using a dummy token.

    A recognised secret returns invalid-input-response (the token is
    deliberately bogus); an unknown secret returns invalid-input-secret.
    The secret is never printed. Network failure is non-fatal.
    """
    data = urllib.parse.urlencode(
        {"secret": secret, "response": "invalid-local-check"}
    ).encode()
    request = urllib.request.Request(SITEVERIFY_URL, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        print(
            "Could not reach Cloudflare to pre-check the secret "
            f"({type(exc).__name__}); saving it locally anyway."
        )
        return True

    codes = payload.get("error-codes") or []
    if "invalid-input-secret" in codes or "missing-input-secret" in codes:
        print(
            "Cloudflare rejected this Secret Key. Copy the Secret Key from "
            "the widget's Settings page, not the Site Key or an API token."
        )
        return False
    if payload.get("success") is True:
        print(
            "Cloudflare treated this as a test secret key. Test keys do not "
            "protect public signup; use the production widget's Secret Key."
        )
        return False
    return True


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
    if site_key[:2].lower() in {"1x", "2x", "3x"}:
        print(
            "That is a Cloudflare test site key, not a production widget key. "
            "Create a real Turnstile widget and use its Site Key."
        )
        return 1
    while True:
        secret_key = _prompt_key("Turnstile Secret Key")
        if _secret_is_recognised(secret_key):
            break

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
