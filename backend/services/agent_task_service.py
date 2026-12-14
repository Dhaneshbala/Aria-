"""Background agent tasks — long AI jobs, queued and run one at a time.

Why one at a time
─────────────────
ARIA targets a 16 GB M4. Only one generation model fits comfortably in
memory, so a second concurrent agent would page the first model out (or
thrash unified memory) and make both jobs slower. This service therefore
keeps a single persistent worker thread and a FIFO queue: submit returns a
task handle immediately, the worker runs each prompt through the normal
``orchestrate()`` pipeline (SSE frames), and the UI polls for progress.

The worker executes ``asyncio.run`` in its own thread, so callers never
need an event loop and the FastAPI request path stays non-blocking apart
from a small JSON write. Each task gets its own conversation id, and
``persist=True`` means the finished conversation is saved exactly like a
normal chat — the "Open conversation" button in the UI jumps straight to
it.

Cancellation is cooperative: the flag is checked between SSE frames (a
model call already in flight cannot be interrupted safely). A per-task
timeout guarantees a task can never stay in ``running`` forever.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import queue
import tempfile
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from services import request_scope

logger = logging.getLogger(__name__)

MODES = ("normal", "think", "fast", "socratic", "hype")
ACTIVE = frozenset({"queued", "running"})
FINISHED = frozenset({"done", "error", "cancelled"})

MAX_QUEUED = 10
MAX_FINISHED = 50
LOG_LIMIT = 50
DEFAULT_TIMEOUT = 900.0
MAX_PROMPT = 8000

_PLAN_PROMPT = (
    "You are in PLAN-ONLY mode for a background task. Do not use computer, "
    "shell, file or browser-control tools and do not make any changes. "
    "Return a clear numbered plan with assumptions and risks, then stop. "
    "The user must approve the plan before any work is executed.\n\n"
    "ORIGINAL REQUEST:\n{prompt}"
)


class AgentTaskError(Exception):
    """Base class for user-visible agent-task failures."""


class InvalidTaskError(AgentTaskError, ValueError):
    """The submitted task is not valid (blank/long prompt, bad mode)."""


class QueueFullError(AgentTaskError):
    """The queue already holds the maximum number of waiting tasks."""


class TaskNotFoundError(AgentTaskError, LookupError):
    """No task with that id (or it belongs to another account)."""


class TaskNotFinishedError(AgentTaskError):
    """Only finished tasks can be deleted; running tasks must be cancelled."""


# ── Orchestrator hook ─────────────────────────────────────────────────────────
# A module-level reference so tests can replace it with a fake async
# generator. Imported lazily: this module is also loaded by the API process
# before any model stack is needed.


def _default_orchestrate(**kwargs: Any):
    from services.orchestrator import orchestrate as _orchestrate

    return _orchestrate(**kwargs)


orchestrate = _default_orchestrate


# ── Helpers ───────────────────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _default_data_file() -> Path:
    from models.database import DATA_DIR

    return DATA_DIR / "agent_tasks.json"


def _app_config() -> dict[str, Any]:
    """The saved app config, matching a normal chat turn.

    ``orchestrate(persist=True)`` only saves the turn when ``memory_enabled``
    is on, and model/memory/KB routing reads the same config. Without it the
    agents would run with an empty config and silently skip persistence.
    """
    try:
        from models.database import get_config

        return get_config()
    except Exception:
        return {}


def _coerce_timeout(value: float | None) -> float:
    if value is None:
        raw = os.environ.get("ARIA_AGENT_TASK_TIMEOUT", str(DEFAULT_TIMEOUT))
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = DEFAULT_TIMEOUT
    try:
        value = float(value)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT
    return value if value > 0 else DEFAULT_TIMEOUT


def _default_title(prompt: str) -> str:
    text = " ".join(prompt.split())
    return text[:60] + ("…" if len(text) > 60 else "")


def _approved_prompt(original: str, plan: str) -> str:
    """Carry the approved plan into a fresh follow-up task (bounded)."""
    header = (
        "Execute the approved plan below for the original request. Follow the "
        "plan, and stop to explain instead of guessing if a step is unsafe, "
        "unclear or fails.\n\nORIGINAL REQUEST:\n"
    )
    middle = "\n\nAPPROVED PLAN:\n"
    footer = "\n\nThis plan was explicitly approved by the user."
    room = max(0, MAX_PROMPT - len(header) - len(middle) - len(footer))
    # Preserve at least a useful slice of both halves when either the request
    # or the model's plan is near the 8k limit. If one side is short the other
    # gets the remaining budget.
    plan_budget = min(len(plan), max(1_000, room // 2))
    original_budget = min(len(original), max(0, room - plan_budget))
    plan_budget = min(len(plan), max(0, room - original_budget))
    return header + original[:original_budget] + middle + plan[:plan_budget] + footer


def _parse_frame(frame: str) -> dict[str, Any] | None:
    """Extract one JSON payload from an orchestrator SSE frame."""
    if not isinstance(frame, str):
        return None
    for line in frame.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        raw = line[5:].strip()
        if not raw or raw == "[DONE]":
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None
    return None


def _tool_detail(content: Any) -> str:
    """Short human-readable tool summary for the log (never the full payload)."""
    try:
        if isinstance(content, str):
            text = content
        else:
            text = json.dumps(content, ensure_ascii=False)
    except Exception:
        text = str(content)
    return text[:400]


class AgentTaskService:
    """Thread-safe task queue: submit / list / get / cancel / delete."""

    def __init__(
        self,
        data_file: Path | str | None = None,
        timeout: float | None = None,
        max_queued: int = MAX_QUEUED,
        max_finished: int = MAX_FINISHED,
    ) -> None:
        self._data_file = (
            Path(data_file) if data_file is not None else _default_data_file()
        )
        self._timeout = _coerce_timeout(timeout)
        self._max_queued = max(1, int(max_queued))
        self._max_finished = max(1, int(max_finished))
        self._lock = threading.RLock()
        self._tasks: list[dict[str, Any]] = []
        self._cancel_flags: dict[str, threading.Event] = {}
        self._queue: queue.Queue[tuple[str, str] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._loaded = False
        self._load()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            tasks: list[dict[str, Any]] = []
            if self._data_file.exists():
                try:
                    raw = json.loads(self._data_file.read_text(encoding="utf-8"))
                    tasks = raw.get("tasks", []) if isinstance(raw, dict) else raw
                except Exception as exc:
                    logger.warning("Could not read agent tasks file: %s", exc)
                    tasks = []
            if not isinstance(tasks, list):
                tasks = []

            changed = False
            restored: list[dict[str, Any]] = []
            for task in tasks:
                if not isinstance(task, dict) or not task.get("id"):
                    changed = True
                    continue
                task.setdefault("title", _default_title(task.get("prompt", "")))
                task.setdefault("prompt", "")
                task.setdefault("mode", "normal")
                task.setdefault("attempt", 1)
                task.setdefault("retry_of", None)
                task.setdefault("plan_only", False)
                task.setdefault("approved_from", None)
                task.setdefault("approved_at", None)
                task.setdefault("approved_task_id", None)
                task.setdefault("created_at", _now())
                task.setdefault("started_at", None)
                task.setdefault("finished_at", None)
                task.setdefault("conversation_id", str(uuid.uuid4()))
                task.setdefault("result", "")
                task.setdefault("log", [])
                task.setdefault("error", None)
                task.pop("_cancel_requested", None)
                if not isinstance(task.get("log"), list):
                    task["log"] = []
                # A task that was in flight when the process stopped can never
                # resume: its asyncio loop and model stream are gone.
                if task.get("status") in ACTIVE:
                    task["status"] = "error"
                    task["error"] = "ARIA restarted before this task finished."
                    task["finished_at"] = _now()
                    self._append_log_locked(
                        task,
                        {
                            "type": "error",
                            "message": "ARIA restarted before this task finished.",
                        },
                    )
                    changed = True
                restored.append(task)

            self._tasks = restored
            if self._prune_finished_locked():
                changed = True
            if changed:
                self._save_locked()

    def _save_locked(self) -> None:
        payload = {"version": 1, "tasks": self._tasks}
        try:
            self._data_file.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(payload, indent=2, ensure_ascii=False)
            fd, tmp = tempfile.mkstemp(
                dir=str(self._data_file.parent), prefix=".agent_tasks.tmp."
            )
            try:
                with open(fd, "w", encoding="utf-8") as handle:
                    handle.write(text)
                    handle.flush()
                    os.fsync(handle.fileno())
                Path(tmp).replace(self._data_file)
            finally:
                path = Path(tmp)
                if path.exists():
                    try:
                        path.unlink()
                    except Exception:
                        pass
        except Exception as exc:
            # Persistence is best-effort: an unreadable disk must not kill the
            # queue or lose the in-memory task the user is watching.
            logger.warning("Could not persist agent tasks: %s", exc)

    def _prune_finished_locked(self) -> bool:
        finished = [t for t in self._tasks if t.get("status") in FINISHED]
        if len(finished) <= self._max_finished:
            return False
        finished.sort(
            key=lambda t: t.get("finished_at") or t.get("created_at") or "",
        )
        drop = {t["id"] for t in finished[: len(finished) - self._max_finished]}
        self._tasks = [t for t in self._tasks if t.get("id") not in drop]
        for task_id in drop:
            self._cancel_flags.pop(task_id, None)
        return True

    # ── Locked record helpers ─────────────────────────────────────────────────

    def _find_locked(
        self, task_id: str, owner: str | None = None
    ) -> dict[str, Any] | None:
        for task in self._tasks:
            if task.get("id") != task_id:
                continue
            if owner is not None and task.get("owner") != owner:
                return None
            return task
        return None

    @staticmethod
    def _append_log_locked(task: dict[str, Any], entry: dict[str, Any]) -> None:
        entry = {**entry, "at": _now()}
        log = task.setdefault("log", [])
        log.append(entry)
        if len(log) > LOG_LIMIT:
            del log[: len(log) - LOG_LIMIT]

    def _append_log(self, task_id: str, entry: dict[str, Any]) -> None:
        with self._lock:
            task = self._find_locked(task_id)
            if task is None:
                return
            self._append_log_locked(task, entry)
            self._save_locked()

    def _set_result(self, task_id: str, result: str) -> None:
        with self._lock:
            task = self._find_locked(task_id)
            if task is not None:
                task["result"] = result

    @staticmethod
    def _public(task: dict[str, Any], full: bool = False) -> dict[str, Any]:
        """JSON-safe copy; never expose internal fields or another owner."""
        data = {
            key: value
            for key, value in task.items()
            if not key.startswith("_") and key != "owner"
        }
        if not full:
            log = task.get("log") or []
            data.pop("log", None)
            data.pop("result", None)
            data.pop("prompt", None)
            data["log_count"] = len(log)
            data["has_result"] = bool(task.get("result"))
            data["result_preview"] = (task.get("result") or "")[:240]
            data["prompt_preview"] = (task.get("prompt") or "")[:280]
        else:
            data["log"] = list(task.get("log") or [])
        return data

    # ── Public API ────────────────────────────────────────────────────────────

    def submit(
        self,
        prompt: str,
        title: str | None = None,
        mode: str = "normal",
        owner: str | None = None,
        *,
        plan_only: bool = False,
    ) -> dict[str, Any]:
        prompt = (prompt or "").strip()
        if not prompt:
            raise InvalidTaskError("prompt is required")
        if len(prompt) > MAX_PROMPT:
            raise InvalidTaskError(f"prompt is too long (max {MAX_PROMPT} chars)")
        if mode not in MODES:
            raise InvalidTaskError(f"mode must be one of: {', '.join(MODES)}")
        clean_title = " ".join((title or "").split()) or _default_title(prompt)
        if len(clean_title) > 80:
            clean_title = clean_title[:80].rstrip()
        owner = owner or request_scope.current_username()

        with self._lock:
            queued = sum(1 for t in self._tasks if t.get("status") == "queued")
            if queued >= self._max_queued:
                raise QueueFullError(
                    f"Agent queue is full ({self._max_queued} waiting). "
                    "Wait for a task to finish or cancel a queued one."
                )
            task = {
                "id": uuid.uuid4().hex,
                "title": clean_title,
                "prompt": prompt,
                "mode": mode,
                "attempt": 1,
                "retry_of": None,
                "plan_only": bool(plan_only),
                "approved_from": None,
                "approved_at": None,
                "approved_task_id": None,
                "status": "queued",
                "created_at": _now(),
                "started_at": None,
                "finished_at": None,
                "conversation_id": str(uuid.uuid4()),
                "result": "",
                "log": [],
                "error": None,
                "owner": owner,
            }
            self._tasks.append(task)
            self._cancel_flags[task["id"]] = threading.Event()
            self._prune_finished_locked()
            self._save_locked()
            # Snapshot before waking the worker: the returned status is always
            # "queued", even if the worker picks it up immediately.
            public = self._public(task, full=True)

        self._ensure_worker()
        self._queue.put((task["id"], owner))
        return public

    def list_tasks(self, owner: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            tasks = [t for t in self._tasks if owner is None or t.get("owner") == owner]
            tasks.sort(key=lambda t: t.get("created_at") or "")
            return [self._public(t) for t in tasks]

    def get_task(self, task_id: str, owner: str | None = None) -> dict[str, Any]:
        with self._lock:
            task = self._find_locked(task_id, owner)
            if task is None:
                raise TaskNotFoundError("Agent task not found")
            return self._public(task, full=True)

    def cancel(self, task_id: str, owner: str | None = None) -> dict[str, Any]:
        with self._lock:
            task = self._find_locked(task_id, owner)
            if task is None:
                raise TaskNotFoundError("Agent task not found")
            status = task.get("status")
            if status == "queued":
                # Never started: mark it finished immediately and let the
                # worker skip it when the queue reaches this id.
                task["status"] = "cancelled"
                task["finished_at"] = _now()
                task["error"] = None
                self._append_log_locked(
                    task,
                    {
                        "type": "status",
                        "status": "cancelled",
                        "label": "Cancelled before it started",
                    },
                )
                flag = self._cancel_flags.get(task_id)
                if flag is not None:
                    flag.set()
                self._prune_finished_locked()
                self._save_locked()
            elif status == "running":
                flag = self._cancel_flags.setdefault(task_id, threading.Event())
                flag.set()
                task["_cancel_requested"] = True
                self._append_log_locked(
                    task,
                    {
                        "type": "status",
                        "status": "cancelling",
                        "label": "Cancellation requested",
                    },
                )
                self._save_locked()
            # done/error/cancelled: idempotent no-op.
            return self._public(task, full=True)

    def retry(self, task_id: str, owner: str | None = None) -> dict[str, Any]:
        """Start a fresh attempt of a finished task (same prompt/mode)."""
        with self._lock:
            task = self._find_locked(task_id, owner)
            if task is None:
                raise TaskNotFoundError("Agent task not found")
            if task.get("status") not in FINISHED:
                raise TaskNotFinishedError(
                    "This agent is still running. Cancel it before retrying."
                )
            prompt = str(task.get("prompt") or "")
            title = str(task.get("title") or "")
            mode = str(task.get("mode") or "normal")
            attempt = int(task.get("attempt") or 1) + 1
            plan_only = bool(task.get("plan_only"))
            task_owner = task.get("owner")

            # RLock: submit() re-enters safely. Keeping the lock through the
            # clone makes the retry marker and queued task one state change.
            clone = self.submit(
                prompt,
                title=title,
                mode=mode,
                owner=task_owner,
                plan_only=plan_only,
            )
            new_task = self._find_locked(clone["id"])
            if new_task is None:
                raise TaskNotFoundError("Agent task not found after retry")
            new_task["retry_of"] = task_id
            new_task["attempt"] = attempt
            self._append_log_locked(
                new_task,
                {
                    "type": "status",
                    "status": "queued",
                    "label": f"Retry attempt {attempt}",
                },
            )
            self._save_locked()
            return self._public(new_task, full=True)

    def approve(self, task_id: str, owner: str | None = None) -> dict[str, Any]:
        """Approve a finished plan-only task and queue its execution."""
        with self._lock:
            task = self._find_locked(task_id, owner)
            if task is None:
                raise TaskNotFoundError("Agent task not found")
            if task.get("status") != "done" or not task.get("plan_only"):
                raise InvalidTaskError(
                    "Only a finished plan-only task can be approved."
                )
            if task.get("approved_at") or task.get("approved_task_id"):
                raise InvalidTaskError("This plan has already been approved.")
            plan = str(task.get("result") or "").strip()
            if not plan:
                raise InvalidTaskError(
                    "The plan is empty; retry the plan before approving it."
                )
            original = str(task.get("prompt") or "")
            title = str(task.get("title") or "")
            mode = str(task.get("mode") or "normal")
            task_owner = task.get("owner")

            # RLock: approve and its clone are one atomic operation, so two
            # concurrent approvals cannot both pass the already-approved
            # check and queue duplicate executions.
            clone = self.submit(
                _approved_prompt(original, plan),
                title=title,
                mode=mode,
                owner=task_owner,
            )
            new_task = self._find_locked(clone["id"])
            if new_task is None:
                raise TaskNotFoundError("Agent task not found after approval")
            new_task["approved_from"] = task_id
            self._append_log_locked(
                new_task,
                {
                    "type": "status",
                    "status": "queued",
                    "label": "Running the approved plan",
                },
            )
            task["approved_at"] = _now()
            task["approved_task_id"] = new_task["id"]
            self._append_log_locked(
                task,
                {
                    "type": "status",
                    "status": "approved",
                    "label": "Plan approved — execution queued",
                },
            )
            self._save_locked()
            return self._public(new_task, full=True)

    def delete(self, task_id: str, owner: str | None = None) -> None:
        with self._lock:
            task = self._find_locked(task_id, owner)
            if task is None:
                raise TaskNotFoundError("Agent task not found")
            if task.get("status") not in FINISHED:
                raise TaskNotFinishedError(
                    "This agent is still running. Cancel it before deleting."
                )
            self._tasks = [t for t in self._tasks if t.get("id") != task_id]
            self._cancel_flags.pop(task_id, None)
            self._save_locked()

    def clear_finished(self, owner: str | None = None) -> int:
        with self._lock:
            before = len(self._tasks)
            kept = []
            for task in self._tasks:
                owned = owner is None or task.get("owner") == owner
                if owned and task.get("status") in FINISHED:
                    self._cancel_flags.pop(task.get("id"), None)
                    continue
                kept.append(task)
            self._tasks = kept
            removed = before - len(kept)
            if removed:
                self._save_locked()
            return removed

    # ── Worker ────────────────────────────────────────────────────────────────

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._worker_loop,
                name="aria-agent-worker",
                daemon=True,
            )
            self._thread.start()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                self._execute(*item)
            except Exception as exc:
                logger.exception("Agent worker error")
                if item is not None:
                    self._finish(item[0], "error", error=f"Worker error: {exc}"[:500])
            finally:
                self._queue.task_done()

    def _execute(self, task_id: str, owner: str) -> None:
        with self._lock:
            task = self._find_locked(task_id)
            if task is None or task.get("status") != "queued":
                return
            task["status"] = "running"
            task["started_at"] = _now()
            task["error"] = None
            flag = self._cancel_flags.get(task_id)
            if flag is None:
                flag = threading.Event()
                self._cancel_flags[task_id] = flag
            prompt = task["prompt"]
            conversation_id = task["conversation_id"]
            mode = task["mode"]
            plan_only = bool(task.get("plan_only"))
            self._save_locked()

        # Scoped stores (KB, memory, todos) follow the account that submitted
        # the task, even though the worker thread has no request of its own.
        try:
            request_scope.set_user(owner)
        except Exception:
            pass

        try:
            status, result, error = asyncio.run(
                self._run_async(
                    task_id,
                    prompt,
                    conversation_id,
                    mode,
                    flag,
                    plan_only=plan_only,
                )
            )
        except Exception as exc:
            logger.warning("Agent task %s crashed: %s", task_id[:8], exc)
            status, result, error = "error", "", f"{type(exc).__name__}: {exc}"[:500]
        self._finish(task_id, status, result=result, error=error)

    async def _run_async(
        self,
        task_id: str,
        prompt: str,
        conversation_id: str,
        mode: str,
        cancel_event: threading.Event,
        *,
        plan_only: bool = False,
    ) -> tuple[str, str, str | None]:
        text_parts: list[str] = []
        status = "done"
        error: str | None = None
        saw_done = False
        agen = None
        config = _app_config()
        if plan_only:
            # Belt-and-braces with the prompt instruction: plan-only tasks
            # cannot receive computer tools even if the operator enabled them.
            config = {
                **config,
                "computer_access_enabled": False,
                "computer_use_enabled": False,
                "computer_allow_shell": False,
            }
        run_prompt = _PLAN_PROMPT.format(prompt=prompt) if plan_only else prompt

        try:
            async with asyncio.timeout(self._timeout):
                agen = orchestrate(
                    message=run_prompt,
                    conversation_id=conversation_id,
                    config=config,
                    mode=mode,
                    persist=True,
                )
                async for frame in agen:
                    if cancel_event.is_set():
                        status = "cancelled"
                        break
                    event = _parse_frame(frame)
                    if not event:
                        continue
                    etype = event.get("type")
                    if etype == "text":
                        text_parts.append(str(event.get("content") or ""))
                        self._set_result(task_id, "".join(text_parts))
                    elif etype == "progress":
                        self._append_log(
                            task_id,
                            {
                                "type": "progress",
                                "step": event.get("step"),
                                "status": event.get("status"),
                                "pct": event.get("pct"),
                                "label": event.get("label"),
                            },
                        )
                    elif etype == "tool":
                        self._append_log(
                            task_id,
                            {
                                "type": "tool",
                                "tool": event.get("tool"),
                                "detail": _tool_detail(event.get("content")),
                            },
                        )
                    elif etype == "error":
                        status = "error"
                        error = str(event.get("content") or "ARIA reported an error")[
                            :500
                        ]
                        self._append_log(task_id, {"type": "error", "message": error})
                    elif etype == "done":
                        saw_done = True
                        break
            if cancel_event.is_set() and status != "cancelled":
                status = "cancelled"
            if status == "done" and not saw_done and not "".join(text_parts).strip():
                status = "error"
                error = "Agent finished without producing a response."
                self._append_log(task_id, {"type": "error", "message": error})
        except TimeoutError:
            status = "error"
            error = (
                f"Timed out after {self._timeout:g}s "
                "(adjust with ARIA_AGENT_TASK_TIMEOUT)."
            )
            self._append_log(task_id, {"type": "error", "message": error})
        except asyncio.CancelledError:
            status = "cancelled"
        except Exception as exc:
            logger.warning("Agent task %s failed: %s", task_id[:8], exc)
            status = "error"
            error = f"{type(exc).__name__}: {exc}"[:500]
            self._append_log(task_id, {"type": "error", "message": error})
        finally:
            if agen is not None:
                try:
                    await agen.aclose()
                except Exception:
                    pass

        result = "".join(text_parts)
        if status == "cancelled":
            error = None
        return status, result, error

    def _finish(
        self,
        task_id: str,
        status: str,
        result: str = "",
        error: str | None = None,
    ) -> None:
        with self._lock:
            task = self._find_locked(task_id)
            if task is None:
                return
            flag = self._cancel_flags.pop(task_id, None)
            if flag is not None and flag.is_set():
                status = "cancelled"
            if task.get("status") == "cancelled":
                status = "cancelled"
            if status not in FINISHED:
                status = "error"
            task["status"] = status
            task["result"] = result or task.get("result") or ""
            task["finished_at"] = _now()
            task["error"] = (
                None if status in ("done", "cancelled") else (error or "Task failed")
            )
            if status == "cancelled":
                self._append_log_locked(
                    task,
                    {"type": "status", "status": "cancelled", "label": "Cancelled"},
                )
            self._prune_finished_locked()
            self._save_locked()

    # ── Shutdown (tests + clean process exit) ─────────────────────────────────

    def shutdown(self, timeout: float = 5.0, cancel_active: bool = True) -> None:
        """Stop the worker. Safe to call more than once.

        Queued tasks are cancelled immediately; a running task is asked to
        stop at its next SSE frame. The thread is daemonised, so a slow model
        call can never keep the process alive.
        """
        with self._lock:
            thread = self._thread
            if thread is None:
                return
            if cancel_active:
                changed = False
                for task in self._tasks:
                    status = task.get("status")
                    if status == "queued":
                        task["status"] = "cancelled"
                        task["finished_at"] = _now()
                        task["error"] = None
                        self._append_log_locked(
                            task,
                            {
                                "type": "status",
                                "status": "cancelled",
                                "label": "Cancelled at shutdown",
                            },
                        )
                        changed = True
                    elif status == "running":
                        flag = self._cancel_flags.setdefault(
                            task["id"], threading.Event()
                        )
                        flag.set()
                        changed = True
                if changed:
                    self._prune_finished_locked()
                    self._save_locked()
            self._queue.put(None)
        thread.join(timeout)
        with self._lock:
            if self._thread is thread and not thread.is_alive():
                self._thread = None


# ── Process-wide singleton used by the router ─────────────────────────────────

_service: AgentTaskService | None = None
_service_lock = threading.Lock()


def get_service() -> AgentTaskService:
    global _service
    with _service_lock:
        if _service is None:
            _service = AgentTaskService()
        return _service


def reset_service(timeout: float = 5.0) -> None:
    """Drop the singleton and stop its worker (tests / restart)."""
    global _service
    with _service_lock:
        service, _service = _service, None
    if service is not None:
        service.shutdown(timeout=timeout)
