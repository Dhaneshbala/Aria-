"""
Knowledge Base router — upload, search, manage documents for RAG.
"""

import logging
import os
import re
import tempfile

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse

from models.database import MODELS, get_config
from services.knowledge_base_service import COLLECTIONS, KnowledgeBaseService
from services.ollama_service import OllamaService
from services.untrusted import UNTRUSTED_RULES, wrap_untrusted

router = APIRouter(prefix="/api/kb", tags=["knowledge-base"])
logger = logging.getLogger(__name__)


def kb_svc():
    """The KnowledgeBaseService partition for the CURRENT account.

    Local mode → the historic shared instance; accounts mode → the
    requesting account's own store (stage 2 isolation)."""
    return KnowledgeBaseService.for_current_user()


ollama = OllamaService()

MAX_KB_SIZE = 50 * 1024 * 1024  # 50 MB
MAX_SNIPPET_CHARS = 2000  # cap per-result text so one huge chunk can't bloat responses
MAX_RESULTS = 50  # hard cap on returned docs


def _kb_ask_timeout() -> float:
    """Bound RAG answer generation so a stalled model frees the request."""
    try:
        value = float(os.environ.get("ARIA_KB_ASK_TIMEOUT", "90"))
    except (TypeError, ValueError):
        value = 90.0
    return min(max(value, 10.0), 240.0)


def _extractive_kb_answer(question: str, results: list[dict]) -> str:
    """Return source-grounded text when the local model is unavailable.

    RAG must still be useful when generation fails: the retrieved chunks are
    already the evidence the student needs. Keep the answer short, cite the
    source, and make the degraded state explicit instead of emitting a 500 or
    a generic "AI unavailable" warning.
    """
    excerpts: list[str] = []
    for result in results[:2]:
        text = re.sub(r"\s+", " ", str(result.get("text") or "")).strip()
        if not text:
            continue
        source = (
            result.get("metadata", {}).get("source")
            or result.get("collection")
            or "your document"
        )
        excerpts.append(f"{text[:700]} [Source: {source}]")
    if not excerpts:
        return (
            "AI summarisation is unavailable right now, and I could not find "
            "a readable excerpt. Please try again in a minute."
        )
    return (
        "AI summarisation is unavailable right now. Here is the most relevant "
        "evidence from your document: " + " ".join(excerpts)
    )


def _cap_results(results: list[dict]) -> list[dict]:
    """Truncate oversized text fields; mark cuts with truncated=True."""
    capped = []
    for r in results[:MAX_RESULTS]:
        text = r.get("text", "")
        if isinstance(text, str) and len(text) > MAX_SNIPPET_CHARS:
            r = {**r, "text": text[:MAX_SNIPPET_CHARS], "truncated": True}
        capped.append(r)
    return capped


async def _read_capped(file: UploadFile, limit: int = MAX_KB_SIZE) -> bytes:
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"File too large (max {limit // (1024 * 1024)}MB)")
    return data


@router.post("/upload")
async def upload_to_kb(
    file: UploadFile = File(...),
    collection: str | None = Form(default=None),
):
    """Upload a document to the knowledge base. Auto-detects collection if not specified."""
    data = await _read_capped(file)
    suffix = os.path.splitext(file.filename or "file")[1] or ".txt"

    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    try:
        result = await kb_svc().ingest_file(
            tmp_path,
            collection=collection,
            original_name=os.path.basename(file.filename or "file"),
        )
        return result
    finally:
        os.unlink(tmp_path)


@router.post("/upload-multiple")
async def upload_multiple(
    files: list[UploadFile] = File(...),
    collection: str | None = Form(default=None),
):
    """Upload multiple documents at once."""
    results = []
    for file in files:
        data = await _read_capped(file)
        suffix = os.path.splitext(file.filename or "file")[1] or ".txt"
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        try:
            result = await kb_svc().ingest_file(
                tmp_path,
                collection=collection,
                original_name=os.path.basename(file.filename or "file"),
            )
            results.append(result)
        except Exception as e:
            results.append(
                {"status": "error", "error": str(e), "document": file.filename}
            )
        finally:
            os.unlink(tmp_path)
    return {"results": results, "total": len(results)}


