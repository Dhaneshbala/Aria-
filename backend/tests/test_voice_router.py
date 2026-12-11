"""Regression tests for /api/voice/* — no whisper, no TTS audio generated.

Covers: transcription shapes (dict + legacy str results), size/empty guards,
language list shape, synthesis guards and audio transport.
"""

import asyncio
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.voice_service import VoiceService, _audio_suffix, sanitize_for_speech


def _client():
    from fastapi.testclient import TestClient

    import main

    return TestClient(main.app)


def _mock_transcribe(monkeypatch, result):
    async def _t(self, data, content_type="audio/webm", language=None):
        return result

    monkeypatch.setattr(VoiceService, "transcribe", _t)


def _mock_synthesize(monkeypatch, result):
    async def _s(self, text):
        return result

    monkeypatch.setattr(VoiceService, "synthesize", _s)


class TestLanguages:
    def test_languages_shape(self):
        r = _client().get("/api/voice/languages")
        assert r.status_code == 200
        langs = r.json()["languages"]
        assert len(langs) > 50  # whisper supports ~99
        codes = {item["code"] for item in langs}
        assert {"en", "zh", "ar", "hi", "es"} <= codes
        names = [item["name"] for item in langs]
        assert names == sorted(names)  # sorted by name per the router


class TestTranscribe:
    def test_dict_result_shape(self, monkeypatch):
        _mock_transcribe(
            monkeypatch,
            {
                "text": "hello there",
                "language": "en",
                "language_prob": 0.98,
                "model": "small",
            },
        )
        r = _client().post(
            "/api/voice/transcribe", files={"audio": ("a.webm", b"RIFFDATA")}
        )
        assert r.status_code == 200
        body = r.json()
        assert body["transcript"] == "hello there"
        assert body["language"] == "en"
        assert body["model"] == "small"
        assert body["language_prob"] == pytest.approx(0.98)

    def test_legacy_str_result(self, monkeypatch):
        _mock_transcribe(monkeypatch, "plain text result")
        r = _client().post(
            "/api/voice/transcribe", files={"audio": ("a.webm", b"RIFFDATA")}
        )
        assert r.status_code == 200
        assert r.json() == {"transcript": "plain text result"}

    def test_empty_audio_rejected(self):
        r = _client().post("/api/voice/transcribe", files={"audio": ("a.webm", b"")})
        assert r.status_code == 400
        assert "empty" in r.json()["detail"].lower()

    def test_oversize_audio_rejected(self):
        big = b"x" * (25 * 1024 * 1024 + 1)
        r = _client().post("/api/voice/transcribe", files={"audio": ("a.webm", big)})
        assert r.status_code == 413


class TestSynthesize:
    def test_audio_bytes_served(self, monkeypatch):
        _mock_synthesize(monkeypatch, b"AAC_PAYLOAD")
        r = _client().post("/api/voice/synthesize", json={"text": "Read me aloud."})
        assert r.status_code == 200
        assert r.headers["content-type"] == "audio/mp4"
        assert r.content == b"AAC_PAYLOAD"

    def test_not_available_message(self, monkeypatch):
        _mock_synthesize(monkeypatch, b"")
        r = _client().post("/api/voice/synthesize", json={"text": "hello"})
        assert r.status_code == 200
        assert "TTS not available" in r.json()["error"]

    def test_blank_text_rejected(self):
        r = _client().post("/api/voice/synthesize", json={"text": "   "})
        assert r.status_code == 400

    def test_oversize_text_rejected(self):
        r = _client().post(
            "/api/voice/synthesize",
            json={"text": "a" * (VoiceService.MAX_INPUT_CHARS + 1)},
        )
        assert r.status_code == 413
        assert f"max {VoiceService.MAX_INPUT_CHARS}" in r.json()["error"]


class TestSpeechSanitizer:
    def test_markdown_is_rendered_as_prose(self):
        raw = """## Photosynthesis

**Plants** use *sunlight* to make [sugar](https://example.com).

- Step 1: `CO2` and water
- Step 2: oxygen

```python
print('hidden')
```
"""
        spoken = sanitize_for_speech(raw)
        assert "#" not in spoken
        assert "*" not in spoken
        assert "`" not in spoken
        assert "https://" not in spoken
        assert "Plants use sunlight to make sugar." in spoken
        assert "Step 1: CO2 and water." in spoken
        assert "print" not in spoken
        assert "Code example shown on screen." in spoken

    def test_math_and_symbols_are_speakable(self):
        spoken = sanitize_for_speech(
            r"The area is $\pi r^2$, $x \ge 3$, and $\frac{1}{2}$ of 100%."
        )
        assert "pi r to the power of 2" in spoken
        assert "x greater than or equal to 3" in spoken
        assert "1 over 2" in spoken
        assert "100 percent" in spoken
        assert "$" not in spoken
        assert "\\" not in spoken

    def test_tables_and_emoji_are_spoken_cleanly(self):
        spoken = sanitize_for_speech(
            "| Stage | What happens |\n|---|---|\n| Sun | Heats water ☀️ |"
        )
        assert "Stage, What happens." in spoken
        assert "Sun, Heats water." in spoken
        assert "☀" not in spoken

    def test_inequalities_are_not_mistaken_for_html(self):
        spoken = sanitize_for_speech("<b>Bold</b>, x < 3 and y > 2.")
        assert "Bold" in spoken
        assert "x less than 3" in spoken
        assert "y greater than 2" in spoken
        assert "<" not in spoken
        assert ">" not in spoken

    def test_synthesize_sanitizes_and_trims_long_text(self, monkeypatch):
        svc = VoiceService()
        seen = {}

        def fake_tts(text):
            seen["text"] = text
            return b"AUDIO"

        monkeypatch.setattr(svc, "_tts_sync", fake_tts)
        raw = "**Hello** " + ("word " * 3000)
        assert asyncio.run(svc.synthesize(raw)) == b"AUDIO"
        assert "*" not in seen["text"]
        assert len(seen["text"]) <= VoiceService.MAX_SYNTH_CHARS
        assert seen["text"].endswith("The rest is on screen.")


def test_audio_suffix_matches_browser_container():
    assert _audio_suffix("audio/webm;codecs=opus") == ".webm"
    assert _audio_suffix("audio/mp4") == ".m4a"
    assert _audio_suffix("audio/ogg") == ".ogg"
    assert _audio_suffix("audio/wav") == ".wav"
    assert _audio_suffix(None) == ".webm"
