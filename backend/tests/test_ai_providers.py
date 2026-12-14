"""Tests for the AI usage ledger and provider abstraction.

Covers: routing (explicit anthropic:/openrouter: prefixes), the consent gate
(cloud off by default), provider-reported token recording, cost estimation
from config pricing, daily rollup + retention, and the strict-TLS kill switch
for search. No real API or Ollama calls — httpx/requests are faked at the
client layer.
"""

import asyncio
import json
from typing import ClassVar

import pytest
import requests as _requests

import services.ollama_service as oll_mod
import services.research_service as research_mod
from config.settings import settings
from services import ai_providers
from services.ai_providers import (
    AnthropicProvider,
    OpenAICompatProvider,
    OpenRouterProvider,
    ProviderDisabledError,
    resolve_provider,
)
from services.ollama_service import OllamaService
from services.usage_service import (
    LEDGER_PATH,
    _load,
    get_summary,
    record_usage,
)


def _reset_ledger():
    LEDGER_PATH.unlink(missing_ok=True)


# ── resolve_provider ─────────────────────────────────────────────────────────


def test_plain_model_routes_to_ollama():
    assert resolve_provider("qwen3.5:9b") == ("ollama", "qwen3.5:9b")


def test_anthropic_prefix_routes_to_anthropic():
    assert resolve_provider("anthropic:claude-haiku-5-5") == (
        "anthropic",
        "claude-haiku-5-5",
    )


def test_openrouter_prefix_routes_to_openrouter():
    # OpenRouter IDs are vendor/model — the colon split must keep the slash.
    assert resolve_provider("openrouter:anthropic/claude-haiku-4.5") == (
        "openrouter",
        "anthropic/claude-haiku-4.5",
    )
    assert resolve_provider("openrouter:meta-llama/llama-3.3-70b-instruct") == (
        "openrouter",
        "meta-llama/llama-3.3-70b-instruct",
    )


def test_mlx_alias_uses_loaded_model_id(monkeypatch):
    """mlx_lm.server treats an unknown id as an HF repo, so ARIA must send
    the exact loaded path (or a configured override) instead of the alias."""
    monkeypatch.setenv("ARIA_MLX_MODEL_ID", "/models/Qwen3.5-4B-4bit")
    local = OpenAICompatProvider(vendor="mlx")
    assert local._wire_model("qwen3.5-4b-aria") == "/models/Qwen3.5-4B-4bit"

    cloud = OpenAICompatProvider(vendor="openrouter")
    assert cloud._wire_model("qwen3.5-4b-aria") == "qwen3.5-4b-aria"


# ── Consent gate (cloud off by default) ──────────────────────────────────────


async def test_cloud_disabled_without_consent(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "aria_cloud_consent", False)
    provider = AnthropicProvider(api_key="test-key")
    with pytest.raises(ProviderDisabledError):
        await provider.complete("claude-haiku-5-5", "hi")
    with pytest.raises(ProviderDisabledError):
        [d async for d in provider.stream("claude-haiku-5-5", "sys", "msg")]


async def test_cloud_disabled_without_key(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "anthropic_api_key", "", raising=False)
    provider = AnthropicProvider(api_key=None)
    with pytest.raises(ProviderDisabledError):
        await provider.complete("claude-haiku-5-5", "hi")


def test_cloud_enabled_with_key_and_consent(monkeypatch):
    monkeypatch.setattr(settings, "anthropic_api_key", "test-key")
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    AnthropicProvider(api_key="test-key")._require_enabled()  # must not raise


# ── Usage ledger ─────────────────────────────────────────────────────────────


def test_record_and_summarise():
    _reset_ledger()
    record_usage(
        provider="ollama",
        model="qwen3.5:9b",
        prompt_tokens=10,
        completion_tokens=20,
        duration_ms=100,
    )
    record_usage(provider="ollama", model="qwen3.5:9b", ok=False)
    summary = get_summary(30)
    assert summary["totals"]["requests"] == 2
    assert summary["totals"]["failures"] == 1
    assert summary["totals"]["prompt_tokens"] == 10
    assert summary["totals"]["completion_tokens"] == 20
    # Ollama is free — cost must be 0
    assert summary["totals"]["estimated_cost_usd"] == 0.0


