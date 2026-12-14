"""Online sign-up protection: public config, Turnstile, per-IP throttle.

Hermetic: no servers, no tunnels, no real Cloudflare calls. ``respx``
intercepts the siteverify endpoint; router integration tests monkeypatch
``services.turnstile.verify`` exactly as the real router calls it.
"""

from __future__ import annotations

import asyncio
import importlib.util
import plistlib
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import main
from routers import auth as auth_router
from services import accounts, turnstile

SITE_KEY = "0x4AAAAAAA-test-site-key"
SECRET_KEY = "0x4AAAAAAA-test-secret-key"


def client() -> TestClient:
    return TestClient(main.app)  # no lifespan — no model warmup in tests


@pytest.fixture(autouse=True)
def _clear_signup_window():
    auth_router._reset_signup_throttle()
    yield
    auth_router._reset_signup_throttle()


def accounts_mode(monkeypatch, *, turnstile_keys: bool = False, limit=None) -> None:
    monkeypatch.setenv("ARIA_AUTH_MODE", "accounts")
    monkeypatch.setenv("ARIA_OPEN_REGISTRATION", "1")
    if turnstile_keys:
        monkeypatch.setenv("TURNSTILE_SITE_KEY", SITE_KEY)
        monkeypatch.setenv("TURNSTILE_SECRET_KEY", SECRET_KEY)
    else:
        monkeypatch.delenv("TURNSTILE_SITE_KEY", raising=False)
        monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    if limit is None:
        monkeypatch.delenv("ARIA_SIGNUP_HOURLY_LIMIT", raising=False)
    else:
        monkeypatch.setenv("ARIA_SIGNUP_HOURLY_LIMIT", str(limit))


def local_mode(monkeypatch) -> None:
    monkeypatch.setenv("ARIA_AUTH_MODE", "local")
    monkeypatch.delenv("TURNSTILE_SITE_KEY", raising=False)
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)


def register(
    c: TestClient,
    username: str,
    *,
    token: str | None = None,
    password="SturdyPass123",
    email: str | None = None,
):
    body = {"username": username, "password": password}
    if email is None:
        email = f"{username}@example.com" if username else ""
    if email:
        body["email"] = email
    if token is not None:
        body["turnstile_token"] = token
    return c.post("/api/auth/register", json=body)


# ───────────────────────────── public config endpoint


