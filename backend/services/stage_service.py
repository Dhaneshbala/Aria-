"""Stage service — NSW stage resolution, per-subject streams, advancement (§14A).

Single place that decides *what stage the app works at* for a request:

- ``student_stage()`` — the account's base NSW stage, derived from its
  configured school grade (K→ES1, 1-2→S1, 3-4→S2, 5-6→S3, 7-8→S4,
  9-10→S5, 11-12→S6).
- ``streams()`` / ``effective_stage(kla)`` — per-subject "extension"
  streams. A student who has been advanced in a subject works at the
  NEXT stage's content for that subject (the product rule: Stage 4
  extension ⇒ Stage 5 material, Stage 5 extension ⇒ Stage 6, …).
- ``advance(kla)`` — the gated promotion: only allowed when *every*
  syllabus outcome recorded for that subject at its current effective
  stage is ``confident``. Admins bypass the gate.

Data lives in one per-account file (``subject_streams.json`` via the
Stage-2 store partitioning), so two student accounts never share a
stream. Stages only ever move forward; the base stage always comes from
the grade, so moving a student back in Settings immediately re-scopes
every subject.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

# Canonical NSW stage order (Early Stage 1 → Stage 6).
STAGE_ORDER: tuple[str, ...] = ("ES1", "S1", "S2", "S3", "S4", "S5", "S6")

STREAMS = ("standard", "extension")

_LOCK = threading.RLock()


# ── files ────────────────────────────────────────────────────────────────────


def _streams_file() -> Path:
    """Per-account stream file; base path in local mode (single student)."""
    from services.scoping import store_path

    return store_path("subject_streams.json")


def _load_streams() -> dict:
    try:
        p = _streams_file()
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {k: v for k, v in data.items() if k in _klas() and v in STREAMS}
    except Exception as e:
        logger.debug("Streams load failed: %s", e)
    return {}


def _save_streams(data: dict) -> None:
    import json

    try:
        p = _streams_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        logger.debug("Streams save failed: %s", e)


def _klas() -> set[str]:
    try:
        from services.nsw_curriculum_service import get_curriculum_service

        return {k.lower() for k in get_curriculum_service().get_klas()}
    except Exception:
        return set()


# ── stage maths ──────────────────────────────────────────────────────────────


def stage_index(code: str) -> int:
    return STAGE_ORDER.index(code) if code in STAGE_ORDER else -1


def next_stage(code: str) -> str | None:
    i = stage_index(code)
    return STAGE_ORDER[i + 1] if 0 <= i < len(STAGE_ORDER) - 1 else None


def stage_label(code: str) -> str:
    """Country-aware label for a stage band (§14B): 'Stage 4 · Years 7-8'
    for NSW, 'Middle School · Grades 7-8' for the US, '初中 7-8年级' for a
    China student, 'Key Stage 3 · Years 7-8' for England."""
    try:
        from services.profile_service import band_label_for

        return band_label_for(code) or code
    except Exception:
        pass
    try:
        from services.nsw_curriculum_service import NSW_STAGES

        return NSW_STAGES.get(code, {}).get("name", code)
    except Exception:
        return code


def stage_years(code: str) -> str | None:
    """Year-range string for the band, from the country label if present."""
    try:
        from data.country_registry import band_years
        from services.profile_service import get_effective

        years = band_years(get_effective()["country"], code)
        if years:
            return years
    except Exception:
        pass
    try:
        from services.nsw_curriculum_service import NSW_STAGES

        return NSW_STAGES.get(code, {}).get("years")
    except Exception:
        return None


def student_stage() -> str:
    """Base NSW stage for the configured student grade (ES1 fallback)."""
    try:
        from models.database import get_config
        from services.nsw_curriculum_service import get_curriculum_service

        grade = get_config().get("student_grade", "Year 7")
        stage = get_curriculum_service().get_stage_for_grade(grade)
        if stage:
            return stage
    except Exception as e:
        logger.debug("Stage lookup failed: %s", e)
    return "S4"


# ── streams ──────────────────────────────────────────────────────────────────


def streams() -> dict:
    """Per-subject stream map, e.g. {"mathematics": "extension"}."""
    return dict(_load_streams())


def stream_for(kla: str) -> str:
    return _load_streams().get((kla or "").lower(), "standard")


def set_stream(kla: str, stream: str) -> dict:
    """Set one subject's stream. Returns {"ok"} or {"error"}."""
    kla = (kla or "").lower()
    if kla not in _klas():
        return {"error": f"unknown subject: {kla or '(empty)'}"}
    if stream not in STREAMS:
        return {"error": f"stream must be one of {STREAMS}"}
    with _LOCK:
        data = _load_streams()
        if stream == "standard":
            data.pop(kla, None)  # base stage always derives from the grade
        else:
            data[kla] = "extension"
        _save_streams(data)
    return {"ok": True, "kla": kla, "stream": stream}


