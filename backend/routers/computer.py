"""REST surface for ARIA's Claude-style computer access.

Two-layer gate: the operator switches (``computer_access_enabled`` /
``computer_allow_shell`` / ``computer_use_enabled``) are admin-only. Once
enabled, any signed-in user manages their OWN expiring session grant —
GET /status, POST /grant and DELETE /grant are session-scoped, in-memory
and expire on their own, so the in-chat Allow card works for students too.
Everything else under /api/computer stays operator-only.

The pointer/keyboard layer lives under /api/computer/use/*. It reuses the
same grant endpoint (scope ``computer_use``) rather than adding a second
grant vocabulary; those action endpoints remain admin/operator surfaces in
accounts mode because /api/computer is an operator prefix in services/gate.py.
"""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from models import database
from services import computer_service, computer_use_service

logger = logging.getLogger(__name__)

router = APIRouter(tags=["computer"])


class GrantRequest(BaseModel):
    scope: str = "computer"  # "computer" | "computer_shell" | "computer_use"
    minutes: int = 120  # 5..240, generous sessions capped


# ── Computer-use actions (discriminated by ``type``) ──────────────────────
class ClickAction(BaseModel):
    type: Literal["click"] = "click"
    x: int
    y: int
    button: Literal["left", "right"] = "left"
    double: bool = False
    app: str | None = None


class MoveAction(BaseModel):
    type: Literal["move"] = "move"
    x: int
    y: int
    app: str | None = None


class DragAction(BaseModel):
    type: Literal["drag"] = "drag"
    x1: int
    y1: int
    x2: int
    y2: int
    app: str | None = None


class ScrollAction(BaseModel):
    type: Literal["scroll"] = "scroll"
    dy: int
    dx: int = 0
    app: str | None = None


class TypeTextAction(BaseModel):
    type: Literal["type"] = "type"
    text: str
    app: str | None = None


class KeyAction(BaseModel):
    type: Literal["key"] = "key"
    key: str
    modifiers: list[str] = Field(default_factory=list)
    app: str | None = None


class FocusAction(BaseModel):
    type: Literal["focus"] = "focus"
    app: str


class ScreenshotAction(BaseModel):
    type: Literal["screenshot"] = "screenshot"
    app: str | None = None


class ListAppsAction(BaseModel):
    type: Literal["list_apps"] = "list_apps"


class FrontmostAction(BaseModel):
    type: Literal["frontmost"] = "frontmost"


class StatusAction(BaseModel):
    type: Literal["status"] = "status"


ComputerUseAction = Annotated[
    ClickAction
    | MoveAction
    | DragAction
    | ScrollAction
    | TypeTextAction
    | KeyAction
    | FocusAction
    | ScreenshotAction
    | ListAppsAction
    | FrontmostAction
    | StatusAction,
    Field(discriminator="type"),
]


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
    if req.scope not in ("computer", "computer_shell", "computer_use"):
        raise HTTPException(400, f"Unknown scope: {req.scope}")
    cfg = database.get_config()
    if req.scope == "computer_shell" and not cfg.get("computer_allow_shell"):
        raise HTTPException(
            403,
            "Shell commands are switched off in Admin → Features — enable them first.",
        )
    if req.scope == "computer_use" and not cfg.get("computer_use_enabled"):
        raise HTTPException(
            403,
            "Computer use is switched off in Admin → Features — enable it first.",
        )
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


# ── Computer use: pointer / keyboard / app focus ──────────────────────────
@router.get("/api/computer/use/status")
async def use_status():
    """Permissions, gates, frontmost app and allowlist — no gate required."""
    return {"ok": True, **computer_use_service.status(database.get_config())}


@router.post("/api/computer/use/action")
async def use_action(action: ComputerUseAction, request: Request):
    user = getattr(request.state, "user", None) or {}
    actor = user.get("username") or "local"
    try:
        result = computer_use_service.execute(
            action.model_dump(exclude_none=True),
            database.get_config(),
            actor=actor,
        )
    except computer_use_service.ComputerUseUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(504, str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        logger.exception("computer-use action failed")
        raise HTTPException(500, f"Computer-use action failed: {exc}") from exc
    return {"ok": True, **result}


@router.post("/api/computer/use/panic")
async def use_panic(request: Request):
    """Revoke the computer-use grant immediately and return a snapshot."""
    user = getattr(request.state, "user", None) or {}
    actor = user.get("username") or "local"
    return {"ok": True, **computer_use_service.panic(actor=actor)}
