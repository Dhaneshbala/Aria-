"""Syllabus tracker — NSW outcomes with per-student progress.

Curriculum content comes from NSWCurriculumService (read-only); this module
stores only the student's status per outcome: none | learning | confident.
"""

import json
import logging
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

STATUSES = ("none", "learning", "confident")

# Module-level lock: status writes come from the UI and chat flows; without
# it concurrent updates race (last-writer-wins) and progress rows vanish.
_LOCK = threading.RLock()


def _data_file() -> Path:
    """Per-account progress file (§14A: the advance gate is per student)."""
    from services.scoping import store_path

    return store_path("syllabus_progress.json")


def _load() -> dict:
    try:
        p = _data_file()
        if p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception as e:
        logger.debug("Syllabus progress load failed: %s", e)
    return {"progress": {}}


def _save(data: dict) -> None:
    try:
        p = _data_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        logger.debug("Syllabus progress save failed: %s", e)


def _key(kla: str, stage: str, code: str) -> str:
    return f"{kla}:{stage}:{code}"


def student_stage() -> str:
    """Stage for the configured student grade (→ stage_service, §14A)."""
    from services.stage_service import student_stage as _student_stage

    return _student_stage()


def set_status(kla: str, stage: str, code: str, status: str) -> dict:
    if status not in STATUSES:
        return {"error": f"status must be one of {STATUSES}"}
    if not (kla and stage and code):
        return {"error": "kla, stage and code are required"}
    with _LOCK:
        data = _load()
        data["progress"][_key(kla, stage, code)] = {
            "status": status,
            "updated_at": time.time(),
        }
        _save(data)
    return {"ok": True}


def outcomes_with_status(kla: str, stage: str) -> list[dict]:
    """Curriculum outcomes merged with saved statuses."""
    from services.nsw_curriculum_service import get_curriculum_service

    svc = get_curriculum_service()
    codes = svc.get_outcomes(kla, stage) or []
    saved = _load()["progress"]
    return [
        {
            "code": code,
            "status": saved.get(_key(kla, stage, code), {}).get("status", "none"),
        }
        for code in codes
    ]


def _stage_code(stage: str | None) -> str:
    """Normalise a user-supplied stage ('S4', 'Stage 4', 'Early Stage 1')
    to a known code; returns '' when unknown."""
    raw = (stage or "").strip()
    if not raw:
        return ""
    from services.stage_service import STAGE_ORDER

    if raw in STAGE_ORDER:
        return raw
    if raw.lower() in ("early stage 1", "es1"):
        return "ES1"
    import re as _re

    m = _re.match(r"(?i)^stage\s*([1-6])$", raw)
    if m:
        return f"S{m.group(1)}"
    # Anything else is a GRADE ('Year 9', 11) — map it as one.
    from services.nsw_curriculum_service import get_curriculum_service

    nsw = get_curriculum_service().get_stage_for_grade(raw)
    if nsw in STAGE_ORDER:
        return nsw
    return ""


def overview(stage: str | None = None) -> dict:
    """Per-KLA coverage for a stage (defaults to the student's).

    Details the caller's per-subject stream so the UI can show which
    subject works above its base stage, plus what finishing unlocks.
    """
    from services.nsw_curriculum_service import get_curriculum_service
    from services.stage_service import (
        effective_stage,
        stage_label,
        stage_map,
        stage_years,
        stream_for,
    )

    svc = get_curriculum_service()
    code = _stage_code(stage)
    if stage and not code:
        return {"error": f"unknown stage: {stage}"}
    stage = code or student_stage()
    klas = svc.get_klas() or {}
    saved = _load()["progress"]
    subjects = []
    for kla in sorted(klas):
        codes = svc.get_outcomes(kla, stage) or []
        counts = {"none": 0, "learning": 0, "confident": 0}
        for out_code in codes:
            st = saved.get(_key(kla, stage, out_code), {}).get("status", "none")
            counts[st if st in counts else "none"] += 1
        total = len(codes)
        stream = stream_for(kla)
        subjects.append(
            {
                "kla": kla,
                "name": klas[kla].get("name", kla)
                if isinstance(klas[kla], dict)
                else str(klas[kla]),
                "stage": stage,
                "total": total,
                "confident": counts["confident"],
                "learning": counts["learning"],
                "pct": round(100 * counts["confident"] / total) if total else 0,
                "stream": stream,
                "effective_stage": effective_stage(kla),
                "effective_label": stage_label(effective_stage(kla)),
                "is_own_stage": effective_stage(kla) == stage,
            }
        )
    smap = stage_map()
    return {
        "stage": stage,
        "stage_label": stage_label(stage),
        "stage_years": stage_years(stage),
        "subjects": subjects,
        "student_stage": smap["student_stage"],
        "stages": smap["stages"],
        "streams": smap["streams"],
        "is_admin": smap["is_admin"],
    }
