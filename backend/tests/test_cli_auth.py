"""Accounts-mode CLI tests: token storage, login/logout/whoami/unlock."""

from __future__ import annotations

import argparse
import asyncio
import io
import stat
import sys

import pytest

from aria_cli import auth
from aria_cli.app import main as cli_main
from aria_cli.commands import cmd_login, cmd_logout, cmd_unlock, cmd_whoami
from aria_cli.errors import ApiError, CliError
from aria_cli.output import Console
from aria_cli.parser import build_parser


@pytest.fixture(autouse=True)
def token_file(tmp_path, monkeypatch):
    path = tmp_path / "token"
    monkeypatch.setenv("ARIA_CLI_TOKEN_FILE", str(path))
    monkeypatch.delenv("ARIA_API_TOKEN", raising=False)
    return path


def _console() -> tuple[Console, io.StringIO, io.StringIO]:
    out, err = io.StringIO(), io.StringIO()
    return Console(stdout=out, stderr=err, color=False), out, err


def _run(coro):
    return asyncio.run(coro)


class FakeClient:
    base_url = "http://127.0.0.1:8000"

    def __init__(self) -> None:
        self.login_error: Exception | None = None
        self.login_calls: list[tuple[str, str]] = []
        self.unlock_calls: list[tuple[str, str]] = []
        self.logged_out = False
        self.me_payload = {
            "username": "dhanesh",
            "role": "admin",
            "auth_mode": "accounts",
        }

    async def login(self, username: str, password: str) -> dict:
        self.login_calls.append((username, password))
        if self.login_error is not None:
            raise self.login_error
        return {
            "token": "session-token-123",
            "username": username,
            "role": "admin",
            "auth_mode": "accounts",
        }

    async def me(self) -> dict:
        return self.me_payload

    async def logout(self) -> dict:
        self.logged_out = True
        return {"ok": True}

    async def admin_unlock(self, username: str, password: str) -> dict:
        self.unlock_calls.append((username, password))
        return {"ok": True, "window_minutes": 15}


def test_token_store_roundtrip_and_permissions(token_file):
    saved = auth.save_token("  abc.def  ")
    assert saved == token_file
    assert token_file.read_text() == "abc.def\n"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert auth.load_token() == "abc.def"
    assert auth.clear_token() is True
    assert auth.clear_token() is False


def test_token_env_overrides_file(monkeypatch):
    auth.save_token("from-file")
    monkeypatch.setenv("ARIA_API_TOKEN", "from-env")
    assert auth.load_token() == "from-env"


def test_login_prompts_via_stdin_and_stores_token(monkeypatch, token_file):
    monkeypatch.setattr(sys, "stdin", io.StringIO("hunter2\n"))
    args = argparse.Namespace(token="", username="dhanesh", password_stdin=True)
    fake = FakeClient()
    console, out, _ = _console()

    code = _run(cmd_login(args, fake, console))

    assert code == 0
    assert fake.login_calls == [("dhanesh", "hunter2")]
    assert token_file.read_text().strip() == "session-token-123"
    assert "Logged in as dhanesh (admin)" in out.getvalue()
    assert "session-token-123" not in out.getvalue()


def test_login_wrong_password_is_user_facing(monkeypatch, token_file):
    monkeypatch.setattr(sys, "stdin", io.StringIO("wrong\n"))
    args = argparse.Namespace(token="", username="dhanesh", password_stdin=True)
    fake = FakeClient()
    fake.login_error = ApiError("nope", status_code=401)
    console, _, _ = _console()

    with pytest.raises(CliError, match="Wrong email/username or password"):
        _run(cmd_login(args, fake, console))
    assert not token_file.exists()


def test_login_imports_existing_token(token_file):
    args = argparse.Namespace(token="imported-token", username="", password_stdin=False)
    fake = FakeClient()
    console, out, err = _console()

    code = _run(cmd_login(args, fake, console))

    assert code == 0
    assert token_file.read_text().strip() == "imported-token"
    assert "dhanesh (admin)" in out.getvalue()
    assert "Imported" in err.getvalue()


def test_logout_revokes_and_clears(token_file):
    auth.save_token("session")
    args = argparse.Namespace()
    fake = FakeClient()
    console, out, _ = _console()

    code = _run(cmd_logout(args, fake, console))

    assert code == 0
    assert fake.logged_out is True
    assert not token_file.exists()
    assert "Logged out" in out.getvalue()


def test_whoami_prints_account():
    args = argparse.Namespace()
    console, out, _ = _console()
    assert _run(cmd_whoami(args, FakeClient(), console)) == 0
    assert "dhanesh (admin)" in out.getvalue()


def test_unlock_uses_signed_in_username(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("hunter2\n"))
    args = argparse.Namespace(username="", password_stdin=True)
    fake = FakeClient()
    console, out, _ = _console()

    code = _run(cmd_unlock(args, fake, console))

    assert code == 0
    assert fake.unlock_calls == [("dhanesh", "hunter2")]
    assert "15 minutes" in out.getvalue()


def test_app_dispatches_login(monkeypatch, token_file):
    monkeypatch.setattr(sys, "stdin", io.StringIO("hunter2\n"))
    fake = FakeClient()
    console, out, _ = _console()

    code = cli_main(
        ["login", "--username", "dhanesh", "--password-stdin"],
        client=fake,
        console=console,
    )

    assert code == 0
    assert token_file.read_text().strip() == "session-token-123"
    assert "Logged in" in out.getvalue()


def test_parser_exposes_session_commands_and_computer_use_scope():
    parser = build_parser()
    login = parser.parse_args(["login", "--username", "u", "--token", "tok", "--json"])
    assert login.command == "login"
    assert login.username == "u"
    assert login.token == "tok"
    assert login.json is True

    grant = parser.parse_args(
        ["computer", "grant", "--scope", "computer_use", "--minutes", "15"]
    )
    assert grant.command == "computer"
    assert grant.scope == "computer_use"
    assert grant.minutes == 15

    unlock = parser.parse_args(["unlock", "--password-stdin"])
    assert unlock.command == "unlock"
    assert unlock.password_stdin is True
