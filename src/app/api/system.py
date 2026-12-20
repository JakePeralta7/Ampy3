"""System metadata endpoints."""

from fastapi import APIRouter

from src.app import __version__
from src.app.api.deps import CurrentUserDep
from src.app.schemas.system import VersionResponse

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/version", response_model=VersionResponse)
async def get_version(_user: CurrentUserDep):
    """Return the running application version."""
    return {"version": __version__, "repository_url": "https://github.com/JakePeralta7/Ampy3"}
