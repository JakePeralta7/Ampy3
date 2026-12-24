"""Typed health, readiness and version responses."""

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Liveness probe body."""

    status: str


class ReadinessChecks(BaseModel):
    """Per-dependency readiness verdicts."""

    database: str


class ReadinessResponse(BaseModel):
    """Readiness probe body (200 when ready, 503 otherwise)."""

    status: str
    checks: ReadinessChecks


class VersionResponse(BaseModel):
    """Running application version and its public repository URL."""

    version: str
    repository_url: str