@router.get("/search")
async def search_kb(
    q: str = Query(..., description="Search query"),
    collections: str | None = Query(
        default=None, description="Comma-separated collection names"
    ),
    n: int = Query(default=5, ge=1, le=20),
):
    """Semantic search across the knowledge base."""
    col_list = [c.strip() for c in collections.split(",")] if collections else None
    results = await kb_svc().search(q, collections=col_list, n_results=n)
    degraded = any(bool(r.get("degraded")) for r in results)
    results = _cap_results(results)
    payload = {"query": q, "results": results, "count": len(results)}
    if degraded:
        payload["degraded"] = True
        payload["warning"] = (
            "Semantic search is temporarily unavailable; showing keyword matches."
        )
    return payload


@router.get("/documents")
async def list_documents(collection: str | None = Query(default=None)):
    """List all ingested documents."""
    docs = kb_svc().list_documents(collection=collection)
    truncated = len(docs) > MAX_RESULTS
    docs = docs[:MAX_RESULTS]
    return {"documents": docs, "count": len(docs), "truncated": truncated}


@router.delete("/documents/{file_hash}")
async def delete_document(file_hash: str):
    """Delete a document and its chunks from the knowledge base."""
    ok = kb_svc().delete_document(file_hash)
    if ok:
        return {"status": "deleted", "file_hash": file_hash}
    return JSONResponse(status_code=404, content={"error": "Document not found"})


@router.get("/stats")
async def get_stats():
    """Get knowledge base statistics."""
    return kb_svc().get_stats()


@router.get("/collections")
async def list_collections():
    """List all available collections with their descriptions."""
    return {"collections": COLLECTIONS}


@router.post("/rebuild")
async def rebuild_index():
    """Rebuild all embeddings (e.g. after changing embedding model)."""
    result = await kb_svc().rebuild_index()
    return result


@router.post("/ask")
async def ask_kb(
    question: str = Form(...),
    collections: str | None = Form(default=None),
    n: int = Form(default=6),
):
    """Multi-document RAG chat — search the whole library and stream an answer."""
    try:
        n = max(1, min(int(n), 20))
    except Exception:
        n = 6
    col_list = [c.strip() for c in collections.split(",")] if collections else None
    results = await kb_svc().search(question, collections=col_list, n_results=n)
    results = _cap_results(results)

    if not results:

        async def no_results():
            yield "data: I couldn't find anything in your document library about that.\n\n"
            yield "data: Try uploading documents first on this page.\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(no_results(), media_type="text/event-stream")

    context_parts = []
    for r in results:
        src = r.get("metadata", {}).get("source", r.get("collection", "unknown"))
        excerpt = wrap_untrusted("knowledge-base", r["text"][:1200])
        context_parts.append(f"[Source: {src}]\n{excerpt}")
    context = "\n\n".join(context_parts)

    config = get_config()
    model = config.get("model", config.get("reasoning_model", MODELS["main"]))
    system = (
        "You are ARIA, an AI study assistant. Answer the student's question using ONLY "
        "the document excerpts below. Quote the source document name for each fact "
        "(e.g. [Source: Science_Notes.pdf]). If the excerpts don't cover the question, say so.\n\n"
        + UNTRUSTED_RULES
        + "\n\n"
        + f"DOCUMENTS:\n{context}"
    )

    async def generate():
        emitted = False
        try:
            async for token in ollama.stream(
                model,
                system,
                question,
                context_window=8192,
                timeout=_kb_ask_timeout(),
            ):
                if str(token).strip():
                    emitted = True
                    yield f"data: {token}\n\n"
        except Exception as exc:
            logger.warning("KB answer generation failed: %s", exc)
        if not emitted:
            fallback = _extractive_kb_answer(question, results)
            yield f"data: {fallback}\n\n"
            yield "data: [DONE]\n\n"
            return
        yield "data: [DONE]\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream")
