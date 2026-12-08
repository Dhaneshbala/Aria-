"""ARIA must use the models that are actually installed on this machine.

Regression: dozens of call sites read ``MODELS`` directly (bypassing
``get_config()``), so while it sat on a placeholder name every one of them
called a model that does not exist and Ollama answered 404 — that is what
broke /api/study/quiz and the e2e suite. MODELS now resolves from the saved
config, with env vars still winning for CI/Docker.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

#: env vars that override the model on purpose — stripped for these tests
MODEL_ENV = (
    "ARIA_MAIN_MODEL",
    "ARIA_EMBED_MODEL",
    "MODELS_MAIN",
    "REASONING_MODEL",
    "MODELS_EMBEDDING",
    "EMBEDDING_MODEL",
)


def _run(code: str, data_dir: Path, extra_env: dict | None = None) -> str:
    """Run a snippet in a clean interpreter pointed at ``data_dir``."""
    env = {k: v for k, v in os.environ.items() if k not in MODEL_ENV}
    env["ARIA_DATA_DIR"] = str(data_dir)
    env.update(extra_env or {})
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(BACKEND),
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


_READ_MODELS = (
    "from models.database import MODELS; print(MODELS['main'], MODELS['embedding'])"
)
_READ_CONFIG = (
    "from models.database import get_config; c = get_config(); "
    "print(c['model'], c['embedding_model'])"
)


def test_modes_default_to_models_that_exist_locally(tmp_path):
    """Fresh install (no config.json) → the defaults must be pullable names."""
    out = _run(_READ_MODELS, tmp_path)
    assert out == "qwen3.5:4b qwen3-embedding:0.6b"


def test_modes_follow_the_saved_config(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"model": "custom-model:1b", "embedding_model": "custom-embed:1b"})
    )
    assert _run(_READ_MODELS, tmp_path) == "custom-model:1b custom-embed:1b"
    # get_config() must agree with MODELS — no split brain between the two
    assert _run(_READ_CONFIG, tmp_path) == "custom-model:1b custom-embed:1b"


def test_env_overrides_still_win_over_the_saved_config(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"model": "custom-model:1b", "embedding_model": "custom-embed:1b"})
    )
    out = _run(
        _READ_MODELS,
        tmp_path,
        {"ARIA_MAIN_MODEL": "env-model:2b", "ARIA_EMBED_MODEL": "env-embed:2b"},
    )
    assert out == "env-model:2b env-embed:2b"


def test_blank_config_values_do_not_wipe_the_default(tmp_path):
    (tmp_path / "config.json").write_text(
        json.dumps({"model": "", "embedding_model": "   "})
    )
    assert _run(_READ_MODELS, tmp_path) == "qwen3.5:4b qwen3-embedding:0.6b"


# ── ChromaDB's embedding-function protocol ──────────────────────────────────
# Without name()/get_config()/build_from_config() get_or_create_collection()
# raised AttributeError, _init_chroma() swallowed it and memory silently
# switched itself off while every chat kept working.


def test_embedding_function_satisfies_chromas_protocol():
    from services.memory_service import _NomicEmbeddingFunction

    ef = _NomicEmbeddingFunction()
    # Must match the name already persisted in ~/.aria_data/chromadb, or chroma
    # refuses the collection as a conflicting embedding function.
    assert ef.name() == "aria-mxbai-ollama"
    assert isinstance(ef.get_config(), dict)
    rebuilt = _NomicEmbeddingFunction.build_from_config(ef.get_config())
    assert isinstance(rebuilt, _NomicEmbeddingFunction)


def test_memory_service_initialises_chromadb():
    from services.memory_service import MemoryService

    # conftest points ARIA_DATA_DIR at a temp dir → fresh collections, so this
    # exercises the exact create path that used to fail.
    assert MemoryService()._chroma_available is True
