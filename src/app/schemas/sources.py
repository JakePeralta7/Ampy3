"""Source metadata and connection test schemas."""

from pydantic import BaseModel, Field


class SourceTestRequest(BaseModel):
    source_id: str = Field(max_length=50)
    # Same generous bound as the persisted ytmusic_auth setting.
    auth: str | None = Field(default=None, max_length=1024 * 1024)


class SourceTestResponse(BaseModel):
    ok: bool
    error: str | None = None
