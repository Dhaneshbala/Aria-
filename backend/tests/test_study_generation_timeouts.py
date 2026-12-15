"""Bounded study generation: flashcards and summaries must not hang."""

import asyncio
import json

from services import study_service
from services.study_service import StudyService


async def _no_model_load(model):
    return None


def test_flashcard_topup_timeout_keeps_partial_cards(monkeypatch):
    calls = 0

    async def fake_complete(model, prompt, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps({"cards": [{"front": "What is 2 + 2?", "back": "4"}]})
        await asyncio.sleep(1)
        return "{}"

    monkeypatch.setattr(study_service.ollama, "complete", fake_complete)
    monkeypatch.setattr(study_service, "_ensure_generation_model", _no_model_load)
    monkeypatch.setattr(study_service, "_flashcards_timeout", lambda: 0.05)

    cards = asyncio.run(StudyService().generate_flashcards("arithmetic", 3))
    assert len(cards) == 1
    assert cards[0]["front"] == "What is 2 + 2?"
    assert calls == 2


def test_summary_timeout_returns_source_sentences(monkeypatch):
    async def stalled(model, prompt, **kw):
        await asyncio.sleep(1)
        return "should not arrive"

    monkeypatch.setattr(study_service.ollama, "complete", stalled)
    monkeypatch.setattr(study_service, "_summary_timeout", lambda: 0.05)

    text = "Plants use sunlight. They absorb carbon dioxide and release oxygen."
    summary = asyncio.run(StudyService().generate_summary(text))
    assert "AI summary is temporarily unavailable" in summary
    assert "Plants use sunlight." in summary
    assert "should not arrive" not in summary
