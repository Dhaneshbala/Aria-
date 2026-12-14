"""Argument parser for ``aria``.

Global options are accepted both before and after the subcommand (for example
``aria --json ask hi`` and ``aria ask hi --json``). Sub-parsers use
``argparse.SUPPRESS`` defaults so they never clobber values parsed by the root
parser.
"""

from __future__ import annotations

import argparse

from aria_cli import __version__

MODES = ("normal", "think", "fast", "socratic", "hype")
SCOPES = ("computer", "computer_shell", "computer_use")


def _bounded_int(low: int, high: int):
    def parse(value: str) -> int:
        try:
            number = int(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(
                f"expected an integer, got {value!r}"
            ) from exc
        if not low <= number <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return number

    return parse


def _add_global_options(parser: argparse.ArgumentParser, *, defaults: bool) -> None:
    """Add global flags; sub-parsers suppress defaults to avoid overwriting."""

    def fallback(value):
        return value if defaults else argparse.SUPPRESS

    group = parser.add_argument_group("global options")
    group.add_argument(
        "--base-url",
        metavar="URL",
        default=fallback(None),
        help="ARIA backend origin (default: $ARIA_API_URL or http://127.0.0.1:8000)",
    )
    group.add_argument(
        "--token",
        metavar="TOKEN",
        default=fallback(None),
        help=(
            "Bearer token for the backend (default: $ARIA_API_TOKEN, then "
            "~/.aria_cli_token from `aria login`; optional in local mode)"
        ),
    )
    group.add_argument(
        "--agent-token",
        metavar="TOKEN",
        default=fallback(None),
        help="X-Agent-Token for agent endpoints (default: $ARIA_AGENT_TOKEN)",
    )
    group.add_argument(
        "--json",
        action="store_true",
        default=fallback(False),
        help="machine-readable output where the command supports it",
    )
    group.add_argument(
        "--no-color",
        action="store_true",
        default=fallback(False),
        help="disable ANSI colour (also honours $NO_COLOR)",
    )
    group.add_argument(
        "--debug",
        action="store_true",
        default=fallback(False),
        help="show a traceback for unexpected errors",
    )


def _globalized(
    parser: argparse.ArgumentParser, *, defaults: bool = False
) -> argparse.ArgumentParser:
    _add_global_options(parser, defaults=defaults)
    return parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aria",
        description=(
            "Command-line client for the ARIA study assistant backend "
            "(streaming chat, diagnostics, computer access and the guarded "
            "agent terminal)."
        ),
        epilog=(
            "Examples:\n"
            '  aria ask "Explain photosynthesis in two sentences"\n'
            '  aria ask --mode think --conversation <id> "What did I get wrong?"\n'
            "  aria chat\n"
            "  aria login --username you@example.com\n"
            "  aria whoami\n"
            "  aria doctor\n"
            "  aria computer status\n"
            "  aria computer grant --scope computer_shell --minutes 60\n"
            '  aria run "ls -la" --cwd ~/Documents\n'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    _add_global_options(parser, defaults=True)
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")

    ask = subparsers.add_parser(
        "ask",
        help="ask one question and stream the answer",
        description="Ask one question. Answer tokens stream as they arrive.",
    )
    _globalized(ask)
    ask.add_argument("question", nargs="+", metavar="QUESTION")
    ask.add_argument(
        "--mode",
        choices=MODES,
        default="normal",
        help="response style (default: normal)",
    )
    ask.add_argument(
        "--conversation",
        metavar="ID",
        default="",
        help="continue an existing conversation instead of starting one",
    )
    ask.add_argument(
        "--temp",
        action="store_true",
        help="incognito turn (the backend does not save it)",
    )
    ask.add_argument(
        "--verbose",
        action="store_true",
        help="show progress/tool/permission frames on stderr",
    )

    chat = subparsers.add_parser(
        "chat",
        help="interactive chat with conversation continuity",
        description=(
            "Start an interactive REPL. /new resets the conversation, /id shows "
            "its id, /exit (or /quit) leaves."
        ),
    )
    _globalized(chat)
    chat.add_argument(
        "--mode",
        choices=MODES,
        default="normal",
        help="response style (default: normal)",
    )
    chat.add_argument(
        "--conversation",
        metavar="ID",
        default="",
        help="resume an existing conversation",
    )
    chat.add_argument(
        "--verbose",
        action="store_true",
        help="show progress/tool/permission frames on stderr",
    )

    doctor = subparsers.add_parser(
        "doctor",
        help="check backend, Ollama, models and computer grants",
        description="Run local diagnostics; exits non-zero if a check fails.",
    )
    _globalized(doctor)
    doctor.add_argument(
        "--ollama-url",
        metavar="URL",
        default=None,
        help="Ollama origin (default: $OLLAMA_URL or http://127.0.0.1:11434)",
    )

    completion = subparsers.add_parser(
        "completion",
        help="print a shell completion script",
        description=(
            "Print a completion script for bash, zsh or fish. It is static and "
            "needs no extra Python package."
        ),
    )
    _globalized(completion)
    completion.add_argument(
        "shell",
        choices=("bash", "zsh", "fish"),
        help="shell to generate completions for",
    )

    login = subparsers.add_parser(
        "login",
        help="sign in and store a session token",
        description=(
            "Sign in to an accounts-mode backend and store the bearer token in "
            "~/.aria_cli_token (mode 0600). Local mode does not need this."
        ),
    )
    _globalized(login)
    login.add_argument(
        "--username",
        metavar="USER",
        default=None,
        help="username (omit to be prompted)",
    )
    login.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from the first stdin line instead of prompting",
    )

    logout = subparsers.add_parser(
        "logout",
        help="revoke the session server-side and delete the stored token",
    )
    _globalized(logout)

    whoami = subparsers.add_parser(
        "whoami",
        help="show the signed-in account and role",
    )
    _globalized(whoami)

    unlock = subparsers.add_parser(
        "unlock",
        help="re-enter your password to unlock admin actions for 15 minutes",
        description=(
            "Step-up confirmation for admin/operator mutations such as "
            "`aria run`. The unlock expires automatically."
        ),
    )
    _globalized(unlock)
    unlock.add_argument(
        "--username",
        metavar="USER",
        default=None,
        help="username (default: the signed-in account)",
    )
    unlock.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password from the first stdin line instead of prompting",
    )

    computer = subparsers.add_parser(
        "computer",
        help="inspect or change computer-access grants",
        description="Manage the expiring computer-access session grants.",
    )
    _globalized(computer)
    computer_actions = computer.add_subparsers(
        dest="computer_action", metavar="ACTION", required=True
    )

    computer_status = computer_actions.add_parser(
        "status", help="show access switches and active grants"
    )
    _globalized(computer_status)

    computer_grant = computer_actions.add_parser(
        "grant", help="grant computer access for a limited time"
    )
    _globalized(computer_grant)
    computer_grant.add_argument(
        "--scope",
        choices=SCOPES,
        default="computer",
        help="what to allow (default: computer)",
    )
    computer_grant.add_argument(
        "--minutes",
        type=_bounded_int(5, 240),
        default=120,
        metavar="N",
        help="grant lifetime, 5-240 minutes (default: 120)",
    )

    computer_revoke = computer_actions.add_parser(
        "revoke", help="revoke a computer-access grant"
    )
    _globalized(computer_revoke)
    computer_revoke.add_argument(
        "--scope",
        choices=SCOPES,
        default="computer",
        help="what to revoke (default: computer)",
    )

    run = subparsers.add_parser(
        "run",
        help="run an allowlisted command through the agent terminal",
        description=(
            "Run a command through /api/agent/terminal. The backend only "
            "accepts local callers and a small command allowlist."
        ),
    )
    _globalized(run)
    run.add_argument("run_command", nargs="+", metavar="COMMAND")
    run.add_argument(
        "--cwd",
        metavar="PATH",
        default=None,
        help="working directory (must be inside the backend's allowed roots)",
    )
    run.add_argument(
        "--timeout",
        type=_bounded_int(1, 120),
        default=30,
        metavar="SECONDS",
        help="command timeout, 1-120 seconds (default: 30)",
    )

    return parser
