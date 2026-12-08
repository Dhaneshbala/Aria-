"""Image generation: Pollinations rate limits must degrade, not error.

Regression: "make a flashcard image" (or any second image inside 45s) used to
come straight back as an error, because Pollinations' free tier answers
HTTP 402 FREE_LIMIT ("1 image every 45 seconds per IP. Retry after Ns") and
the service gave up on the first hit with a misleading "check your internet
connection" message.

Now the wait is parsed from the response, honoured, and only after the
bounded retries are exhausted does generate() report anything — and then it
says what actually happened.
"""

import base64
import json

import pytest

import services.imagegen_service as ig
import services.orchestrator as orch
from services.imagegen_service import ImageGenService

_PNG = b"\x89PNG\r\n\x1a\nfake-image-bytes"


class _Resp:
    """Minimal stand-in for httpx.Response (status/headers/text/content)."""

    def __init__(self, status_code=200, content=b"", headers=None, text=""):
        self.status_code = status_code
        self.content = content
        self.headers = dict(headers or {})
        self._text = text
        self.request = None

    @property
    def text(self) -> str:
        return self._text

    def json(self):
        return json.loads(self._text)


def _limited(after: int, status: int = 402) -> _Resp:
    """Pollinations' real FREE_LIMIT body — note the 'Retry after Ns' hint."""
    body = json.dumps(
        {
            "status": status,
            "success": False,
            "error": {
                "code": "FREE_LIMIT",
                "message": (
                    "Free limit reached: 1 image every 45 seconds per IP. "
                    f"Retry after {after}s, or get unlimited images."
                ),
            },
        }
    )
    return _Resp(status, headers={"content-type": "application/json"}, text=body)


def _image(status: int = 200) -> _Resp:
    return _Resp(status, content=_PNG, headers={"content-type": "image/png"})


