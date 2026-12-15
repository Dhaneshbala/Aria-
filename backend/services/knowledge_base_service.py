"""
Knowledge Base Service — ARIA's RAG-powered knowledge system.
─────────────────────────────────────────────────────────────
Stores documents in ChromaDB with nomic-embed-text embeddings.
Supports: PDF, DOCX, PPTX, XLSX, TXT, MD, HTML, CSV, JSON, images (OCR).
Collections: education_au, general, coding, research, math, science, history, geography, literature, productivity, user_docs.
"""

import asyncio
import hashlib
import json
import logging
import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import ClassVar

import chromadb
from chromadb.config import Settings

logger = logging.getLogger(__name__)

try:
    from models.database import DATA_DIR as _CENTRAL_DATA_DIR

    DATA_DIR = _CENTRAL_DATA_DIR
except Exception:
    DATA_DIR = Path(os.environ.get("ARIA_DATA_DIR", Path.home() / ".aria_data"))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
KB_DIR = DATA_DIR / "knowledge_base"
KB_DIR.mkdir(parents=True, exist_ok=True)
# Permanent originals — uploads arrive as temp files the router deletes after
# ingest, and rebuild_index needs the files to still exist on disk.
KB_FILES_DIR = KB_DIR / "files"
KB_FILES_DIR.mkdir(parents=True, exist_ok=True)

try:
    from models.database import MODELS

    EMBEDDING_MODEL = MODELS["embedding"]
except Exception:
    EMBEDDING_MODEL = "qwen3-embedding:0.6b"
CHUNK_SIZE = 800  # Phase 2 free win: larger chunks for science/history (was 600)
CHUNK_OVERLAP = 120  # was 100 — better context retention

COLLECTIONS = {
    "education_au": "Australian education — NSW syllabus, ACARA, textbooks",
    "general": "General knowledge — Wikipedia, encyclopedias",
    "coding": "Programming — official docs, MDN, frameworks",
    "research": "Academic — arXiv, PubMed, open-access papers",
    "math": "Mathematics — formulas, proofs, competition problems",
    "science": "Science — physics, chemistry, biology",
    "history": "History — events, timelines, civilisations",
    "geography": "Geography — maps, climate, countries",
    "literature": "Literature — books, analysis, literary devices",
    "productivity": "Productivity — study techniques, time management",
    "user_docs": "User-uploaded documents — personal study materials",
}


def _chunk_text(
    text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP
) -> list[str]:
    """Split text into overlapping chunks by character count (approx token count)."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if overlap >= chunk_size:
        overlap = chunk_size // 2  # overlap must leave forward progress
    chunks = []
    step = (chunk_size - overlap) * 4
    start = 0
    while start < len(text):
        end = start + chunk_size * 4  # ~4 chars per token
        chunk = text[start:end]
        if chunk.strip():
            chunks.append(chunk.strip())
        start += step
    return chunks


def _file_hash(filepath: str) -> str:
    """SHA-256 hash of file contents for deduplication."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for block in iter(lambda: f.read(8192), b""):
            h.update(block)
    return h.hexdigest()[:16]


def _detect_collection(filepath: str, text: str) -> str:
    """Auto-detect which collection a document belongs to based on content heuristics."""
    lower = text[:2000].lower()
    name = Path(filepath).name.lower()

    # Education (Australian)
    au_keywords = [
        "australia",
        "nsw",
        "nesa",
        "acara",
        "syllabus",
        "stage 4",
        "stage 5",
        "year 7",
        "year 8",
        "year 9",
        "year 10",
        "hsc",
        "australian curriculum",
    ]
    if any(k in lower for k in au_keywords) or "australia" in name:
        return "education_au"

    # Coding
    code_keywords = [
        "def ",
        "function ",
        "class ",
        "import ",
        "const ",
        "let ",
        "python",
        "javascript",
        "docker",
        "api",
        "return ",
        "async ",
        "await ",
        "console.log",
    ]
    code_exts = [
        ".py",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".java",
        ".cpp",
        ".rs",
        ".go",
        ".html",
        ".css",
    ]
    if any(k in lower for k in code_keywords) or any(
        name.endswith(e) for e in code_exts
    ):
        return "coding"

    # Research
    research_keywords = [
        "abstract",
        "methodology",
        "conclusion",
        "doi:",
        "arxiv",
        "references",
        "citation",
        "peer-reviewed",
        "hypothesis",
    ]
    if sum(1 for k in research_keywords if k in lower) >= 2:
        return "research"

    # Math
    math_keywords = [
        "equation",
        "theorem",
        "proof",
        "formula",
        "integral",
        "derivative",
        "matrix",
        "vector",
        "algebra",
        "geometry",
        "calculus",
        "probability",
    ]
    if sum(1 for k in math_keywords if k in lower) >= 2:
        return "math"

    # Science
    science_keywords = [
        "experiment",
        "hypothesis",
        "molecule",
        "cell",
        "atom",
        "physics",
        "chemistry",
        "biology",
        "organism",
        "reaction",
    ]
    if sum(1 for k in science_keywords if k in lower) >= 2:
        return "science"

    # History
    history_keywords = [
        "war",
        "revolution",
        "century",
        "empire",
        "civilisation",
        "dynasty",
        "treaty",
        "colonial",
        "ancient",
        "medieval",
    ]
    if sum(1 for k in history_keywords if k in lower) >= 2:
        return "history"

    # Geography
    geo_keywords = [
        "continent",
        "climate",
        "latitude",
        "longitude",
        "river",
        "mountain",
        "ocean",
        "country",
        "population",
        "ecosystem",
    ]
    if sum(1 for k in geo_keywords if k in lower) >= 2:
        return "geography"

    # Literature
    lit_keywords = [
        "novel",
        "poem",
        "author",
        "narrative",
        "metaphor",
        "character",
        "theme",
        "symbolism",
        "literary",
        "prose",
    ]
    if sum(1 for k in lit_keywords if k in lower) >= 2:
        return "literature"

    return "general"


