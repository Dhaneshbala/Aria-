"""Student profile API (§14B) — country + teaching language, per account."""

from fastapi import APIRouter
from pydantic import BaseModel

from services import profile_service as profile

router = APIRouter(prefix="/api/v2/student", tags=["student"])


class ProfileRequest(BaseModel):
    country: str | None = None
    language: str | None = None


@router.get("/profile")
async def get_profile():
    return profile.get_effective()


@router.put("/profile")
async def set_profile_fields(req: ProfileRequest):
    """Write the ACCOUNT's own profile. Only country/language keys are read
    from the JSON body — students cannot touch anything else. An empty
    string for language resets it to the country's default."""
    if req.country is None and req.language is None:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=400, content={"error": "nothing to set"})
    result = profile.set_profile({"country": req.country, "language": req.language})
    if "error" in result:
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=400, content=result)
    return result