def test_anthropic_cost_from_config():
    _reset_ledger()
    record_usage(
        provider="anthropic",
        model="claude-haiku-5-5",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    summary = get_summary(1)
    # verified price: $0.10 in / $0.50 out → $0.60 for 1M+1M tokens
    assert summary["totals"]["estimated_cost_usd"] == pytest.approx(0.60, abs=0.001)


def test_negative_tokens_clamped():
    _reset_ledger()
    record_usage(provider="ollama", model="m", prompt_tokens=-5)
    assert get_summary(1)["totals"]["prompt_tokens"] >= 0


def test_retention_pruning():
    _reset_ledger()
    for _ in range(150):
        record_usage(provider="ollama", model="m")
    assert len(_load()["days"]) <= 91


def test_ledger_write_is_valid_json():
    _reset_ledger()
    record_usage(provider="ollama", model="m", prompt_tokens=1)
    with open(LEDGER_PATH, encoding="utf-8") as f:
        json.load(f)  # valid JSON despite concurrent writers (atomic tmp+replace)


def test_usage_endpoints_served():
    """The /api/v2/usage endpoints return a well-formed rollup."""
    record_usage(
        provider="ollama", model="qwen3.5:9b", prompt_tokens=4, completion_tokens=6
    )
    from fastapi.testclient import TestClient

    import main

    client = TestClient(main.app)
    r = client.get("/api/v2/usage/summary?days=1")
    assert r.status_code == 200
    body = r.json()
    assert body["totals"]["prompt_tokens"] >= 4
    assert body["totals"]["completion_tokens"] >= 6
    today = client.get("/api/v2/usage/today")
    assert today.status_code == 200
    assert "providers" in today.json()["usage"]


# ── Ollama usage capture (fake streaming client, idiom from test_ollama_cache)


class _FakeStreamResp:
    sse: ClassVar[list[str]] = []

    def raise_for_status(self):
        pass

    async def aiter_lines(self):
        for line in _FakeStreamResp.sse:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeStreamClient:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, *a, **k):
        return _FakeStreamResp()


async def test_ollama_stream_records_final_usage(monkeypatch):
    _reset_ledger()
    _FakeStreamResp.sse = [
        json.dumps({"message": {"content": "Hi"}, "done": False}),
        json.dumps(
            {
                "message": {"content": "!"},
                "done": True,
                "prompt_eval_count": 12,
                "eval_count": 34,
            }
        ),
    ]
    monkeypatch.setattr(oll_mod.httpx, "AsyncClient", _FakeStreamClient)
    out = ""
    async for delta in OllamaService().stream("qwen3.5:9b", "sys", "msg"):
        out += delta
    assert out == "Hi!"
    summary = get_summary(1)
    assert summary["totals"]["prompt_tokens"] == 12
    assert summary["totals"]["completion_tokens"] == 34
    assert summary["totals"]["requests"] == 1


# ── Anthropic provider (fake client matching the async-with stream pattern) ──


class _SseResp:
    sse: ClassVar[list[str]] = []

    def raise_for_status(self):
        pass

    async def aiter_lines(self):
        for line in _SseResp.sse:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FakeAnthropicStreamClient:
    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, *a, **k):
        return _SseResp()


class _FakeAnthropicPostClient:
    status: ClassVar[int] = 200
    body: ClassVar[dict] = {}
    n_posts: ClassVar[int] = 0
    last_body: ClassVar[dict | None] = None
    last_url: ClassVar[str] = ""
    last_kwargs: ClassVar[dict] = {}

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, *a, **k):
        import httpx

        _FakeAnthropicPostClient.n_posts += 1
        _FakeAnthropicPostClient.last_url = a[0] if a else ""
        _FakeAnthropicPostClient.last_kwargs = k
        _FakeAnthropicPostClient.last_body = k.get("json") or a[-1]
        s, body = _FakeAnthropicPostClient.status, _FakeAnthropicPostClient.body

        class _Resp:
            status_code = s

            def raise_for_status(self):
                if s >= 400:
                    raise httpx.HTTPStatusError(
                        f"HTTP {s}", request=None, response=None
                    )

            def json(self):
                return body

        return _Resp()


