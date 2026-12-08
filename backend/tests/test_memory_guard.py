"""8 GiB model-footprint guard: unload non-active models, never the answerer."""

from __future__ import annotations

import pytest

from services.memory_guard import DEFAULT_LIMIT_GIB, enforce_memory_budget, limit_gib


class FakeOllama:
    def __init__(self, models):
        self.models = [dict(m) for m in models]
        self.unloaded = []

    async def running_models_detail(self):
        return [dict(m) for m in self.models]

    async def unload_model(self, name):
        self.unloaded.append(name)
        self.models = [
            m for m in self.models if (m.get("name") or m.get("model")) != name
        ]
        return True


def _model(name, gib):
    return {"name": name, "size": int(gib * 1024**3)}


def test_limit_defaults_to_eight_gib_and_accepts_env(monkeypatch):
    monkeypatch.delenv("ARIA_MEMORY_LIMIT_GB", raising=False)
    assert limit_gib() == DEFAULT_LIMIT_GIB == 8.0
    monkeypatch.setenv("ARIA_MEMORY_LIMIT_GB", "6.5")
    assert limit_gib() == 6.5
    monkeypatch.setenv("ARIA_MEMORY_LIMIT_GB", "not-a-number")
    assert limit_gib() == 8.0


async def test_guard_keeps_the_active_model_and_unloads_others():
    fake = FakeOllama(
        [
            _model("qwen3.5:9b", 7.7),
            _model("qwen3.5:4b", 4.1),
            _model("qwen3-embedding:0.6b", 1.0),
        ]
    )
    report = await enforce_memory_budget("qwen3.5:9b", limit_gb=8.0, ollama=fake)

    assert "qwen3.5:9b" not in fake.unloaded
    assert "qwen3.5:4b" in fake.unloaded
    assert "qwen3-embedding:0.6b" in fake.unloaded
    assert report["used_gb"] <= 8.0
    assert report["limit_gb"] == 8.0


async def test_guard_does_not_unload_when_already_under_budget():
    fake = FakeOllama([_model("qwen3.5:4b", 4.1), _model("qwen3-embedding:0.6b", 1.0)])
    report = await enforce_memory_budget("qwen3.5:4b", limit_gb=8.0, ollama=fake)
    assert fake.unloaded == []
    assert report["used_gb"] == pytest.approx(5.1, abs=0.05)


async def test_guard_never_kills_the_only_active_model_over_budget():
    fake = FakeOllama([_model("qwen3.5:9b", 9.5)])
    report = await enforce_memory_budget("qwen3.5:9b", limit_gb=8.0, ollama=fake)
    assert fake.unloaded == []
    assert report["used_gb"] == pytest.approx(9.5, abs=0.05)
