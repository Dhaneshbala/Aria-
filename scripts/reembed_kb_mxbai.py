#!/usr/bin/env python3
"""One-shot migration: re-embed all populated KB collections with mxbai-embed-large.

The user KB collections were built with nomic-embed-text (768-dim). The setup now
standardizes on mxbai-embed-large (1024-dim), so vectors must be rebuilt.

Safe to run twice (skips collections already at 1024-dim).
Run with the backend STOPPED.
"""

import json
import sys
import urllib.request

import chromadb

CHROMA_PATH = "/Users/Dhanesh/.aria_data/users/dhanesh/knowledge_base/chroma"
OLLAMA_URL = "http://127.0.0.1:11434/api/embed"
EMBED_MODEL = "mxbai-embed-large"
BATCH = 32


def embed(texts):
    req = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps({"model": EMBED_MODEL, "input": texts}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        data = json.loads(r.read())
    return data["embeddings"]


def dim_of(collection):
    for d in (768, 1024):
        try:
            collection.query(query_embeddings=[[0.0] * d], n_results=1)
            return d
        except Exception:
            pass
    return None


def main():
    import warnings

    warnings.filterwarnings("ignore")
    client = chromadb.PersistentClient(path=CHROMA_PATH)
    total_migrated = 0

    for col in client.list_collections():
        name = getattr(col, "name", col)
        c = client.get_collection(name)
        n = c.count()
        if n == 0:
            print(f"  - {name}: empty, skipped")
            continue
        d = dim_of(c)
        if d == 1024:
            print(f"  - {name}: already 1024-dim ({n} items), skipped")
            continue

        got = c.get(include=["documents", "metadatas"])
        ids = got["ids"]
        docs = got["documents"]
        metas = got["metadatas"]
        meta_level = c.metadata  # preserve collection-level metadata if any

        vecs = []
        for i in range(0, len(docs), BATCH):
            chunk = docs[i : i + BATCH]
            vecs.extend(embed(chunk))

        client.delete_collection(name)
        new_c = client.create_collection(name=name, metadata=meta_level)
        new_c.add(ids=ids, documents=docs, metadatas=metas, embeddings=vecs)

        new_dim = dim_of(new_c)
        assert new_dim == 1024, f"{name}: expected 1024 after rebuild, got {new_dim}"
        total_migrated += n
        print(f"  - {name}: re-embedded {n} items -> 1024-dim OK")

    print(f"Done. Migrated {total_migrated} items total.")


if __name__ == "__main__":
    sys.exit(main())
