"""Conversation title commands are part of the chat workflow.

The sidebar exposes rename, and the API must validate ownership/existence,
trim the title, and reject an empty value without touching chat history.
"""

from fastapi.testclient import TestClient

from main import app
from services import memory_service

client = TestClient(app)


def _seed(conversation_id: str):
    conversations = memory_service._load_json(memory_service.CONVERSATIONS_FILE, {})
    conversations[conversation_id] = [
        {
            "user": "Explain photosynthesis",
            "ai": "Plants use sunlight, water and carbon dioxide.",
            "timestamp": "2026-12-15T00:00:00+00:00",
        }
    ]
    memory_service._save_json(memory_service.CONVERSATIONS_FILE, conversations)


def test_conversation_title_can_be_renamed_and_read():
    cid = "title-test-1"
    _seed(cid)

    response = client.put(
        f"/api/chat/conversations/{cid}/title", json={"title": "  Biology revision  "}
    )

    assert response.status_code == 200
    assert response.json() == {"id": cid, "title": "Biology revision"}
    assert client.get(f"/api/chat/conversations/{cid}/title").json()["title"] == (
        "Biology revision"
    )


def test_conversation_title_rejects_empty_and_unknown_ids():
    cid = "title-test-2"
    _seed(cid)

    empty = client.put(f"/api/chat/conversations/{cid}/title", json={"title": "   "})
    assert empty.status_code == 400

    missing = client.put(
        "/api/chat/conversations/no-such-conversation/title",
        json={"title": "Nope"},
    )
    assert missing.status_code == 404


def test_conversation_title_is_capped_at_sixty_characters():
    cid = "title-test-3"
    _seed(cid)

    response = client.put(
        f"/api/chat/conversations/{cid}/title", json={"title": "x" * 80}
    )

    assert response.status_code == 200
    assert len(response.json()["title"]) == 60


def test_conversation_search_finds_matching_turn():
    cid = "title-test-search"
    conversations = memory_service._load_json(memory_service.CONVERSATIONS_FILE, {})
    conversations[cid] = [
        {
            "user": "Explain the unique-search-term process",
            "ai": "The unique-search-term process converts light into energy.",
            "timestamp": "2026-12-15T00:00:00+00:00",
        }
    ]
    memory_service._save_json(memory_service.CONVERSATIONS_FILE, conversations)

    response = client.get("/api/chat/search?q=unique-search-term")

    assert response.status_code == 200
    results = response.json()
    assert any(item["id"] == cid for item in results)
