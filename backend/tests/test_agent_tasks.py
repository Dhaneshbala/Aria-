"""Agent-task queue tests — no model/Ollama calls.

The service's module-level ``orchestrate`` reference is replaced with fake
async generators that yield the same SSE frames the real orchestrator does.
Every wait is bounded and every worker is stopped in teardown so pytest can
never hang on a background thread.
"""

import asyncio
import json
import threading
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services import agent_task_service as ats

# ── Fake SSE helpers ──────────────────────────────────────────────────────────


def _event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def _text(chunk: str) -> str:
    return _event({"type": "text", "content": chunk})


def _done() -> str:
    return _event({"type": "done"})


def wait_for(predicate, timeout: float = 4.0, label: str = "condition"):
    """Poll until predicate returns truthy; fail with the last value."""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(0.01)
    raise AssertionError(f"timed out waiting for {label}: {last!r}")


def _finished(service, task_id):
    task = service.get_task(task_id)
    return task if task["status"] in ats.FINISHED else None


def _done_factory(calls, delay: float = 0.0):
    def factory(**kwargs):
        calls.append(kwargs)

        async def gen():
            if delay:
                await asyncio.sleep(delay)
            yield _event(
                {
                    "type": "progress",
                    "step": "intent",
                    "status": "done",
                    "pct": 10,
                    "label": "Understanding request",
                }
            )
            yield _text("Hello ")
            yield _text("world")
            yield _event(
                {
                    "type": "tool",
                    "tool": "web_search",
                    "content": [{"title": "A result"}],
                }
            )
            yield _done()

        return gen()

    return factory


class _ConcurrencyTracker:
    def __init__(self, delay: float = 0.02):
        self.calls = []
        self.active = 0
        self.max_active = 0
        self.delay = delay

    def factory(self, **kwargs):
        self.calls.append(kwargs)

        async def gen():
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            try:
                await asyncio.sleep(self.delay)
                yield _text(kwargs["message"])
                await asyncio.sleep(self.delay)
                yield _done()
            finally:
                self.active -= 1

        return gen()


def _blocking_factory(entered: threading.Event, release: threading.Event):
    def factory(**kwargs):
        async def gen():
            entered.set()
            yield _text("started")
            while not release.is_set():
                await asyncio.sleep(0.01)
                yield _event(
                    {
                        "type": "progress",
                        "step": "wait",
                        "status": "running",
                        "pct": 50,
                        "label": "Waiting",
                    }
                )
            yield _text(" finished")
            yield _done()

        return gen()

    return factory


def _stall_factory(calls):
    def factory(**kwargs):
        calls.append(kwargs)

        async def gen():
            yield _text("partial output")
            await asyncio.sleep(30)
            yield _done()

        return gen()

    return factory


# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture
def make_service(tmp_path):
    created = []
    path = tmp_path / "agent_tasks.json"

    def factory(**kwargs):
        kwargs.setdefault("data_file", path)
        service = ats.AgentTaskService(**kwargs)
        created.append(service)
        return service

    factory.path = path
    yield factory
    for service in reversed(created):
        service.shutdown(timeout=3.0)


@pytest.fixture
def make_router_client(monkeypatch, make_service):
    clients = []

    def factory(fake_orchestrate):
        monkeypatch.setattr(ats, "orchestrate", fake_orchestrate)
        service = make_service()
        from routers import agent_tasks as router_mod

        monkeypatch.setattr(router_mod, "get_service", lambda: service)
        app = FastAPI()
        app.include_router(router_mod.router)
        client = TestClient(app)
        clients.append(client)
        return client, service

    yield factory
    for client in clients:
        client.close()


# ── Service tests ─────────────────────────────────────────────────────────────


