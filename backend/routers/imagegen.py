from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from models.database import get_config
from services.image_jobs import image_alt, image_jobs
from services.imagegen_service import ImageGenService

router = APIRouter(prefix="/api/imagegen", tags=["imagegen"])
sd = ImageGenService()


class ImageRequest(BaseModel):
    prompt: str
    negative: str = ""
    width: int = 512
    height: int = 512
    model: str = "flux"  # "flux" | "turbo" | "sana" | "flux-realism"


def _resolve_model(requested: str) -> str:
    """Config wins when it explicitly names a Pollinations model."""
    config = get_config() or {}
    return config.get("pollinations_model") or requested or "flux"


@router.post("/generate")
async def generate_image(req: ImageRequest):
    result = await sd.generate(
        req.prompt,
        req.negative,
        req.width,
        req.height,
        model=_resolve_model(req.model),
    )
    return result


@router.post("/jobs")
async def create_image_job(req: ImageRequest):
    """Start image generation in the background and return a job handle.

    Chat uses the same manager, so the SSE stream can end immediately while
    the image continues rendering. Poll ``GET /api/imagegen/jobs/{id}`` for
    status, or DELETE it to cancel.
    """
    job = await image_jobs.submit(
        req.prompt,
        negative=req.negative,
        width=req.width,
        height=req.height,
        model=_resolve_model(req.model),
        alt=image_alt(req.prompt),
    )
    return job


@router.get("/jobs")
async def list_image_jobs(limit: int = 20):
    return {"jobs": image_jobs.list_recent(limit=max(1, min(50, limit)))}


@router.get("/jobs/{job_id}")
async def get_image_job(job_id: str):
    job = image_jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="image job not found")
    return job


@router.delete("/jobs/{job_id}")
async def cancel_image_job(job_id: str):
    job = await image_jobs.cancel(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="image job not found")
    return job


@router.get("/status")
async def image_gen_status():
    status = await sd.is_available()
    return {
        "pollinations": status.get("pollinations", False),
        "stable_diffusion": status.get("stable_diffusion", False),
        "mflux": status.get("mflux", False),
        "recommended": "pollinations",
        "jobs": image_jobs.stats(),
        "note": "Pollinations.ai uses remote FLUX/Sana diffusion. Local FLUX.2 Klein 4B via mflux is an optional fallback.",
    }
