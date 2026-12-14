"""
Chat router — main SSE streaming endpoint.
Handles text + optional image + optional document.
For large documents, uses smart chunking to pass only relevant pages.
"""

import uuid

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from models.database import get_config
from services import accounts, gate
from services.document_service import DocumentService
from services.memory_service import (
    MemoryService,
    ensure_conversation_owner,
)
from services.online_quota import (
    ConcurrencyLimitError,
    acquire_generation_slot,
    check_chat_quota,
)
from services.orchestrator import orchestrate
from services.rate_limit import chat_limit

router = APIRouter(prefix="/api/chat", tags=["chat"])
doc_svc = DocumentService()
mem_svc = MemoryService()

_chat_limit = chat_limit


def _owner(request: Request) -> str | None:
    """Username for ownership scoping — only meaningful in accounts mode."""
    if accounts.accounts_enabled():
        return gate.current_user(request)["username"]
    return None


def _deny_other(e: PermissionError) -> HTTPException:
    return HTTPException(403, "This conversation belongs to another account.")


def _sse_error_frame(info: str) -> str:
    import json as _json

    return f"data: {_json.dumps({'type': 'error', 'content': f'ARIA hit an internal error while answering: {info}'})}\n\n"


def _quota_detail(reason: str) -> str:
    if reason == "hourly":
        return "Hourly chat limit reached. Try again later."
    if reason == "daily":
        return "Daily chat limit reached. Try again tomorrow."
    return "Chat limit reached. Try again later."


def _normalize_chat_message(
    message: str,
    *,
    has_image: bool = False,
    has_document: bool = False,
    has_kb_docs: bool = False,
) -> str:
    """Validate text and turn attachment-only sends into a real instruction."""
    if len(message) > 8000:
        raise HTTPException(400, "Message too long (max 8000 chars)")
    # Strip control chars except newline/tab
    message = "".join(c for c in message if c == "\n" or c == "\t" or ord(c) >= 32)
    if message.strip():
        return message
    # Attaching a photo/document/notebook without typing is a valid send in
    # the composer. Give the model a real instruction instead of rejecting it.
    if has_image:
        return "What can you tell me about this image?"
    if has_document:
        return "Please explain the attached document."
    if has_kb_docs:
        return "Please explain the attached notebook material."
    raise HTTPException(400, "Message cannot be empty")


MAX_IMAGE_SIZE = 20 * 1024 * 1024  # 20 MB
MAX_DOC_SIZE = 50 * 1024 * 1024  # 50 MB


