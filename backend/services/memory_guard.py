"""Keep ARIA's resident Ollama models inside a user-set memory budget.

The Mac has 16 GB of unified memory; ARIA's default working budget is 8 GiB so
macOS, the browser and the rest of the app stay responsive. Ollama reports the
actual resident footprint (weights + KV cache) at ``/api/ps``; this guard
unloads the least-important non-active models when the total crosses the cap.

This is a model-footprint guard, not an OS-level cgroup. It never unloads the
model that is about to answer a request; if that one model alone exceeds the
budget, the guard logs it and leaves it to the caller to choose a smaller
context/model.
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)

DEFAULT_LIMIT_GIB = 8.0
_GIB = 1024**3


def limit_gib() -> float:
    raw = (os.environ.get("ARIA_MEMORY_LIMIT_GB") or "").strip()
    try:
        value = float(raw) if raw else DEFAULT_LIMIT_GIB
    except ValueError:
        value = DEFAULT_LIMIT_GIB
    return max(1.0, value)


def limit_bytes() -> int:
    return int(limit_gib() * _GIB)


def _model_size(model: dict) -> int:
    for key in ("size", "size_vram"):
        try:
            value = int(model.get(key) or 0)
        except (TypeError, ValueError):
            value = 0
        if value:
            return value
    return 0


async def enforce_memory_budget(
    active_model: str | None = None,
    *,
    limit_gb: float | None = None,
    ollama=None,
) -> dict:
    """Unload non-active residents until the Ollama footprint fits the cap.

    Returns a small report for health/diagnostics. Best-effort: an unavailable
    Ollama endpoint is not an error for the caller.
    """
    if ollama is None:
        from services.orchestrator import ollama as shared_ollama

        ollama = shared_ollama
    cap = int((limit_gb if limit_gb is not None else limit_gib()) * _GIB)
    try:
        models = await ollama.running_models_detail()
    except Exception as exc:
        logger.debug("Memory guard could not inspect Ollama residents: %s", exc)
        return {"limit_gb": cap / _GIB, "used_gb": None, "unloaded": []}

    used = sum(_model_size(m) for m in models)
    unloaded: list[str] = []
    if used > cap:
        active = (active_model or "").strip()
        # Prefer unloading text models over the embedding model, but the
        # embedding model is still expendable when a 9B answer needs the room.
        ordered = sorted(
            models,
            key=lambda m: (
                (m.get("name") or m.get("model") or "") == active,
                "embed" in (m.get("name") or m.get("model") or "").lower(),
                -_model_size(m),
            ),
        )
        for model in ordered:
            if used <= cap:
                break
            name = str(model.get("name") or model.get("model") or "")
            if not name or name == active:
                continue
            try:
                if await ollama.unload_model(name):
                    used -= _model_size(model)
                    unloaded.append(name)
            except Exception as exc:
                logger.debug("Memory guard could not unload %s: %s", name, exc)

    report = {
        "limit_gb": round(cap / _GIB, 2),
        "used_gb": round(used / _GIB, 2),
        "unloaded": unloaded,
    }
    if used > cap:
        logger.warning(
            "Memory budget still over cap after unload: %.2f GiB > %.2f GiB",
            used / _GIB,
            cap / _GIB,
        )
    return report