class _Client:
    """Fake AsyncClient: pops queued responses for GET, fails POST (local SD)."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.gets = 0
        self.posts = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, **kwargs):
        self.gets += 1
        # Repeat the last response forever — exhaustion tests stay bounded.
        return (
            self._responses.pop(0) if len(self._responses) > 1 else self._responses[-1]
        )

    async def post(self, url, **kwargs):
        self.posts += 1
        return _Resp(500, headers={"content-type": "application/json"}, text="{}")


class _Sleeps:
    """Stands in for asyncio.sleep so tests never actually wait 40s."""

    def __init__(self):
        self.t = []

    async def sleep(self, seconds):
        self.t.append(seconds)


def _wire(monkeypatch, responses):
    client = _Client(responses)
    sleeps = _Sleeps()
    monkeypatch.setattr(ig.httpx, "AsyncClient", lambda **kw: client)
    monkeypatch.setattr(ig, "asyncio", sleeps)
    return client, sleeps


# ── how long Pollinations asks us to wait ───────────────────────────────────


def test_rate_limit_wait_reads_the_free_limit_hint():
    assert ig._rate_limit_wait(_limited(13)) == 13.0
    assert ig._rate_limit_wait(_limited(40, status=429)) == 40.0


def test_rate_limit_wait_prefers_the_retry_after_header():
    r = _Resp(429, headers={"retry-after": "7", "content-type": "text/plain"})
    assert ig._rate_limit_wait(r) == 7.0


def test_rate_limit_wait_ignores_ordinary_failures():
    # Never sleep on a plain error — that would stall every request.
    assert ig._rate_limit_wait(_image()) is None
    assert (
        ig._rate_limit_wait(
            _Resp(500, headers={"content-type": "text/plain"}, text="boom")
        )
        is None
    )
    plain_json = _Resp(
        200, headers={"content-type": "application/json"}, text='{"error": "nope"}'
    )
    assert ig._rate_limit_wait(plain_json) is None


# ── the behaviour the user actually asked for ───────────────────────────────


async def test_rate_limited_request_waits_and_then_generates(monkeypatch):
    """402 → wait what it asked (+ margin) → retry → real image, no error."""
    client, sleeps = _wire(monkeypatch, [_limited(2), _image()])

    out = await ImageGenService()._pollinations("a volcano", 512, 512, "flux")

    assert out == "data:image/png;base64," + base64.b64encode(_PNG).decode()
    # the raw hint plus the safety margin: live, the exact hint was too short
    assert sleeps.t == [2.0 + ig._RATE_LIMIT_WAIT_MARGIN]
    assert client.gets == 2


async def test_generate_returns_the_image_after_a_rate_limit(monkeypatch):
    _client, sleeps = _wire(monkeypatch, [_limited(1), _image()])

    result = await ImageGenService().generate("a volcano")

    assert result["source"] == "pollinations"
    assert result["image"].startswith("data:image/png;base64,")
    assert sleeps.t == [1.0 + ig._RATE_LIMIT_WAIT_MARGIN]


async def test_gives_up_after_bounded_waits_with_an_honest_message(monkeypatch):
    """Never block the chat forever: cap the total wait, then explain why."""
    client, sleeps = _wire(monkeypatch, [_limited(40), _limited(40)])

    result = await ImageGenService().generate("a volcano")

    assert "error" in result
    assert "45 seconds" in result["error"]  # says rate limit, not "no internet"
    assert "try again" in result["error"].lower()
    # probes cheaply, escalates once, then gives up with an honest message
    # instead of blocking the chat forever
    assert sleeps.t == [ig._RATE_LIMIT_QUICK_WAIT_CAP, ig._RATE_LIMIT_LATER_WAIT]
    assert client.gets == 3
    assert client.posts == 1  # local Stable Diffusion was still tried as fallback


async def test_5xx_during_recovery_is_retried_not_fatal(monkeypatch):
    """Live: after the wait Pollinations answered 503, then the image.

    A 5xx mid-recovery must not abort the request — that is exactly the case
    that used to surface as an error to the user.
    """
    client, sleeps = _wire(
        monkeypatch, [_limited(5), _Resp(503, text="hiccup"), _image()]
    )

    # Bypass tenacity's own backoff so this test measures OUR retry logic.
    async def _raw_fetch(c, url):
        r = await c.get(url, follow_redirects=True)
        if r.status_code >= 500:
            import httpx

            raise httpx.HTTPStatusError("server error", request=r.request, response=r)
        return r

    import services.imagegen_service as mod

    monkeypatch.setattr(mod, "_fetch_pollinations", _raw_fetch)

    out = await ImageGenService()._pollinations("a volcano", 512, 512, "flux")

    assert out is not None and out.startswith("data:image/png;base64,")
    assert sleeps.t == [5.0 + ig._RATE_LIMIT_WAIT_MARGIN, ig._RATE_LIMIT_RECOVERY_WAIT]
    assert client.gets == 3


async def test_5xx_on_the_first_attempt_fails_fast(monkeypatch):
    """A dead service must not be retried for a minute — fail, don't stall."""
    _client, sleeps = _wire(monkeypatch, [_Resp(503, text="down")])

    import httpx

    async def _raw_fetch(c, url):
        r = await c.get(url, follow_redirects=True)
        if r.status_code >= 500:
            raise httpx.HTTPStatusError("server error", request=r.request, response=r)
        return r

    import services.imagegen_service as mod

    monkeypatch.setattr(mod, "_fetch_pollinations", _raw_fetch)

    result = await ImageGenService().generate("a volcano")

    assert "error" in result
    assert sleeps.t == []  # never entered the rate-limit recovery path
    assert "internet" in result["error"].lower()


async def test_ordinary_failure_keeps_the_network_message(monkeypatch):
    # 404 (not 5xx): no tenacity retry, just an ordinary failure.
    _wire(
        monkeypatch, [_Resp(404, headers={"content-type": "text/plain"}, text="nope")]
    )

    result = await ImageGenService().generate("a volcano")

    assert "error" in result
    assert "internet" in result["error"].lower()
    assert "45 seconds" not in result["error"]


async def test_successful_first_try_never_sleeps(monkeypatch):
    client, sleeps = _wire(monkeypatch, [_image()])

    result = await ImageGenService().generate("a volcano")

    assert result["source"] == "pollinations"
    assert sleeps.t == []
    assert client.gets == 1


@pytest.mark.parametrize("status", [402, 429])
def test_every_rate_limit_status_is_recognised(status):
    assert ig._rate_limit_wait(_limited(5, status=status)) == 5.0


async def test_a_repeat_402_escalates_the_wait(monkeypatch):
    """The hint proved optimistic live — a repeat 402 must take a longer wait,
    not another short probe."""
    client, sleeps = _wire(monkeypatch, [_limited(2), _limited(2), _image()])

    out = await ImageGenService()._pollinations("a volcano", 512, 512, "flux")

    assert out is not None and out.startswith("data:image/png;base64,")
    assert sleeps.t == [2.0 + ig._RATE_LIMIT_WAIT_MARGIN, ig._RATE_LIMIT_LATER_WAIT]
    assert client.gets == 3


