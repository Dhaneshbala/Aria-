"""Computer-use router: auth, validation, response mapping and grant scope."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import main
import services.computer_use_service as cus
from models import database
from services import accounts, computer_service

SAFARI = "com.apple.Safari"


@pytest.fixture
def client():
    return TestClient(main.app)


@pytest.fixture
def enabled_config(monkeypatch):
    cfg = {
        "computer_use_enabled": True,
        "computer_use_allow_apps": [SAFARI],
        "computer_allow_shell": False,
    }
    monkeypatch.setattr(database, "get_config", lambda: cfg)
    computer_service._GRANTS.clear()
    cus._reset_rate_limit()
    yield cfg
    computer_service._GRANTS.clear()
    cus._reset_rate_limit()


def body(action_type):
    return {
        "click": {"type": "click", "x": 10, "y": 20},
        "move": {"type": "move", "x": 10, "y": 20},
        "drag": {"type": "drag", "x1": 1, "y1": 2, "x2": 3, "y2": 4},
        "scroll": {"type": "scroll", "dy": -2},
        "type": {"type": "type", "text": "hello"},
        "key": {"type": "key", "key": "s", "modifiers": ["cmd"]},
        "focus": {"type": "focus", "app": SAFARI},
        "screenshot": {"type": "screenshot"},
        "list_apps": {"type": "list_apps"},
        "frontmost": {"type": "frontmost"},
        "status": {"type": "status"},
    }[action_type]


def test_use_status_shape(client, monkeypatch):
    monkeypatch.setattr(
        cus,
        "status",
        lambda _cfg: {
            "available": True,
            "enabled": True,
            "grant_active": False,
            "permissions": {"accessibility": True, "screen_recording": True},
            "frontmost": {"bundle_id": SAFARI},
            "allowlist": {"configured": [], "resolved": [], "unresolved": []},
        },
    )
    response = client.get("/api/computer/use/status")
    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["available"] is True
    assert payload["permissions"]["accessibility"] is True


@pytest.mark.parametrize(
    "action_type",
    [
        "click",
        "move",
        "drag",
        "scroll",
        "type",
        "key",
        "focus",
        "screenshot",
        "list_apps",
        "frontmost",
        "status",
    ],
)
def test_use_action_accepts_every_discriminated_variant(
    client, monkeypatch, action_type
):
    seen = {}

    def fake_execute(action, config, actor=""):
        seen.update(action)
        return {"echo": action["type"], "actor": actor}

    monkeypatch.setattr(cus, "execute", fake_execute)
    response = client.post("/api/computer/use/action", json=body(action_type))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["ok"] is True
    assert payload["echo"] == action_type
    assert payload["actor"] in ("local", "local-owner")
    assert seen["type"] == action_type


def test_use_action_rejects_unknown_type_and_missing_fields(client):
    r = client.post("/api/computer/use/action", json={"type": "launch_missiles"})
    assert r.status_code == 422
    r = client.post("/api/computer/use/action", json={"type": "click", "x": 1})
    assert r.status_code == 422
    r = client.post("/api/computer/use/action", json={"type": "type"})
    assert r.status_code == 422
    r = client.post("/api/computer/use/action", json={"type": "focus"})
    assert r.status_code == 422


def test_use_action_disabled_gate_403(client, monkeypatch):
    monkeypatch.setattr(database, "get_config", lambda: {"computer_use_enabled": False})
    r = client.post("/api/computer/use/action", json=body("click"))
    assert r.status_code == 403
    assert "switched off" in r.json()["detail"]


def test_use_action_error_mapping(client, enabled_config, monkeypatch):
    def raiser(exc):
        def _raise(*_args, **_kwargs):
            raise exc

        return _raise

    monkeypatch.setattr(cus, "execute", raiser(PermissionError("not allowlisted")))
    r = client.post("/api/computer/use/action", json=body("click"))
    assert r.status_code == 403
    assert "not allowlisted" in r.json()["detail"]

    monkeypatch.setattr(cus, "execute", raiser(ValueError("outside the screen")))
    r = client.post("/api/computer/use/action", json=body("click"))
    assert r.status_code == 400
    assert "outside the screen" in r.json()["detail"]

    monkeypatch.setattr(cus, "execute", raiser(TimeoutError("focus timeout")))
    r = client.post("/api/computer/use/action", json=body("focus"))
    assert r.status_code == 504

    monkeypatch.setattr(
        cus, "execute", raiser(cus.ComputerUseUnavailable("PyObjC missing"))
    )
    r = client.post("/api/computer/use/action", json=body("click"))
    assert r.status_code == 503
    assert "PyObjC" in r.json()["detail"]


def test_use_panic(client, enabled_config, monkeypatch):
    pressed = []

    def fake_panic(actor=""):
        pressed.append(actor)
        return {"revoked": True, "scope": "computer_use", "grants": {}}

    monkeypatch.setattr(cus, "panic", fake_panic)
    r = client.post("/api/computer/use/panic")
    assert r.status_code == 200
    assert r.json() == {
        "ok": True,
        "revoked": True,
        "scope": "computer_use",
        "grants": {},
    }
    assert pressed in (["local"], ["local-owner"])


def test_grant_computer_use_scope(client, enabled_config):
    r = client.post(
        "/api/computer/grant",
        json={"scope": "computer_use", "minutes": 30},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"scope": "computer_use", "minutes": 30}
    assert computer_service.has_grant("computer_use") is True

    r = client.request(
        "DELETE",
        "/api/computer/grant",
        json={"scope": "computer_use"},
    )
    assert r.status_code == 200
    assert r.json() == {"revoked": True}
    assert computer_service.has_grant("computer_use") is False


def test_grant_computer_use_requires_operator_switch(client, monkeypatch):
    monkeypatch.setattr(database, "get_config", lambda: {"computer_use_enabled": False})
    r = client.post(
        "/api/computer/grant",
        json={"scope": "computer_use", "minutes": 30},
    )
    assert r.status_code == 403
    assert "Computer use is switched off" in r.json()["detail"]


def test_grant_still_rejects_unknown_scope(client, enabled_config):
    r = client.post("/api/computer/grant", json={"scope": "root"})
    assert r.status_code == 400
    assert "Unknown scope" in r.json()["detail"]


def test_use_endpoints_require_auth_and_admin_in_accounts_mode(client, monkeypatch):
    monkeypatch.setenv("ARIA_AUTH_MODE", "accounts")
    unauth = client.get("/api/computer/use/status")
    assert unauth.status_code == 401

    accounts._init_schema()
    username = "routerstudent"
    if accounts.get_user_by_username(username) is None:
        accounts.create_user(username, "SturdyPass123", role="student")
    login = client.post(
        "/api/auth/login",
        json={"username": username, "password": "SturdyPass123"},
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['token']}"}

    denied = client.get("/api/computer/use/status", headers=headers)
    assert denied.status_code == 403
    assert "administrator" in denied.json()["error"]["message"].lower()
