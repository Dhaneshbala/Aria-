"""UI-entered provider secrets — one store per data dir.

Admin → AI Provider Keys writes here; values merge into the live settings
instance (apply immediately — no restart). `.env` stays the command-line
home for keys; a value stored here (the newest edit surface) overrides the
env fallback, and clearing the UI key removes it so `.env` applies again on
next restart.

Guarantees: 0600 file perms, full values never returned by any endpoint
(masked tails only), never written to logs or ledgers, per-data-dir (main
and pilot stay independent).
"""

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

# Whitelist — settings field names a superadmin may set from the UI.
KEY_FIELDS = {
    "openrouter_api_key",
    "anthropic_api_key",
    "google_api_key",
    "nvidia_api_key",
    "poolside_api_key",
    # Reserved: cloud voice provider is not wired yet; the slot exists so
    # the key has one home when the Fish Audio adapter lands.
    "fish_audio_api_key",
}
CONSENT_FIELD = "aria_cloud_consent"  # bool — same gate as ARIA_CLOUD_CONSENT=1
_MAX_LEN = 768


def _path() -> Path:
    try:
        from models.database import DATA_DIR

        base = Path(DATA_DIR)
    except Exception:
        base = Path(os.environ.get("ARIA_DATA_DIR", "data"))
    return base / "secrets.json"


def load() -> dict:
    """Stored secrets, {} when absent/corrupt (never raises)."""
    p = _path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning("secrets.json unreadable (starting clean): %s", e)
        return {}


def _save(data: dict) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(p)
    try:
        os.chmod(p, 0o600)
    except Exception as e:
        logger.debug("chmod 0600 on secrets.json failed: %s", e)


def apply_to_settings() -> int:
    """Push stored values into the live settings instance. Returns count."""
    data = load()
    from config.settings import settings

    applied = 0
    for field in KEY_FIELDS | {CONSENT_FIELD}:
        if field not in data:
            continue
        val = data[field]
        if field == CONSENT_FIELD:
            setattr(settings, field, bool(val))
            applied += 1
        else:
            raw = str(val or "").strip()
            if not raw:
                continue  # empty → env fallback governs
            setattr(settings, field, raw)
            applied += 1
    return applied


def set_key(field: str, value) -> dict:
    """Store/clear one whitelisted field and apply it live.

    "" / None (for key fields) clears the stored value (env fallback returns
    on next restart). Returns {field, set, tail}; raises ValueError for
    unknown fields or oversized values. Full key NEVER leaves this module.
    """
    field = str(field or "").strip()
    if field not in KEY_FIELDS and field != CONSENT_FIELD:
        raise ValueError(f"Unknown key field: {field}")
    from config.settings import settings

    data = load()
    if field == CONSENT_FIELD:
        stored = bool(value)
        data[field] = stored
        setattr(settings, field, stored)
        _save(data)
        return {"field": field, "set": stored, "tail": ""}
    raw = "" if value is None else str(value).strip()
    if len(raw) > _MAX_LEN:
        raise ValueError("Key too long (max 768 chars)")
    if not raw:
        data.pop(field, None)
        # Clearing lives the stored key off. A .env-provided value returns
        # after restart; say so in the UI note.
        setattr(settings, field, "")
        set_flag = False
        tail = ""
    else:
        data[field] = raw
        setattr(settings, field, raw)
        set_flag = True
        tail = raw[-4:] if len(raw) >= 4 else raw
    _save(data)
    return {"field": field, "set": set_flag, "tail": tail}


def status() -> dict:
    """Masked overview for the admin UI — tails only, never full values.

    `set`/`tail` reflect the EFFECTIVE value (stored-UI key or `.env`
    fallback merged in settings); `stored` says whether the UI store itself
    holds that key.
    """
    data = load()
    from config.settings import settings

    keys = {}
    for f in sorted(KEY_FIELDS):
        effective = str(getattr(settings, f, "") or "")
        keys[f] = {
            "set": bool(effective),
            "tail": effective[-4:] if effective else "",
            "stored": f in data and bool(str(data[f] or "").strip()),
        }
    return {
        "keys": keys,
        # Effective consent = stored toggle OR .env value (merged view).
        "cloud_consent": bool(getattr(settings, "aria_cloud_consent", False)),
    }
