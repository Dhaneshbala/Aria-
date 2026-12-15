"""Quiz streaming: questions arrive one-by-one as verified (no waiting for all).

Uses fakes for generation + verification — no model needed.
"""

import asyncio
import json

import pytest

from services import study_service
from services.study_service import StudyService

RAW = """Q1: 2+2?
A) 3
B) 4
C) 5
D) 6
Correct: B
Explanation: 2+2=4
Q2: Capital of France?
A) Paris
B) Rome
C) Madrid
D) Berlin
Correct: A
Explanation: Paris is the capital.
"""


@pytest.fixture
def svc(monkeypatch):
    s = StudyService()

    async def fake_complete(model, prompt, **kw):
        assert "SPECIFICALLY about" in prompt  # shared builder format
        return RAW

    async def fake_verify(self, q, topic, model):
        q = dict(q)
        q["verified"] = "majority_verified"
        return q

    monkeypatch.setattr("services.study_service.ollama.complete", fake_complete)
    monkeypatch.setattr(StudyService, "_verify_single_question", fake_verify)
    return s


async def test_stream_yields_each_question_with_progress(svc):
    events = []
    async for ev in svc.generate_quiz_stream("general", "easy", 2, model="m"):
        events.append(ev)
    kinds = [k for k, *_ in events]
    assert kinds[0] == "total"
    assert kinds.count("question") == 2
    assert ("progress", 2, 2) in [(k, *p) for k, *p in events if k == "progress"]
    qs = [p[0] for k, *p in events if k == "question"]
    assert all(q.get("verified") == "majority_verified" for q in qs)
    assert all(len(q.get("options", [])) >= 4 for q in qs)


async def test_stream_drops_self_correcting_question_and_tops_up(svc, monkeypatch):
    calls = 0

    async def fake_complete(model, prompt, **kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps(
                {
                    "questions": [
                        {
                            "question": "Grass has 600 kJ. How much energy reaches the fox after two transfers?",
                            "options": ["5", "25", "45", "6"],
                            "correct": "D",
                            "explanation": "Grass 600 kJ gives rabbits 60 kJ and foxes 6 kJ.",
                        },
                        {
                            "question": "Grass has 50 kJ. How much energy reaches the fox after two transfers?",
                            "options": ["5", "25", "45", "6"],
                            "correct": "D",
                            "explanation": (
                                "Wait, 10% of 50 is 0.5, so none of the options match. "
                                "Let's adjust the producer to 600 kJ so the fox gets 6 kJ."
                            ),
                        },
                    ]
                }
            )
        return json.dumps(
            {
                "questions": [
                    {
                        "question": "Grass has 800 kJ. How much energy reaches the fox after two transfers?",
                        "options": ["8", "80", "40", "20"],
                        "correct": "A",
                        "explanation": "Grass 800 kJ gives rabbits 80 kJ and foxes 8 kJ.",
                    }
                ]
            }
        )

    monkeypatch.setattr("services.study_service.ollama.complete", fake_complete)
    events = [
        ev
        async for ev in svc.generate_quiz_stream("food chains", "medium", 2, model="m")
    ]
    questions = [p[0] for k, *p in events if k == "question"]
    assert calls == 2
    assert len(questions) == 2
    assert all("Wait" not in q["explanation"] for q in questions)


async def test_stream_empty_generation_yields_error(svc, monkeypatch):
    async def blank(model, prompt, **kw):
        return "no questions here, just prose"

    monkeypatch.setattr("services.study_service.ollama.complete", blank)
    events = [ev async for ev in svc.generate_quiz_stream("x", "easy", 2, model="m")]
    assert events and events[0][0] == "error"


async def test_slow_hard_model_gets_a_realistic_generation_timeout(monkeypatch):
    """A cold 9B quiz can take >80s on a 16 GB Mac.

    The old 50s wait cancelled the first request after its structured-output
    retry, which made a healthy local model look broken. Exercise the actual
    wait_for value without loading a model.
    """

    async def fake_complete(model, prompt, **kw):
        return json.dumps(
            {
                "questions": [
                    {
                        "question": "Which gas do plants absorb during photosynthesis?",
                        "options": [
                            "Oxygen",
                            "Carbon dioxide",
                            "Nitrogen",
                            "Hydrogen",
                        ],
                        "correct": "B",
                        "explanation": "Plants take in carbon dioxide and release oxygen.",
                    }
                ]
            }
        )

    async def no_model_load(model):
        return None

    observed: list[float] = []
    real_wait_for = asyncio.wait_for

    async def capture_wait_for(awaitable, timeout):
        observed.append(float(timeout))
        return await real_wait_for(awaitable, timeout)

    monkeypatch.setattr(study_service.ollama, "complete", fake_complete)
    monkeypatch.setattr(study_service, "_ensure_generation_model", no_model_load)
    monkeypatch.setattr(study_service, "_default_model", lambda: "qwen3.5:4b")
    monkeypatch.setattr(study_service.asyncio, "wait_for", capture_wait_for)

    questions = await StudyService()._generate_clean_quiz(
        "Photosynthesis", "medium", 1, "qwen3.5:9b"
    )
    assert len(questions) == 1
    assert observed and observed[0] >= 120


async def test_shared_prompt_builder_matches_generate_quiz_format():
    p = StudyService._build_quiz_prompt("Fractions", "easy", 3)
    assert "SPECIFICALLY about: Fractions" in p
    assert '"questions"' in p
    assert '"correct":"A"' in p
    assert "Return ONLY a JSON object" in p


def test_quiz_stream_done_reports_requested_and_returned(monkeypatch):
    """The UI can tell the student when the model returned a short quiz."""
    from fastapi.testclient import TestClient

    import main
    import routers.study as study_router

    async def fake_stream(topic, level, count, model):
        yield ("total", 1)
        yield (
            "question",
            {
                "question": "What is 2 + 2?",
                "options": ["3", "4", "5", "6"],
                "correct": "B",
                "explanation": "2 + 2 = 4.",
            },
        )
        yield ("progress", 1, 1)

    monkeypatch.setattr(study_router.study_svc, "generate_quiz_stream", fake_stream)
    with TestClient(main.app) as client:
        response = client.post(
            "/api/study/quiz/stream",
            json={"topic": "arithmetic", "level": "easy", "count": 3},
        )
    assert response.status_code == 200
    done = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ][-1]
    assert done["type"] == "done"
    assert done["requested"] == 3
    assert done["returned"] == 1
