"""Persistent per-IP signup throttle for the public instance.

The online backend runs one worker, but it can restart during a deploy or
incident. An in-memory window would forget completed registrations at that
point. This small JSON-backed window survives restarts. It stores client IPs,
so it lives under the private data directory and never leaves the Mac. Failed
verification/registration attempts release their reservation so a mistyped
Turnstile does not burn a student's quota.
"""

from __future__ import annotations

import json
import logging
import math
import os
import secrets
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 3600.0
MAX_TRACKED_IPS = 10_000
_LOCK = threading.Lock()


def _path() -> Path:
    data_dir = os.environ.get("ARIA_DATA_DIR", "").strip()
    root = Path(data_dir).expanduser() if data_dir else Path.home() / ".aria_data"
    return root / "signup_claims.json"


def _load() -> dict[str, list[list[object]]]:
    path = _path()
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, TypeError) as exc:
        logger.warning("Ignoring unreadable signup throttle file %s: %s", path, exc)
        return {}
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, list[list[object]]] = {}
    for key, entries in raw.items():
        if not isinstance(key, str) or not isinstance(entries, list):
            continue
        valid: list[list[object]] = []
        for entry in entries:
            if (
                isinstance(entry, list)
                and len(entry) == 2
                and isinstance(entry[0], str)
                and isinstance(entry[1], (int, float))
            ):
                valid.append([entry[0], float(entry[1])])
        if valid:
            cleaned[key] = valid
    return cleaned


def _save(data: dict[str, list[list[object]]]) -> None:
    path = _path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(json.dumps(data, separators=(",", ":")))
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(path)
    except OSError as exc:
        # A throttle-storage failure must not take down registration.
        logger.warning("Could not persist signup throttle: %s", exc)


def _prune(data: dict[str, list[list[object]]], now: float) -> None:
    cutoff = now - WINDOW_SECONDS
    for key in list(data):
        data[key] = [entry for entry in data[key] if entry[1] > cutoff]
        if not data[key]:
            del data[key]
    if len(data) > MAX_TRACKED_IPS:
        oldest = sorted(
            data,
            key=lambda key: min(entry[1] for entry in data[key]),
        )
        for key in oldest[: len(data) - MAX_TRACKED_IPS]:
            del data[key]


def claim(remote_ip: str, limit: int) -> tuple[int, str | None]:
    """Reserve one slot; return (retry_after, token) or (0, None) if disabled."""
    if limit <= 0:
        return 0, None
    key = remote_ip or "unknown"
    now = time.time()
    with _LOCK:
        data = _load()
        _prune(data, now)
        entries = data.setdefault(key, [])
        if len(entries) >= limit:
            oldest = min(entry[1] for entry in entries)
            return max(1, math.ceil(WINDOW_SECONDS - (now - oldest))), None
        token = secrets.token_hex(12)
        entries.append([token, now])
        _save(data)
        return 0, token


def release(remote_ip: str, token: str | None) -> None:
    if not token:
        return
    key = remote_ip or "unknown"
    now = time.time()
    with _LOCK:
        data = _load()
        _prune(data, now)
        entries = data.get(key)
        if not entries:
            return
        remaining = [entry for entry in entries if entry[0] != token]
        if remaining:
            data[key] = remaining
        else:
            data.pop(key, None)
        _save(data)


def reset() -> None:
    """Test/helper hook: remove the persisted window."""
    with _LOCK:
        try:
            _path().unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Could not clear signup throttle: %s", exc)
