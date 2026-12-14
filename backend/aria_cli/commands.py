"""Implementations of the ``aria`` subcommands.

Every command is an async function taking parsed args, an :class:`AriaClient`
(or a test double with the same tiny surface) and a :class:`Console`. Keeping
I/O explicit is what makes the CLI testable without a live server.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from dataclasses import dataclass, field
from typing import Any

from aria_cli.auth import clear_token, save_token
from aria_cli.client import AriaClient, ChatStream, is_loopback_url
from aria_cli.completions import completion_script
from aria_cli.config import (
    ConfigState,
    configured_models,
    load_config,
)
from aria_cli.config import ollama_url as resolve_ollama_url
from aria_cli.errors import ApiError, CliError
from aria_cli.output import Console


@dataclass
class StreamResult:
    """What happened while consuming one answer."""

    text_written: bool = False
    errors: list[str] = field(default_factory=list)


# ── Chat streaming (shared by ask + chat) ────────────────────────────────────


def _content_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _describe_event(frame: dict[str, Any]) -> str | None:
    """One dim status line for ``--verbose``; None for frames worth hiding."""
    kind = frame.get("type")
    if kind == "status":
        return _content_text(frame.get("content")) or None
    if kind == "progress":
        label = frame.get("label") or frame.get("step") or "working"
        pct = frame.get("pct")
        return f"{label} ({pct}%)" if pct is not None else str(label)
    if kind == "permission":
        content = frame.get("content")
        if isinstance(content, dict):
            need = content.get("need", "permission")
            scope = content.get("scope", "")
            return f"permission needed: {need} {scope}".rstrip()
        return "permission needed"
    if kind == "tool":
        tool = frame.get("tool") or "tool"
        return f"tool: {tool}"
    if kind == "image":
        return "image received (not displayed in the terminal)"
    if kind == "diagram":
        return "diagram generated (not displayed in the terminal)"
    if kind == "intent":
        intents = frame.get("content")
        if isinstance(intents, list) and intents:
            return "intent: " + ", ".join(str(i) for i in intents[:5])
    return None


async def _consume_stream(
    stream: ChatStream,
    console: Console,
    *,
    verbose: bool = False,
) -> StreamResult:
    """Print answer tokens as they arrive and collect server-side errors."""
    result = StreamResult()
    last_text = ""

    async for frame in stream.events():
        kind = frame.get("type")

        if console.json_mode:
            console.json_line(frame)

        if kind == "text":
            content = frame.get("content")
            if isinstance(content, str) and content:
                if not console.json_mode:
                    console.out(content, end="")
                result.text_written = True
                last_text = content
        elif kind == "error":
            message = _content_text(frame.get("content")) or "unknown stream error"
            result.errors.append(message)
            console.err(f"aria: {message}")
        elif kind == "done":
            break
        elif verbose and not console.json_mode:
            line = _describe_event(frame)
            if line:
                console.err(console.dim(line))

    if not console.json_mode and result.text_written and not last_text.endswith("\n"):
        console.out()
    return result


def _join_text(parts: list[str] | str | None) -> str:
    if isinstance(parts, str):
        return parts.strip()
    if not parts:
        return ""
    return " ".join(part for part in parts if part).strip()


async def cmd_ask(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """One-shot question; streams the answer and prints the conversation id."""
    question = _join_text(args.question)
    if not question:
        console.err("aria: the question cannot be empty.")
        return 2

    verbose = bool(getattr(args, "verbose", False))
    async with client.chat(
        message=question,
        conversation_id=args.conversation or "",
        mode=args.mode,
        temp=bool(getattr(args, "temp", False)),
    ) as stream:
        conversation_id = stream.conversation_id
        result = await _consume_stream(stream, console, verbose=verbose)

    if console.json_mode:
        console.json_line(
            {
                "type": "meta",
                "conversation_id": conversation_id or None,
                "mode": args.mode,
            }
        )
    elif conversation_id:
        console.err(console.dim(f"conversation: {conversation_id}"))

    return 1 if result.errors else 0


_CHAT_HELP = (
    "Commands: /new starts a fresh conversation, /id shows the current id, "
    "/help shows this list, /exit (or /quit) leaves. Blank lines are ignored."
)


def _chat_note(console: Console, text: str, *, dim: bool = False) -> None:
    """REPL chrome goes to stderr in JSON mode so stdout stays pure NDJSON."""
    if console.json_mode:
        console.err(text)
    else:
        console.out(console.dim(text) if dim else text)


async def cmd_chat(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Interactive REPL with conversation continuity."""
    conversation_id = args.conversation or ""
    banner = "ARIA chat — /help for commands, /exit to quit."
    if not console.json_mode:
        banner += "  Ctrl-C interrupts an answer."
    _chat_note(console, banner)
    if conversation_id:
        _chat_note(console, f"continuing conversation {conversation_id}", dim=True)

    while True:
        try:
            line = console.prompt("you> ", to_stderr=console.json_mode)
        except EOFError:
            if not console.json_mode:
                console.out()
            break
        except KeyboardInterrupt:
            if not console.json_mode:
                console.out()
            continue

        text = line.strip()
        if not text:
            continue

        if text.startswith("/"):
            command = text.split()[0].lower()
            if command in ("/exit", "/quit"):
                break
            if command == "/new":
                conversation_id = ""
                _chat_note(console, "Started a new conversation.", dim=True)
                continue
            if command == "/id":
                if conversation_id:
                    _chat_note(console, conversation_id)
                else:
                    _chat_note(
                        console, "(new conversation — the next message starts one)"
                    )
                continue
            if command == "/help":
                _chat_note(console, _CHAT_HELP)
                continue
            console.err(f"aria: unknown command {command} — try /help")
            continue

        started_new = not conversation_id
        try:
            async with client.chat(
                message=text,
                conversation_id=conversation_id,
                mode=args.mode,
            ) as stream:
                if not console.json_mode:
                    console.out("aria> ", end="")
                result = await _consume_stream(
                    stream, console, verbose=bool(getattr(args, "verbose", False))
                )
                if not console.json_mode and not result.text_written:
                    console.out()
                conversation_id = stream.conversation_id or conversation_id
                if console.json_mode:
                    console.json_line(
                        {
                            "type": "meta",
                            "conversation_id": conversation_id or None,
                            "mode": args.mode,
                        }
                    )
                elif started_new and conversation_id:
                    console.err(console.dim(f"conversation: {conversation_id}"))
        except KeyboardInterrupt:
            if not console.json_mode:
                console.out()
            console.err("aria: interrupted — press Enter to ask something else.")
            continue
        except CliError as exc:
            console.err(f"aria: {exc}")
            continue

    _chat_note(console, "Bye.")
    return 0


