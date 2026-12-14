"""Minimal, testable Server-Sent Events reader.

The backend emits ``data: {json}\\n\\n`` frames. This parser implements the
parts of the SSE spec clients actually encounter:

* ``data:`` fields combined with newlines (multi-line JSON/payloads),
* optional ``event:`` / ``id:`` fields,
* comments (``: keep-alive``) and unknown fields ignored,
* LF and CRLF line endings,
* a final frame flushed at EOF even without a trailing blank line.

No third-party dependency: lines come from ``httpx``'s async line iterator.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from typing import Any

from aria_cli.errors import StreamProtocolError


@dataclass(frozen=True, slots=True)
class SSEEvent:
    """One dispatched SSE event."""

    data: str
    event: str = "message"
    id: str | None = None


async def iter_sse(lines: AsyncIterable[str]) -> AsyncIterator[SSEEvent]:
    """Yield complete SSE events from an async stream of lines."""
    data_lines: list[str] = []
    event = "message"
    event_id: str | None = None
    first_line = True

    async for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if first_line:
            line = line.lstrip("\ufeff")
            first_line = False

        if line == "":
            if data_lines:
                yield SSEEvent("\n".join(data_lines), event or "message", event_id)
            data_lines = []
            event = "message"
            event_id = None
            continue

        if line.startswith(":"):
            continue

        field, _colon, value = line.partition(":")
        value = value.removeprefix(" ")

        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event = value or "message"
        elif field == "id":
            event_id = value
        # ``retry`` and unknown fields are intentionally ignored.

    # A well-behaved server terminates frames with a blank line, but flushing
    # at EOF means a dropped final newline never loses the answer.
    if data_lines:
        yield SSEEvent("\n".join(data_lines), event or "message", event_id)


def decode_event(event: SSEEvent) -> dict[str, Any]:
    """Decode a chat SSE event's JSON payload into a dict."""
    try:
        payload = json.loads(event.data)
    except (TypeError, ValueError) as exc:
        raise StreamProtocolError(f"ARIA sent a malformed stream frame: {exc}") from exc
    if not isinstance(payload, dict):
        raise StreamProtocolError(
            f"ARIA sent an unexpected stream frame (expected an object, got {type(payload).__name__})"
        )
    return payload


async def iter_json_events(lines: AsyncIterable[str]) -> AsyncIterator[dict[str, Any]]:
    """Yield decoded chat events from raw SSE lines."""
    async for event in iter_sse(lines):
        yield decode_event(event)
