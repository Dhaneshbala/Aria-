"""Study notes must degrade without taking down the study page.

The local model can stall while a request is queued behind another generation.
A 500 after five minutes is worse than a clearly labelled scaffold that keeps
the student moving.
"""

import asyncio

import httpx

from services.study_service import StudyService


def test_notes_falls_back_to_scaffold_on_model_timeout(monkeypatch):
    async def timeout(*args, **kwargs):
        raise httpx.ReadTimeout("model did not answer", request=None)

    monkeypatch.setattr("services.study_service.ollama.complete", timeout)

    notes = asyncio.run(StudyService().generate_notes("Photosynthesis"))

    assert "Photosynthesis" in notes
    assert "AI notes are temporarily unavailable" in notes
    assert "Check your understanding" in notes


def test_notes_falls_back_when_model_returns_blank(monkeypatch):
    async def blank(*args, **kwargs):
        return "   "

    monkeypatch.setattr("services.study_service.ollama.complete", blank)

    notes = asyncio.run(StudyService().generate_notes("Fractions"))

    assert "Fractions" in notes
    assert "study scaffold" in notes


def test_notes_returns_model_output_when_available(monkeypatch):
    async def answer(*args, **kwargs):
        return "# Generated notes\n\nReal model output."

    monkeypatch.setattr("services.study_service.ollama.complete", answer)

    notes = asyncio.run(StudyService().generate_notes("Cells"))

    assert notes == "# Generated notes\n\nReal model output."