@router.post("")
@_chat_limit
async def chat(
    request: Request,
    message: str = Form(...),
    conversation_id: str = Form(default=""),
    image: UploadFile | None = File(default=None),
    document: UploadFile | None = File(default=None),
    documents: list[UploadFile] | None = File(default=None),
    mode: str = Form(default="normal"),
    temp: str = Form(default="false"),
    kb_doc_ids: str = Form(default=""),
):
    message = _normalize_chat_message(
        message,
        has_image=image is not None,
        has_document=document is not None or bool(documents),
        has_kb_docs=bool(kb_doc_ids.strip()),
    )
    if mode not in ("normal", "think", "fast", "socratic", "hype"):
        mode = "normal"
    # Simple conversation_id sanitization (uuid or hex)
    if conversation_id and len(conversation_id) > 64:
        raise HTTPException(400, "Invalid conversation_id")
    if not conversation_id:
        conversation_id = str(uuid.uuid4())
    # Ownership: first writer becomes the single owner (Section 13).
    user = gate.current_user(request)
    try:
        ensure_conversation_owner(conversation_id, user["username"])
    except PermissionError:
        raise _deny_other(PermissionError())

    config = get_config()
    # Temp (incognito) chat: the stream runs exactly as normal but nothing is
    # written — no turn record, no memory, no auto-title.
    persist = str(temp).lower() not in ("true", "1", "yes")

    # ── Read image ────────────────────────────────────────────────────────────
    image_data = None
    image_mime = None
    if image:
        image_data = await image.read()
        if len(image_data) > MAX_IMAGE_SIZE:
            raise HTTPException(
                413,
                f"Image too large. Maximum size: {MAX_IMAGE_SIZE // (1024 * 1024)} MB",
            )
        image_mime = image.content_type or "image/jpeg"

    # Normalize to list — supports 1 or up to 10 PDFs
    all_docs: list[UploadFile] = []
    if document:
        all_docs.append(document)
    if documents:
        # FastAPI may give single or list; ensure list
        if isinstance(documents, list):
            all_docs.extend(documents)
        else:
            all_docs.append(documents)
    # Deduplicate only when we are sure it is the same file sent twice.
    # UploadFile.size is None on Starlette, so (name, None) would wrongly
    # drop two different files with the same filename.
    seen = set()
    uniq_docs = []
    for d in all_docs:
        size = getattr(d, "size", None)
        if size is None:
            uniq_docs.append(d)
            continue
        key = (d.filename, size)
        if key not in seen:
            seen.add(key)
            uniq_docs.append(d)
    all_docs = uniq_docs[:10]  # cap at 10

    from services.telemetry_service import record_event

    record_event(
        "chat_message",
        mode=mode,
        has_image=image_data is not None,
        has_doc=len(all_docs) > 0,
        doc_count=len(all_docs),
    )

    # ── Read and smart-chunk documents (multiple PDFs) ────────────────────────
    doc_text = None
    if all_docs:
        # Split budget across docs so total stays within max_chars
        total_budget = config.get("doc_context_chars", 8000)
        # If many docs, give more budget but cap at 15000 to avoid context blowout
        if len(all_docs) > 1:
            total_budget = min(15000, total_budget + (len(all_docs) - 1) * 2000)
        per_doc_budget = max(1500, total_budget // len(all_docs))
        parts = []
        for doc_file in all_docs:
            doc_bytes = await doc_file.read()
            if len(doc_bytes) > MAX_DOC_SIZE:
                raise HTTPException(
                    413,
                    f"Document {doc_file.filename} too large. Maximum size: {MAX_DOC_SIZE // (1024 * 1024)} MB",
                )
            filename = doc_file.filename or "document"
            ctx = await doc_svc.get_context_for_query(
                doc_bytes, filename, message, max_chars=per_doc_budget
            )
            if not ctx or not ctx.strip():
                # Honest notice instead of silent empty context — the tutor
                # must tell the student the truth, never invent page contents.
                parts.append(
                    f"[File: {filename}]\n\n"
                    f"ARIA DOCUMENT NOTICE: no readable text could be extracted from this file. "
                    f"It is likely a scanned/image-only PDF or a corrupted/unsupported file. "
                    f"Tell the student you couldn't read the document (and that photo uploads in "
                    f"Chat CAN be read via camera/vision). Never invent the document's contents."
                )
            else:
                parts.append(f"[File: {filename}]\n\n{ctx}")
        doc_text = "\n\n---\n\n".join(parts)

    # ── Stream via orchestrator — respects client Stop (AbortError) ─────────
    import asyncio
    import logging

    _log = logging.getLogger(__name__)

    # ── Online load control (no-op unless the online env flags are set) ──────
    try:
        slot = await acquire_generation_slot()
    except ConcurrencyLimitError as exc:
        raise HTTPException(
            status_code=429,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc

    try:
        allowed, retry_after, reason = await asyncio.to_thread(
            check_chat_quota, user["username"]
        )
    except BaseException:
        slot.release()
        raise
    if not allowed:
        slot.release()
        raise HTTPException(
            status_code=429,
            detail=_quota_detail(reason),
            headers={"Retry-After": str(retry_after)},
        )

    async def event_stream():
        try:
            async for chunk in orchestrate(
                message=message,
                conversation_id=conversation_id,
                image_data=image_data,
                image_mime=image_mime,
                doc_text=doc_text,
                config=config,
                mode=mode,
                persist=persist,
                kb_doc_ids=[h.strip() for h in kb_doc_ids.split(",") if h.strip()]
                or None,
            ):
                # If user pressed Stop (AbortError), client disconnects
                if await request.is_disconnected():
                    _log.info(
                        "Client disconnected (%s), aborting stream", conversation_id[:8]
                    )
                    break
                yield chunk
        except asyncio.CancelledError:
            _log.info("Stream cancelled for %s", conversation_id[:8])
            raise
        except Exception as e:
            # Orchestrator normally yields its own error chunks — but a crash
            # between steps (e.g. retrieval, prompt build) would otherwise end
            # the stream silently. Log loudly AND tell the user what happened.
            _log.warning("event_stream failed: %s", e, exc_info=True)
            try:
                yield _sse_error_frame(str(e) or e.__class__.__name__)
            except Exception:
                pass
        finally:
            slot.release()

    try:
        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Conversation-Id": conversation_id,
                "X-Accel-Buffering": "no",
            },
            background=BackgroundTask(slot.release),
        )
    except BaseException:
        slot.release()
        raise


