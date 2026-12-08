"""AI provider abstraction — Ollama (local, default) + Anthropic / OpenRouter
(opt-in cloud).

Privacy-first routing rules
---------------------------
* Ollama is the only provider unless BOTH of these conditions hold:
    - a credential is configured (ANTHROPIC_API_KEY or OPENROUTER_API_KEY)
    - ARIA_CLOUD_CONSENT=1     (explicit consent that student messages go to
                                the cloud provider — this cannot be implied)
* There is NO silent fallback to the cloud: if Ollama is down, requests fail
  with a clear message. Cloud consent must be deliberate.
* A model ID prefixed with `anthropic:` / `openrouter:` is an explicit
  per-request choice, e.g. `anthropic:claude-haiku-5-5` (verified ID, Claude
  docs 2026-10) or `openrouter:anthropic/claude-haiku-4.5` (OpenRouter
  vendor/model form).
* Retries: non-streaming 5xx/429 get exactly one retry (1s backoff — bounded).
  Streaming starts get no retry (token already shown to the student).
* Usage: cloud providers report exact input/output tokens in `usage`; those
  plus a configured-pricing estimate are written to the local usage ledger.

Verified endpoint/field contract (https://platform.claude.com/docs/en/api):
POST /v1/messages — headers x-api-key, anthropic-version: 2023-06-01;
body requires max_tokens; response content[].text, usage.input_tokens,
usage.output_tokens. Streaming = SSE lines, delta at
`type:"content_block_delta"` → delta.text; final `message_delta` carries
usage.output_tokens (set: include usage with `stream_usage` behaviour of the
messages API).

OpenRouter contract (https://openrouter.ai/docs — OpenAI-compatible):
POST /api/v1/chat/completions — Authorization: Bearer <key>; body messages[] +
max_tokens; response choices[0].message.content, usage.prompt_tokens /
usage.completion_tokens. Streaming = SSE `data:` lines with
chat.completion.chunk shape → choices[0].delta.content; request
`usage: {"include": true}` to receive a final chunk carrying usage.
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncGenerator

import httpx

logger = logging.getLogger(__name__)

ANTHROPIC_BASE = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2023-06-01"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
# Direct-vendor OpenAI-compatible endpoints (regitries below). Each vendor
# keeps its OWN credential in settings — no shared cloud key.
OPENAI_COMPAT_PROVIDERS = {
    "openrouter": {
        "base": OPENROUTER_BASE,
        "key": "openrouter_api_key",
        "attribution": True,  # HTTP-Referer / X-Title etiquette (OpenRouter)
        "stream_usage": True,  # usage:{"include":true} chunk convention
    },
    "google": {
        "base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "key": "google_api_key",
    },
    "nvidia": {
        "base": "https://integrate.api.nvidia.com/v1",
        "key": "nvidia_api_key",
    },
    "poolside": {
        "base": "https://inference.poolside.ai/v1",
        "key": "poolside_api_key",
    },
    # Local MLX server (mlx_lm.server) is OpenAI-compatible. It is not a cloud
    # vendor: no key, no consent gate and no usage charge.
    "mlx": {
        "base": os.environ.get("ARIA_MLX_BASE", "http://127.0.0.1:8081/v1"),
        "key": None,
        "local": True,
    },
}
_CLOUD_TIMEOUT = 120.0


class ProviderDisabledError(RuntimeError):
    """Raised when a cloud model is requested without consent/credential."""


class CreditsExhaustedError(RuntimeError):
    """Raised in accounts mode when a wallet has no credit for a cloud call."""


def _cloud_precheck() -> None:
    """Budget + wallet gates, both enforced before any cloud dispatch.

    - Global daily cloud budget (admin-dashboard-controlled). Local
      Ollama is never capped — offline study always stays free.
    - Wallet (accounts mode only): the caller needs at least some
      credit. Deduction happens after the exact provider-reported usage
      is captured, so a short overshoot is bounded by max_tokens.
    """
    try:
        from services.budget_service import cloud_spending_allowed

        allowed, message = cloud_spending_allowed()
        if not allowed:
            raise ProviderDisabledError(message)
    except ProviderDisabledError:
        raise
    except Exception as e:  # budget subsystem failure must not soft-block
        logger.debug("budget check skipped: %s", e)
    try:
        from services import accounts, credits

        if accounts.accounts_enabled():
            from services.request_scope import current_username

            user = accounts.get_user_by_username(current_username())
            if user is None:
                raise ProviderDisabledError("Session user is not resolvable.")
            if user["role"] != "superadmin" and not credits.reserve_enough(user["id"]):
                raise CreditsExhaustedError(
                    "Your Cloud Boost wallet is empty. Local models remain "
                    "always free; an admin can grant credits."
                )
    except (CreditsExhaustedError, ProviderDisabledError):
        raise
    except Exception as e:
        logger.debug("wallet check skipped: %s", e)


def resolve_provider(model: str) -> tuple[str, str]:
    """("ollama"|"anthropic"|compat-vendor, model_id) from a possibly-prefixed
    model string.

    Cloud prefixes: `anthropic:<id>`, or `vendor:<id>` for any vendor in
    OPENAI_COMPAT_PROVIDERS (openrouter, google, nvidia, poolside), e.g.
    `openrouter:anthropic/claude-haiku-4.5` or `google:gemma-4-26b-a4b-it`.
    Unknown prefixes fall back to Ollama (the model list there is user-
    controlled), preserving today's behaviour for plain IDs.
    """
    if isinstance(model, str):
        if model.startswith("anthropic:"):
            return "anthropic", model.split(":", 1)[1].strip()
        for vendor in OPENAI_COMPAT_PROVIDERS:
            if model.startswith(vendor + ":"):
                return vendor, model.split(":", 1)[1].strip()
    return "ollama", model


def _cloud_enabled(vendor: str | None = None) -> bool:
    """Consent gate. Without `vendor`: any mounted cloud credential counts.
    With `vendor`: THAT vendor's credential is required (plus consent) —
    each provider only activates with its own key."""
    try:
        from config.settings import settings

        consent = bool(settings.aria_cloud_consent)
        gateway = _gateway_url() is not None
        if vendor and vendor in OPENAI_COMPAT_PROVIDERS:
            cfg = OPENAI_COMPAT_PROVIDERS[vendor]
            if cfg.get("local"):
                return True
            if (
                vendor == "openrouter"
                and gateway
                and not getattr(settings, "openrouter_api_key", "")
            ):
                return consent  # gateway carries the credential instead
            return consent and bool(getattr(settings, cfg["key"], ""))
        direct = any(
            bool(getattr(settings, cfg["key"], ""))
            for cfg in OPENAI_COMPAT_PROVIDERS.values()
            if not cfg.get("local")
        ) or bool(settings.anthropic_api_key)
        return consent and (direct or gateway)
    except Exception:
        return False


def _gateway_url() -> str | None:
    """The Cloud Boost gateway base URL, or None for direct Anthropic
    traffic. The gateway holds the real API key; the backend only carries
    its own gw_ token — never an Anthropic credential."""
    try:
        from config.settings import settings

        url = (settings.aria_gateway_url or "").strip()
        return url.rstrip("/") if url else None
    except Exception:
        return None


def _openai_image_parts(message: str, images) -> str | list:
    """OpenAI chat content-parts builder: text + inline base64 image_url parts."""
    if not images:
        return message
    parts = [{"type": "text", "text": message}]
    for b64, mime in images:
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{b64}"},
            }
        )
    return parts


def _anthropic_image_parts(message: str, images) -> str | list:
    """Anthropic messages content builder: image blocks first, then text."""
    if not images:
        return message
    parts = [
        {
            "type": "image",
            "source": {"type": "base64", "media_type": mime, "data": b64},
        }
        for b64, mime in images
    ]
    parts.append({"type": "text", "text": message})
    return parts


class AnthropicProvider:
    """Server-side adapter for the Anthropic Messages API.

    Routes direct to Anthropic, or through the Cloud Boost gateway when
    ``ARIA_GATEWAY_URL`` is set (gateway auth is ``Authorization: Bearer
    gw_…``; direct auth stays ``x-api-key`` on the real credential).
    """

    def __init__(self, api_key: str | None = None, base_url: str | None = None):
        from config.settings import settings

        gw_url = _gateway_url() if base_url is None else None
        if gw_url:
            self._base = gw_url
            self._key = settings.aria_gateway_token
            self._via_gateway = True
        else:
            self._base = (base_url or ANTHROPIC_BASE).rstrip("/")
            if api_key is not None:
                self._key = api_key
            else:
                self._key = settings.anthropic_api_key
            self._via_gateway = False

    def _require_enabled(self):
        if not _cloud_enabled():
            raise ProviderDisabledError(
                "Cloud AI is disabled. ARIA runs fully offline by default. "
                "To use Anthropic models set ANTHROPIC_API_KEY (or route via "
                "ARIA_GATEWAY_URL) and consent with ARIA_CLOUD_CONSENT=1 — "
                "this sends student content to Anthropic."
            )
        _cloud_precheck()

    def _headers(self) -> dict:
        if self._via_gateway:
            return {
                "Authorization": f"Bearer {self._key}",
                "anthropic-version": ANTHROPIC_VERSION,
                "content-type": "application/json",
            }
        return {
            "x-api-key": self._key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

    def _body(
        self,
        model: str,
        system: str,
        message: str,
        max_tokens: int,
        stream: bool,
    ) -> dict:
        return {
            "model": model,
            # Require a positive cap — Anthropic rejects missing/zero
            "max_tokens": max(256, int(max_tokens or 2048)),
            "system": system or "You are a helpful assistant.",
            "messages": [{"role": "user", "content": message}],
            "stream": stream,
        }

    @staticmethod
    def _record(model: str, usage: dict, duration_ms: float, ok: bool = True) -> None:
        try:
            from services.request_scope import current_username
            from services.usage_service import record_usage

            record_usage(
                provider="anthropic",
                model=model,
                prompt_tokens=usage.get("input_tokens", 0),
                completion_tokens=usage.get("output_tokens", 0),
                duration_ms=duration_ms,
                ok=ok,
                user=current_username(),
            )
        except Exception as e:
            logger.debug("usage record (anthropic) failed: %s", e)
            return
        # Credit deduction — only for successful cloud calls, accounts
        # mode, non-superadmin. Base-price estimate (cache discounts
        # ignored → never undercharges). One ledger row per call.
        if not ok:
            return
        try:
            from config.pricing import price_for
            from services import accounts, credits
            from services.request_scope import current_username

            if not accounts.accounts_enabled():
                return
            user = accounts.get_user_by_username(current_username())
            if user is None or user["role"] == "superadmin":
                return
            p_in, p_out = price_for("anthropic", model)
            if p_in <= 0 and p_out <= 0:
                return
            cost = (
                max(0, int(usage.get("input_tokens", 0))) / 1_000_000 * p_in
                + max(0, int(usage.get("output_tokens", 0))) / 1_000_000 * p_out
            )
            micro = round(cost * 1_000_000)
            if micro > 0:
                credits.apply(
                    user["id"],
                    -micro,
                    "usage",
                    f"Cloud {model} ({usage.get('input_tokens', 0)}in/"
                    f"{usage.get('output_tokens', 0)}out tok)",
                )
        except Exception as e:
            logger.debug("credit deduction skipped: %s", e)

    async def complete(
        self,
        model: str,
        message: str,
        system: str = "You are a helpful assistant.",
        max_tokens: int = 2048,
        timeout: float | None = None,
        images: list | None = None,
    ) -> str:
        """`images`: optional [(base64, mime), …] — sent as vision blocks.

        Non-streaming only today: the vision pipeline (image_service) asks
        with `stream=False` either way.
        """
        self._require_enabled()
        url = f"{self._base}/v1/messages"
        body = self._body(model, system, message, max_tokens, stream=False)
        if images:
            body["messages"] = [
                {"role": "user", "content": _anthropic_image_parts(message, images)}
            ]
        started = time.monotonic()
        last_exc: Exception | None = None
        for attempt in range(2):  # one bounded retry on 429/5xx
            try:
                async with httpx.AsyncClient(
                    timeout=timeout or _CLOUD_TIMEOUT
                ) as client:
                    r = await client.post(url, json=body, headers=self._headers())
                if r.status_code in (429, 500, 502, 503) and attempt == 0:
                    logger.warning(
                        "Anthropic %s on %s — retrying once", r.status_code, model
                    )
                    import asyncio

                    await asyncio.sleep(1)
                    continue
                r.raise_for_status()
                data = r.json()
                usage = data.get("usage", {}) or {}
                self._record(model, usage, (time.monotonic() - started) * 1000)
                parts = [
                    b.get("text", "")
                    for b in data.get("content", [])
                    if b.get("type") == "text"
                ]
                return "".join(parts)
            except (httpx.HTTPError, ValueError) as e:
                last_exc = e
                self._record(model, {}, (time.monotonic() - started) * 1000, ok=False)
                break
        logger.error("Anthropic complete failed for %s: %s", model, last_exc)
        raise last_exc or RuntimeError("anthropic complete failed")

    async def stream(
        self,
        model: str,
        system: str,
        message: str,
        max_tokens: int = 2048,
        timeout: float | None = None,
    ) -> AsyncGenerator[str]:
        """Yield text deltas. No retry once streaming starts."""
        self._require_enabled()
        url = f"{self._base}/v1/messages"
        body = self._body(model, system, message, max_tokens, stream=True)
        started = time.monotonic()
        usage_in, usage_out = 0, 0
        try:
            async with (
                httpx.AsyncClient(timeout=timeout or _CLOUD_TIMEOUT) as client,
                client.stream("POST", url, json=body, headers=self._headers()) as resp,
            ):
                resp.raise_for_status()
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    try:
                        evt = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    if evt.get("type") == "content_block_delta":
                        text = evt.get("delta", {}).get("text", "")
                        if text:
                            yield text
                    elif evt.get("type") == "message_start":
                        usage_in = (
                            evt.get("message", {})
                            .get("usage", {})
                            .get("input_tokens", 0)
                        )
                    elif evt.get("type") == "message_delta":
                        usage_out = evt.get("usage", {}).get("output_tokens", usage_out)
                    elif evt.get("type") == "error":
                        raise RuntimeError(
                            evt.get("error", {}).get(
                                "message", "anthropic stream error"
                            )
                        )
        except httpx.HTTPError as e:
            self._record(
                model,
                {"input_tokens": usage_in, "output_tokens": usage_out},
                (time.monotonic() - started) * 1000,
                ok=False,
            )
            logger.error("Anthropic stream failed for %s: %s", model, e)
            raise
        self._record(
            model,
            {"input_tokens": usage_in, "output_tokens": usage_out},
            (time.monotonic() - started) * 1000,
        )


class OpenAICompatProvider:
    """Server-side adapter for OpenAI-compatible chat APIs.

    Talks to any vendor in OPENAI_COMPAT_PROVIDERS — OpenRouter (default),
    Google AI Studio, NVIDIA NIM, Poolside. Each vendor uses ITS OWN
    credential (`<VENDOR>_API_KEY` in settings) and is gated by
    ARIA_CLOUD_CONSENT=1. Models are addressed as `<vendor>:<model-id>`,
    e.g. `openrouter:anthropic/claude-…` or `google:gemma-4-26b-a4b-it`.

    Verified wire contract (per vendor's docs — openrouter.ai/docs,
    ai.google.dev/gemini-api/docs/openai, docs.api.nvidia.com,
    docs.poolside.ai/api):
    POST <base>/chat/completions with Authorization: Bearer <key>;
    non-stream → choices[0].message.content + usage.prompt_tokens /
    usage.completion_tokens; stream → SSE chat.completion.chunk lines,
    text at choices[0].delta.content, usage on the final chunk when the
    request body carries `usage: {"include": true}` (OpenRouter only —
    other vendors may reject unknown fields).
    """

    def __init__(self, api_key: str | None = None, vendor: str | None = None):
        from config.settings import settings

        self._vendor = vendor if vendor in OPENAI_COMPAT_PROVIDERS else "openrouter"
        cfg = OPENAI_COMPAT_PROVIDERS[self._vendor]
        self._local = bool(cfg.get("local"))
        self._base = cfg["base"].rstrip("/")
        self._attribution = bool(cfg.get("attribution"))
        self._stream_usage = bool(cfg.get("stream_usage"))
        if api_key is not None:
            self._key = api_key
        elif self._local:
            self._key = ""
        else:
            self._key = getattr(settings, cfg["key"], "") or ""

    def _require_enabled(self):
        if self._local:
            return
        if not _cloud_enabled(self._vendor):
            raise ProviderDisabledError(
                "Cloud AI is disabled. ARIA runs fully offline by default. "
                f"To use {self._vendor} models set "
                f"{OPENAI_COMPAT_PROVIDERS[self._vendor]['key'].upper()} and "
                "consent with ARIA_CLOUD_CONSENT=1 — this sends student "
                f"content to {self._vendor}."
            )
        _cloud_precheck()

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        if self._attribution:
            # OpenRouter attribution headers (optional, recommended by their
            # docs — shows the app name on their dashboard). Other vendors
            # don't want app-specific headers.
            headers["HTTP-Referer"] = "http://localhost:5173"
            headers["X-Title"] = "ARIA"
        return headers

    def _body(
        self,
        model: str,
        system: str,
        message: str,
        max_tokens: int,
        stream: bool,
    ) -> dict:
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system or "You are a helpful assistant."},
                {"role": "user", "content": message},
            ],
            # Require a positive cap — mirrors the Anthropic adapter.
            "max_tokens": max(256, int(max_tokens or 2048)),
            "stream": stream,
        }
        if stream and self._stream_usage:
            # OpenRouter convention: ask for a final usage chunk. Omitted
            # elsewhere — unknown fields can 400 on stricter endpoints.
            body["usage"] = {"include": True}
        return body

    def _wire_model(self, model: str) -> str:
        """Local MLX servers key requests by their loaded model path, so a
        friendly alias like `qwen3.5-4b-aria` must be rewritten to that exact
        id (otherwise mlx_lm tries to fetch it from Hugging Face)."""
        if self._local:
            override = os.environ.get("ARIA_MLX_MODEL_ID", "").strip()
            if override:
                return override
        return model

    def _record(
        self, model: str, usage: dict, duration_ms: float, ok: bool = True
    ) -> None:
        if self._local:
            return
        _record_cloud_usage(self._vendor, model, usage, duration_ms, ok)

    async def complete(
        self,
        model: str,
        message: str,
        system: str = "You are a helpful assistant.",
        max_tokens: int = 2048,
        timeout: float | None = None,
        images: list | None = None,
    ) -> str:
        """`images`: optional [(base64, mime), …] — sent as data-URL image
        parts on the user message (vision-capable models only, e.g. any
        `openrouter:` model whose input modalities include image)."""
        self._require_enabled()
        url = f"{self._base}/chat/completions"
        body = self._body(
            self._wire_model(model), system, message, max_tokens, stream=False
        )
        if images:
            body["messages"][-1]["content"] = _openai_image_parts(message, images)
        started = time.monotonic()
        last_exc: Exception | None = None
        for attempt in range(2):  # one bounded retry on 429/5xx
            try:
                async with httpx.AsyncClient(
                    timeout=timeout or _CLOUD_TIMEOUT
                ) as client:
                    r = await client.post(url, json=body, headers=self._headers())
                if r.status_code in (429, 500, 502, 503) and attempt == 0:
                    logger.warning(
                        "OpenRouter %s on %s — retrying once", r.status_code, model
                    )
                    import asyncio

                    await asyncio.sleep(1)
                    continue
                r.raise_for_status()
                data = r.json()
                usage = data.get("usage", {}) or {}
                self._record(model, usage, (time.monotonic() - started) * 1000)
                choices = data.get("choices", []) or []
                content = ""
                if choices:
                    content = (choices[0].get("message", {}) or {}).get("content", "")
                return content
            except (httpx.HTTPError, ValueError) as e:
                last_exc = e
                self._record(model, {}, (time.monotonic() - started) * 1000, ok=False)
                break
        logger.error("OpenRouter complete failed for %s: %s", model, last_exc)
        raise last_exc or RuntimeError("openrouter complete failed")

    # Retry budget for a stream that fails BEFORE any delta flowed (the free
    # shared pools — e.g. `:free` endpoints — regularly reject with 429 for a
    # few seconds). Backoff seconds before retry 1 / retry 2.
    _START_RETRIES = 2
    _START_BACKOFF = (3.0, 8.0)

    async def stream(
        self,
        model: str,
        system: str,
        message: str,
        max_tokens: int = 2048,
        timeout: float | None = None,
    ) -> AsyncGenerator[str]:
        """Yield text deltas.

        If the POST is rejected by a busy/rejecting endpoint (429/5xx) BEFORE
        any text delta has been yielded, retry the whole request a couple of
        times with a short backoff — nothing has been shown yet, so the retry
        is invisible to the user. Once deltas start flowing there is no retry
        (a partially-shown answer cannot be rewound); failures after that
        surface as normal stream errors.
        """
        self._require_enabled()
        url = f"{self._base}/chat/completions"
        body = self._body(
            self._wire_model(model), system, message, max_tokens, stream=True
        )
        attempt = 0
        while True:
            usage: dict = {}
            started = time.monotonic()
            first_delta = True
            try:
                async with (
                    httpx.AsyncClient(timeout=timeout or _CLOUD_TIMEOUT) as client,
                    client.stream(
                        "POST", url, json=body, headers=self._headers()
                    ) as resp,
                ):
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            evt = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        if evt.get("usage"):
                            usage = evt["usage"]
                        choices = evt.get("choices", []) or []
                        if choices:
                            text = (choices[0].get("delta", {}) or {}).get(
                                "content", ""
                            )
                            if text:
                                yield text
                                first_delta = False
            except httpx.HTTPError as e:
                self._record(
                    model, usage, (time.monotonic() - started) * 1000, ok=False
                )
                status = getattr(getattr(e, "response", None), "status_code", None)
                retryable = (
                    first_delta
                    and attempt < self._START_RETRIES
                    and (status == 429 or (status is not None and status >= 500))
                )
                if retryable:
                    attempt += 1
                    wait = self._START_BACKOFF[attempt - 1]
                    logger.info(
                        "Cloud stream for %s rejected before any text "
                        "(HTTP %s) — retrying in %.1fs (attempt %d/%d)",
                        model,
                        status,
                        wait,
                        attempt,
                        self._START_RETRIES,
                    )
                    await asyncio.sleep(wait)
                    continue
                logger.error("OpenRouter stream failed for %s: %s", model, e)
                raise
            self._record(model, usage, (time.monotonic() - started) * 1000)
            return


def _record_cloud_usage(
    provider: str, model: str, usage: dict, duration_ms: float, ok: bool = True
) -> None:
    """Usage ledger + wallet credit deduction for a cloud call (shared by the
    Anthropic and OpenRouter adapters). Tokens come from the provider's own
    report; cost is the configured-pricing estimate, never a bill price."""
    try:
        from services.request_scope import current_username
        from services.usage_service import record_usage

        record_usage(
            provider=provider,
            model=model,
            prompt_tokens=usage.get("prompt_tokens", 0),
            completion_tokens=usage.get("completion_tokens", 0),
            duration_ms=duration_ms,
            ok=ok,
            user=current_username(),
        )
    except Exception as e:
        logger.debug("usage record (%s) failed: %s", provider, e)
        return
    # Credit deduction — only for successful cloud calls, accounts
    # mode, non-superadmin. One ledger row per call.
    if not ok:
        return
    try:
        from config.pricing import price_for
        from services import accounts, credits
        from services.request_scope import current_username

        if not accounts.accounts_enabled():
            return
        user = accounts.get_user_by_username(current_username())
        if user is None or user["role"] == "superadmin":
            return
        p_in, p_out = price_for(provider, model)
        if p_in <= 0 and p_out <= 0:
            return
        cost = (
            max(0, int(usage.get("prompt_tokens", 0))) / 1_000_000 * p_in
            + max(0, int(usage.get("completion_tokens", 0))) / 1_000_000 * p_out
        )
        micro = round(cost * 1_000_000)
        if micro > 0:
            credits.apply(
                user["id"],
                -micro,
                "usage",
                f"Cloud {model} ({usage.get('prompt_tokens', 0)}in/"
                f"{usage.get('completion_tokens', 0)}out tok)",
            )
    except Exception as e:
        logger.debug("credit deduction skipped: %s", e)


# Back-compat name: the generic compat adapter REPLACES the OpenRouter-only
# class (openrouter is now just the registry's default vendor). All existing
# callers/tests keep working unchanged.
OpenRouterProvider = OpenAICompatProvider
