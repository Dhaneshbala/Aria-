"""Online-profile guard: environment switches + HTTP middleware."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from services.online_guard import (
    LOCAL_TOOLS_DISABLED_DETAIL,
    computer_allowed,
    computer_use_allowed,
    install,
    is_blocked_path,
    local_tools_allowed,
)

_ENV = (
    "ARIA_LOCAL_TOOLS",
    "ARIA_COMPUTER_DISABLED",
    "ARIA_COMPUTER_USE_DISABLED",
)


@pytest.fixture(autouse=True)
def _clear(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def guarded_app():
    app = FastAPI()

    @app.get("/api/computer/status")
    async def computer_status():
        return {"ok": True, "surface": "computer"}

    @app.post("/api/agent/terminal")
    async def agent_terminal():
        return {"ok": True, "surface": "agent"}

    @app.get("/api/agent-tasks")
    async def agent_tasks():
        return {"ok": True, "surface": "agent-tasks"}

    @app.post("/api/intelligence/agents/summarise-folder")
    async def summarise_folder():
        return {"ok": True, "surface": "folder-agent"}

    @app.get("/api/intelligence/knowledge-graph")
    async def graph():
        return {"ok": True, "surface": "graph"}

    @app.get("/api/system/health")
    async def system_health():
        return {"ok": True, "surface": "system"}

    @app.get("/api/backup/list")
    async def backup_list():
        return {"ok": True, "surface": "backup"}

    @app.get("/api/chat")
    async def chat():
        return {"ok": True, "surface": "chat"}

    @app.get("/api/computerish")
    async def near_miss():
        return {"ok": True, "surface": "near-miss"}

    install(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["https://study.example"],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    return app


def test_env_switch_defaults_and_values(monkeypatch):
    assert local_tools_allowed() is True
    assert computer_allowed() is True
    assert computer_use_allowed() is True
    for value in ("0", "false", "OFF", "no"):
        monkeypatch.setenv("ARIA_LOCAL_TOOLS", value)
        assert local_tools_allowed() is False
        assert computer_allowed() is False
        assert computer_use_allowed() is False


def test_computer_use_flag_is_narrower(monkeypatch):
    monkeypatch.setenv("ARIA_COMPUTER_USE_DISABLED", "1")
    assert computer_allowed() is True
    assert computer_use_allowed() is False

    monkeypatch.setenv("ARIA_COMPUTER_DISABLED", "1")
    assert computer_allowed() is False
    assert computer_use_allowed() is False


def test_online_prompt_note(monkeypatch):
    from services import orchestrator

    assert orchestrator._online_system_note() == ""
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    note = orchestrator._online_system_note()
    assert "ONLINE INSTANCE" in note
    assert "cannot access their computer" in note


def test_blocked_prefixes():
    assert is_blocked_path("/api/computer/use/action")
    assert is_blocked_path("/api/agent/terminal")
    assert is_blocked_path("/api/agent-tasks")
    assert is_blocked_path("/api/computerish")
    assert is_blocked_path("/api/intelligence/agents/summarise-folder")
    assert is_blocked_path("/api/system/health")
    assert is_blocked_path("/api/backup/list")
    assert not is_blocked_path("/api/intelligence/knowledge-graph")
    assert not is_blocked_path("/api/chat")
    assert not is_blocked_path("/api/admin/users")


def test_local_app_is_untouched(guarded_app):
    client = TestClient(guarded_app)
    assert client.get("/api/computer/status").status_code == 200
    assert client.post("/api/agent/terminal").status_code == 200
    assert client.get("/api/agent-tasks").status_code == 200
    assert client.get("/api/system/health").status_code == 200
    assert client.get("/api/backup/list").status_code == 200


def test_online_blocks_computer_and_agent_paths(guarded_app, monkeypatch):
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    client = TestClient(guarded_app)

    for method, path in (
        ("GET", "/api/computer/status"),
        ("POST", "/api/agent/terminal"),
        ("GET", "/api/agent-tasks"),
        ("GET", "/api/computerish"),
        ("POST", "/api/intelligence/agents/summarise-folder"),
        ("GET", "/api/system/health"),
        ("GET", "/api/backup/list"),
    ):
        response = client.request(method, path)
        assert response.status_code == 403, path
        assert response.json()["detail"] == LOCAL_TOOLS_DISABLED_DETAIL

    assert client.get("/api/chat").status_code == 200
    assert client.get("/api/intelligence/knowledge-graph").status_code == 200


def test_blocked_response_keeps_cors_headers(guarded_app, monkeypatch):
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    client = TestClient(guarded_app)
    response = client.get(
        "/api/computer/status", headers={"Origin": "https://study.example"}
    )
    assert response.status_code == 403
    assert response.headers["access-control-allow-origin"] == "https://study.example"


def test_preflight_is_allowed_through(guarded_app, monkeypatch):
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    client = TestClient(guarded_app)
    response = client.options(
        "/api/computer/status",
        headers={
            "Origin": "https://study.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "https://study.example"


def test_main_app_runs_guard_outside_auth_gate(monkeypatch):
    """A blocked tool path must be a 403, never a gate-produced 401.

    Regression for middleware add-order: the gate is registered before the
    guard, so the guard has to be added last (CORS → guard → gate).
    """
    import main

    names = [middleware.cls.__name__ for middleware in main.app.user_middleware]
    assert (
        names.index("CORSMiddleware")
        < names.index("OnlineGuardMiddleware")
        < names.index("GateMiddleware")
    )

    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    response = TestClient(main.app).get("/api/computer/status")
    assert response.status_code == 403
    assert response.json()["detail"] == LOCAL_TOOLS_DISABLED_DETAIL
