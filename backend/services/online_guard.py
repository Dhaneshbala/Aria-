"""Online safety guard — hard-disable local tools on a tunneled instance.

When ARIA is exposed through ngrok/Cloudflare, every request can *look*
local: the tunnel terminates on this Mac and forwards to 127.0.0.1, so
``request.client.host`` is loopback (and the agent router's loopback
exemptions would happily allow shell/file calls). Client-IP checks are
therefore not a security boundary.

The boundary is this environment switch:

- ``ARIA_LOCAL_TOOLS=0`` (also false/off/no) means the process is the
  online instance. Requests under ``/api/computer*`` and ``/api/agent*``
  are rejected with a JSON 403 before any router can act.
- ``ARIA_COMPUTER_DISABLED=1`` / ``ARIA_COMPUTER_USE_DISABLED=1`` keep
  computer use off even for in-process callers (the orchestrator checks
  :func:`computer_allowed` too).

Default (flags unset) behaviour is exactly the local app: everything is
allowed and the middleware is a pass-through. The flags are read per
request so tests and config reloads do not need to rebuild the app.
"""

from __future__ import annotations

import logging
import os

from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

LOCAL_TOOLS_DISABLED_DETAIL = "Local tools are disabled on this instance."

# Anything under these roots is a local-tool or operator surface. This
# deliberately includes siblings such as /api/agent-tasks (prefix match) and
# the older background-agent folder reader (which can walk the Mac's
# filesystem). /api/system and /api/backup are also local-only: they expose
# machine paths, logs and archive download/restore, which must never cross
# the public tunnel. Admin user management stays available under /api/admin.
BLOCKED_PREFIXES = (
    "/api/computer",
    "/api/agent",
    "/api/intelligence/agents",
    "/api/system",
    "/api/backup",
)

_OFF_VALUES = frozenset({"0", "false", "off", "no"})
_ON_VALUES = frozenset({"1", "true", "yes", "on"})


def _env_value(name: str) -> str | None:
    raw = os.environ.get(name)
    if raw is None:
        return None
    value = raw.strip()
    return value or None


def local_tools_allowed() -> bool:
    """False only when ARIA_LOCAL_TOOLS is explicitly 0/false/off/no."""
    raw = _env_value("ARIA_LOCAL_TOOLS")
    if raw is None:
        return True
    return raw.lower() not in _OFF_VALUES


def _flag_enabled(name: str) -> bool:
    raw = _env_value(name)
    return raw is not None and raw.lower() in _ON_VALUES


def computer_allowed() -> bool:
    """True only when files/browser/computer context are permitted."""
    return local_tools_allowed() and not _flag_enabled("ARIA_COMPUTER_DISABLED")


def computer_use_allowed() -> bool:
    """True only when pointer/keyboard/app-focus actions are permitted."""
    return computer_allowed() and not _flag_enabled("ARIA_COMPUTER_USE_DISABLED")


def is_blocked_path(path: str) -> bool:
    """Prefix match for the operator/agent surfaces (see BLOCKED_PREFIXES)."""
    return any(path.startswith(prefix) for prefix in BLOCKED_PREFIXES)


class OnlineGuardMiddleware:
    """Pure-ASGI guard: reject local-tool paths before routing.

    Registered so Starlette's CORSMiddleware wraps it — the JSON 403 (and
    a preflight's 200) therefore carries the normal CORS headers. OPTIONS
    is passed through so browsers can complete preflight; the actual
    GET/POST is still rejected.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope.get("type") == "http"
            and scope.get("method", "GET").upper() != "OPTIONS"
            and not local_tools_allowed()
            and is_blocked_path(scope.get("path", ""))
        ):
            logger.warning(
                "Online guard blocked local-tool request: %s %s",
                scope.get("method", "GET"),
                scope.get("path", ""),
            )
            response = JSONResponse(
                status_code=403,
                content={"detail": LOCAL_TOOLS_DISABLED_DETAIL},
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def install(app) -> None:
    """Register the guard. Add this BEFORE CORSMiddleware in main.py."""
    app.add_middleware(OnlineGuardMiddleware)
