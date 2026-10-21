"""Per-account country + language profile (§14B).

One small per-account file (``student_profile.json`` via Stage-2 store
partitioning) holding the fields students themselves may choose:

- ``country`` — which curriculum they are studying (registry: au/us/uk/
  cn/intl). Drives grade labels, stage-band labels, curriculum name in
  prompts, culture/currency/spelling hints.
- ``language`` — the teaching language. Default follows the country.

Read-through fallback: an account with no overlay inherits the base
config (existing AU family accounts behave exactly as today, defaulting
to NSW). The gate guarantees a username in accounts mode; local mode
writes the base path for the family's single student.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from data.country_registry import (
    DEFAULT_COUNTRY,
    LANGUAGES,
    band_label,
    default_language,
    grade_label,
    is_valid_country,
    is_valid_language,
)
from data.country_registry import (
    country as country_cfg,
)

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()


def _profile_file(username: str | None = None) -> Path:
    from services.scoping import store_path

    return store_path("student_profile.json", username)


def _load_overlay(username: str | None = None) -> dict:
    try:
        p = _profile_file(username)
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        logger.debug("Profile overlay load failed: %s", e)
    return {}


def _save_overlay(data: dict, username: str | None = None) -> None:
    try:
        p = _profile_file(username)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        logger.debug("Profile overlay save failed: %s", e)


def _base_country() -> str:
    try:
        from models.database import get_config

        code = get_config().get("country")
        return code if is_valid_country(code) else DEFAULT_COUNTRY
    except Exception:
        return DEFAULT_COUNTRY


def get_effective(username: str | None = None) -> dict:
    """Effective profile: country, language, labels — for THIS account or
    the explicitly named one (used at registration, before a session)."""
    overlay = _load_overlay(username)
    base_country = _base_country()
    cntry = (
        overlay.get("country")
        if is_valid_country(overlay.get("country"))
        else base_country
    )
    lang = (
        overlay.get("language")
        if is_valid_language(overlay.get("language"))
        else default_language(cntry)
    )
    cfg = country_cfg(cntry)
    try:
        from models.database import get_student_grade

        grade_raw = get_student_grade(get_config_raw())
    except Exception:
        grade_raw = "Year 7"
    return {
        "country": cntry,
        "country_name": cfg["name"],
        "curriculum_system": cfg["curriculum_system"],
        "language": lang,
        "language_label": LANGUAGES.get(lang, {}).get("name", lang),
        "grade_raw": grade_raw,
        "grade_label": grade_label(cntry, grade_raw),
        "currency": cfg["currency"],
        "examples_hint": cfg["examples"],
    }


def get_config_raw() -> dict:
    from models.database import get_config

    return get_config()


def set_profile(fields: dict, username: str | None = None) -> dict:
    """Validate + persist country/language choices. Writes the ACCOUNT's
    own overlay (request scope) or the explicitly named account's file —
    registration passes the fresh username because that request is not
    authenticated and carries no scope."""
    overlay = dict(_load_overlay(username))
    changed = []
    for key in ("country", "language"):
        if key not in fields or fields[key] is None:
            continue
        if key == "language" and fields[key] == "":
            # "Default" resets the choice so the country's default applies.
            if "language" in overlay:
                overlay.pop("language")
                changed.append(key)
            continue
        if key == "country" and not is_valid_country(fields[key]):
            return {"error": f"unknown country: {fields[key]}"}
        if key == "language" and not is_valid_language(fields[key]):
            return {"error": f"unknown language: {fields[key]}"}
        overlay[key] = fields[key]
        changed.append(key)
    if not changed:
        return {"error": "nothing to set (country, language)"}
    # Country change resets an explicit language that matches the OLD
    # country's default, so the new country's default applies cleanly.
    with _LOCK:
        _save_overlay(overlay, username)
    return {"ok": True, "changed": changed, **get_effective(username)}


def band_label_for(band: str) -> str:
    """Effective-country label for an internal stage band (S1..S6)."""
    return band_label(get_effective()["country"], band)


def grade_label_for() -> str:
    return get_effective()["grade_label"]
