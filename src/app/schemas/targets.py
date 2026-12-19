"""Target discovery and connection test schemas."""

from typing import Annotated

from pydantic import BaseModel, Field


class TargetConfigField(BaseModel):
    """One configurable field of a sync target, projected from factory metadata."""

    key: str
    label: str
    type: str
    placeholder: str | None = None
    hint: str | None = None
    sensitive: bool
    required: bool


class TargetInfo(BaseModel):
    """Generic sync-target metadata served by ``GET /v1/targets/``.

    Key names and presentation metadata only - never config values.
    """

    id: str
    name: str
    display_name: str | None = None
    required_keys: list[str]
    sensitive_keys: list[str]
    config_fields: list[TargetConfigField]


class TargetTestRequest(BaseModel):
    target_id: str = Field(max_length=50)
    config: dict[Annotated[str, Field(max_length=128)], Annotated[str, Field(max_length=4096)]] = (
        Field(max_length=50)
    )


class TargetTestResponse(BaseModel):
    ok: bool
    error: str | None = None