def test_submit_runs_to_done_with_result_log_and_conversation(
    make_service, monkeypatch
):
    calls = []
    monkeypatch.setattr(ats, "orchestrate", _done_factory(calls))
    service = make_service()

    task = service.submit("Write a study plan", title="Study plan", mode="think")
    assert task["status"] == "queued"
    assert task["conversation_id"]
    assert task["created_at"]
    assert task["result"] == ""

    done = wait_for(lambda: _finished(service, task["id"]), label="task done")
    assert done["status"] == "done"
    assert done["result"] == "Hello world"
    assert done["error"] is None
    assert done["started_at"] and done["finished_at"]
    assert any(entry["type"] == "progress" for entry in done["log"])
    assert any(
        entry["type"] == "tool" and entry["tool"] == "web_search"
        for entry in done["log"]
    )
    assert calls and calls[0]["message"] == "Write a study plan"
    assert calls[0]["conversation_id"] == task["conversation_id"]
    assert calls[0]["mode"] == "think"
    assert calls[0]["persist"] is True
    assert "memory_enabled" in calls[0]["config"]


def test_plan_only_disables_tools_until_approved(make_service, monkeypatch):
    calls = []
    monkeypatch.setattr(ats, "orchestrate", _done_factory(calls))
    service = make_service()

    task = service.submit("Design a five-day revision plan", plan_only=True)
    assert task["plan_only"] is True
    assert task["status"] == "queued"

    planned = wait_for(lambda: _finished(service, task["id"]), label="plan done")
    assert planned["status"] == "done"
    assert calls[0]["message"].startswith("You are in PLAN-ONLY mode")
    assert calls[0]["config"]["computer_access_enabled"] is False
    assert calls[0]["config"]["computer_use_enabled"] is False
    assert calls[0]["config"]["computer_allow_shell"] is False

    approved = service.approve(task["id"])
    assert approved["status"] == "queued"
    assert approved["approved_from"] == task["id"]
    assert approved["plan_only"] is False
    assert "APPROVED PLAN" in approved["prompt"]

    with pytest.raises(ats.InvalidTaskError, match="already been approved"):
        service.approve(task["id"])

    executed = wait_for(
        lambda: _finished(service, approved["id"]), label="approved execution done"
    )
    assert executed["status"] == "done"
    assert "APPROVED PLAN" in calls[1]["message"]
    assert "Hello world" in calls[1]["message"]

    original = service.get_task(task["id"])
    assert original["approved_at"]
    assert original["approved_task_id"] == approved["id"]


def test_approved_prompt_stays_within_the_submit_limit():
    prompt = ats._approved_prompt("original " * 1_000, "step " * 2_000)
    assert len(prompt) <= ats.MAX_PROMPT
    assert "ORIGINAL REQUEST" in prompt
    assert "APPROVED PLAN" in prompt
    assert prompt.endswith("explicitly approved by the user.")


def test_retry_creates_a_new_attempt_with_the_same_prompt(make_service, monkeypatch):
    calls = []
    monkeypatch.setattr(ats, "orchestrate", _done_factory(calls))
    service = make_service()

    task = service.submit("Summarise chapter 4", title="Chapter 4", mode="fast")
    wait_for(lambda: _finished(service, task["id"]), label="first attempt done")

    retried = service.retry(task["id"])
    assert retried["status"] == "queued"
    assert retried["retry_of"] == task["id"]
    assert retried["attempt"] == 2
    assert retried["prompt"] == task["prompt"]
    assert retried["title"] == task["title"]
    assert retried["mode"] == "fast"

    done = wait_for(lambda: _finished(service, retried["id"]), label="retry done")
    assert done["status"] == "done"
    assert calls[-1]["message"] == task["prompt"]


