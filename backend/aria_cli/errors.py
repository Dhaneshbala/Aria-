"""Exception types shared by the CLI.

Errors that should be shown to a person (rather than as a traceback) derive
from :class:`CliError`. ``main`` prints their message and uses ``exit_code``.
"""

from __future__ import annotations


class CliError(Exception):
    """A user-facing CLI failure."""

    exit_code = 1


class ApiError(CliError):
    """The backend (or an HTTP dependency) could not fulfil a request.

    ``kind`` distinguishes transport problems (``connection``), HTTP error
    responses (``http``) and malformed responses (``protocol``) so callers can
    tailor hints without parsing the message.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        kind: str = "api",
        hint: str = "",
    ) -> None:
        self.status_code = status_code
        self.kind = kind
        self.hint = hint
        super().__init__(message)

    def __str__(self) -> str:
        text = super().__str__()
        if self.hint:
            return f"{text} ({self.hint})"
        return text


class StreamProtocolError(CliError):
    """An SSE frame was not the JSON object the chat endpoint promises."""
