"""Knowledge-base answers should remain useful when generation fails.

The retrieved document already contains the answer. Returning the source
excerpt is a safer fallback than a stream containing only an AI error.
"""

import httpx
from fastapi.testclient import TestClient

from main import app
from routers import kb as kb_router

client = TestClient(app)


def test_extractive_answer_keeps_grounded_source_text():
    answer = kb_router._extractive_kb_answer(
        "What does photosynthesis produce?",
        [
            {
                "text": (
                    "Photosynthesis uses sunlight, water and carbon dioxide to "
                    "make glucose and oxygen."
                ),
                "metadata": {"source": "photosynthesis.txt"},
                "collection": "science",
            }
        ],
    )

    assert "glucose" in answer
    assert "oxygen" in answer
    assert "photosynthesis.txt" in answer
    assert "AI summarisation is unavailable" in answer


def test_kb_ask_streams_extractive_fallback_on_timeout(monkeypatch):
    class FakeKnowledgeBase:
        async def search(self, *args, **kwargs):
            return [
                {
                    "text": (
                        "Photosynthesis produces glucose and oxygen in the "
                        "chloroplasts."
                    ),
                    "metadata": {"source": "photosynthesis.txt"},
                    "collection": "science",
                }
            ]

    async def stalled_stream(*args, **kwargs):
        raise httpx.ReadTimeout("model did not answer", request=None)
        yield  # pragma: no cover - keeps this an async generator

    monkeypatch.setattr(kb_router, "kb_svc", lambda: FakeKnowledgeBase())
    monkeypatch.setattr(kb_router.ollama, "stream", stalled_stream)

    response = client.post(
        "/api/kb/ask", data={"question": "What does photosynthesis produce?"}
    )

    assert response.status_code == 200
    assert "oxygen" in response.text.lower()
    assert "photosynthesis.txt" in response.text
    assert "[DONE]" in response.text
