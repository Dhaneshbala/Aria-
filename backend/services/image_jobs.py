"""Background image-generation jobs.

The chat stream must not wait for a 30-90 second diffusion call. This manager
starts one task per image, returns a job handle immediately, and keeps a small
in-memory cache so repeated prompts are instant. Jobs are intentionally
in-memory: generated images are ephemeral study aids, and the backend already
persists chat text separately.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from services import request_scope
from services.imagegen_service import ImageGenService

logger = logging.getLogger(__name__)

_MAX_JOBS = 80
_MAX_CACHE = 20
_JOB_TTL = 60 * 60.0


def image_alt(prompt: str, fallback: str = "AI-generated illustration") -> str:
    """Short, useful alt text without a second model call."""
    text = " ".join((prompt or "").split()).strip(" ,.")
    if not text:
        return fallback
    return f"AI illustration: {text[:180]}"


class ImageJobManager:
    def __init__(
        self,
        service_factory: Callable[[], ImageGenService] = ImageGenService,
        max_jobs: int = _MAX_JOBS,
        max_cache: int = _MAX_CACHE,
        ttl: float = _JOB_TTL,
    ) -> None:
        self._service_factory = service_factory
        self._max_jobs = max_jobs
        self._max_cache = max_cache
        self._ttl = ttl
        self._jobs: dict[str, dict[str, Any]] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()

    @staticmethod
    def _key(
        prompt: str,
        negative: str,
        width: int,
        height: int,
        model: str,
        owner: str,
    ) -> str:
        raw = f"{owner}|{prompt}|{negative}|{width}x{height}|{model}".encode()
        return hashlib.sha256(raw).hexdigest()[:24]

    def _prune(self) -> None:
        now = time.time()
        stale = [
            jid
            for jid, job in self._jobs.items()
            if job["status"] in {"done", "error", "cancelled"}
            and now - float(job.get("updated_at", now)) > self._ttl
        ]
        for jid in stale:
            self._jobs.pop(jid, None)
        while len(self._jobs) > self._max_jobs:
            oldest = min(
                (
                    (jid, job)
                    for jid, job in self._jobs.items()
                    if job["status"] in {"done", "error", "cancelled"}
                ),
                key=lambda item: float(item[1].get("updated_at", 0)),
                default=None,
            )
            if oldest is None:
                break
            self._jobs.pop(oldest[0], None)
        while len(self._cache) > self._max_cache:
            self._cache.popitem(last=False)

    def _make_job(
        self,
        prompt: str,
        negative: str,
        width: int,
        height: int,
        model: str,
        alt: str,
        owner: str,
    ) -> dict[str, Any]:
        now = time.time()
        return {
            "id": uuid.uuid4().hex[:16],
            "owner": owner,
            "status": "queued",
            "prompt": prompt,
            "negative": negative,
            "width": width,
            "height": height,
            "model": model,
            "alt": alt,
            "image": None,
            "source": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }

    @staticmethod
    def public(job: dict[str, Any]) -> dict[str, Any]:
        """A JSON-safe copy; never expose mutable internal state or the owner."""
        safe = dict(job)
        safe.pop("owner", None)
        return safe

    async def submit(
        self,
        prompt: str,
        negative: str = "",
        width: int = 512,
        height: int = 512,
        model: str = "flux",
        alt: str = "",
        owner: str | None = None,
    ) -> dict[str, Any]:
        self._prune()
        prompt = (prompt or "").strip()
        if not prompt:
            raise ValueError("image prompt is required")
        width = max(256, min(1024, int(width)))
        height = max(256, min(1024, int(height)))
        alt = (alt or image_alt(prompt))[:220]
        owner = owner or request_scope.current_username()
        key = self._key(prompt, negative, width, height, model, owner)

        cached = self._cache.get(key)
        if cached:
            job = self._make_job(prompt, negative, width, height, model, alt, owner)
            job.update(
                status="done",
                image=cached["image"],
                source=cached.get("source"),
                cached=True,
            )
            self._cache.move_to_end(key)
            self._jobs[job["id"]] = job
            return self.public(job)

        job = self._make_job(prompt, negative, width, height, model, alt, owner)
        self._jobs[job["id"]] = job
        task = asyncio.create_task(self._run(job["id"], key))
        self._tasks[job["id"]] = task
        task.add_done_callback(lambda _t, jid=job["id"]: self._tasks.pop(jid, None))
        return self.public(job)

    async def _run(self, job_id: str, cache_key: str) -> None:
        job = self._jobs.get(job_id)
        if job is None:
            return
        job["status"] = "running"
        job["updated_at"] = time.time()
        try:
            service = self._service_factory()
            result = await service.generate(
                job["prompt"],
                negative=job["negative"],
                width=job["width"],
                height=job["height"],
                model=job["model"],
            )
            if not isinstance(result, dict) or not result.get("image"):
                error = (
                    result.get("error", "Image generation failed")
                    if isinstance(result, dict)
                    else "Image generation failed"
                )
                raise RuntimeError(str(error))
            job.update(
                status="done",
                image=result["image"],
                source=result.get("source"),
                error=None,
            )
            self._cache[cache_key] = {
                "image": result["image"],
                "source": result.get("source"),
            }
            self._cache.move_to_end(cache_key)
            self._prune()
        except asyncio.CancelledError:
            job.update(status="cancelled", error="Image generation cancelled")
            raise
        except Exception as exc:
            logger.warning("Image job %s failed: %s", job_id, exc)
            job.update(status="error", error=str(exc)[:300])
        finally:
            job["updated_at"] = time.time()

    def get(self, job_id: str, owner: str | None = None) -> dict[str, Any] | None:
        self._prune()
        job = self._jobs.get(job_id)
        if job is None:
            return None
        owner = owner or request_scope.current_username()
        if job.get("owner") != owner:
            return None
        return self.public(job)

    def list_recent(
        self, limit: int = 20, owner: str | None = None
    ) -> list[dict[str, Any]]:
        self._prune()
        owner = owner or request_scope.current_username()
        jobs = sorted(
            (job for job in self._jobs.values() if job.get("owner") == owner),
            key=lambda j: float(j.get("created_at", 0)),
            reverse=True,
        )
        return [self.public(job) for job in jobs[:limit]]

    async def cancel(
        self, job_id: str, owner: str | None = None
    ) -> dict[str, Any] | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        owner = owner or request_scope.current_username()
        if job.get("owner") != owner:
            return None
        if job["status"] in {"queued", "running"}:
            task = self._tasks.get(job_id)
            if task is not None:
                task.cancel()
            job.update(status="cancelled", error="Image generation cancelled")
            job["updated_at"] = time.time()
        return self.public(job)

    def stats(self) -> dict[str, int]:
        return {
            "jobs": len(self._jobs),
            "active": sum(
                1
                for job in self._jobs.values()
                if job["status"] in {"queued", "running"}
            ),
            "cached": len(self._cache),
        }


# One process-wide manager; routers and chat share the same cache.
image_jobs = ImageJobManager()
