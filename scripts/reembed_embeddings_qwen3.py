#!/usr/bin/env python3
"""Re-embed persisted Chroma vectors with the currently configured model.

Run this after changing ``embedding_model`` (Admin → AI Models, config.json or
ARIA_EMBED_MODEL). Chroma keeps the old vectors as-is when the embedding
function changes; queries then use the new model against old geometry and
retrieval silently gets worse. This script rewrites every stored vector.

Covers:
  * memory        ~/.aria_data/chromadb            (aria_memory, aria_global_memory)
  * knowledge base ~/.aria_data/knowledge_base/chroma
                   ~/.aria_data/users/*/knowledge_base/chroma

Usage:
    .venv/bin/python scripts/reembed_embeddings_qwen3.py          # dry run
    .venv/bin/python scripts/reembed_embeddings_qwen3.py --yes    # migrate

The script backs up each store to ~/.aria_data/backups/ before writing.
Safe to run twice: vectors are simply recomputed with the current model.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import httpx  # noqa: E402

BATCH = 32


def _model_and_url() -> tuple[str, str]:
    try:
        from models.database import MODELS, OLLAMA_URL

        return MODELS["embedding"], OLLAMA_URL.rstrip("/").split("/api")[0]
    except Exception:
        import os

        data = Path(os.environ.get("ARIA_DATA_DIR", Path.home() / ".aria_data"))
        model = os.environ.get("ARIA_EMBED_MODEL", "qwen3-embedding:0.6b")
        try:
            cfg = json.loads((data / "config.json").read_text())
            model = cfg.get("embedding_model") or model
        except Exception:
            pass
        return model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


MODEL, OLLAMA_URL = _model_and_url()


def embed(texts: list[str]) -> list[list[float]]:
    r = httpx.post(
        f"{OLLAMA_URL}/api/embed",
        json={"model": MODEL, "input": texts},
        timeout=120,
    )
    r.raise_for_status()
    data = r.json()
    vectors = data.get("embeddings") or []
    if len(vectors) != len(texts):
        raise RuntimeError(f"expected {len(texts)} vectors, got {len(vectors)}")
    return vectors


def chroma_paths() -> list[Path]:
    data = Path.home() / ".aria_data"
    try:
        from models.database import DATA_DIR

        data = Path(DATA_DIR)
    except Exception:
        pass
    paths = [data / "chromadb", data / "knowledge_base" / "chroma"]
    paths += sorted((data / "users").glob("*/knowledge_base/chroma"))
    return [p for p in paths if p.exists()]


def backup(path: Path, root: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = root / "backups" / f"{path.parent.name}-{path.name}-{stamp}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(path, dest)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="actually write vectors")
    args = ap.parse_args()

    try:
        import chromadb
    except Exception as e:
        print(f"chromadb is not installed: {e}")
        return 1

    print(f"Embedding model: {MODEL} at {OLLAMA_URL}")
    dim = len(embed(["dimension probe"])[0])
    print(f"Vector dimension: {dim}")

    total = 0
    for path in chroma_paths():
        print(f"\n=== {path}")
        client = chromadb.PersistentClient(path=str(path))
        work = []
        for entry in client.list_collections():
            name = getattr(entry, "name", entry)
            collection = client.get_collection(name)
            count = collection.count()
            if not count:
                print(f"  - {name}: empty, skipped")
                continue
            data = collection.get(include=["documents"])
            ids = data.get("ids") or []
            docs = data.get("documents") or []
            pairs = [(i, d) for i, d in zip(ids, docs) if d]
            print(f"  - {name}: {len(pairs)} documents")
            work.append((name, collection, pairs))

        if not work or not args.yes:
            continue

        backup_path = backup(path, Path.home() / ".aria_data")
        print(f"  backup: {backup_path}")

        for name, collection, pairs in work:
            for start in range(0, len(pairs), BATCH):
                chunk = pairs[start : start + BATCH]
                vectors = embed([d for _, d in chunk])
                collection.update(
                    ids=[i for i, _ in chunk],
                    embeddings=vectors,
                )
            total += len(pairs)
            probe = embed(["scholarship test"])
            result = collection.query(query_embeddings=probe, n_results=1)
            got = (result.get("ids") or [[]])[0]
            print(f"    {name}: re-embedded -> query ok ({len(got)} hit)")

    if args.yes:
        print(f"\nDone. Re-embedded {total} vectors with {MODEL}.")
    else:
        print("\nDry run — pass --yes to rewrite vectors.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
