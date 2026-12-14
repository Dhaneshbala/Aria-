"""Terminal output helpers.

A tiny wrapper around text streams keeps commands easy to test (pass
``StringIO`` objects) and centralises colour handling:

* ANSI colour is used only when stdout is a TTY, ``NO_COLOR`` is unset and the
  caller did not pass ``--no-color``;
* ``✓`` / ``✗`` markers are always printed, so logs stay readable when piped.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from typing import Any, TextIO

_GREEN = "\033[32m"
_RED = "\033[31m"
_DIM = "\033[2m"
_RESET = "\033[0m"


@dataclass
class Console:
    """Small façade over the three standard streams."""

    stdout: TextIO = field(default_factory=lambda: sys.stdout)
    stderr: TextIO = field(default_factory=lambda: sys.stderr)
    stdin: TextIO = field(default_factory=lambda: sys.stdin)
    json_mode: bool = False
    color: bool | None = None

    def __post_init__(self) -> None:
        if self.color is None:
            self.color = _stream_supports_color(self.stdout)

    def out(self, text: str = "", *, end: str = "\n") -> None:
        self.stdout.write(f"{text}{end}")
        self.stdout.flush()

    def err(self, text: str = "", *, end: str = "\n") -> None:
        self.stderr.write(f"{text}{end}")
        self.stderr.flush()

    def prompt(self, text: str, *, to_stderr: bool = False) -> str:
        """Write a prompt, read one line, raise EOFError on Ctrl-D."""
        stream = self.stderr if to_stderr else self.stdout
        stream.write(text)
        stream.flush()
        line = self.stdin.readline()
        if line == "":
            raise EOFError
        return line.rstrip("\r\n")

    def paint(self, text: str, code: str) -> str:
        if not self.color:
            return text
        return f"{code}{text}{_RESET}"

    def ok(self) -> str:
        return self.paint("✓", _GREEN)

    def fail(self) -> str:
        return self.paint("✗", _RED)

    def dim(self, text: str) -> str:
        return self.paint(text, _DIM)

    def json_line(self, payload: Any) -> None:
        """One compact JSON object per line (NDJSON)."""
        self.out(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))

    def json_pretty(self, payload: Any) -> None:
        self.out(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def _stream_supports_color(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, ValueError):
        return False