def test_config_is_public_in_accounts_mode(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    c = client()

    r = c.get("/api/auth/config")  # deliberately no Authorization header
    assert r.status_code == 200, r.text
    assert r.json() == {
        "accounts_mode": True,
        "open_registration": True,
        "turnstile_site_key": SITE_KEY,
    }

    # Other API surfaces still require a session.
    assert c.get("/api/chat/conversations").status_code == 401


def test_config_reports_closed_registration(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    monkeypatch.setenv("ARIA_OPEN_REGISTRATION", "0")
    cfg = client().get("/api/auth/config").json()
    assert cfg["open_registration"] is False
    assert cfg["accounts_mode"] is True


def test_config_returns_public_site_key_even_without_secret(monkeypatch):
    accounts_mode(monkeypatch)
    monkeypatch.setenv("TURNSTILE_SITE_KEY", SITE_KEY)
    cfg = client().get("/api/auth/config").json()
    # The site key is public; the launcher still refuses to open public
    # registration with a site key but no server secret.
    assert cfg["turnstile_site_key"] == SITE_KEY


def test_local_mode_unchanged_without_keys(monkeypatch):
    local_mode(monkeypatch)
    c = client()
    cfg = c.get("/api/auth/config").json()
    assert cfg == {
        "accounts_mode": False,
        "open_registration": True,
        "turnstile_site_key": "",
    }
    r = register(c, "onlinelocaluser")
    assert r.status_code == 200, r.text
    assert r.json()["token"].startswith("ses_")


def test_online_profile_refuses_signup_without_turnstile(monkeypatch):
    accounts_mode(monkeypatch)
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")
    c = client()

    r = register(c, "onlineguardnokeys")

    assert r.status_code == 503
    assert "not configured" in r.json()["detail"]


def test_online_profile_refuses_site_key_without_secret(monkeypatch):
    accounts_mode(monkeypatch)
    monkeypatch.setenv("TURNSTILE_SITE_KEY", SITE_KEY)
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")

    r = register(client(), "onlineguardsiteonly")

    assert r.status_code == 503


def test_online_profile_with_full_turnstile_can_register(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")

    async def fake_verify(token, remote_ip=None):
        return token == "verified"

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    r = register(client(), "onlineguardfull", token="verified")
    assert r.status_code == 200, r.text
    assert r.json()["token"].startswith("ses_")


def test_online_signup_requires_email(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")

    r = register(client(), "onlinenoemail", email="", token="verified")

    assert r.status_code == 400
    assert "Email" in r.json()["detail"]


def test_online_signup_derives_username_and_logs_in_by_email(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")

    async def fake_verify(token, remote_ip=None):
        return token == "verified"

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    c = client()
    email = "Dhanesh.Balavijayan@School.Example"

    r = register(c, "", token="verified", email=email)

    assert r.status_code == 200, r.text
    me = r.json()
    assert me["username"] == "dhanesh.balavijayan"
    assert me["email"] == "dhanesh.balavijayan@school.example"

    signed_in = c.post(
        "/api/auth/login",
        json={
            "username": "DHANESH.BALAVIJAYAN@SCHOOL.EXAMPLE",
            "password": "SturdyPass123",
        },
    )
    assert signed_in.status_code == 200, signed_in.text


def test_online_signup_rejects_invalid_and_duplicate_email(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    monkeypatch.setenv("ARIA_LOCAL_TOOLS", "0")

    async def fake_verify(token, remote_ip=None):
        return token == "verified"

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    c = client()

    bad = register(c, "onlinebademail", token="verified", email="not-an-email")
    assert bad.status_code == 400
    assert "@" in bad.json()["detail"]

    too_long = "a" * 64 + "@" + ("b" * 186) + ".com"
    assert len(too_long) > 254
    long_response = register(c, "onlinelongemail", token="verified", email=too_long)
    assert long_response.status_code == 400

    first = register(c, "onlineemailfirst", token="verified", email="dup@example.com")
    assert first.status_code == 200, first.text
    duplicate = register(
        c, "onlineemailsecond", token="verified", email="DUP@example.com"
    )
    assert duplicate.status_code == 400
    assert "email" in duplicate.json()["detail"].lower()


# ─────────────────────────────── Turnstile service


def test_turnstile_disabled_without_secret(monkeypatch):
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    # Local mode: no token needed and no outbound call attempted.
    assert asyncio.run(turnstile.verify("", "203.0.113.10")) is True


def test_turnstile_missing_token_is_rejected_without_network(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", SECRET_KEY)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(turnstile.SITEVERIFY_URL).mock(
            return_value=httpx.Response(200, json={"success": True})
        )
        assert asyncio.run(turnstile.verify("", "203.0.113.10")) is False
        assert not route.called


@respx.mock
def test_turnstile_success_sends_secret_token_and_ip(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", SECRET_KEY)
    route = respx.post(turnstile.SITEVERIFY_URL).mock(
        return_value=httpx.Response(200, json={"success": True})
    )

    assert asyncio.run(turnstile.verify("token-abc", "203.0.113.10")) is True

    request = route.calls.last.request
    payload = parse_qs(request.content.decode())
    assert payload["secret"] == [SECRET_KEY]
    assert payload["response"] == ["token-abc"]
    assert payload["remoteip"] == ["203.0.113.10"]


@respx.mock
def test_turnstile_failed_verification_is_rejected(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", SECRET_KEY)
    respx.post(turnstile.SITEVERIFY_URL).mock(
        return_value=httpx.Response(
            200, json={"success": False, "error-codes": ["invalid-input-response"]}
        )
    )
    assert asyncio.run(turnstile.verify("bad-token", "203.0.113.10")) is False


@respx.mock
def test_turnstile_network_error_fails_closed(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", SECRET_KEY)
    respx.post(turnstile.SITEVERIFY_URL).mock(
        side_effect=httpx.ConnectError("cloudflare unreachable")
    )
    with pytest.raises(turnstile.TurnstileUnavailable):
        asyncio.run(turnstile.verify("token-abc", "203.0.113.10"))


@respx.mock
def test_turnstile_upstream_5xx_fails_closed(monkeypatch):
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", SECRET_KEY)
    respx.post(turnstile.SITEVERIFY_URL).mock(
        return_value=httpx.Response(503, text="upstream down")
    )
    with pytest.raises(turnstile.TurnstileUnavailable):
        asyncio.run(turnstile.verify("token-abc", "203.0.113.10"))


# ─────────────────────── register integration (fake verifier)


def test_register_verifies_turnstile_before_create(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    seen: list[tuple[str, str]] = []

    async def fake_verify(token: str, remote_ip: str) -> bool:
        seen.append((token, remote_ip))
        return True

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    c = client()

    r = register(c, "onlineturnstileok", token="token-ok")
    assert r.status_code == 200, r.text
    assert seen and seen[0][0] == "token-ok"
    assert seen[0][1]  # client address was passed through
    assert accounts.get_user_by_username("onlineturnstileok") is not None


def test_register_rejected_token_never_creates_user(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)
    created: list[tuple] = []

    async def fake_verify(token: str, remote_ip: str) -> bool:
        return False

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    monkeypatch.setattr(
        auth_router.accounts,
        "create_user",
        lambda *a, **k: created.append((a, k)),
    )
    c = client()

    r = register(c, "onlineturnstilebad", token="token-bad")
    assert r.status_code == 400
    assert "verification failed" in r.json()["detail"].lower()
    assert created == []


def test_register_missing_token_rejected_when_configured(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)

    async def fake_verify(token: str, remote_ip: str) -> bool:
        return bool(token)

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    r = register(client(), "onlineturnstilemissing")
    assert r.status_code == 400
    assert accounts.get_user_by_username("onlineturnstilemissing") is None


def test_register_siteverify_outage_returns_503(monkeypatch):
    accounts_mode(monkeypatch, turnstile_keys=True)

    async def fake_verify(token: str, remote_ip: str) -> bool:
        raise turnstile.TurnstileUnavailable("down")

    monkeypatch.setattr(turnstile, "verify", fake_verify)
    r = register(client(), "onlineturnstileoutage", token="token-ok")
    assert r.status_code == 503
    assert "unavailable" in r.json()["detail"].lower()
    assert accounts.get_user_by_username("onlineturnstileoutage") is None


def test_register_without_turnstile_config_is_unchanged(monkeypatch):
    accounts_mode(monkeypatch)  # accounts mode, but no Turnstile keys
    r = register(client(), "onlinenoturnstile")
    assert r.status_code == 200, r.text
    assert accounts.get_user_by_username("onlinenoturnstile") is not None


# ───────────────────────────── per-IP signup throttle


def test_signup_throttle_returns_429_and_retry_after(monkeypatch):
    accounts_mode(monkeypatch, limit=2)
    c = client()
    assert register(c, "onlineratelimit1").status_code == 200
    assert register(c, "onlineratelimit2").status_code == 200

    r = register(c, "onlineratelimit3")
    assert r.status_code == 429
    retry_after = int(r.headers["retry-after"])
    assert 1 <= retry_after <= 3600
    assert "too many sign-ups" in r.json()["detail"].lower()
    assert accounts.get_user_by_username("onlineratelimit3") is None


def test_signup_throttle_disabled_by_default_or_zero(monkeypatch):
    accounts_mode(monkeypatch, limit=0)
    c = client()
    for name in ("onlineratenone1", "onlineratenone2", "onlineratenone3"):
        assert register(c, name).status_code == 200


def test_failed_registration_does_not_burn_throttle_slot(monkeypatch):
    accounts_mode(monkeypatch, limit=1)
    accounts._init_schema()
    if accounts.get_user_by_username("onlinetaken") is None:
        accounts.create_user("onlinetaken", "SturdyPass123")
    c = client()

    # Duplicate username is a failed registration: its reserved slot is
    # released, so one legitimate account can still be created this hour.
    assert register(c, "onlinetaken").status_code == 400
    assert register(c, "onlinerateslot").status_code == 200
    assert register(c, "onlinerateslot2").status_code == 429


# ─────────────────────────── scripts / launcher artefacts


def test_online_launcher_has_valid_bash_syntax():
    launcher = Path(__file__).resolve().parents[2] / "bin" / "aria-online"
    result = subprocess.run(
        ["bash", "-n", str(launcher)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    text = launcher.read_text(encoding="utf-8")
    assert "--host 127.0.0.1" in text
    assert "--forwarded-allow-ips=127.0.0.1" in text
    assert "ARIA_SERVE_UI=1" in text
    assert "caffeinate -dimsu" in text


def test_launchd_template_is_valid_and_holds_no_secrets():
    path = (
        Path(__file__).resolve().parents[2] / "deploy" / "com.aria.online.plist.example"
    )
    text = path.read_text(encoding="utf-8")
    plist = plistlib.loads(text.encode())
    assert plist["Label"] == "com.aria.online"
    assert plist["KeepAlive"] is True
    assert "aria-online" in " ".join(plist["ProgramArguments"])
    for secret in (
        "TURNSTILE_SECRET_KEY",
        "NGROK_AUTHTOKEN",
        "ARIA_ONLINE_ADMIN_PASSWORD",
    ):
        assert secret not in text


def _load_bootstrap_module():
    path = Path(__file__).resolve().parents[2] / "scripts" / "online_bootstrap.py"
    spec = importlib.util.spec_from_file_location("online_bootstrap_test", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


BOOTSTRAP = _load_bootstrap_module()


def test_bootstrap_plan_creates_with_strong_password():
    action, message = BOOTSTRAP.plan_bootstrap(None, "onlineadmin", "SturdyPass123")
    assert action == "create"
    assert "onlineadmin" in message


def test_bootstrap_plan_rejects_weak_or_missing_password():
    for password in ("", "short", "onlyletters"):
        action, message = BOOTSTRAP.plan_bootstrap(None, "onlineadmin", password)
        assert action == "error"
        assert "password" in message.lower()


def test_bootstrap_plan_is_idempotent_for_existing_admin():
    existing = {"id": 7, "role": "superadmin", "status": "active"}
    action, message = BOOTSTRAP.plan_bootstrap(existing, "onlineadmin", "ignored")
    assert action == "skip"
    assert "unchanged" in message


def test_bootstrap_plan_refuses_to_promote_existing_student():
    existing = {"id": 8, "role": "student", "status": "active"}
    action, message = BOOTSTRAP.plan_bootstrap(
        existing, "onlinestudent", "SturdyPass123"
    )
    assert action == "error"
    assert "refusing" in message.lower()


def test_bootstrap_plan_refuses_suspended_admin():
    existing = {"id": 9, "role": "admin", "status": "suspended"}
    action, _ = BOOTSTRAP.plan_bootstrap(existing, "onlineadmin", "SturdyPass123")
    assert action == "error"


def test_bootstrap_is_noop_in_local_mode(monkeypatch, capsys):
    monkeypatch.setenv("ARIA_AUTH_MODE", "local")
    assert BOOTSTRAP.main([]) == 0
    assert "not accounts" in capsys.readouterr().out
