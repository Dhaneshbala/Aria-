"""Task-based model routing tests for the 16 GB local setup."""

from services import study_service


def test_study_model_for_task_uses_4b_normally_and_9b_for_hard(monkeypatch):
    monkeypatch.setattr(study_service, "_default_model", lambda: "qwen3.5:4b")
    monkeypatch.setattr(study_service, "_hard_model", lambda: "qwen3.5:9b")

    assert study_service.model_for_task("easy") == "qwen3.5:4b"
    assert study_service.model_for_task("medium") == "qwen3.5:4b"
    assert study_service.model_for_task(None) == "qwen3.5:4b"
    assert study_service.model_for_task("medium", task="quiz") == "qwen3.5:9b"
    assert study_service.model_for_task("hard") == "qwen3.5:9b"
    assert study_service.model_for_task("exam") == "qwen3.5:9b"
    assert study_service.model_for_task("olympiad") == "qwen3.5:9b"
    assert study_service.model_for_task("easy", hard=True) == "qwen3.5:9b"


def test_study_model_for_task_falls_back_to_normal(monkeypatch):
    monkeypatch.setattr(study_service, "_default_model", lambda: "qwen3.5:4b")
    monkeypatch.setattr(study_service, "_hard_model", lambda: "qwen3.5:4b")

    assert study_service.model_for_task("exam") == "qwen3.5:4b"
