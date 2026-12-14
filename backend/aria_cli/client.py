"""HTTP client for the ARIA backend.

Only ``httpx`` is used (already a backend dependency). The client knows the
exact wire shapes of the endpoints the CLI touches:

* ``POST /api/chat`` — multipart form, SSE response, conversation id header,
* ``GET /api/health``,
* ``GET|POST|DELETE /api/computer/...``,
* ``GET /api/tags`` on Ollama (for ``aria doctor``),
* ``POST /api/agent/terminal`` with the mandatory ``X-Agent-Request: 1``.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Self
from urllib.parse import urlsplit

import httpx

from aria_cli import __version__
from aria_cli.config import DEFAULT_OLLAMA_URL
from aria_cli.errors import ApiError
from aria_cli.sse import iter_json_events

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
JSON_TIMEOUT = 30.0
OLLAMA_TIMEOUT = 8.0
CHAT_TIMEOUT = httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0)
_MAX_ERROR_CHARS = 500


def normalize_base_url(raw: str | None = None) -> str:
    """Return a usable origin, defaulting to ``$ARIA_API_URL``/localhost."""
    value = (raw or os.environ.get("ARIA_API_URL") or DEFAULT_BASE_URL).strip()
    if not value:
        raise ApiError("The API URL is empty.", kind="config")
    if "://" not in value:
        value = f"http://{value}"
    try:
        parsed = httpx.URL(value)
    except (httpx.InvalidURL, ValueError) as exc:
        raise ApiError(f"Invalid API URL {value!r}: {exc}", kind="config") from exc
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise ApiError(
            f"Invalid API URL {value!r}: expected http(s)://host:port", kind="config"
        )
    return value.rstrip("/")


def is_loopback_url(url: str) -> bool:
    """True for localhost / 127.0.0.0/8 / ::1 literals."""
    host = urlsplit(url).hostname
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _extract_detail(text: str) -> str:
    """Pull FastAPI's ``detail`` or ARIA's ``error.message`` out of a body."""
    import json

    stripped = text.strip()
    if not stripped:
        return "no response body"
    try:
        payload = json.loads(stripped)
    except ValueError:
        return stripped[:_MAX_ERROR_CHARS]
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()[:_MAX_ERROR_CHARS]
        if isinstance(detail, list):
            parts = [
                str(item.get("msg", item)) if isinstance(item, dict) else str(item)
                for item in detail
            ]
            joined = "; ".join(parts).strip()
            if joined:
                return joined[:_MAX_ERROR_CHARS]
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])[:_MAX_ERROR_CHARS]
        if isinstance(error, str) and error.strip():
            return error.strip()[:_MAX_ERROR_CHARS]
        if payload.get("message"):
            return str(payload["message"])[:_MAX_ERROR_CHARS]
    return stripped[:_MAX_ERROR_CHARS]


@dataclass
class ChatStream:
    """A live chat response: raw SSE lines plus the conversation id header."""

    lines: AsyncIterable[str]
    conversation_id: str = ""

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        async for frame in iter_json_events(self.lines):
            yield frame


class AriaClient:
    """Async client for one ARIA backend."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        token: str = "",
        agent_token: str = "",
        ollama_url: str | None = None,
        timeout: float = JSON_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.ollama_url = (
            ollama_url or os.environ.get("OLLAMA_URL") or DEFAULT_OLLAMA_URL
        ).rstrip("/")
        self.token = token.strip()
        self.agent_token = agent_token.strip()

        headers = {
            "User-Agent": f"aria-cli/{__version__}",
            "Accept": "application/json, text/event-stream",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        self._transport = transport
        self._http = httpx.AsyncClient(
            base_url=self.base_url,
            headers=headers,
            timeout=timeout,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ── Plumbing ──────────────────────────────────────────────────────────

    def _connection_error(
        self, exc: httpx.RequestError, target: str | None = None
    ) -> ApiError:
        where = target or self.base_url
        detail = str(exc).strip() or exc.__class__.__name__
        return ApiError(
            f"Cannot reach ARIA at {where}: {detail}. Is the backend running?",
            kind="connection",
        )

    def _http_error(self, status: int, body: str, url: str) -> ApiError:
        detail = _extract_detail(body)
        hint = ""
        if status == 401:
            hint = "run `aria login` (or pass --token / set ARIA_API_TOKEN)"
        return ApiError(
            f"ARIA returned HTTP {status} for {url}: {detail}",
            status_code=status,
            kind="http",
            hint=hint,
        )

    async def _json(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = JSON_TIMEOUT,
    ) -> dict[str, Any]:
        try:
            response = await self._http.request(
                method, path, json=json, headers=headers, timeout=timeout
            )
        except httpx.RequestError as exc:
            raise self._connection_error(exc) from exc

        if response.status_code >= 400:
            raise self._http_error(
                response.status_code, response.text, str(response.request.url)
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                f"ARIA returned a non-JSON response for {path}.",
                status_code=response.status_code,
                kind="protocol",
            ) from exc
        if not isinstance(payload, dict):
            raise ApiError(
                f"ARIA returned an unexpected JSON payload for {path}.",
                status_code=response.status_code,
                kind="protocol",
            )
        return payload

    # ── Endpoints ─────────────────────────────────────────────────────────

    async def health(self) -> dict[str, Any]:
        return await self._json("GET", "/api/health", timeout=8.0)

    async def login(self, username: str, password: str) -> dict[str, Any]:
        """Exchange credentials for a bearer token (accounts mode only)."""
        return await self._json(
            "POST",
            "/api/auth/login",
            json={"username": username, "password": password},
        )

    async def logout(self) -> dict[str, Any]:
        return await self._json("POST", "/api/auth/logout")

    async def me(self) -> dict[str, Any]:
        return await self._json("GET", "/api/auth/me")

    async def admin_unlock(self, username: str, password: str) -> dict[str, Any]:
        """Step-up confirmation for admin mutations (15-minute window)."""
        return await self._json(
            "POST",
            "/api/auth/admin/unlock",
            json={"username": username, "password": password},
        )

    async def computer_status(self) -> dict[str, Any]:
        return await self._json("GET", "/api/computer/status")

    async def computer_grant(
        self, scope: str = "computer", minutes: int = 120
    ) -> dict[str, Any]:
        return await self._json(
            "POST",
            "/api/computer/grant",
            json={"scope": scope, "minutes": minutes},
        )

    async def computer_revoke(self, scope: str = "computer") -> dict[str, Any]:
        return await self._json("DELETE", "/api/computer/grant", json={"scope": scope})

    async def run_terminal(
        self, command: str, *, cwd: str | None = None, timeout: int = 30
    ) -> dict[str, Any]:
        """Run a command through the guarded agent terminal endpoint.

        The router requires ``X-Agent-Request: 1`` on every call and, when the
        server has ``ARIA_AGENT_TOKEN`` set, a matching ``X-Agent-Token``.
        Authorization (if configured) rides along from the client defaults.
        """
        headers = {"X-Agent-Request": "1"}
        if self.agent_token:
            headers["X-Agent-Token"] = self.agent_token
        payload: dict[str, Any] = {"command": command, "timeout": timeout}
        if cwd:
            payload["cwd"] = cwd
        return await self._json(
            "POST",
            "/api/agent/terminal",
            json=payload,
            headers=headers,
        )

    async def ollama_tags(self, ollama_url: str | None = None) -> list[str]:
        """Installed model names from Ollama's ``/api/tags``.

        Uses a separate client so the ARIA bearer token is never sent to
        Ollama (which may live on a different host).
        """
        target = (ollama_url or self.ollama_url).rstrip("/")
        try:
            async with httpx.AsyncClient(
                timeout=OLLAMA_TIMEOUT, transport=self._transport
            ) as probe:
                response = await probe.get(f"{target}/api/tags")
        except httpx.RequestError as exc:
            detail = str(exc).strip() or exc.__class__.__name__
            raise ApiError(
                f"Cannot reach Ollama at {target}: {detail}. Is Ollama running?",
                kind="connection",
            ) from exc

        if response.status_code >= 400:
            raise ApiError(
                f"Ollama returned HTTP {response.status_code} at {target}/api/tags.",
                status_code=response.status_code,
                kind="http",
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ApiError(
                f"Ollama returned a non-JSON response at {target}/api/tags.",
                kind="protocol",
            ) from exc
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            return []
        names: list[str] = []
        for entry in models:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                names.append(entry["name"])
        return names

    @asynccontextmanager
    async def chat(
        self,
        *,
        message: str,
        conversation_id: str = "",
        mode: str = "normal",
        temp: bool = False,
    ) -> AsyncIterator[ChatStream]:
        """Open the SSE chat stream.

        Uses ``files=`` so httpx sends ``multipart/form-data`` exactly like the
        browser's FormData (the router declares ``Form(...)`` fields).
        """
        fields = [
            ("message", (None, message)),
            ("conversation_id", (None, conversation_id or "")),
            ("mode", (None, mode)),
            ("temp", (None, "true" if temp else "false")),
        ]
        request = self._http.build_request(
            "POST", "/api/chat", files=fields, timeout=CHAT_TIMEOUT
        )
        try:
            response = await self._http.send(request, stream=True)
        except httpx.RequestError as exc:
            raise self._connection_error(exc) from exc

        try:
            if response.status_code >= 400:
                body = (await response.aread()).decode("utf-8", errors="replace")
                raise self._http_error(
                    response.status_code, body, str(response.request.url)
                )
            yield ChatStream(
                response.aiter_lines(),
                response.headers.get("x-conversation-id", "") or "",
            )
        except httpx.RequestError as exc:
            raise self._connection_error(exc) from exc
        finally:
            await response.aclose()
