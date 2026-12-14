"""Tests for the ARIA CLI — parser, SSE, streaming, grants and diagnostics.

Everything runs against in-memory fakes (``httpx.MockTransport`` or small duck
typed clients); no backend or Ollama process is required.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

from aria_cli import commands as cli_commands
from aria_cli import config as cli_config
from aria_cli.client import AriaClient, is_loopback_url, normalize_base_url
from aria_cli.commands import (
    cmd_ask,
    cmd_chat,
    cmd_completion,
    cmd_computer,
    cmd_doctor,
    cmd_run,
    exit_code_for_returncode,
)
from aria_cli.completions import completion_script
from aria_cli.config import ConfigState, configured_models, load_config
from aria_cli.errors import ApiError, CliError, StreamProtocolError
from aria_cli.output import Console
from aria_cli.parser import build_parser
from aria_cli.sse import SSEEvent, decode_event, iter_sse

# ── Helpers ─────────────────────────────────────────────────────────────────


def make_console(
    stdin_text: str = "", *, json_mode: bool = False
) -> tuple[Console, io.StringIO, io.StringIO]:
    out = io.StringIO()
    err = io.StringIO()
    console = Console(
        stdout=out,
        stderr=err,
        stdin=io.StringIO(stdin_text),
        color=False,
        json_mode=json_mode,
    )
    return console, out, err


async def _lines(*items: str):
    for item in items:
        yield item


class FakeStream:
    """Duck-typed ChatStream yielding already-decoded frames."""

    def __init__(self, events: list[dict], conversation_id: str) -> None:
        self._events = events
        self.conversation_id = conversation_id

    async def events(self):
        for frame in self._events:
            yield frame


class FakeChatClient:
    """Records chat calls; returns one scripted answer per call."""

    base_url = "http://127.0.0.1:8000"

    def __init__(self, turns: list[tuple[list[dict], str]]) -> None:
        self.turns = list(turns)
        self.calls: list[dict] = []

    @asynccontextmanager
    async def chat(
        self,
        *,
        message: str,
        conversation_id: str = "",
        mode: str = "normal",
        temp: bool = False,
    ):
        self.calls.append(
            {
                "message": message,
                "conversation_id": conversation_id,
                "mode": mode,
                "temp": temp,
            }
        )
        events, conv = self.turns.pop(0)
        yield FakeStream(events, conv)


class FakeDoctorClient:
    """Fake backend for doctor tests. Pass exceptions to simulate failures."""

    base_url = "http://127.0.0.1:8000"

    def __init__(
        self,
        *,
        health: dict | Exception | None = None,
        tags: list[str] | Exception | None = None,
        status: dict | Exception | None = None,
    ) -> None:
        self.health_result = (
            {"status": "ok", "version": "2.1.0"} if health is None else health
        )
        self.tags_result = (
            ["qwen3.5:4b", "qwen3.5:9b", "qwen3-embedding:0.6b"]
            if tags is None
            else tags
        )
        self.status_result = (
            {"enabled": True, "allow_shell": False, "roots": [], "grants": {}}
            if status is None
            else status
        )
        self.ollama_calls: list[str | None] = []

    @staticmethod
    def _value(result):
        if isinstance(result, Exception):
            raise result
        return result

    async def health(self):
        return self._value(self.health_result)

    async def ollama_tags(self, ollama_url=None):
        self.ollama_calls.append(ollama_url)
        return self._value(self.tags_result)

    async def computer_status(self):
        return self._value(self.status_result)


def _config_state(tmp_path: Path, data: dict | None = None) -> ConfigState:
    return ConfigState(
        tmp_path / "config.json",
        data
        if data is not None
        else {
            "model": "qwen3.5:4b",
            "hard_model": "qwen3.5:9b",
            "embedding_model": "qwen3-embedding:0.6b",
        },
        loaded=True,
    )


# ── Parser ──────────────────────────────────────────────────────────────────


def test_parser_ask_defaults():
    args = build_parser().parse_args(["ask", "Explain", "this"])
    assert args.command == "ask"
    assert args.question == ["Explain", "this"]
    assert args.mode == "normal"
    assert args.conversation == ""
    assert args.temp is False
    assert args.base_url is None
    assert args.json is False


@pytest.mark.parametrize(
    "argv",
    [
        ["--json", "--base-url", "http://example.test:9000", "ask", "hi"],
        ["ask", "hi", "--json", "--base-url", "http://example.test:9000"],
    ],
)
def test_parser_global_options_before_or_after_subcommand(argv):
    args = build_parser().parse_args(argv)
    assert args.json is True
    assert args.base_url == "http://example.test:9000"


def test_parser_ask_mode_and_conversation():
    args = build_parser().parse_args(
        ["ask", "--mode", "socratic", "--conversation", "conv-9", "why?"]
    )
    assert args.mode == "socratic"
    assert args.conversation == "conv-9"


def test_parser_rejects_unknown_mode():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["ask", "hi", "--mode", "turbo"])


def test_parser_computer_grant_defaults_and_scope():
    parser = build_parser()
    defaults = parser.parse_args(["computer", "grant"])
    assert defaults.computer_action == "grant"
    assert defaults.scope == "computer"
    assert defaults.minutes == 120

    custom = parser.parse_args(
        ["computer", "grant", "--scope", "computer_shell", "--minutes", "45"]
    )
    assert custom.scope == "computer_shell"
    assert custom.minutes == 45


def test_parser_computer_rejects_out_of_range_minutes():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["computer", "grant", "--minutes", "999"])


def test_parser_run_options():
    args = build_parser().parse_args(
        ["run", "echo", "hi", "--cwd", "/tmp", "--timeout", "15"]
    )
    assert args.command == "run"
    assert args.run_command == ["echo", "hi"]
    assert args.timeout == 15
    assert args.cwd == "/tmp"


def test_parser_completion_shells():
    parser = build_parser()
    assert parser.parse_args(["completion", "bash"]).shell == "bash"
    assert parser.parse_args(["completion", "zsh"]).shell == "zsh"
    assert parser.parse_args(["completion", "fish"]).shell == "fish"
    with pytest.raises(SystemExit):
        parser.parse_args(["completion", "powershell"])


@pytest.mark.parametrize(
    ("shell", "needle"),
    [
        ("bash", "complete -F _aria_complete aria"),
        ("zsh", "#compdef aria"),
        ("fish", "complete -c aria -f"),
    ],
)
def test_completion_scripts_cover_each_shell(shell, needle):
    script = completion_script(shell)
    assert needle in script
    assert "computer" in script and "doctor" in script


async def test_cmd_completion_prints_script_without_trailing_noise():
    console, out, err = make_console()
    args = build_parser().parse_args(["completion", "bash"])
    code = await cmd_completion(args, object(), console)
    assert code == 0
    assert out.getvalue().startswith("# ARIA bash completion")
    assert err.getvalue() == ""


def test_parser_no_command():
    assert build_parser().parse_args([]).command is None


# ── SSE parsing ─────────────────────────────────────────────────────────────


async def test_sse_multiline_data_joined_with_newline():
    events = [
        event
        async for event in iter_sse(
            _lines("data: first", "data: second", "", "data: third", "")
        )
    ]
    assert [event.data for event in events] == ["first\nsecond", "third"]


async def test_sse_event_and_id_fields():
    events = [
        event
        async for event in iter_sse(
            _lines("id: 42", "event: done", 'data: {"type": "done"}', "")
        )
    ]
    assert len(events) == 1
    assert events[0].event == "done"
    assert events[0].id == "42"
    assert decode_event(events[0]) == {"type": "done"}


async def test_sse_comments_crlf_and_eof_flush():
    events = [
        event
        async for event in iter_sse(
            _lines(": keep-alive\r\n", "data: one\r\n", "\r\n", "data: two")
        )
    ]
    assert [event.data for event in events] == ["one", "two"]


async def test_sse_ignores_unknown_fields_and_blank_frames():
    events = [
        event
        async for event in iter_sse(
            _lines("retry: 1000", "foo: bar", "", "data: payload", "")
        )
    ]
    assert [event.data for event in events] == ["payload"]


def test_sse_decode_error_frame():
    event = SSEEvent('{"type": "error", "content": "boom"}')
    assert decode_event(event) == {"type": "error", "content": "boom"}


def test_sse_decode_rejects_malformed_json_and_non_objects():
    with pytest.raises(StreamProtocolError):
        decode_event(SSEEvent("not json"))
    with pytest.raises(StreamProtocolError):
        decode_event(SSEEvent('"just a string"'))


# ── ask ─────────────────────────────────────────────────────────────────────


async def test_ask_streams_tokens_and_prints_conversation_id():
    client = FakeChatClient(
        [
            (
                [
                    {"type": "text", "content": "Hel"},
                    {"type": "text", "content": "lo"},
                    {"type": "done"},
                ],
                "conv-123",
            )
        ]
    )
    console, out, err = make_console()
    args = build_parser().parse_args(
        ["ask", "--mode", "fast", "--conversation", "prev", "Say", "hello"]
    )

    code = await cmd_ask(args, client, console)

    assert code == 0
    assert out.getvalue() == "Hello\n"
    assert "conversation: conv-123" in err.getvalue()
    assert client.calls == [
        {
            "message": "Say hello",
            "conversation_id": "prev",
            "mode": "fast",
            "temp": False,
        }
    ]


async def test_ask_error_frame_exits_nonzero():
    client = FakeChatClient(
        [
            (
                [
                    {"type": "text", "content": "partial"},
                    {"type": "error", "content": "model crashed"},
                    {"type": "done"},
                ],
                "conv-err",
            )
        ]
    )
    console, out, err = make_console()
    args = build_parser().parse_args(["ask", "hi"])

    code = await cmd_ask(args, client, console)

    assert code == 1
    assert out.getvalue() == "partial\n"
    assert "model crashed" in err.getvalue()


async def test_ask_json_mode_emits_ndjson_and_meta():
    client = FakeChatClient(
        [([{"type": "text", "content": "Hi"}, {"type": "done"}], "conv-json")]
    )
    console, out, err = make_console(json_mode=True)
    args = build_parser().parse_args(["ask", "--json", "hi"])

    code = await cmd_ask(args, client, console)

    assert code == 0
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert lines[0] == {"type": "text", "content": "Hi"}
    assert lines[1] == {"type": "done"}
    assert lines[2] == {
        "type": "meta",
        "conversation_id": "conv-json",
        "mode": "normal",
    }
    assert "conversation:" not in err.getvalue()


async def test_ask_posts_multipart_and_streams_over_http():
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        body = b'data: {"type": "text", "content": "Hi"}\n\ndata: {"type": "done"}\n\n'
        return httpx.Response(
            200,
            headers={
                "content-type": "text/event-stream",
                "x-conversation-id": "conv-http",
            },
            content=body,
        )

    console, out, err = make_console()
    args = build_parser().parse_args(
        ["ask", "--mode", "fast", "--conversation", "abc", "hello there"]
    )
    async with AriaClient(
        "http://127.0.0.1:8000",
        token="test-token",
        transport=httpx.MockTransport(handler),
    ) as client:
        code = await cmd_ask(args, client, console)

    request = captured["request"]
    assert code == 0
    assert out.getvalue() == "Hi\n"
    assert "conversation: conv-http" in err.getvalue()
    assert request.method == "POST"
    assert request.url.path == "/api/chat"
    assert request.headers["authorization"] == "Bearer test-token"
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content.decode()
    assert 'name="message"' in body and "hello there" in body
    assert 'name="mode"' in body and "fast" in body
    assert 'name="conversation_id"' in body and "abc" in body


async def test_chat_http_error_is_wrapped_with_hint():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Sign in required."})

    async with AriaClient(
        "http://127.0.0.1:8000", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(ApiError) as info:
            async with client.chat(message="hi"):
                pass

    assert info.value.status_code == 401
    assert "Sign in required." in str(info.value)
    assert "aria login" in str(info.value)
    assert "--token" in str(info.value)


async def test_ollama_tags_never_receives_backend_bearer_token():
    captured: dict[str, str | None] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["authorization"] = request.headers.get("authorization")
        return httpx.Response(
            200, json={"models": [{"name": "qwen3.5:4b"}, {"name": "other:1b"}]}
        )

    async with AriaClient(
        "http://127.0.0.1:8000",
        token="server-token",
        transport=httpx.MockTransport(handler),
    ) as client:
        names = await client.ollama_tags("http://ollama.test:11434")

    assert names == ["qwen3.5:4b", "other:1b"]
    assert captured["authorization"] is None


# ── chat REPL ───────────────────────────────────────────────────────────────


async def test_chat_keeps_conversation_and_new_resets_it():
    client = FakeChatClient(
        [
            ([{"type": "text", "content": "one"}, {"type": "done"}], "conv-a"),
            ([{"type": "text", "content": "two"}, {"type": "done"}], "conv-b"),
            ([{"type": "text", "content": "three"}, {"type": "done"}], "conv-c"),
        ]
    )
    console, out, err = make_console("first\nsecond\n/new\nthird\n/exit\n")
    args = build_parser().parse_args(["chat"])

    code = await cmd_chat(args, client, console)

    assert code == 0
    assert [call["message"] for call in client.calls] == ["first", "second", "third"]
    assert [call["conversation_id"] for call in client.calls] == ["", "conv-a", ""]
    assert "one" in out.getvalue() and "two" in out.getvalue()
    assert "conversation: conv-a" in err.getvalue()
    assert "Bye." in out.getvalue()


async def test_chat_ignores_blank_lines_and_handles_eof():
    client = FakeChatClient([])
    console, out, _err = make_console("\n   \n")
    args = build_parser().parse_args(["chat"])

    code = await cmd_chat(args, client, console)

    assert code == 0
    assert client.calls == []
    assert "Bye." in out.getvalue()


async def test_chat_error_frame_does_not_end_repl():
    client = FakeChatClient(
        [
            ([{"type": "error", "content": "boom"}, {"type": "done"}], "conv-x"),
            ([{"type": "text", "content": "recovered"}, {"type": "done"}], "conv-x"),
        ]
    )
    console, out, err = make_console("bad\ngood\n/exit\n")
    args = build_parser().parse_args(["chat"])

    code = await cmd_chat(args, client, console)

    assert code == 0
    assert len(client.calls) == 2
    assert "boom" in err.getvalue()
    assert "recovered" in out.getvalue()


async def test_chat_unknown_slash_command_does_not_call_model():
    client = FakeChatClient([])
    console, _out, err = make_console("/nope\n/exit\n")
    args = build_parser().parse_args(["chat"])

    code = await cmd_chat(args, client, console)

    assert code == 0
    assert client.calls == []
    assert "unknown command" in err.getvalue()


async def test_chat_json_mode_keeps_stdout_as_ndjson():
    client = FakeChatClient(
        [([{"type": "text", "content": "hello"}, {"type": "done"}], "conv-json")]
    )
    console, out, err = make_console("hi\n/exit\n", json_mode=True)
    args = build_parser().parse_args(["chat", "--json"])

    code = await cmd_chat(args, client, console)

    assert code == 0
    lines = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [line["type"] for line in lines] == ["text", "done", "meta"]
    assert lines[-1]["conversation_id"] == "conv-json"
    # Prompts, banner and farewell go to stderr, never stdout.
    assert "you> " in err.getvalue()
    assert "Bye." in err.getvalue()


# ── computer ────────────────────────────────────────────────────────────────


async def test_computer_grant_payload_and_headers():
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(200, json={"scope": "computer_shell", "minutes": 45})

    console, out, _err = make_console()
    args = build_parser().parse_args(
        ["computer", "grant", "--scope", "computer_shell", "--minutes", "45"]
    )
    async with AriaClient(
        "http://127.0.0.1:8000",
        token="test-token",
        transport=httpx.MockTransport(handler),
    ) as client:
        code = await cmd_computer(args, client, console)

    request = captured["request"]
    assert code == 0
    assert request.method == "POST"
    assert request.url.path == "/api/computer/grant"
    assert request.headers["authorization"] == "Bearer test-token"
    assert json.loads(request.content) == {"scope": "computer_shell", "minutes": 45}
    assert "Granted computer + shell access for 45 minutes." in out.getvalue()


async def test_computer_revoke_payload():
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(200, json={"revoked": True})

    console, out, _err = make_console()
    args = build_parser().parse_args(["computer", "revoke", "--scope", "computer"])
    async with AriaClient(
        "http://127.0.0.1:8000", transport=httpx.MockTransport(handler)
    ) as client:
        code = await cmd_computer(args, client, console)

    request = captured["request"]
    assert code == 0
    assert request.method == "DELETE"
    assert request.url.path == "/api/computer/grant"
    assert json.loads(request.content) == {"scope": "computer"}
    assert out.getvalue() == "Revoked computer access.\n"


async def test_computer_status_renders_switches_and_grants():
    status = {
        "enabled": True,
        "allow_shell": False,
        "roots": ["~/Desktop", "~/.aria_data"],
        "grants": {
            "computer": {"by": "local", "seconds_left": 118},
            "computer_shell": {"by": "admin", "seconds_left": 3670},
        },
    }

    class Client:
        base_url = "http://127.0.0.1:8000"

        async def computer_status(self):
            return status

    console, out, _err = make_console()
    args = build_parser().parse_args(["computer", "status"])

    code = await cmd_computer(args, Client(), console)

    assert code == 0
    text = out.getvalue()
    assert "Computer access: on" in text
    assert "Shell commands: off" in text
    assert "  - ~/Desktop" in text
    assert "  - computer: 2m left (by local)" in text
    assert "  - computer_shell: 1h 01m left (by admin)" in text


async def test_computer_status_json_mode():
    class Client:
        base_url = "http://127.0.0.1:8000"

        async def computer_status(self):
            return {"enabled": False, "allow_shell": False, "roots": [], "grants": {}}

    console, out, _err = make_console(json_mode=True)
    args = build_parser().parse_args(["computer", "status"])

    code = await cmd_computer(args, Client(), console)

    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["enabled"] is False


# ── run / agent terminal ────────────────────────────────────────────────────


async def test_run_sends_agent_headers_and_payload():
    captured: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["request"] = request
        return httpx.Response(
            200,
            json={
                "stdout": "hi\n",
                "stderr": "warn\n",
                "returncode": 3,
                "command": "echo hi",
            },
        )

    console, out, err = make_console()
    args = build_parser().parse_args(
        ["run", "echo", "hi", "--cwd", "/tmp", "--timeout", "15"]
    )
    async with AriaClient(
        "http://127.0.0.1:8000",
        token="test-token",
        agent_token="agent-secret",
        transport=httpx.MockTransport(handler),
    ) as client:
        code = await cmd_run(args, client, console)

    request = captured["request"]
    assert code == 3
    assert request.method == "POST"
    assert request.url.path == "/api/agent/terminal"
    assert request.headers["x-agent-request"] == "1"
    assert request.headers["x-agent-token"] == "agent-secret"
    assert request.headers["authorization"] == "Bearer test-token"
    assert json.loads(request.content) == {
        "command": "echo hi",
        "timeout": 15,
        "cwd": "/tmp",
    }
    assert out.getvalue() == "hi\n"
    assert err.getvalue() == "warn\n"


async def test_run_error_response_returns_one():
    class Client:
        base_url = "http://127.0.0.1:8000"

        async def run_terminal(self, command, *, cwd=None, timeout=30):
            return {"error": "Command not allowed: rm"}

    console, out, err = make_console()
    args = build_parser().parse_args(["run", "rm -rf /"])

    code = await cmd_run(args, Client(), console)

    assert code == 1
    assert out.getvalue() == ""
    assert "Command not allowed: rm" in err.getvalue()


async def test_run_refuses_non_loopback_backend_before_request():
    class Client:
        base_url = "http://aria.example.com:8000"
        called = False

        async def run_terminal(self, command, *, cwd=None, timeout=30):
            self.called = True
            return {}

    client = Client()
    console, _out, _err = make_console()
    args = build_parser().parse_args(["run", "echo hi"])

    with pytest.raises(CliError, match="loopback"):
        await cmd_run(args, client, console)
    assert client.called is False


def test_exit_code_for_returncode():
    assert exit_code_for_returncode(0) == 0
    assert exit_code_for_returncode(7) == 7
    assert exit_code_for_returncode(-9) == 137
    assert exit_code_for_returncode(300) == 255
    assert exit_code_for_returncode("nope") == 1


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:8000", True),
        ("http://localhost:8000", True),
        ("http://[::1]:8000", True),
        ("http://192.168.1.5:8000", False),
        ("https://aria.example.com", False),
    ],
)
def test_is_loopback_url(url, expected):
    assert is_loopback_url(url) is expected


def test_normalize_base_url_adds_scheme_and_strips_slash(monkeypatch):
    monkeypatch.delenv("ARIA_API_URL", raising=False)
    assert normalize_base_url("127.0.0.1:8000/") == "http://127.0.0.1:8000"
    with pytest.raises(ApiError):
        normalize_base_url("ftp://example.com")


# ── doctor ──────────────────────────────────────────────────────────────────


def _doctor_args(parser_args: list[str] | None = None):
    return build_parser().parse_args(
        parser_args or ["doctor", "--ollama-url", "http://ollama.test:11434"]
    )


async def test_doctor_success(monkeypatch, tmp_path):
    state = _config_state(tmp_path)
    monkeypatch.setattr(cli_commands, "load_config", lambda: state)
    client = FakeDoctorClient()
    console, out, _err = make_console()

    code = await cmd_doctor(_doctor_args(), client, console)

    text = out.getvalue()
    assert code == 0
    assert text.count("✓") == 5
    assert "All checks passed." in text
    assert "main qwen3.5:4b" in text
    assert client.ollama_calls == ["http://ollama.test:11434"]


async def test_doctor_backend_and_ollama_failure(monkeypatch, tmp_path):
    state = _config_state(tmp_path)
    monkeypatch.setattr(cli_commands, "load_config", lambda: state)
    client = FakeDoctorClient(
        health=ApiError("connection refused", kind="connection"),
        tags=ApiError("ollama down", kind="connection"),
        status=ApiError("computer 403", status_code=403),
    )
    console, out, _err = make_console()

    code = await cmd_doctor(_doctor_args(), client, console)

    text = out.getvalue()
    assert code == 1
    assert "connection refused" in text
    assert "cannot verify" in text
    assert "computer 403" in text
    assert "check" in text and "failed." in text


async def test_doctor_missing_model(monkeypatch, tmp_path):
    state = _config_state(tmp_path)
    monkeypatch.setattr(cli_commands, "load_config", lambda: state)
    client = FakeDoctorClient(tags=["qwen3.5:4b"])
    console, out, _err = make_console()

    code = await cmd_doctor(_doctor_args(), client, console)

    assert code == 1
    assert "missing hard: qwen3.5:9b" in out.getvalue()
    assert "embedding: qwen3-embedding:0.6b" in out.getvalue()


async def test_doctor_invalid_config_uses_defaults_and_fails(monkeypatch, tmp_path):
    state = ConfigState(
        tmp_path / "config.json",
        {},
        loaded=False,
        error="invalid JSON: Expecting value",
    )
    monkeypatch.setattr(cli_commands, "load_config", lambda: state)
    client = FakeDoctorClient()
    console, out, _err = make_console()

    code = await cmd_doctor(_doctor_args(), client, console)

    text = out.getvalue()
    assert code == 1
    assert "invalid JSON" in text
    assert "using defaults" in text
    # Defaults are installed in this fake, so only the config check fails.
    assert text.count("✓") == 4


async def test_doctor_missing_config_is_ok_with_defaults(monkeypatch, tmp_path):
    state = ConfigState(tmp_path / "config.json", {}, loaded=False)
    monkeypatch.setattr(cli_commands, "load_config", lambda: state)
    client = FakeDoctorClient()
    console, out, _err = make_console()

    code = await cmd_doctor(_doctor_args(), client, console)

    assert code == 0
    assert "not found" in out.getvalue()
    assert "config missing, using defaults" in out.getvalue()


async def test_doctor_json_mode(monkeypatch, tmp_path):
    state = _config_state(tmp_path)
    monkeypatch.setattr(cli_commands, "load_config", lambda: state)
    client = FakeDoctorClient()
    console, out, _err = make_console(json_mode=True)

    code = await cmd_doctor(_doctor_args(), client, console)

    payload = json.loads(out.getvalue())
    assert code == 0
    assert payload["ok"] is True
    assert [check["name"] for check in payload["checks"]] == [
        "backend",
        "config",
        "ollama",
        "models",
        "computer",
    ]


# ── config ──────────────────────────────────────────────────────────────────


def test_config_missing_file_uses_defaults(tmp_path):
    state = load_config(tmp_path / "absent.json")
    assert state.loaded is False
    assert state.error is None
    assert configured_models(state.data) == [
        ("main", "qwen3.5:4b"),
        ("hard", "qwen3.5:9b"),
        ("embedding", "qwen3-embedding:0.6b"),
    ]


def test_config_invalid_json_uses_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json", encoding="utf-8")
    state = load_config(path)
    assert state.loaded is False
    assert state.error is not None and "invalid JSON" in state.error
    assert configured_models(state.data)[0] == ("main", "qwen3.5:4b")


def test_config_non_object_is_rejected(tmp_path):
    path = tmp_path / "config.json"
    path.write_text('["not", "an", "object"]', encoding="utf-8")
    state = load_config(path)
    assert state.loaded is False
    assert state.error is not None and "expected a JSON object" in state.error


def test_config_custom_models(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "reasoning_model": "custom-main",
                "hard_model": "custom-hard",
                "embedding_model": "custom-embed",
            }
        ),
        encoding="utf-8",
    )
    state = load_config(path)
    assert state.loaded is True
    assert configured_models(state.data) == [
        ("main", "custom-main"),
        ("hard", "custom-hard"),
        ("embedding", "custom-embed"),
    ]


def test_config_path_respects_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("ARIA_DATA_DIR", str(tmp_path))
    assert cli_config.config_path() == tmp_path / "config.json"


# ── main dispatch ───────────────────────────────────────────────────────────


def test_main_dispatches_with_injected_client():
    from aria_cli.app import main

    client = FakeChatClient(
        [([{"type": "text", "content": "ok"}, {"type": "done"}], "conv-main")]
    )
    console, out, _err = make_console()

    code = main(["ask", "hi"], client=client, console=console)

    assert code == 0
    assert out.getvalue() == "ok\n"


# ── bin/aria launcher ───────────────────────────────────────────────────────


def test_bin_launcher_resolves_symlinks(tmp_path):
    repo_root = Path(__file__).resolve().parents[2]
    launcher = repo_root / "bin" / "aria"
    assert launcher.is_file()
    assert os.access(launcher, os.X_OK)

    link = tmp_path / "aria"
    link.symlink_to(launcher)

    env = os.environ.copy()
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
    result = subprocess.run(
        [str(link), "--version"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    assert "aria 0.1.0" in result.stdout
