"""Background image-job lifecycle tests (no network, no diffusion)."""

import asyncio

from services.image_jobs import ImageJobManager, image_alt


class FakeImageService:
    calls = 0

    async def generate(self, prompt, negative="", width=512, height=512, model="flux"):
        FakeImageService.calls += 1
        await asyncio.sleep(0)
        return {"image": "data:image/png;base64,ZmFrZQ==", "source": "fake"}


class FailingImageService:
    async def generate(self, *args, **kwargs):
        await asyncio.sleep(0)
        raise RuntimeError("diffusion unavailable")


class SlowImageService:
    async def generate(self, *args, **kwargs):
        await asyncio.sleep(10)
        return {"image": "data:image/png;base64,ZmFrZQ==", "source": "fake"}


async def _wait(manager, job_id, timeout=1.0, owner=None):
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        job = manager.get(job_id, owner=owner)
        if job and job["status"] in {"done", "error", "cancelled"}:
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"job {job_id} did not finish: {manager.get(job_id, owner=owner)}"
    )


def test_image_alt_is_short_and_never_empty():
    assert image_alt("  a   water cycle  ").startswith("AI illustration: a water cycle")
    assert image_alt("") == "AI-generated illustration"
    assert len(image_alt("x" * 500)) <= 220


async def test_job_completes_and_reuses_cache():
    FakeImageService.calls = 0
    manager = ImageJobManager(service_factory=lambda: FakeImageService())
    first = await manager.submit("a volcano", width=512, height=512, alt="A volcano")
    assert first["status"] in {"queued", "running"}
    done = await _wait(manager, first["id"])
    assert done["status"] == "done"
    assert done["image"].startswith("data:image/png")
    assert done["source"] == "fake"
    assert done["alt"] == "A volcano"

    second = await manager.submit("a volcano", width=512, height=512, alt="A volcano")
    assert second["status"] == "done"
    assert second["cached"] is True
    assert FakeImageService.calls == 1


async def test_job_error_is_reported_without_raising():
    manager = ImageJobManager(service_factory=lambda: FailingImageService())
    job = await manager.submit("a volcano")
    done = await _wait(manager, job["id"])
    assert done["status"] == "error"
    assert "diffusion unavailable" in done["error"]


async def test_jobs_are_scoped_to_their_owner():
    FakeImageService.calls = 0
    manager = ImageJobManager(service_factory=lambda: FakeImageService())
    job = await manager.submit("a volcano", owner="alice")
    await _wait(manager, job["id"], owner="alice")

    assert manager.get(job["id"], owner="bob") is None
    assert manager.list_recent(owner="bob") == []
    assert await manager.cancel(job["id"], owner="bob") is None
    assert manager.get(job["id"], owner="alice")["status"] == "done"


async def test_job_can_be_cancelled():
    manager = ImageJobManager(service_factory=lambda: SlowImageService())
    job = await manager.submit("a slow volcano")
    cancelled = await manager.cancel(job["id"])
    assert cancelled["status"] == "cancelled"
    await asyncio.sleep(0.02)
    assert manager.get(job["id"])["status"] == "cancelled"


async def test_job_dimensions_are_bounded():
    manager = ImageJobManager(service_factory=lambda: FakeImageService())
    job = await manager.submit("a volcano", width=10, height=5000)
    assert job["width"] == 256
    assert job["height"] == 1024