def test_approve_rejects_non_plan_and_active_tasks(make_service, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(ats, "orchestrate", _blocking_factory(entered, release))
    service = make_service()
    task = service.submit("normal task")
    wait_for(lambda: entered.is_set(), label="task started")

    with pytest.raises(ats.InvalidTaskError):
        service.approve(task["id"])
    with pytest.raises(ats.TaskNotFinishedError):
        service.retry(task["id"])

    service.cancel(task["id"])
    release.set()
    service.shutdown(timeout=3.0)


def test_error_frame_keeps_partial_text_and_reports_error(make_service, monkeypatch):
    def factory(**kwargs):
        async def gen():
            yield _text("draft answer")
            yield _event({"type": "error", "content": "model exploded"})
            yield _done()

        return gen()

    monkeypatch.setattr(ats, "orchestrate", factory)
    service = make_service()
    task = service.submit("Break please")

    failed = wait_for(lambda: _finished(service, task["id"]), label="task error")
    assert failed["status"] == "error"
    assert "model exploded" in failed["error"]
    assert failed["result"] == "draft answer"
    assert any(entry["type"] == "error" for entry in failed["log"])


def test_generator_exception_marks_error(make_service, monkeypatch):
    def factory(**kwargs):
        async def gen():
            yield _text("only a bit")
            raise RuntimeError("stream blew up")

        return gen()

    monkeypatch.setattr(ats, "orchestrate", factory)
    service = make_service()
    task = service.submit("Crash")

    failed = wait_for(lambda: _finished(service, task["id"]), label="task error")
    assert failed["status"] == "error"
    assert "stream blew up" in failed["error"]
    assert failed["result"] == "only a bit"


def test_one_task_runs_at_a_time_in_fifo_order(make_service, monkeypatch):
    tracker = _ConcurrencyTracker(delay=0.02)
    monkeypatch.setattr(ats, "orchestrate", tracker.factory)
    service = make_service()

    first = service.submit("first task")
    second = service.submit("second task")
    assert second["status"] == "queued"

    wait_for(lambda: _finished(service, first["id"]), label="first done")
    wait_for(lambda: _finished(service, second["id"]), label="second done")

    assert tracker.max_active == 1
    assert [call["message"] for call in tracker.calls] == ["first task", "second task"]


def test_cancel_queued_task_immediately(make_service, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    calls = []
    original = _blocking_factory(entered, release)

    def factory(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)

    monkeypatch.setattr(ats, "orchestrate", factory)
    service = make_service()

    first = service.submit("blocker")
    wait_for(lambda: entered.is_set(), label="blocking task started")
    wait_for(
        lambda: service.get_task(first["id"])["status"] == "running",
        label="running",
    )
    second = service.submit("queued loser")
    assert service.get_task(second["id"])["status"] == "queued"

    cancelled = service.cancel(second["id"])
    assert cancelled["status"] == "cancelled"
    assert cancelled["finished_at"]

    release.set()
    wait_for(lambda: _finished(service, first["id"]), label="first done")
    assert service.get_task(second["id"])["status"] == "cancelled"
    assert len(calls) == 1  # the cancelled task never started


def test_cancel_running_task_at_next_frame(make_service, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(ats, "orchestrate", _blocking_factory(entered, release))
    service = make_service()

    task = service.submit("long running")
    wait_for(lambda: entered.is_set(), label="task started")
    wait_for(
        lambda: service.get_task(task["id"])["status"] == "running",
        label="running",
    )

    service.cancel(task["id"])
    cancelled = wait_for(lambda: _finished(service, task["id"]), label="cancelled task")
    assert cancelled["status"] == "cancelled"
    assert cancelled["error"] is None
    assert cancelled["finished_at"]
    release.set()


def test_timeout_marks_error_and_worker_survives(make_service, monkeypatch):
    calls = []
    monkeypatch.setattr(ats, "orchestrate", _stall_factory(calls))
    service = make_service(timeout=0.15)

    task = service.submit("stall forever")
    failed = wait_for(lambda: _finished(service, task["id"]), label="timeout")
    assert failed["status"] == "error"
    assert "timed out" in failed["error"].lower()
    assert failed["result"] == "partial output"
    assert failed["finished_at"]

    # The worker must still accept work after a timeout.
    monkeypatch.setattr(ats, "orchestrate", _done_factory([]))
    second = service.submit("after timeout")
    done = wait_for(lambda: _finished(service, second["id"]), label="second done")
    assert done["status"] == "done"


def test_queue_full_is_rejected(make_service, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(ats, "orchestrate", _blocking_factory(entered, release))
    service = make_service(max_queued=2)

    first = service.submit("running now")
    wait_for(lambda: entered.is_set(), label="task started")
    wait_for(
        lambda: service.get_task(first["id"])["status"] == "running",
        label="running",
    )
    service.submit("queued one")
    service.submit("queued two")

    with pytest.raises(ats.QueueFullError, match="queue is full"):
        service.submit("rejected")

    release.set()
    wait_for(lambda: _finished(service, first["id"]), label="first done")


def test_finished_task_can_be_deleted_but_active_cannot(make_service, monkeypatch):
    entered = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(ats, "orchestrate", _blocking_factory(entered, release))
    service = make_service()
    task = service.submit("active")
    wait_for(lambda: entered.is_set(), label="task started")

    with pytest.raises(ats.TaskNotFinishedError):
        service.delete(task["id"])

    service.cancel(task["id"])
    wait_for(lambda: _finished(service, task["id"]), label="cancelled")
    service.delete(task["id"])
    with pytest.raises(ats.TaskNotFoundError):
        service.get_task(task["id"])


def test_persistence_reload_keeps_finished_task(make_service, monkeypatch):
    calls = []
    monkeypatch.setattr(ats, "orchestrate", _done_factory(calls))
    first_service = make_service()
    task = first_service.submit("persist me")
    wait_for(lambda: _finished(first_service, task["id"]), label="done")
    first_service.shutdown()

    reloaded = make_service()
    restored = reloaded.get_task(task["id"])
    assert restored["status"] == "done"
    assert restored["result"] == "Hello world"
    assert restored["conversation_id"] == task["conversation_id"]


def test_reload_marks_orphans_error_and_prunes_to_last_50(tmp_path):
    path = tmp_path / "agent_tasks.json"
    tasks = []
    for index in range(55):
        tasks.append(
            {
                "id": f"done-{index}",
                "prompt": f"task {index}",
                "status": "done",
                "created_at": f"2026-01-01T00:00:{index:02d}+00:00",
                "finished_at": f"2026-01-01T00:00:{index:02d}+00:00",
                "result": "ok",
            }
        )
    tasks.append(
        {
            "id": "orphan-running",
            "prompt": "interrupted",
            "status": "running",
            "created_at": "2026-01-02T00:00:00+00:00",
        }
    )
    tasks.append(
        {
            "id": "orphan-queued",
            "prompt": "never started",
            "status": "queued",
            "created_at": "2026-01-02T00:00:01+00:00",
        }
    )
    path.write_text(json.dumps({"version": 1, "tasks": tasks}), encoding="utf-8")

    service = ats.AgentTaskService(data_file=path)
    try:
        running = service.get_task("orphan-running")
        queued = service.get_task("orphan-queued")
        assert running["status"] == "error"
        assert queued["status"] == "error"
        assert "restart" in running["error"].lower()
        assert running["finished_at"] and queued["finished_at"]

        summaries = service.list_tasks()
        assert len([t for t in summaries if t["status"] in ats.FINISHED]) == 50
        assert all(t["status"] not in ats.ACTIVE for t in summaries)
        saved = json.loads(path.read_text(encoding="utf-8"))["tasks"]
        assert len(saved) == 50
    finally:
        service.shutdown()


def test_invalid_inputs_are_rejected(make_service):
    service = make_service()
    with pytest.raises(ats.InvalidTaskError):
        service.submit("   ")
    with pytest.raises(ats.InvalidTaskError):
        service.submit("x" * 8001)
    with pytest.raises(ats.InvalidTaskError):
        service.submit("hello", mode="warp")


def test_list_summaries_omit_log_and_result(make_service, monkeypatch):
    calls = []
    monkeypatch.setattr(ats, "orchestrate", _done_factory(calls))
    service = make_service()
    task = service.submit("summarise me")
    wait_for(lambda: _finished(service, task["id"]), label="done")

    summaries = service.list_tasks()
    assert len(summaries) == 1
    summary = summaries[0]
    assert summary["id"] == task["id"]
    assert "log" not in summary and "result" not in summary
    assert summary["log_count"] >= 1
    assert summary["has_result"] is True
    assert summary["result_preview"].startswith("Hello world")

    full = service.get_task(task["id"])
    assert "log" in full and "result" in full


# ── Router tests (standalone app — never imports backend.main) ───────────────


def test_router_crud(make_router_client):
    calls = []
    client, _ = make_router_client(_done_factory(calls, delay=0.01))

    created = client.post(
        "/api/agent-tasks",
        json={"prompt": "Plan my week", "title": "Week plan", "mode": "think"},
    )
    assert created.status_code == 201
    body = created.json()
    task_id = body["id"]
    assert body["title"] == "Week plan"
    assert body["conversation_id"]

    def current_detail():
        response = client.get(f"/api/agent-tasks/{task_id}")
        if response.status_code != 200:
            return None
        body = response.json()
        return body if body["status"] in ats.FINISHED else None

    detail = wait_for(current_detail, label="router task done")
    assert detail["status"] == "done"
    assert detail["result"] == "Hello world"

    listing = client.get("/api/agent-tasks").json()["tasks"]
    assert len(listing) == 1
    assert listing[0]["id"] == task_id
    assert "log" not in listing[0]

    cancelled = client.post(f"/api/agent-tasks/{task_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "done"  # finished tasks are a no-op

    deleted = client.delete(f"/api/agent-tasks/{task_id}")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert client.get(f"/api/agent-tasks/{task_id}").status_code == 404


def test_router_validation_and_unknown_ids(make_router_client):
    client, _ = make_router_client(_done_factory([], delay=0.01))

    assert client.post("/api/agent-tasks", json={"prompt": ""}).status_code == 422
    assert (
        client.post("/api/agent-tasks", json={"prompt": "x" * 8001}).status_code == 422
    )
    assert (
        client.post(
            "/api/agent-tasks", json={"prompt": "hi", "mode": "warp"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/agent-tasks", json={"prompt": "hi", "title": "t" * 81}
        ).status_code
        == 422
    )
    assert client.get("/api/agent-tasks/nope").status_code == 404
    assert client.post("/api/agent-tasks/nope/cancel").status_code == 404
    assert client.delete("/api/agent-tasks/nope").status_code == 404


def test_router_plan_approval_and_retry(make_router_client):
    calls = []
    client, _ = make_router_client(_done_factory(calls, delay=0.01))

    created = client.post(
        "/api/agent-tasks",
        json={"prompt": "Plan a science revision session", "plan_only": True},
    )
    assert created.status_code == 201
    plan_id = created.json()["id"]

    def plan_done():
        body = client.get(f"/api/agent-tasks/{plan_id}").json()
        return body if body["status"] in ats.FINISHED else None

    plan = wait_for(plan_done, label="plan task finished")
    assert plan["plan_only"] is True
    assert plan["status"] == "done"

    approved = client.post(f"/api/agent-tasks/{plan_id}/approve")
    assert approved.status_code == 201, approved.text
    assert approved.json()["approved_from"] == plan_id

    executed_id = approved.json()["id"]
    wait_for(
        lambda: (
            client.get(f"/api/agent-tasks/{executed_id}").json()["status"]
            in ats.FINISHED
        ),
        label="approved task finished",
    )
    original = client.get(f"/api/agent-tasks/{plan_id}").json()
    assert original["approved_task_id"] == executed_id

    retried = client.post(f"/api/agent-tasks/{executed_id}/retry")
    assert retried.status_code == 201, retried.text
    assert retried.json()["retry_of"] == executed_id
    assert retried.json()["attempt"] == 2


def test_router_rejects_approving_a_normal_task(make_router_client):
    client, _ = make_router_client(_done_factory([], delay=0.01))
    created = client.post("/api/agent-tasks", json={"prompt": "normal"})
    task_id = created.json()["id"]
    wait_for(
        lambda: (
            client.get(f"/api/agent-tasks/{task_id}").json()["status"] in ats.FINISHED
        ),
        label="normal task finished",
    )
    response = client.post(f"/api/agent-tasks/{task_id}/approve")
    assert response.status_code == 400
    assert "plan-only" in response.json()["detail"]


def test_router_running_delete_conflict_and_cancel(make_router_client):
    entered = threading.Event()
    release = threading.Event()
    client, _ = make_router_client(_blocking_factory(entered, release))

    created = client.post("/api/agent-tasks", json={"prompt": "keep running"})
    task_id = created.json()["id"]
    wait_for(lambda: entered.is_set(), label="router task started")

    conflict = client.delete(f"/api/agent-tasks/{task_id}")
    assert conflict.status_code == 409
    assert "cancel" in conflict.json()["detail"].lower()

    cancelled = client.post(f"/api/agent-tasks/{task_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] in {"running", "cancelled"}
    wait_for(
        lambda: (
            client.get(f"/api/agent-tasks/{task_id}").json()["status"] == "cancelled"
        ),
        label="router task cancelled",
    )
    release.set()
    assert client.delete(f"/api/agent-tasks/{task_id}").status_code == 200
