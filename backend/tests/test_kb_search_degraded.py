"""When query embeddings are unavailable, KB search falls back to keywords."""

import asyncio

from services import ollama_service
from services.knowledge_base_service import KnowledgeBaseService


class _Collection:
    def count(self):
        return 1

    def get(self, **kwargs):
        assert kwargs["where_document"] == {"$contains": "unique-term"}
        return {
            "documents": [["Class notes with the unique-term inside."]],
            "metadatas": [[{"source": "notes.pdf"}]],
        }


def test_keyword_search_marks_results_degraded(monkeypatch):
    svc = object.__new__(KnowledgeBaseService)
    monkeypatch.setattr(svc, "get_collection", lambda name: _Collection())

    results = svc._keyword_search("unique-term", ["user_docs"], 5, None)

    assert len(results) == 1
    assert results[0]["degraded"] is True
    assert results[0]["metadata"]["source"] == "notes.pdf"


def test_search_falls_back_when_embedding_times_out(monkeypatch):
    svc = object.__new__(KnowledgeBaseService)
    monkeypatch.setattr(svc, "get_collection", lambda name: _Collection())

    async def no_embedding(self, model, text):
        raise TimeoutError("cold embedding model")

    monkeypatch.setattr(ollama_service.OllamaService, "embed", no_embedding)

    results = asyncio.run(
        svc.search("unique-term", collections=["user_docs"], n_results=3)
    )
    assert results and results[0]["degraded"] is True
