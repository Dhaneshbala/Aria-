"""Read-only access to ARIA's local configuration.

The CLI deliberately does not import backend modules: it must work from any
directory (and against a backend running in another directory) with only the
``backend`` folder on ``PYTHONPATH``. Configuration is therefore read straight
from ``~/.aria_data/config.json`` (or ``$ARIA_DATA_DIR/config.json``), with
safe fallbacks if the file is missing, unreadable or corrupt.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "model": "qwen3.5:4b",
    "hard_model": "qwen3.5:9b",
    "embedding_model": "qwen3-embedding:0.6b",
}
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
CONFIG_FILENAME = "config.json"


@dataclass(frozen=True)
class ConfigState:
    """Result of a tolerant config read.

    ``loaded`` is true only when a JSON object was parsed from disk. ``error``
    describes a corrupt/unreadable file (a missing file is not an error — that
    is a normal first run). ``data`` always contains something safe to read.
    """

    path: Path
    data: dict[str, Any] = field(default_factory=dict)
    loaded: bool = False
    error: str | None = None


def data_dir() -> Path:
    """ARIA's data directory, honouring ``ARIA_DATA_DIR``."""
    override = os.environ.get("ARIA_DATA_DIR")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".aria_data"


def config_path() -> Path:
    return data_dir() / CONFIG_FILENAME


def load_config(path: Path | None = None) -> ConfigState:
    """Load ``config.json`` without ever raising."""
    target = Path(path).expanduser() if path is not None else config_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ConfigState(target, {}, loaded=False)
    except OSError as exc:
        return ConfigState(target, {}, loaded=False, error=f"cannot read file: {exc}")

    try:
        payload = json.loads(raw)
    except ValueError as exc:
        return ConfigState(target, {}, loaded=False, error=f"invalid JSON: {exc}")

    if not isinstance(payload, dict):
        return ConfigState(
            target,
            {},
            loaded=False,
            error=f"expected a JSON object, got {type(payload).__name__}",
        )
    return ConfigState(target, payload, loaded=True)


def _string_setting(config: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = config.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def configured_models(config: dict[str, Any] | None = None) -> list[tuple[str, str]]:
    """Return ``(role, model)`` pairs the doctor should verify.

    Missing values fall back to the same defaults the backend ships with, so a
    first-run machine still gets a meaningful diagnosis.
    """
    data = config or {}
    main = _string_setting(data, "model", "reasoning_model")
    hard = _string_setting(data, "hard_model")
    embedding = _string_setting(data, "embedding_model")
    return [
        ("main", main or DEFAULT_CONFIG["model"]),
        ("hard", hard or DEFAULT_CONFIG["hard_model"]),
        ("embedding", embedding or DEFAULT_CONFIG["embedding_model"]),
    ]


def ollama_url(
    config: dict[str, Any] | None = None, override: str | None = None
) -> str:
    """Resolve Ollama's base URL: flag > env > config > default."""
    candidate = (
        (override or "").strip()
        or os.environ.get("OLLAMA_URL", "").strip()
        or _string_setting(config or {}, "ollama_url")
        or DEFAULT_OLLAMA_URL
    )
    return candidate.rstrip("/")
