"""Agent-task router — submit and manage background AI jobs.

The service runs one task at a time on a persistent worker thread (16 GB
Mac: one local model resident). Endpoints are synchronous ``def`` functions
so FastAPI runs the small JSON/file work in its threadpool instead of
blocking the event loop.
"""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from services import gate, request_scope
from services.agent_task_service import (
    AgentTaskError,
    QueueFullError,
    TaskNotFinishedError,
    TaskNotFoundError,
    get_service,
)

router = APIRouter(prefix="/api/agent-tasks", tags=["agent-tasks"])


class AgentTaskCreate(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000)
    title: str | None = Field(default=None, min_length=1, max_length=80)
    mode: Literal["normal", "think", "fast", "socratic", "hype"] = "normal"
    plan_only: bool = False


def _owner(request: Request) -> str:
    """Account username; ``local-owner`` in local mode (gate convention).

    The gate middleware always resolves ``request.state.user``; the
    ContextVar fallback keeps the router usable when mounted standalone
    (tests, tooling) before the accounts schema exists.
    """
    try:
        return gate.current_user(request)["username"]
    except Exception:
        return request_scope.current_username()


def _http_error(exc: AgentTaskError) -> HTTPException:
    if isinstance(exc, TaskNotFoundError):
        return HTTPException(404, str(exc))
    if isinstance(exc, TaskNotFinishedError):
        return HTTPException(409, str(exc))
    if isinstance(exc, QueueFullError):
        return HTTPException(429, str(exc))
    return HTTPException(400, str(exc))


@router.post("", status_code=201)
def create_agent_task(body: AgentTaskCreate, request: Request):
    try:
        return get_service().submit(
            prompt=body.prompt,
            title=body.title,
            mode=body.mode,
            owner=_owner(request),
            plan_only=body.plan_only,
        )
    except AgentTaskError as exc:
        raise _http_error(exc) from exc


@router.get("")
def list_agent_tasks(request: Request):
    return {"tasks": get_service().list_tasks(owner=_owner(request))}


@router.get("/{task_id}")
def get_agent_task(task_id: str, request: Request):
    try:
        return get_service().get_task(task_id, owner=_owner(request))
    except AgentTaskError as exc:
        raise _http_error(exc) from exc


@router.post("/{task_id}/retry", status_code=201)
def retry_agent_task(task_id: str, request: Request):
    try:
        return get_service().retry(task_id, owner=_owner(request))
    except AgentTaskError as exc:
        raise _http_error(exc) from exc


@router.post("/{task_id}/approve", status_code=201)
def approve_agent_task(task_id: str, request: Request):
    try:
        return get_service().approve(task_id, owner=_owner(request))
    except AgentTaskError as exc:
        raise _http_error(exc) from exc


@router.post("/{task_id}/cancel")
def cancel_agent_task(task_id: str, request: Request):
    try:
        return get_service().cancel(task_id, owner=_owner(request))
    except AgentTaskError as exc:
        raise _http_error(exc) from exc


@router.delete("/{task_id}")
def delete_agent_task(task_id: str, request: Request):
    try:
        get_service().delete(task_id, owner=_owner(request))
    except AgentTaskError as exc:
        raise _http_error(exc) from exc
    return {"deleted": True, "id": task_id}


@router.delete("")
def clear_finished_agent_tasks(request: Request):
    deleted = get_service().clear_finished(owner=_owner(request))
    return {"deleted": deleted}


# Eagerly load the persisted task file when the app imports this router, so
# orphaned queued/running tasks are marked as errors at startup (not on the
# first page view). The worker thread still starts lazily on first submit.
get_service()