@router.get("/conversations")
async def get_conversations(request: Request):
    return await mem_svc.get_conversations(user=_owner(request))


@router.get("/skills")
async def list_study_skills(request: Request):
    """Study skills discoverable by the composer — front-matter only."""
    from services.skills_service import list_skills

    return {"skills": list_skills()}


@router.get("/search")
async def search_conversations(request: Request, q: str = ""):
    if not q.strip():
        return []
    return await mem_svc.search_conversations(q, user=_owner(request))


@router.get("/conversations/{conversation_id}")
async def get_conversation(request: Request, conversation_id: str):
    try:
        return await mem_svc.get_conversation(conversation_id, user=_owner(request))
    except PermissionError as e:
        raise _deny_other(e)


@router.delete("/conversations/{conversation_id}")
async def delete_conversation(request: Request, conversation_id: str):
    try:
        await mem_svc.delete_conversation(conversation_id, user=_owner(request))
    except PermissionError as e:
        raise _deny_other(e)
    return {"deleted": True}


@router.get("/conversations/date/{date}")
async def get_conversations_for_date(request: Request, date: str):
    return await mem_svc.get_conversations_for_date(date, user=_owner(request))


@router.get("/conversations/{conversation_id}/title")
async def get_title(request: Request, conversation_id: str):
    if accounts.accounts_enabled() and conversation_id not in (
        await _owned_title_scope(request)
    ):
        raise HTTPException(403, "This conversation belongs to another account.")
    title = await mem_svc.get_title(conversation_id)
    if title is None:
        raise HTTPException(404, "Conversation not found")
    return {"id": conversation_id, "title": title}


async def _owned_title_scope(request: Request) -> set:
    from services.memory_service import _owned_cids

    user = _owner(request)
    return _owned_cids(user) if user else {_ALL_STAR}  # local mode: no check


_ALL_STAR = "__all__"


@router.put("/conversations/{conversation_id}/title")
async def set_title(conversation_id: str, request: Request):
    try:
        body = await request.json()
        title = (body.get("title") or "").strip()
    except Exception:
        raise HTTPException(400, "Invalid body, expected {title}")
    if not title:
        raise HTTPException(400, "Title cannot be empty")
    if len(title) > 60:
        title = title[:60]
    # verify conversation exists (and belongs to the caller)
    try:
        conv = await mem_svc.get_conversation(conversation_id, user=_owner(request))
    except PermissionError as e:
        raise _deny_other(e)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    new_title = await mem_svc.set_title(conversation_id, title)
    return {"id": conversation_id, "title": new_title}


@router.post("/conversations/{conversation_id}/regenerate-title")
async def regenerate_title(conversation_id: str, request: Request):
    try:
        conv = await mem_svc.get_conversation(conversation_id, user=_owner(request))
    except PermissionError as e:
        raise _deny_other(e)
    if not conv:
        raise HTTPException(404, "Conversation not found")
    new_title = await mem_svc.regenerate_title(conversation_id, use_llm=True)
    if not new_title:
        raise HTTPException(500, "Failed to generate title")
    return {"id": conversation_id, "title": new_title}