# ── Computer access ──────────────────────────────────────────────────────────


def _on_off(value: Any) -> str:
    return "on" if bool(value) else "off"


def _format_duration(seconds: Any) -> str:
    try:
        total = int(seconds)
    except (TypeError, ValueError):
        return "unknown time"
    if total <= 0:
        return "expired"
    if total < 90:
        return f"{total}s"
    if total < 3600:
        return f"{round(total / 60)}m"
    hours, remainder = divmod(total // 60, 60)
    return f"{hours}h {remainder:02d}m" if remainder else f"{hours}h"


def _grants_summary(grants: Any) -> str:
    if not isinstance(grants, dict) or not grants:
        return "no active grants"
    parts: list[str] = []
    for scope, info in sorted(grants.items()):
        if isinstance(info, dict):
            text = f"{scope} ({_format_duration(info.get('seconds_left'))})"
            by = info.get("by")
            if by:
                text += f" by {by}"
        else:
            text = str(scope)
        parts.append(text)
    return ", ".join(parts)


def _print_computer_status(status: dict[str, Any], console: Console) -> None:
    console.out(f"Computer access: {_on_off(status.get('enabled'))}")
    console.out(f"Shell commands: {_on_off(status.get('allow_shell'))}")

    roots = status.get("roots")
    if isinstance(roots, list) and roots:
        console.out("Allowed roots:")
        for root in roots:
            console.out(f"  - {root}")

    grants = status.get("grants")
    if isinstance(grants, dict) and grants:
        console.out("Active grants:")
        for scope, info in sorted(grants.items()):
            if isinstance(info, dict):
                line = f"  - {scope}: {_format_duration(info.get('seconds_left'))} left"
                by = info.get("by")
                if by:
                    line += f" (by {by})"
            else:
                line = f"  - {scope}"
            console.out(line)
    else:
        console.out("Active grants: none")


async def cmd_computer(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    action = getattr(args, "computer_action", None)
    if action == "status":
        status = await client.computer_status()
        if console.json_mode:
            console.json_pretty(status)
        else:
            _print_computer_status(status, console)
        return 0

    if action == "grant":
        result = await client.computer_grant(args.scope, args.minutes)
        if console.json_mode:
            console.json_pretty(result)
            return 0
        scope = str(result.get("scope", args.scope))
        minutes = result.get("minutes", args.minutes)
        label = (
            "computer + shell access"
            if scope == "computer_shell"
            else "computer access"
        )
        console.out(f"Granted {label} for {minutes} minutes. It expires automatically.")
        return 0

    if action == "revoke":
        result = await client.computer_revoke(args.scope)
        if console.json_mode:
            console.json_pretty(result)
            return 0
        if result.get("revoked"):
            console.out(f"Revoked {args.scope} access.")
        else:
            console.out(f"No active {args.scope} grant to revoke.")
        return 0

    console.err("aria: computer requires one of: status, grant, revoke")
    return 2


# ── Session / accounts mode ─────────────────────────────────────────────────


def _read_password(args: argparse.Namespace, prompt: str) -> str:
    """Read a password without putting it on the command line or in history."""
    if getattr(args, "password_stdin", False):
        line = sys.stdin.readline()
        if not line:
            raise CliError("No password was provided on stdin.")
        value = line.rstrip("\r\n")
    else:
        if not sys.stdin.isatty():
            raise CliError(
                "No terminal available for the password prompt; use --password-stdin."
            )
        value = getpass.getpass(prompt)
    if not value:
        raise CliError("The password cannot be empty.")
    return value


def _print_session(data: dict[str, Any], console: Console) -> None:
    if console.json_mode:
        console.json_pretty(
            {key: value for key, value in data.items() if key != "token"}
        )
        return
    username = data.get("username") or data.get("name") or "unknown"
    role = data.get("role") or "student"
    mode = data.get("auth_mode") or "accounts"
    extra = ""
    if data.get("must_change_password"):
        extra = " · password change required"
    console.out(f"{username} ({role}) · {mode}{extra}")


async def cmd_login(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Sign in and persist the bearer token for later commands."""
    imported = str(getattr(args, "token", "") or "").strip()
    if imported:
        try:
            save_token(imported)
        except (OSError, ValueError) as exc:
            raise CliError(f"Could not store the token: {exc}") from exc
        try:
            data = await client.me()
        except ApiError as exc:
            if exc.status_code == 401:
                clear_token()
                raise CliError(
                    "That session token was rejected; nothing was stored."
                ) from exc
            raise
        _print_session(data, console)
        console.err("Imported an existing session token.")
        return 0

    username = str(getattr(args, "username", "") or "").strip()
    if not username:
        if not sys.stdin.isatty():
            raise CliError(
                "Pass --username (email or username) when stdin is not a terminal."
            )
        username = input("Email or username: ").strip()
    if not username:
        raise CliError("An email or username is required.")

    password = _read_password(args, f"Password for {username}: ")
    try:
        data = await client.login(username, password)
    except ApiError as exc:
        if exc.status_code == 401:
            raise CliError("Wrong email/username or password.") from exc
        if exc.status_code == 429:
            raise CliError(
                "Too many attempts; wait a few minutes and try again."
            ) from exc
        raise

    token = str(data.get("token") or "").strip()
    if not token:
        raise ApiError(
            "Login succeeded but the backend returned no session token.",
            kind="protocol",
        )
    try:
        path = save_token(token)
    except (OSError, ValueError) as exc:
        raise CliError(f"Could not store the token: {exc}") from exc

    if console.json_mode:
        console.json_pretty(
            {key: value for key, value in data.items() if key != "token"}
        )
    else:
        console.out(
            f"Logged in as {data.get('username', username)} "
            f"({data.get('role', 'student')}). Token stored in {path}."
        )
    return 0


async def cmd_logout(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Revoke the server session when possible and delete the stored token."""
    removed = clear_token()
    try:
        await client.logout()
    except ApiError as exc:
        if exc.status_code not in (401, 403):
            raise
    if console.json_mode:
        console.json_pretty({"logged_out": True, "token_removed": removed})
    else:
        console.out("Logged out." if removed else "No stored token to remove.")
    return 0


async def cmd_whoami(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    data = await client.me()
    _print_session(data, console)
    return 0


async def cmd_unlock(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Re-verify the password to unlock admin mutations for 15 minutes."""
    username = str(getattr(args, "username", "") or "").strip()
    if not username:
        me = await client.me()
        username = str(me.get("username") or "").strip()
        if not username:
            raise ApiError(
                "Could not determine the signed-in username.", kind="protocol"
            )

    password = _read_password(args, f"Password for {username}: ")
    try:
        data = await client.admin_unlock(username, password)
    except ApiError as exc:
        if exc.status_code == 401:
            raise CliError("Wrong password.") from exc
        if exc.status_code == 429:
            raise CliError("Too many attempts; wait 10 minutes and try again.") from exc
        raise

    minutes = data.get("window_minutes") or data.get("minutes") or 15
    if console.json_mode:
        console.json_pretty(data)
    else:
        console.out(f"Admin actions unlocked for {minutes} minutes.")
    return 0


# ── Agent terminal ──────────────────────────────────────────────────────────


def exit_code_for_returncode(returncode: Any) -> int:
    """Map a child process return code to a portable CLI exit status."""
    try:
        value = int(returncode)
    except (TypeError, ValueError):
        return 1
    if value < 0:  # killed by signal N → 128 + N, like a shell
        return min(255, 128 + abs(value))
    return min(255, value)


async def cmd_run(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Run one allowlisted command through the guarded agent endpoint."""
    command = _join_text(args.run_command)
    if not command:
        console.err("aria: the command cannot be empty.")
        return 2

    if not is_loopback_url(client.base_url):
        raise CliError(
            f"aria run only talks to a loopback backend, but the API URL is "
            f"{client.base_url}. The agent API is local-only by design."
        )

    timeout = int(getattr(args, "timeout", 30))
    result = await client.run_terminal(
        command, cwd=getattr(args, "cwd", None), timeout=timeout
    )

    if console.json_mode:
        console.json_pretty(result)

    error = result.get("error")
    if error:
        console.err(f"aria: {error}")
        return 1

    if not console.json_mode:
        stdout = result.get("stdout")
        if stdout is None:
            stdout = result.get("output") or ""
        stderr = result.get("stderr") or ""
        if stdout:
            console.out(str(stdout), end="" if str(stdout).endswith("\n") else "\n")
        if stderr:
            console.err(str(stderr), end="" if str(stderr).endswith("\n") else "\n")

    return exit_code_for_returncode(result.get("returncode", 0))


async def cmd_completion(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Print a static completion script for the requested shell."""
    try:
        script = completion_script(args.shell)
    except ValueError as exc:
        console.err(f"aria: {exc}")
        return 2
    console.out(script, end="")
    return 0


# ── Doctor ──────────────────────────────────────────────────────────────────


@dataclass
class DoctorCheck:
    name: str
    ok: bool
    detail: str

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail}


def _model_installed(
    model: str, installed: set[str], installed_bases: set[str]
) -> bool:
    """Match exact tags; only a tag-less config entry matches ``name:latest``."""
    if model in installed:
        return True
    if ":" in model:
        return False
    return model in installed_bases


def _model_check(
    models: list[tuple[str, str]], installed: list[str] | None, note: str
) -> DoctorCheck:
    if installed is None:
        return DoctorCheck("models", False, f"cannot verify — Ollama unreachable{note}")
    installed_set = set(installed)
    installed_bases = {name.split(":")[0] for name in installed_set}
    missing = [
        f"{role}: {model}"
        for role, model in models
        if not _model_installed(model, installed_set, installed_bases)
    ]
    wanted = ", ".join(f"{role} {model}" for role, model in models)
    if missing:
        return DoctorCheck("models", False, f"missing {', '.join(missing)}{note}")
    return DoctorCheck("models", True, f"{wanted}{note}")


async def cmd_doctor(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    """Diagnose backend, config, Ollama, configured models and computer grants."""
    state: ConfigState = load_config()
    target_ollama = resolve_ollama_url(state.data, getattr(args, "ollama_url", None))
    checks: list[DoctorCheck] = []

    # 1. Backend /api/health
    try:
        health = await client.health()
        status = str(health.get("status", "ok"))
        version = health.get("version")
        if status == "ok":
            detail = f"connected · v{version}" if version else "connected"
            checks.append(DoctorCheck("backend", True, detail))
        else:
            checks.append(DoctorCheck("backend", False, f"status: {status}"))
    except CliError as exc:
        checks.append(DoctorCheck("backend", False, str(exc)))

    # 2. Local config file (a missing file is fine; a corrupt one is not)
    if state.error:
        checks.append(
            DoctorCheck("config", False, f"{state.error} — using built-in defaults")
        )
    elif state.loaded:
        checks.append(DoctorCheck("config", True, str(state.path)))
    else:
        checks.append(
            DoctorCheck(
                "config", True, f"not found at {state.path} — using built-in defaults"
            )
        )

    # 3. Ollama /api/tags
    installed: list[str] | None = None
    try:
        installed = await client.ollama_tags(target_ollama)
        checks.append(
            DoctorCheck(
                "ollama",
                True,
                f"{len(installed)} model{'s' if len(installed) != 1 else ''} installed",
            )
        )
    except CliError as exc:
        checks.append(DoctorCheck("ollama", False, str(exc)))

    # 4. Configured models actually installed (compare base names too)
    note = ""
    if state.error:
        note = " · config unreadable, using defaults"
    elif not state.loaded:
        note = " · config missing, using defaults"
    checks.append(_model_check(configured_models(state.data), installed, note))

    # 5. Computer access + live grants
    try:
        status = await client.computer_status()
        detail = (
            f"access {_on_off(status.get('enabled'))} · "
            f"shell {_on_off(status.get('allow_shell'))} · "
            f"{_grants_summary(status.get('grants'))}"
        )
        checks.append(DoctorCheck("computer", True, detail))
    except CliError as exc:
        checks.append(DoctorCheck("computer", False, str(exc)))

    if console.json_mode:
        payload = {
            "base_url": client.base_url,
            "ollama_url": target_ollama,
            "config_path": str(state.path),
            "ok": all(check.ok for check in checks),
            "checks": [check.as_dict() for check in checks],
        }
        console.json_pretty(payload)
    else:
        console.out(f"ARIA doctor — {client.base_url}")
        width = max(len(check.name) for check in checks)
        for check in checks:
            marker = console.ok() if check.ok else console.fail()
            console.out(f"  {marker} {check.name:<{width}}  {check.detail}")
        failures = [check for check in checks if not check.ok]
        console.out()
        if failures:
            count = len(failures)
            console.out(f"{count} check{'s' if count != 1 else ''} failed.")
        else:
            console.out("All checks passed.")

    return 0 if all(check.ok for check in checks) else 1
