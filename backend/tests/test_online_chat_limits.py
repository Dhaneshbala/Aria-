"""Chat endpoint integration for online quota enforcement (no model calls)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from main import app
from routers import chat as chat_router


@pytest.fixture
def fake_orchestrate(monkeypatch):
    async def fake(**kwargs):
        yield 'data: {"type": "token", "content": "hello"}\n\n'
        yield 'data: {"type": "done"}\n\n'

    monkeypatch.setattr(chat_router, "orchestrate", fake)
    return fake


@pytest.fixture(autouse=True)
def _quota_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ARIA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("ARIA_CHAT_HOURLY_QUOTA", raising=False)
    monkeypatch.delenv("ARIA_CHAT_DAILY_QUOTA", raising=False)
    monkeypatch.delenv("ARIA_ONLINE_MAX_CONCURRENT", raising=False)


def test_chat_quota_returns_429_with_retry_after(fake_orchestrate, monkeypatch):
    monkeypatch.setenv("ARIA_CHAT_DAILY_QUOTA", "1")
    client = TestClient(app)
    body = {"message": "hello", "mode": "fast"}

    first = client.post("/api/chat", data=body)
    assert first.status_code == 200
    assert "hello" in first.text

    second = client.post("/api/chat", data=body)
    assert second.status_code == 429
    assert int(second.headers["Retry-After"]) >= 1
    assert "Daily chat limit" in second.json()["detail"]


def test_local_chat_is_unlimited_without_quota_env(fake_orchestrate):
    client = TestClient(app)
    body = {"message": "hello", "mode": "fast"}
    for _ in range(2):
        response = client.post("/api/chat", data=body)
        assert response.status_code == 200
