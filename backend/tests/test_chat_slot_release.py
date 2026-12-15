"""The online generation slot is released after a chat stream ends."""

from fastapi.testclient import TestClient

import routers.chat as chat_router
from main import app
from services import online_quota as oq


def test_chat_stream_releases_generation_slot(monkeypatch):
    async def fake_orchestrate(**kwargs):
        yield 'data: {"type":"text","content":"hello"}\n\n'
        yield 'data: {"type":"done"}\n\n'

    monkeypatch.setattr(chat_router, "orchestrate", fake_orchestrate)
    monkeypatch.setenv("ARIA_ONLINE_MAX_CONCURRENT", "1")
    monkeypatch.setenv("ARIA_ONLINE_QUEUE_WAIT", "0")

    with TestClient(app) as client:
        response = client.post("/api/chat", data={"message": "hello"})

    assert response.status_code == 200
    assert '"type":"done"' in response.text
    assert oq.load_snapshot()["active_generations"] == 0
