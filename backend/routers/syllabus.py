"""Syllabus tracker API — NSW outcomes + student progress (§14A streams)."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from services import syllabus_service as syllabus

router = APIRouter(prefix="/api/v2/syllabus", tags=["syllabus"])


class ProgressRequest(BaseModel):
    kla: str = ""
    stage: str = ""
    code: str = ""
    status: str = "none"


class AdvanceRequest(BaseModel):
    kla: str = ""


@router.get("/overview")
async def syllabus_overview(stage: str | None = None):
    result = syllabus.overview(stage)
    if "error" in result:
        return JSONResponse(status_code=400, content=result)
    return result


@router.get("/outcomes")
async def syllabus_outcomes(kla: str, stage: str):
    return {
        "kla": kla,
        "stage": stage,
        "outcomes": syllabus.outcomes_with_status(kla, stage),
    }


@router.post("/progress")
async def set_progress(req: ProgressRequest):
    result = syllabus.set_status(req.kla, req.stage, req.code, req.status)
    if "error" in result:
        return JSONResponse(status_code=400, content=result)
    return result


@router.get("/stage-map")
async def stage_map():
    """Stages (ES1→S6) + per-subject stream/effective stage for THIS account."""
    from services import stage_service

    return stage_service.stage_map()


@router.post("/advance")
async def advance_subject(req: AdvanceRequest):
    """Promote one subject to the next stage (gated on outcome completion)."""
    from services import stage_service

    result = stage_service.advance(req.kla)
    if "error" in result:
        status = (
            403
            if isinstance(result["error"], dict)
            and result["error"].get("type") == "stage_locked"
            else 400
        )
        return JSONResponse(status_code=status, content=result)
    return result


@router.post("/retreat")
async def retreat_subject(req: AdvanceRequest):
    """Drop one subject back to the grade's base stage. Always allowed —
    stepping DOWN is never gated."""
    from services import stage_service

    result = stage_service.set_stream(req.kla, "standard")
    if "error" in result:
        return JSONResponse(status_code=400, content=result)
    return result