async def test_anthropic_stream_records_cloud_usage(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "anthropic_api_key", "k", raising=False)
    _reset_ledger()
    _SseResp.sse = [
        'data: {"type":"message_start","message":{"usage":{"input_tokens":4}}}',
        'data: {"type":"content_block_delta","delta":{"text":"Hi"}}',
        'data: {"type":"content_block_delta","delta":{"text":" there"}}',
        'data: {"type":"message_delta","usage":{"output_tokens":9}}',
    ]
    monkeypatch.setattr(ai_providers.httpx, "AsyncClient", _FakeAnthropicStreamClient)
    deltas = [
        d
        async for d in AnthropicProvider(api_key="k").stream(
            "claude-haiku-5-5", "sys", "msg", max_tokens=64
        )
    ]
    assert "".join(deltas) == "Hi there"
    summary = get_summary(1)
    assert summary["totals"]["prompt_tokens"] == 4
    assert summary["totals"]["completion_tokens"] == 9


def test_anthropic_no_retry_after_final_error(monkeypatch):
    """429 retried at most once, then the error surfaces — no endless loops."""
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "anthropic_api_key", "k", raising=False)
    _FakeAnthropicPostClient.n_posts = 0
    _FakeAnthropicPostClient.status = 429
    _FakeAnthropicPostClient.body = {"error": {"message": "rate limited"}}
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    monkeypatch.setattr(ai_providers.time, "sleep", lambda s: None)

    async def run():
        try:
            await AnthropicProvider(api_key="k").complete("claude-haiku-5-5", "hi")
            return False
        except ai_providers.httpx.HTTPError:
            return True

    failed = asyncio.run(run())
    assert failed
    assert _FakeAnthropicPostClient.n_posts == 2, "exactly one retry after 429"


# ── OpenRouter provider (OpenAI-compatible; fakes reuse the Anthropic ones) ──
# Contract under test: SSE chunk text at choices[0].delta.content, final
# usage chunk (usage: {include: true}), non-stream content at
# choices[0].message.content, same consent gate + ledger as Anthropic.


