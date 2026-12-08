"""REST surface for ARIA's Claude-style computer access.

Two-layer gate: the operator switches (``computer_access_enabled`` /
``computer_allow_shell``) are admin-only. Once enabled, any signed-in
user manages their OWN expiring session grant — GET /status, POST /grant
and DELETE /grant are session-scoped, in-memory and expire on their own,
so the in-chat Allow card works for students too. Everything else under
/api/computer stays operator-only.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from models import database
from services import computer_service

router = APIRouter(tags=["computer"])


class GrantRequest(BaseModel):
    scope: str = "computer"  # "computer" | "computer_shell"
    minutes: int = 120  # 5..240, generous sessions capped


class RevokeRequest(BaseModel):
    scope: str = "computer"


@router.get("/api/computer/status")
async def status():
    cfg = database.get_config()
    roots = [
        str(r).replace(str(database.Path.home()), "~")
        for r in computer_service.allowed_roots(cfg)
    ]
    return {
        "enabled": bool(cfg.get("computer_access_enabled")),
        "allow_shell": bool(cfg.get("computer_allow_shell")),
        "roots": roots,
        "grants": computer_service.grants_snapshot(),
    }


@router.post("/api/computer/grant")
async def grant(req: GrantRequest, request: Request):
    if req.scope == "computer_shell" and not database.get_config().get(
        "computer_allow_shell"
    ):
        raise HTTPException(
            403,
            "Shell commands are switched off in Admin → Features — enable them first.",
        )
    if req.scope not in ("computer", "computer_shell"):
        raise HTTPException(400, f"Unknown scope: {req.scope}")
    user = getattr(request.state, "user", None) or {}
    by = user.get("username") or "local"
    try:
        from services.audit import log as audit_log

        audit_log(
            user.get("id"),
            by,
            "computer_grant",
            target=req.scope,
            outcome=f"{req.minutes}min",
        )
    except Exception:
        pass
    return computer_service.grant(req.scope, req.minutes, by=by)


@router.delete("/api/computer/grant")
async def revoke(req: RevokeRequest):
    return {"revoked": computer_service.revoke(req.scope)}
