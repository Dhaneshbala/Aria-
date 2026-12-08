"""Admin → AI Provider Keys — secrets store + endpoint behaviour.

Covers: whitelist-only fields, live application to settings (no restart),
masked status (tails only), clearing semantics (env fallback on restart),
the consent toggle, endpoint auth gating (student 403, unauth 401,
step-up for mutations), and "no secrets leak through config endpoints".
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from main import app
from services import secrets_store

ACCOUNTS = {"ARIA_AUTH_MODE": "accounts"}


def client() -> TestClient:
    return TestClient(app)


def make_user(username: str, role: str = "student", password: str = "SturdyPass123"):
    from services import accounts

    accounts._init_schema()
    existing = accounts.get_user_by_username(username)
    if existing:
        return existing
    return accounts.create_user(username, password, role=role)


def login(c: TestClient, username: str, password: str = "SturdyPass123") -> dict:
    r = c.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def unlocked_admin(username: str, password: str = "SturdyPass123") -> dict:
    """Create-or-confirm the admin, log in, and open the step-up window."""
    c = client()
    make_user(username, role="superadmin", password=password)
    me = login(c, username, password)
    r = c.post(
        "/api/auth/admin/unlock",
        json={"username": username, "password": password},
        headers=bearer(me["token"]),
    )
    assert r.status_code == 200, r.text
    return me


@pytest.fixture(autouse=True)
def _restore_settings():
    """secrets_store mutates the live settings singleton — snapshot/restore."""
    from config.settings import settings

    fields = sorted(secrets_store.KEY_FIELDS) + [secrets_store.CONSENT_FIELD]
    snap = {f: getattr(settings, f, None) for f in fields}
    yield
    for f, val in snap.items():
        setattr(settings, f, val)


# ────────────────────────────────────────────── store unit behaviour


def test_set_key_applies_live_without_restart():
    result = secrets_store.set_key("google_api_key", "sk-test-abcd1234")
    assert result == {"field": "google_api_key", "set": True, "tail": "1234"}

    from config.settings import settings

    assert settings.google_api_key == "sk-test-abcd1234"
    st = secrets_store.status()
    assert st["keys"]["google_api_key"] == {"set": True, "tail": "1234", "stored": True}
    # File persists + masked everywhere.
    data = secrets_store.load()
    assert data["google_api_key"] == "sk-test-abcd1234"


def test_unknown_field_rejected():
    with pytest.raises(ValueError):
        secrets_store.set_key("not_a_key_field", "x")


def test_oversized_value_rejected():
    with pytest.raises(ValueError):
        secrets_store.set_key("google_api_key", "x" * 800)


def test_clear_removes_stored_value():
    secrets_store.set_key("poolside_api_key", "psk-9999")
    result = secrets_store.set_key("poolside_api_key", "")
    assert result["set"] is False
    assert "poolside_api_key" not in secrets_store.load()
    from config.settings import settings

    assert settings.poolside_api_key == ""
    assert secrets_store.status()["keys"]["poolside_api_key"]["set"] is False


def test_consent_toggle():
    secrets_store.set_key("aria_cloud_consent", True)
    from config.settings import settings

    assert settings.aria_cloud_consent is True
    assert secrets_store.status()["cloud_consent"] is True
    secrets_store.set_key("aria_cloud_consent", False)
    assert settings.aria_cloud_consent is False


def test_apply_to_settings_simulates_restart():
    secrets_store.set_key("nvidia_api_key", "nvapi-7777aaaa")
    from config.settings import settings

    settings.nvidia_api_key = ""  # simulate a fresh process without env keys
    assert secrets_store.apply_to_settings() >= 1
    assert settings.nvidia_api_key == "nvapi-7777aaaa"


def test_env_value_reflected_as_set_but_not_stored(monkeypatch):
    monkeypatch.setattr(
        "config.settings.settings.openrouter_api_key", "sk-or-envlast", raising=False
    )
    st = secrets_store.status()
    assert st["keys"]["openrouter_api_key"] == {
        "set": True,
        "tail": "last",
        "stored": False,
    }


# ────────────────────────────────────────────── endpoint gating


def test_keys_endpoint_requires_session(monkeypatch):
    for key, value in ACCOUNTS.items():
        monkeypatch.setenv(key, value)
    c = client()
    assert c.get("/api/admin/keys").status_code == 401


def test_keys_endpoint_forbids_students(monkeypatch):
    for key, value in ACCOUNTS.items():
        monkeypatch.setenv(key, value)
    c = client()
    make_user("sk_student")
    me = login(c, "sk_student")
    r = c.get("/api/admin/keys", headers=bearer(me["token"]))
    assert r.status_code == 403


def test_keys_read_and_write_roundtrip(monkeypatch):
    for key, value in ACCOUNTS.items():
        monkeypatch.setenv(key, value)
    admin = unlocked_admin("sk_admin")
    c = client()

    r = c.get("/api/admin/keys", headers=bearer(admin["token"]))
    assert r.status_code == 200
    body = r.json()
    assert "keys" in body and "cloud_consent" in body
    assert body["keys"]["google_api_key"]["set"] is False

    # Mutation works inside the step-up window…
    r2 = c.post(
        "/api/admin/keys",
        json={"field": "google_api_key", "value": "AIza-test-tail9"},
        headers=bearer(admin["token"]),
    )
    assert r2.status_code == 200, r2.text
    assert r2.json() == {"field": "google_api_key", "set": True, "tail": "ail9"}

    body = c.get("/api/admin/keys", headers=bearer(admin["token"])).json()
    assert body["keys"]["google_api_key"] == {
        "set": True,
        "tail": "ail9",
        "stored": True,
    }

    # …and clearing works too.
    r3 = c.post(
        "/api/admin/keys",
        json={"field": "google_api_key", "value": ""},
        headers=bearer(admin["token"]),
    )
    assert r3.status_code == 200
    assert r3.json()["set"] is False


def test_keys_mutation_requires_fresh_step_up(monkeypatch):
    for key, value in ACCOUNTS.items():
        monkeypatch.setenv(key, value)
    c = client()
    make_user("sk_admin2", role="superadmin")
    me = login(c, "sk_admin2")  # NO unlock
    r = c.post(
        "/api/admin/keys",
        json={"field": "google_api_key", "value": "x"},
        headers=bearer(me["token"]),
    )
    assert r.status_code == 403
    assert r.json()["error"]["type"] == "admin_locked"


def test_unknown_field_rejected_over_http(monkeypatch):
    for key, value in ACCOUNTS.items():
        monkeypatch.setenv(key, value)
    admin = unlocked_admin("sk_admin3")
    c = client()
    r = c.post(
        "/api/admin/keys",
        json={"field": "root_password", "value": "evil"},
        headers=bearer(admin["token"]),
    )
    assert r.status_code == 400


def test_no_secret_values_leak_through_admin_config(monkeypatch):
    for key, value in ACCOUNTS.items():
        monkeypatch.setenv(key, value)
    secrets_store.set_key("google_api_key", "AIza-secret-not-for-config")
    admin = unlocked_admin("sk_admin4")
    c = client()
    config = c.get("/api/admin/config", headers=bearer(admin["token"])).json()
    dumped = str(config)
    assert "AIza-secret-not-for-config" not in dumped
