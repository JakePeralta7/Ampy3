"""Target connection test schemas."""

from typing import Annotated

from pydantic import BaseModel, Field


class TargetTestRequest(BaseModel):
    target_id: str = Field(max_length=50)
    config: dict[Annotated[str, Field(max_length=128)], Annotated[str, Field(max_length=4096)]] = (
        Field(max_length=50)
    )


class TargetTestResponse(BaseModel):
    ok: bool
    error: str | None = None