# ── optional local FLUX.2 (mflux) fallback ───────────────────────────────────


async def test_local_mflux_can_be_selected_as_the_backend(monkeypatch):
    async def fake_mflux(self, prompt, negative, width, height):
        return "data:image/png;base64," + base64.b64encode(_PNG).decode()

    monkeypatch.setenv("IMAGE_GEN_BACKEND", "mflux")
    monkeypatch.delenv("IMAGE_LOCAL_FALLBACK", raising=False)
    monkeypatch.setattr(ImageGenService, "_mflux", fake_mflux)

    result = await ImageGenService().generate("a volcano")

    assert result["source"] == "mflux"
    assert result["image"].startswith("data:image/png;base64,")


async def test_local_mflux_is_a_fallback_when_pollinations_is_unreachable(monkeypatch):
    _wire(
        monkeypatch, [_Resp(404, headers={"content-type": "text/plain"}, text="nope")]
    )
    called = {"mflux": 0}

    async def fake_mflux(self, prompt, negative, width, height):
        called["mflux"] += 1
        return "data:image/png;base64," + base64.b64encode(_PNG).decode()

    monkeypatch.setenv("IMAGE_LOCAL_FALLBACK", "1")
    monkeypatch.delenv("IMAGE_GEN_BACKEND", raising=False)
    monkeypatch.setattr(ImageGenService, "_mflux", fake_mflux)

    result = await ImageGenService().generate("a volcano")

    assert result["source"] == "mflux"
    assert called["mflux"] == 1


def test_local_model_is_not_ready_until_every_weight_shard_is_complete(
    tmp_path, monkeypatch
):
    bin_path = tmp_path / "mflux-generate-flux2"
    bin_path.write_text("#!/bin/sh\n")
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "a.safetensors").write_bytes(b"abc")

    monkeypatch.setattr(ig, "_MFLUX_BIN", str(bin_path))
    monkeypatch.setattr(ig, "_MFLUX_LOCAL_DIR", str(model_dir))
    monkeypatch.setattr(ig, "_MFLUX_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(ig, "_MFLUX_REQUIRED", {"a.safetensors": 3, "b.safetensors": 5})

    assert ImageGenService._mflux_ready() is False
    (model_dir / "b.safetensors").write_bytes(b"12345")
    assert ImageGenService._mflux_ready() is True


async def test_local_flux_unloads_every_resident_generation_model(monkeypatch):
    unloaded = []

    class FakeOllama:
        async def running_models(self):
            return ["qwen3.5:9b", "nemotron-3-nano:4b", "qwen3-embedding:0.6b"]

        async def unload_model(self, model):
            unloaded.append(model)

    monkeypatch.setattr(orch, "ollama", FakeOllama())
    await ImageGenService._unload_text_models()

    assert unloaded == ["qwen3.5:9b", "nemotron-3-nano:4b"]
    assert "qwen3-embedding:0.6b" not in unloaded


async def test_rate_limits_do_not_trigger_the_slow_local_fallback(monkeypatch):
    client, _ = _wire(monkeypatch, [_limited(40), _limited(40)])
    called = {"mflux": 0}

    async def fake_mflux(self, prompt, negative, width, height):
        called["mflux"] += 1
        return "data:image/png;base64," + base64.b64encode(_PNG).decode()

    monkeypatch.setenv("IMAGE_LOCAL_FALLBACK", "1")
    monkeypatch.delenv("IMAGE_GEN_BACKEND", raising=False)
    monkeypatch.setattr(ImageGenService, "_mflux", fake_mflux)

    result = await ImageGenService().generate("a volcano")

    assert "error" in result
    assert called["mflux"] == 0
    assert client.posts == 1  # SD was still tried, as before


# ── Prompt shaping: combined asks keep a clean image subject ────────────────


def test_shape_request_strips_other_deliverable_conjunction():
    # "generate an image and flashcards" used to become "and flashcards".
    p, _, _ = ig.shape_request("generate an image and flashcards")
    assert "and flashcards" not in p
    assert "flashcards" in p


def test_shape_request_keeps_leading_article_subject():
    p, _, _ = ig.shape_request("generate an image of a volcano")
    assert "a volcano" in p
    assert "generate an image of" not in p


def test_shape_request_flashcard_image_subject():
    p, _, _ = ig.shape_request("create a flashcard image of the heart")
    assert "flashcard image of the heart" in p