async def test_openrouter_disabled_without_consent(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", False)
    provider = OpenRouterProvider(api_key="k")
    with pytest.raises(ProviderDisabledError):
        await provider.complete("vendor/model", "hi")
    with pytest.raises(ProviderDisabledError):
        [d async for d in provider.stream("vendor/model", "sys", "msg")]


async def test_openrouter_disabled_without_key(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "", raising=False)
    provider = OpenRouterProvider(api_key=None)
    with pytest.raises(ProviderDisabledError):
        await provider.complete("vendor/model", "hi")


def test_openrouter_enabled_with_consent_and_key(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    OpenRouterProvider(api_key="k")._require_enabled()  # must not raise


async def test_openrouter_stream_records_cloud_usage(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _reset_ledger()
    _SseResp.sse = [
        'data: {"choices":[{"delta":{"content":"Hi"}}]}',
        'data: {"choices":[{"delta":{"content":"!"}}]}',
        'data: {"choices":[],"usage":{"prompt_tokens":4,"completion_tokens":9}}',
        "data: [DONE]",
    ]
    monkeypatch.setattr(ai_providers.httpx, "AsyncClient", _FakeAnthropicStreamClient)
    deltas = [
        d
        async for d in OpenRouterProvider(api_key="k").stream(
            "vendor/model", "sys", "msg", max_tokens=64
        )
    ]
    assert "".join(deltas) == "Hi!"
    summary = get_summary(1)
    assert summary["totals"]["prompt_tokens"] == 4
    assert summary["totals"]["completion_tokens"] == 9
    assert summary["totals"]["requests"] == 1


async def test_openrouter_complete_returns_content_and_records_usage(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _reset_ledger()
    _FakeAnthropicPostClient.n_posts = 0
    _FakeAnthropicPostClient.status = 200
    _FakeAnthropicPostClient.body = {
        "choices": [{"message": {"content": "Hello"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5},
    }
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    out = await OpenRouterProvider(api_key="k").complete("vendor/model", "hi")
    assert out == "Hello"
    summary = get_summary(1)
    assert summary["totals"]["prompt_tokens"] == 3
    assert summary["totals"]["completion_tokens"] == 5
    assert _FakeAnthropicPostClient.n_posts == 1


def test_openrouter_retries_5xx_once(monkeypatch):
    """Same bounded-retry rule as Anthropic: one retry, then surface it."""
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _FakeAnthropicPostClient.n_posts = 0
    _FakeAnthropicPostClient.status = 503
    _FakeAnthropicPostClient.body = {"error": {"message": "upstream busy"}}
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    monkeypatch.setattr(ai_providers.time, "sleep", lambda s: None)

    async def run():
        try:
            await OpenRouterProvider(api_key="k").complete("vendor/model", "hi")
            return False
        except ai_providers.httpx.HTTPError:
            return True

    failed = asyncio.run(run())
    assert failed
    assert _FakeAnthropicPostClient.n_posts == 2, "exactly one retry after 503"


def test_openrouter_cost_zero_when_unmapped():
    """No price configured → honest $0 estimate; tokens are still recorded."""
    _reset_ledger()
    record_usage(
        provider="openrouter",
        model="vendor/model",
        prompt_tokens=1_000_000,
        completion_tokens=1_000_000,
    )
    summary = get_summary(1)
    assert summary["totals"]["estimated_cost_usd"] == 0.0
    assert summary["totals"]["prompt_tokens"] == 1_000_000


def test_openrouter_price_from_map(monkeypatch):
    from config import pricing as pricing_mod

    monkeypatch.setattr(
        pricing_mod, "OPENROUTER_MODEL_PRICES", {"vendor/cheap": (2.0, 4.0)}
    )
    assert pricing_mod.price_for("openrouter", "vendor/cheap") == (2.0, 4.0)


# ── Direct-vendor OpenAI-compatible endpoints (google/nvidia/poolside) ───────
# Each vendor keeps its OWN key and only activates with it; the request goes
# to the vendor's OpenAI-compat base with no OpenRouter-specific fields.


def test_compat_prefixes_route_to_vendor():
    from services.ai_providers import OPENAI_COMPAT_PROVIDERS

    for vendor in ("google", "nvidia", "poolside"):
        assert vendor in OPENAI_COMPAT_PROVIDERS
    assert resolve_provider("google:gemma-4-26b-a4b-it") == (
        "google",
        "gemma-4-26b-a4b-it",
    )


async def test_compat_vendor_only_activates_with_its_own_key(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    monkeypatch.setattr(settings, "poolside_api_key", "", raising=False)
    # OpenRouter's key enabled does NOT unlock Poolside traffic
    provider = OpenAICompatProvider(vendor="poolside", api_key=None)
    with pytest.raises(ProviderDisabledError):
        await provider.complete("poolside/laguna-s-2.1", "hi")


async def test_compat_enabled_with_vendor_key_and_consent(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "google_api_key", "gk", raising=False)
    OpenAICompatProvider(vendor="google", api_key=None)._require_enabled()  # no raise


async def test_poolside_posts_vendor_base_without_openrouter_extras(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "poolside_api_key", "psk", raising=False)
    _FakeAnthropicPostClient.status = 200
    _FakeAnthropicPostClient.body = {
        "choices": [{"message": {"content": "fixed"}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 4},
    }
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    out = await OpenAICompatProvider(vendor="poolside", api_key="psk").complete(
        "poolside/laguna-s-2.1", "fix this bug"
    )
    assert out == "fixed"
    assert (
        _FakeAnthropicPostClient.last_url
        == "https://inference.poolside.ai/v1/chat/completions"
    )
    assert _FakeAnthropicPostClient.last_kwargs["headers"]["Authorization"] == (
        "Bearer psk"
    )
    body = _FakeAnthropicPostClient.last_body
    assert "usage" not in body, "OpenRouter-only usage field must not go to poolside"
    headers = _FakeAnthropicPostClient.last_kwargs["headers"]
    assert "HTTP-Referer" not in headers and "X-Title" not in headers


async def test_google_uses_its_own_key_from_settings(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "google_api_key", "vendor-key", raising=False)
    _FakeAnthropicPostClient.status = 200
    _FakeAnthropicPostClient.body = {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    out = await OpenAICompatProvider(vendor="google", api_key=None).complete(
        "gemma-4-26b-a4b-it", "hi"
    )
    assert out == "ok"
    assert _FakeAnthropicPostClient.last_url == (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert _FakeAnthropicPostClient.last_kwargs["headers"]["Authorization"] == (
        "Bearer vendor-key"
    )


# ── Vision: image parts through the cloud adapters ───────────────────────────


async def test_openrouter_complete_sends_image_parts(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _FakeAnthropicPostClient.status = 200
    _FakeAnthropicPostClient.body = {
        "choices": [{"message": {"content": "A red triangle"}}],
        "usage": {"prompt_tokens": 2, "completion_tokens": 3},
    }
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    out = await OpenRouterProvider(api_key="k").complete(
        "google/gemma-4-26b-a4b-it", "what is this", images=[("QUJD", "image/png")]
    )
    assert out == "A red triangle"
    msgs = _FakeAnthropicPostClient.last_body["messages"]
    assert msgs[0]["role"] == "system"
    parts = msgs[-1]["content"]
    assert parts[0] == {"type": "text", "text": "what is this"}
    assert parts[1]["type"] == "image_url"
    assert parts[1]["image_url"]["url"] == "data:image/png;base64,QUJD"


async def test_anthropic_complete_sends_image_blocks(monkeypatch):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "anthropic_api_key", "k", raising=False)
    _FakeAnthropicPostClient.status = 200
    _FakeAnthropicPostClient.body = {
        "content": [{"type": "text", "text": "A blue square"}],
        "usage": {"input_tokens": 2, "output_tokens": 3},
    }
    monkeypatch.setattr(
        ai_providers.httpx, "AsyncClient", lambda *a, **k: _FakeAnthropicPostClient()
    )
    out = await AnthropicProvider(api_key="k").complete(
        "claude-haiku-5-5", "what is this", images=[("UVZL", "image/jpeg")]
    )
    assert out == "A blue square"
    msgs = _FakeAnthropicPostClient.last_body["messages"]
    assert msgs[0]["role"] == "user"
    parts = msgs[0]["content"]
    assert parts[0]["type"] == "image"
    assert parts[0]["source"]["media_type"] == "image/jpeg"
    assert parts[0]["source"]["data"] == "UVZL"
    assert parts[1] == {"type": "text", "text": "what is this"}


# ── Strict TLS kill switch (research) ────────────────────────────────────────


class _FakeRequestsGet:
    """First call raises SSLError, second call is observed for verify=…"""

    def __init__(self):
        self.calls: list[dict] = []
        self.ssl_error: Exception | None = None

    def __call__(self, url, **kwargs):
        already_tried = bool(self.calls)
        self.calls.append(kwargs)
        if self.ssl_error and not already_tried:
            raise self.ssl_error
        return type("R", (), {"raise_for_status": lambda s: None, "status_code": 200})()


def test_search_strict_tls_disables_fallback(monkeypatch):
    fake = _FakeRequestsGet()
    fake.ssl_error = _requests.exceptions.SSLError("bad cert")
    settings.search_strict_tls = True
    try:
        monkeypatch.setattr(research_mod.requests, "get", fake)
        with pytest.raises(_requests.exceptions.SSLError):  # strict: fail loudly
            research_mod._get("https://example.com", timeout=1)
        assert len(fake.calls) == 1  # no second (insecure) attempt
    finally:
        settings.search_strict_tls = False


def test_search_tls_fallback_remains_by_default(monkeypatch):
    fake = _FakeRequestsGet()
    fake.ssl_error = _requests.exceptions.SSLError("bad cert")
    settings.search_strict_tls = False
    monkeypatch.setattr(research_mod.requests, "get", fake)
    resp = research_mod._get("https://example.com", timeout=1)  # fallback path
    assert resp is not None
    assert fake.calls[0]["verify"] is True  # first attempt verifies
    assert fake.calls[1]["verify"] is False  # logged downgrade for school proxies


# ── OpenAI-compat stream: invisible retry while the busy pool rejects ────────
# The `:free` endpoints commonly answer 429 for a few seconds. A stream that
# has emitted NO text yet can safely be retried whole; after the first delta
# there is no going back, so later failures must propagate as-is.


class _CompatSseResp:
    status: ClassVar[int] = 200
    sse: ClassVar[list[str]] = [
        'data: {"choices":[{"delta":{"content":"OK"}}]}',
        "data: [DONE]",
    ]

    def raise_for_status(self):
        import httpx

        if _CompatSseResp.status >= 400:
            req = httpx.Request("POST", "http://pool.test")
            raise httpx.HTTPStatusError(
                f"HTTP {_CompatSseResp.status}",
                request=req,
                response=httpx.Response(_CompatSseResp.status, request=req),
            )

    async def aiter_lines(self):
        for line in _CompatSseResp.sse:
            yield line

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _FlakyCompatClient:
    """Rejects with class `status` for the first `fails` stream() calls."""

    fails: ClassVar[int] = 0
    n_calls: ClassVar[int] = 0
    reject_status: ClassVar[int] = 429

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    def stream(self, *a, **k):

        _FlakyCompatClient.n_calls += 1
        if _FlakyCompatClient.n_calls <= _FlakyCompatClient.fails:
            _CompatSseResp.status = _FlakyCompatClient.reject_status
        else:
            _CompatSseResp.status = 200
        return _CompatSseResp()


def _compat_client(monkeypatch, fails: int, status: int = 429) -> None:
    monkeypatch.setattr(ai_providers.httpx, "AsyncClient", _FlakyCompatClient)
    _FlakyCompatClient.fails = fails
    _FlakyCompatClient.reject_status = status
    _FlakyCompatClient.n_calls = 0


@pytest.fixture()
def _sleepless(monkeypatch):
    waits: ClassVar[list] = []

    async def _no_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(ai_providers.asyncio, "sleep", _no_sleep)
    return waits


async def test_busy_pool_retried_and_recovers(monkeypatch, _sleepless):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _compat_client(monkeypatch, fails=2)  # reject twice, then succeed
    _reset_ledger()

    deltas = [
        d
        async for d in OpenAICompatProvider(vendor="openrouter", api_key="k").stream(
            "google/gemma-4-26b-a4b-it:free", "sys", "msg", max_tokens=16
        )
    ]
    assert "".join(deltas) == "OK"
    assert _FlakyCompatClient.n_calls == 3  # 2 rejections + 1 success
    assert _sleepless == [3.0, 8.0]  # backoff ladder ran
    # Only the subscribe successful attempt is recorded as ok; 2 failed rows.
    summary = get_summary(1)
    assert summary["totals"]["requests"] == 3


async def test_busy_pool_gives_up_after_budget(monkeypatch, _sleepless):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _compat_client(monkeypatch, fails=99)  # always busy
    _reset_ledger()

    with pytest.raises(Exception):  # noqa: B017 — provider must fail, any error type
        collected = []
        async for d in OpenAICompatProvider(vendor="openrouter", api_key="k").stream(
            "google/gemma-4-26b-a4b-it:free", "sys", "msg"
        ):
            collected.append(d)
    assert _FlakyCompatClient.n_calls == 3  # initial + 2 retries, then raises
    assert _sleepless == [3.0, 8.0]


async def test_no_retry_once_text_started(monkeypatch, _sleepless):
    monkeypatch.setattr(settings, "aria_cloud_consent", True)
    monkeypatch.setattr(settings, "openrouter_api_key", "k", raising=False)
    _compat_client(monkeypatch, fails=0)
    # Simulate a mid-stream drop: first delta arrives, THEN the connection
    # dies. A partially-shown answer cannot be rewound, so the error must
    # propagate immediately — no retry, no duplicated text.
    _reset_ledger()

    async def seq_lines(self):
        import httpx

        yield 'data: {"choices":[{"delta":{"content":"par"}}]}'
        req = httpx.Request("POST", "http://pool.test")
        raise httpx.ConnectError("dropped mid-stream", request=req)

    monkeypatch.setattr(_CompatSseResp, "aiter_lines", seq_lines)
    got = []
    with pytest.raises(Exception):  # noqa: B017 — provider must fail, any error type
        async for d in OpenAICompatProvider(vendor="openrouter", api_key="k").stream(
            "google/gemma-4-26b-a4b-it:free", "sys", "msg"
        ):
            got.append(d)
    assert got == ["par"]  # partial text survived; no duplicated rewind
    assert _FlakyCompatClient.n_calls == 1  # exactly one attempt — no retry
    assert _sleepless == []  # no backoff sleeps — mid-stream never retries