def effective_stage(kla: str | None = None) -> str:
    """Stage the app should work at for ``kla`` (or globally when None).

    With a subject: the subject's stream bumps the base stage forward
    once. Other subjects — and the base stage itself — are unchanged.
    """
    base = student_stage()
    if not kla:
        return base
    if _load_streams().get(kla.lower()) == "extension":
        bumped = next_stage(base)
        return bumped or base  # already S6 → stays S6
    return base


def is_admin() -> bool:
    """Whether THIS request runs as an admin/superadmin account."""
    try:
        from services import accounts
        from services.scoping import scoped_user

        user = accounts.get_user_by_username(scoped_user() or "")
        return (user or {}).get("role") in ("admin", "superadmin")
    except Exception:
        return False


# ── advancement ──────────────────────────────────────────────────────────────


def completion(kla: str, stage: str) -> dict:
    """Outcome coverage for one subject+stage from the syllabus store."""
    from services import syllabus_service

    OUT = syllabus_service.outcomes_with_status(kla, stage)
    confident = sum(1 for o in OUT if o.get("status") == "confident")
    return {
        "kla": kla.lower(),
        "stage": stage,
        "total": len(OUT),
        "confident": confident,
        "complete": bool(OUT) and confident == len(OUT),
    }


def advance(kla: str) -> dict:
    """Promote one subject to the next stage's content.

    Gate: all outcomes for that subject at its CURRENT effective stage
    are ``confident``. Admins bypass. A subject with no outcomes at the
    current stage (e.g. history before Stage 3) advances freely — there
    is nothing to finish first. Never moves past Stage 6.
    """
    kla = (kla or "").lower()
    current = effective_stage(kla)
    nxt = next_stage(current)
    if not nxt:
        return {"error": f"{stage_label(current)} is already the top stage."}
    cov = completion(kla, current)
    if cov["total"] and not cov["complete"] and not is_admin():
        return {
            "error": {
                "type": "stage_locked",
                "message": (
                    f"Finish all {stage_label(current)} {kla} outcomes first "
                    f"({cov['confident']}/{cov['total']} confident). "
                    f"Mark each outcome confident in the Syllabus tracker."
                ),
            },
            "completion": cov,
        }
    result = set_stream(kla, "extension")
    if "error" in result:
        return result
    result["advanced_to"] = nxt
    result["advanced_to_label"] = stage_label(nxt)
    return result


def stage_map() -> dict:
    """Everything the syllabus UI needs to render stages + streams."""
    base = student_stage()
    strms = _load_streams()
    subjects = []
    for kla in sorted(_klas()):
        eff = effective_stage(kla)
        cov = completion(kla, eff)
        subjects.append(
            {
                "kla": kla,
                "stream": strms.get(kla, "standard"),
                "base_stage": base,
                "effective_stage": eff,
                "effective_label": stage_label(eff),
                "next_stage": next_stage(eff),
                "next_stage_label": stage_label(next_stage(eff) or ""),
                "completion": cov,
                "can_admin_bypass": is_admin(),
            }
        )
    stages = []
    for code in STAGE_ORDER:
        stages.append(
            {
                "code": code,
                "name": stage_label(code),
                "years": stage_years(code),
            }
        )
    try:
        from services.profile_service import get_effective

        country_profile = get_effective()
    except Exception:
        country_profile = {}
    return {
        "student_stage": base,
        "student_label": stage_label(base),
        "stages": stages,
        "subjects": subjects,
        "streams": dict(strms),
        "is_admin": is_admin(),
        "country": country_profile.get("country"),
        "country_name": country_profile.get("country_name"),
        "curriculum_system": country_profile.get("curriculum_system"),
        "language": country_profile.get("language"),
        "grade_label": country_profile.get("grade_label"),
        "ts": time.time(),
    }