def _kb_embed_timeout() -> float:
    """Bound query embedding so a cold/stalled model cannot freeze search."""
    try:
        value = float(os.environ.get("ARIA_KB_EMBED_TIMEOUT", "25"))
    except (TypeError, ValueError):
        value = 25.0
    return min(max(value, 5.0), 90.0)


class KnowledgeBaseService:
    """Core knowledge base with ChromaDB vector storage and Ollama embeddings.

    Stage 2: one instance per account partition. Local mode keeps the
    historic ``DATA_DIR/knowledge_base`` root (unchanged); accounts mode
    gives each account its own root under ``DATA_DIR/users/<username>/`` —
    own chroma store, own documents metadata, own persisted upload files,
    so no account can search, read or delete another's documents.
    """

    _instances: ClassVar[dict[str, "KnowledgeBaseService"]] = {}

    def __new__(cls):
        raise RuntimeError(
            "Use KnowledgeBaseService.for_current_user() — "
            "one instance per account partition"
        )

    @classmethod
    def for_current_user(cls) -> "KnowledgeBaseService":
        from services import scoping

        user = scoping.scoped_user()
        key = user or "__base__"
        inst = cls._instances.get(key)
        if inst is None:
            inst = object.__new__(cls)
            inst._init_instance(user)
            cls._instances[key] = inst
        return inst

    def _init_instance(self, user: str | None) -> None:
        from services import scoping

        self._user = user
        if user is None:
            self._root = KB_DIR  # local mode — historic path, unchanged
        else:
            self._root = scoping.store_dir("knowledge_base", user)
        self._files_dir = self._root / "files"
        self._files_dir.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(
            path=str(self._root / "chroma"),
            settings=Settings(anonymized_telemetry=False),
        )
        self._collections: dict[str, chromadb.Collection] = {}
        self._meta_path = self._root / "documents.json"
        self._documents: dict[str, dict] = self._load_meta()
        self._init_collections()

    def _init_collections(self):
        for name in COLLECTIONS:
            try:
                self._collections[name] = self._client.get_or_create_collection(
                    name=f"kb_{name}",
                    metadata={"hnsw:space": "cosine"},
                )
            except Exception as e:
                logger.warning("Failed to create collection %s: %s", name, e)

    def _load_meta(self) -> dict:
        if self._meta_path.exists():
            try:
                return json.loads(self._meta_path.read_text())
            except Exception:
                pass
        return {}

    def _save_meta(self):
        self._meta_path.write_text(json.dumps(self._documents, indent=2, default=str))

    def get_collection(self, name: str) -> chromadb.Collection:
        if name not in self._collections:
            self._collections[name] = self._client.get_or_create_collection(
                name=f"kb_{name}",
                metadata={"hnsw:space": "cosine"},
            )
        return self._collections[name]

    async def add_document(
        self,
        text: str,
        collection: str = "general",
        metadata: dict | None = None,
        embedding_model: str = EMBEDDING_MODEL,
    ) -> dict:
        """Add a raw text document to the knowledge base."""
        from services.ollama_service import OllamaService

        ollama = OllamaService()

        if not text.strip():
            return {"status": "error", "error": "Empty text"}

        # Chunk text
        chunks = _chunk_text(text)
        if not chunks:
            return {"status": "error", "error": "Text too short to chunk"}

        # Generate embeddings
        embeddings = await ollama.embed_batch(embedding_model, chunks)

        # Filter out failed embeddings
        valid = [(i, emb) for i, emb in enumerate(embeddings) if emb]
        if not valid:
            return {
                "status": "error",
                "error": f"Embedding generation failed — is {EMBEDDING_MODEL} installed?",
            }

        # Generate a hash for dedup
        content_hash = hashlib.md5(
            text[:500].encode(), usedforsecurity=False
        ).hexdigest()[:12]

        # Store in ChromaDB
        col = self.get_collection(collection)
        ids = [f"doc_{content_hash}_{i}" for i, _ in valid]
        docs = [chunks[i] for i, _ in valid]
        embs = [e for _, e in valid]
        metas = [
            {
                "source": metadata.get("source", "text_ingest")
                if metadata
                else "text_ingest",
                "chunk_index": i,
                "total_chunks": len(chunks),
                "collection": collection,
                "ingested_at": datetime.now().isoformat(),
                **(metadata or {}),
            }
            for i, _ in valid
        ]

        try:
            col.add(ids=ids, documents=docs, embeddings=embs, metadatas=metas)
        except Exception as e:
            return {"status": "error", "error": f"ChromaDB insert failed: {e}"}

        return {
            "status": "ok",
            "chunks_stored": len(valid),
            "total_chunks": len(chunks),
            "collection": collection,
        }

    async def ingest_file(
        self,
        filepath: str,
        collection: str | None = None,
        metadata: dict | None = None,
        embedding_model: str = EMBEDDING_MODEL,
        original_name: str | None = None,
    ) -> dict:
        """Ingest a file into the knowledge base. Returns ingestion stats.

        A permanent copy of the file is stored under this instance's
        files dir (keyed by content hash) so delete/rebuild flows keep
        working after the caller's temp file is gone. `original_name`
        preserves the human-facing title when re-ingesting a persisted copy.
        """
        from services.document_service import DocumentService
        from services.ollama_service import OllamaService

        doc_svc = DocumentService()
        ollama = OllamaService()

        original_suffix = Path(filepath).suffix.lower()
        filename = original_name or Path(filepath).name
        file_hash = _file_hash(filepath)

        # Dedup check
        if file_hash in self._documents:
            existing = self._documents[file_hash]
            return {"status": "duplicate", "document": existing["title"], "chunks": 0}

        # Persist a permanent copy. If the caller passed one of our own
        # persisted copies (rebuild path), re-use it as-is.
        persistent = self._files_dir / f"{file_hash}{original_suffix}"
        if Path(filepath) != persistent and not persistent.exists():
            try:
                shutil.copyfile(filepath, persistent)
            except Exception as e:
                logger.warning("Could not persist original for %s: %s", filename, e)
        filepath = str(persistent)

        # Extract text
        try:
            with open(filepath, "rb") as fh:  # noqa: ASYNC230 — small local read (<ms); to_thread adds complexity for no benefit
                file_bytes = fh.read()
            pages = await doc_svc.extract_pages(file_bytes, filename)
            full_text = "\n\n".join(p.get("text", "") for p in pages)
        except Exception as e:
            return {"status": "error", "error": f"Text extraction failed: {e}"}

        if not full_text.strip():
            return {"status": "error", "error": "No readable text found in document"}

        # Auto-detect collection
        if not collection:
            collection = _detect_collection(filepath, full_text)

        # Chunk text
        chunks = _chunk_text(full_text)
        if not chunks:
            return {"status": "error", "error": "Document too short to chunk"}

        # Generate embeddings
        logger.info("Embedding %d chunks of %s...", len(chunks), filename)
        embeddings = await ollama.embed_batch(embedding_model, chunks)

        # Filter out failed embeddings
        valid = [(i, emb) for i, emb in enumerate(embeddings) if emb]
        if not valid:
            return {
                "status": "error",
                "error": f"Embedding generation failed — is {EMBEDDING_MODEL} installed?",
            }

        # Store in ChromaDB
        col = self.get_collection(collection)
        ids = [f"{file_hash}_{i}" for i, _ in valid]
        docs = [chunks[i] for i, _ in valid]
        embs = [e for _, e in valid]
        metas = [
            {
                "source": filename,
                "file_hash": file_hash,
                "chunk_index": i,
                "total_chunks": len(chunks),
                "collection": collection,
                "ingested_at": datetime.now().isoformat(),
                **(metadata or {}),
            }
            for i, _ in valid
        ]

        try:
            col.add(ids=ids, documents=docs, embeddings=embs, metadatas=metas)
        except Exception as e:
            return {"status": "error", "error": f"ChromaDB insert failed: {e}"}

        # Save document metadata
        doc_info = {
            "title": filename,
            "file_hash": file_hash,
            "collection": collection,
            "chunks_stored": len(valid),
            "total_chunks": len(chunks),
            "file_size": os.path.getsize(filepath),
            "ingested_at": datetime.now().isoformat(),
            "file_path": filepath,
            **(metadata or {}),
        }
        self._documents[file_hash] = doc_info
        self._save_meta()

        return {
            "status": "ok",
            "document": filename,
            "collection": collection,
            "chunks_stored": len(valid),
            "total_chunks": len(chunks),
        }

    async def search(
        self,
        query: str,
        collections: list[str] | None = None,
        n_results: int = 5,
        embedding_model: str = EMBEDDING_MODEL,
        file_hashes: list[str] | None = None,
    ) -> list[dict]:
        """Semantic search across knowledge base collections.

        `file_hashes` scopes the search to specific notebooks (docs) — used
        when the student attaches one or more notebooks to the conversation.
        """
        from services.ollama_service import OllamaService

        if file_hashes:
            # Notebook-attached: search ALL collections but only the given docs.
            collections = list(COLLECTIONS.keys())
        elif not collections:
            collections = list(COLLECTIONS.keys())

        ollama = OllamaService()
        try:
            query_emb = await asyncio.wait_for(
                ollama.embed(embedding_model, query),
                timeout=_kb_embed_timeout(),
            )
        except (TimeoutError, OSError) as exc:
            logger.warning(
                "KB query embedding unavailable (%s); using keyword fallback", exc
            )
            return self._keyword_search(query, collections, n_results, file_hashes)
        if not query_emb:
            logger.warning("KB query embedding returned empty; using keyword fallback")
            return self._keyword_search(query, collections, n_results, file_hashes)

        all_results = []
        for col_name in collections:
            col = self.get_collection(col_name)
            try:
                count = col.count()
                if count == 0:
                    continue
                where = (
                    {"file_hash": {"$in": list(file_hashes)}} if file_hashes else None
                )
                results = col.query(
                    query_embeddings=[query_emb],
                    n_results=min(n_results, count),
                    include=["documents", "metadatas", "distances"],
                    where=where,
                )
                if results and results["documents"]:
                    for doc, meta, dist in zip(
                        results["documents"][0],
                        results["metadatas"][0],
                        results["distances"][0],
                    ):
                        all_results.append(
                            {
                                "text": doc,
                                "metadata": meta,
                                "distance": dist,
                                "score": 1 - dist,  # cosine distance -> similarity
                                "collection": col_name,
                            }
                        )
            except Exception as e:
                logger.warning("Search failed on collection %s: %s", col_name, e)

        # Deduplicate identical chunks stored in multiple collections
        # (e.g. same doc ingested to math + education_au). Keeps best score.
        seen_texts: dict[str, dict] = {}
        for r in all_results:
            key = (r.get("text") or "").strip()
            if not key:
                continue
            if key not in seen_texts or r["score"] > seen_texts[key]["score"]:
                seen_texts[key] = r
        all_results = list(seen_texts.values())
        # Sort by score descending
        all_results.sort(key=lambda x: x["score"], reverse=True)
        # Phase 3 free reranker — local cross-encoder if available
        try:
            from services.memory_service import _rerank_local

            texts = [r["text"] for r in all_results[:20]]
            ranked = _rerank_local(query, texts, top_k=n_results)
            # Reorder by reranked texts
            txt_to_res = {r["text"]: r for r in all_results}
            reranked_results = [txt_to_res[t] for t in ranked if t in txt_to_res]
            # Fill remaining if any
            for r in all_results:
                if r not in reranked_results and len(reranked_results) < n_results:
                    reranked_results.append(r)
            all_results = reranked_results[:n_results]
        except Exception:
            pass
        return all_results[:n_results]

    def _keyword_search(
        self,
        query: str,
        collections: list[str],
        n_results: int,
        file_hashes: list[str] | None,
    ) -> list[dict]:
        """Literal contains-search fallback when embeddings are unavailable.

        It is deliberately labelled degraded so the UI never presents keyword
        matches as semantic RAG results.
        """
        query = str(query or "").strip()
        if not query:
            return []
        rows: list[dict] = []
        for col_name in collections:
            try:
                col = self.get_collection(col_name)
                if col.count() == 0:
                    continue
                kwargs = {
                    "where_document": {"$contains": query},
                    "include": ["documents", "metadatas"],
                    "limit": max(1, int(n_results)),
                }
                if file_hashes:
                    kwargs["where"] = {"file_hash": {"$in": list(file_hashes)}}
                raw = col.get(**kwargs)
                docs = (raw or {}).get("documents") or []
                metas = (raw or {}).get("metadatas") or []
                # Chroma's query-shaped get returns [[...]]; older/local
                # shapes return flat lists. Normalise both.
                if docs and isinstance(docs[0], list):
                    docs = docs[0]
                if metas and isinstance(metas[0], list):
                    metas = metas[0]
                for idx, doc in enumerate(docs):
                    meta = metas[idx] if idx < len(metas) else {}
                    rows.append(
                        {
                            "text": doc,
                            "metadata": meta or {},
                            "distance": None,
                            "score": 0.0,
                            "collection": col_name,
                            "degraded": True,
                        }
                    )
            except Exception as e:
                logger.debug(
                    "Keyword fallback failed on collection %s: %s", col_name, e
                )
        # De-duplicate and preserve a deterministic order.
        seen: set[str] = set()
        deduped: list[dict] = []
        for row in rows:
            text = str(row.get("text") or "").strip()
            if not text or text in seen:
                continue
            seen.add(text)
            deduped.append(row)
        return deduped[: max(1, int(n_results))]

    def list_documents(self, collection: str | None = None) -> list[dict]:
        """List all ingested documents, optionally filtered by collection."""
        docs = list(self._documents.values())
        if collection:
            docs = [d for d in docs if d.get("collection") == collection]
        return sorted(docs, key=lambda d: d.get("ingested_at", ""), reverse=True)

    def delete_document(self, file_hash: str, delete_file: bool = True) -> bool:
        """Delete a document and its chunks from the knowledge base.

        `delete_file=False` removes the doc + vectors but keeps the persisted
        original on disk (used by rebuild_index, which re-ingests immediately).
        """
        if file_hash not in self._documents:
            return False

        doc = self._documents[file_hash]
        col_name = doc.get("collection", "general")
        col = self.get_collection(col_name)

        try:
            # Find and delete all chunks for this document
            results = col.get(where={"file_hash": file_hash})
            if results and results["ids"]:
                col.delete(ids=results["ids"])
        except Exception as e:
            logger.warning("Failed to delete chunks for %s: %s", file_hash, e)

        del self._documents[file_hash]
        self._save_meta()

        # Remove the persisted original only when it lives in our files dir
        # (never delete paths we didn't create).
        if delete_file:
            try:
                fp = Path(str(doc.get("file_path", "")))
                if fp and fp.parent == self._files_dir:
                    fp.unlink(missing_ok=True)
            except Exception as e:
                logger.debug("Could not remove persisted copy %s: %s", file_hash, e)

        return True

    def get_stats(self) -> dict:
        """Get knowledge base statistics."""
        stats = {
            "total_documents": len(self._documents),
            "collections": {},
        }
        for name, desc in COLLECTIONS.items():
            col = self.get_collection(name)
            count = col.count()
            doc_count = sum(
                1 for d in self._documents.values() if d.get("collection") == name
            )
            stats["collections"][name] = {
                "description": desc,
                "chunks": count,
                "documents": doc_count,
            }
        stats["total_chunks"] = sum(c["chunks"] for c in stats["collections"].values())
        return stats

    async def rebuild_index(self, embedding_model: str = EMBEDDING_MODEL) -> dict:
        """Rebuild all embeddings from stored documents (e.g. after model change)."""
        docs = self.list_documents()
        results = {"rebuilt": 0, "failed": 0, "skipped": 0}
        for doc in docs:
            filepath = doc.get("file_path")
            if not filepath or not os.path.exists(filepath):
                # Legacy/one-off ingests whose source is gone — keep their
                # existing chunks rather than silently destroying the doc.
                results["skipped"] += 1
                continue
            self.delete_document(doc["file_hash"], delete_file=False)
            try:
                await self.ingest_file(
                    filepath,
                    doc.get("collection"),
                    embedding_model=embedding_model,
                    original_name=doc.get("title"),
                )
                results["rebuilt"] += 1
            except Exception as e:
                logger.warning(
                    "Rebuild failed for %s (%s): %s", doc.get("title"), filepath, e
                )
                results["failed"] += 1
        return results
