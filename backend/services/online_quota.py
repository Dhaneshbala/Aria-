"""Online load control — per-account chat quotas + one-generation cap.

Two independent mechanisms protect the 16 GB Mac when ARIA is tunneled:

1. **Chat quotas** (``ARIA_CHAT_HOURLY_QUOTA`` / ``ARIA_CHAT_DAILY_QUOTA``)
   are sliding-window counters keyed by the authenticated account. Counts
   live in ``<ARIA_DATA_DIR>/chat_quota.json`` so they survive a restart.
   Unset or 0 disables a window. IO errors fail open (logged warning): a
   broken quota file must never lock a student out of studying.

2. **A global concurrency cap** (``ARIA_ONLINE_MAX_CONCURRENT``) allows at
   most N generations in flight. Extra requests wait up to
   ``ARIA_ONLINE_QUEUE_WAIT`` seconds (default 10), then get a clear 429
   with ``Retry-After``. The semaphore is created per running event loop
   (pytest and any future worker loop get their own); unset/0 is a no-op.

The local app — flags unset — behaves exactly as before: no file reads,
no waiting, no 429s.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import threading
import time
import weakref
from pathlib import Path

logger = logging.getLogger(__name__)

_HOUR_SECONDS = 3600
_DAY_SECONDS = 86400
_QUOTA_FILENAME = "chat_quota.json"
_DEFAULT_QUEUE_WAIT = 10.0

_file_lock = threading.RLock()
_semaphore_lock = threading.RLock()
# (id(loop), limit) -> (weakref to loop, semaphore). The weakref lets a
# finished pytest event loop be collected and its semaphore dropped.
_semaphores: dict[tuple[int, int], tuple[weakref.ref, asyncio.Semaphore]] = {}
_stats_lock = threading.RLock()
_active_generations = 0
_peak_generations = 0
_rejected_total = 0


# ── Environment parsing ──────────────────────────────────────────────────────


def _env_int(name: str, default: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(float(raw.strip()))
    except (TypeError, ValueError):
        logger.warning("Invalid %s=%r — using %d", name, raw, default)
        return default
    return max(0, value)


def hourly_limit() -> int:
    return _env_int("ARIA_CHAT_HOURLY_QUOTA")


def daily_limit() -> int:
    return _env_int("ARIA_CHAT_DAILY_QUOTA")


def max_concurrent() -> int:
    return _env_int("ARIA_ONLINE_MAX_CONCURRENT")


def queue_wait_seconds() -> float:
    raw = os.environ.get("ARIA_ONLINE_QUEUE_WAIT")
    if raw is None or not raw.strip():
        return _DEFAULT_QUEUE_WAIT
    try:
        return max(0.0, float(raw.strip()))
    except (TypeError, ValueError):
        logger.warning(
            "Invalid ARIA_ONLINE_QUEUE_WAIT=%r — using %.0fs",
            raw,
            _DEFAULT_QUEUE_WAIT,
        )
        return _DEFAULT_QUEUE_WAIT


def _acquired_slot() -> None:
    global _active_generations, _peak_generations
    with _stats_lock:
        _active_generations += 1
        _peak_generations = max(_peak_generations, _active_generations)


def _released_slot() -> None:
    global _active_generations
    with _stats_lock:
        _active_generations = max(0, _active_generations - 1)


def _rejected_slot() -> None:
    global _rejected_total
    with _stats_lock:
        _rejected_total += 1


def load_snapshot() -> dict[str, int | float]:
    """Small, non-secret dashboard snapshot for /api/health and admin UI."""
    with _stats_lock:
        return {
            "active_generations": _active_generations,
            "peak_generations": _peak_generations,
            "rejected_total": _rejected_total,
            "max_concurrent": max_concurrent(),
            "queue_wait_seconds": queue_wait_seconds(),
        }


def data_dir() -> Path:
    raw = os.environ.get("ARIA_DATA_DIR")
    if raw is not None and raw.strip():
        return Path(raw.strip()).expanduser()
    try:
        from models.database import DATA_DIR

        return Path(DATA_DIR)
    except Exception:  # pragma: no cover — import guard for standalone use
        return Path.home() / ".aria_data"


def quota_file_path() -> Path:
    return data_dir() / _QUOTA_FILENAME


def _retry_after(oldest: float, now: float, window: int) -> int:
    remaining = oldest + window - now
    return min(window, max(1, math.ceil(remaining)))


# ── Per-account sliding-window quotas ────────────────────────────────────────


class ChatQuota:
    """File-backed sliding-window counter for one quota store."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path).expanduser() if path is not None else quota_file_path()

    def check(self, user_key: str, now: float | None = None) -> tuple[bool, int, str]:
        """Return ``(allowed, retry_after_seconds, reason)``.

        Allowed requests consume one slot. Rejected requests do not.
        """
        hourly = hourly_limit()
        daily = daily_limit()
        if hourly <= 0 and daily <= 0:
            return True, 0, ""

        key = str(user_key or "").strip() or "anonymous"
        current = time.time() if now is None else float(now)

        with _file_lock:
            users = self._load(current)
            stamps = users.get(key, [])
            in_hour = [ts for ts in stamps if ts > current - _HOUR_SECONDS]
            in_day = [ts for ts in stamps if ts > current - _DAY_SECONDS]

            if hourly > 0 and len(in_hour) >= hourly:
                return (
                    False,
                    _retry_after(min(in_hour), current, _HOUR_SECONDS),
                    "hourly",
                )
            if daily > 0 and len(in_day) >= daily:
                return False, _retry_after(min(in_day), current, _DAY_SECONDS), "daily"

            stamps.append(current)
            users[key] = stamps
            self._save(users)
        return True, 0, ""

    def _load(self, now: float) -> dict[str, list[float]]:
        try:
            raw = self.path.read_text(encoding="utf-8")
            payload = json.loads(raw) if raw.strip() else {}
        except FileNotFoundError:
            return {}
        except Exception as e:
            logger.warning(
                "Chat quota store %s could not be read (%s) — failing open",
                self.path,
                e,
            )
            return {}

        if not isinstance(payload, dict):
            logger.warning(
                "Chat quota store %s has an invalid shape — failing open", self.path
            )
            return {}
        users_raw = payload.get("users")
        if not isinstance(users_raw, dict):
            logger.warning(
                "Chat quota store %s has no users map — failing open", self.path
            )
            return {}

        cutoff = now - _DAY_SECONDS
        users: dict[str, list[float]] = {}
        for key, values in users_raw.items():
            if not isinstance(values, list):
                continue
            stamps = [
                float(ts)
                for ts in values
                if isinstance(ts, (int, float))
                and not isinstance(ts, bool)
                and float(ts) > cutoff
            ]
            if stamps:
                users[str(key)] = stamps
        return users

    def _save(self, users: dict[str, list[float]]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = json.dumps({"users": users}, separators=(",", ":"))
            tmp = self.path.with_name(f".{self.path.name}.tmp")
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception as e:
            # Fail open: the check already succeeded. Losing the write only
            # grants the student extra messages; it never blocks them.
            logger.warning(
                "Chat quota store %s could not be written (%s) — failing open",
                self.path,
                e,
            )


def check_chat_quota(user_key: str, now: float | None = None) -> tuple[bool, int, str]:
    """Module-level convenience wrapper around :class:`ChatQuota`."""
    return ChatQuota().check(user_key, now=now)


# ── Global generation concurrency cap ───────────────────────────────────────


class ConcurrencyLimitError(RuntimeError):
    """Raised when the online instance is saturated past the queue wait."""

    status_code = 429

    def __init__(self, limit: int, retry_after: int = 1) -> None:
        self.limit = limit
        self.retry_after = max(1, int(retry_after))
        super().__init__(
            "ARIA is at its online capacity right now. "
            "Please wait a moment and send your message again."
        )


class GenerationSlot:
    """A held concurrency slot. ``release`` is idempotent and never raises."""

    def __init__(self, semaphore: asyncio.Semaphore | None = None) -> None:
        self._semaphore = semaphore
        self._released = False

    @property
    def held(self) -> bool:
        return self._semaphore is not None and not self._released

    def release(self) -> None:
        if self._semaphore is None or self._released:
            return
        self._released = True
        self._semaphore.release()
        _released_slot()


def _semaphore_for(limit: int) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    key = (id(loop), limit)
    with _semaphore_lock:
        for existing, (loop_ref, _sem) in list(_semaphores.items()):
            if loop_ref() is None:
                _semaphores.pop(existing, None)
        entry = _semaphores.get(key)
        if entry is not None and entry[0]() is loop:
            return entry[1]
        semaphore = asyncio.Semaphore(limit)
        _semaphores[key] = (weakref.ref(loop), semaphore)
        return semaphore


async def acquire_generation_slot() -> GenerationSlot:
    """Acquire a generation slot, waiting up to the configured queue time.

    Raises :class:`ConcurrencyLimitError` (HTTP 429) instead of queueing
    forever. When the cap is unset/0 this returns an inert slot.
    """
    limit = max_concurrent()
    if limit <= 0:
        return GenerationSlot()

    semaphore = _semaphore_for(limit)
    wait = queue_wait_seconds()
    try:
        if wait <= 0:
            if semaphore.locked():
                _rejected_slot()
                raise ConcurrencyLimitError(limit)
            await semaphore.acquire()
        else:
            await asyncio.wait_for(semaphore.acquire(), timeout=wait)
    except TimeoutError:
        _rejected_slot()
        raise ConcurrencyLimitError(
            limit, retry_after=max(1, math.ceil(wait))
        ) from None
    _acquired_slot()
    return GenerationSlot(semaphore)


# Friendly aliases for callers/tests that prefer the shorter name.
acquire_slot = acquire_generation_slot
check_quota = check_chat_quota
