"""Entry point and dispatch for the ``aria`` CLI."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import traceback
from collections.abc import Sequence

from aria_cli.auth import load_token
from aria_cli.client import AriaClient
from aria_cli.commands import (
    cmd_ask,
    cmd_chat,
    cmd_completion,
    cmd_computer,
    cmd_doctor,
    cmd_login,
    cmd_logout,
    cmd_run,
    cmd_unlock,
    cmd_whoami,
)
from aria_cli.errors import CliError
from aria_cli.output import Console
from aria_cli.parser import build_parser


async def _dispatch(
    args: argparse.Namespace, client: AriaClient, console: Console
) -> int:
    handlers = {
        "ask": cmd_ask,
        "chat": cmd_chat,
        "completion": cmd_completion,
        "doctor": cmd_doctor,
        "computer": cmd_computer,
        "run": cmd_run,
        "login": cmd_login,
        "logout": cmd_logout,
        "whoami": cmd_whoami,
        "unlock": cmd_unlock,
    }
    handler = handlers.get(args.command)
    if handler is None:
        console.err(f"aria: unknown command {args.command!r}")
        return 2
    return await handler(args, client, console)


def main(
    argv: Sequence[str] | None = None,
    *,
    client: AriaClient | None = None,
    console: Console | None = None,
) -> int:
    """Parse arguments, run one command and return a process exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if not getattr(args, "command", None):
        parser.print_help()
        return 2

    console = console or Console()
    console.json_mode = bool(getattr(args, "json", False))
    if getattr(args, "no_color", False):
        console.color = False

    owns_client = client is None
    try:
        if client is None:
            client = AriaClient(
                getattr(args, "base_url", None),
                token=getattr(args, "token", None) or load_token(),
                agent_token=getattr(args, "agent_token", None)
                or os.environ.get("ARIA_AGENT_TOKEN", ""),
                ollama_url=getattr(args, "ollama_url", None),
            )

        async def run() -> int:
            if owns_client:
                async with client:
                    return await _dispatch(args, client, console)
            return await _dispatch(args, client, console)

        return asyncio.run(run())
    except KeyboardInterrupt:
        console.err("aria: interrupted")
        return 130
    except BrokenPipeError:
        return 0
    except CliError as exc:
        console.err(f"aria: {exc}")
        if getattr(args, "debug", False):
            traceback.print_exc()
        return exc.exit_code
    except Exception as exc:
        console.err(f"aria: unexpected error: {exc}")
        if getattr(args, "debug", False):
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())
