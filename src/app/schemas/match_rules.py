"""Match rule request/response schemas."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class MatchRuleOut(BaseModel):
    """Output schema for a match rule."""

    id: int
    name: str
    description: str | None = None
    priority: int
    is_active: bool
    is_default: bool
    yaml_content: str
    canvas: dict[str, Any]  # Auto-generated from yaml_content on load
    created_at: str
    updated_at: str

    model_config = {"from_attributes": True}


class MatchRuleCreate(BaseModel):
    """Input schema for creating a new user-defined match rule."""

    name: str
    yaml_content: str


class MatchRuleUpdate(BaseModel):
    """Input schema for updating a match rule.

    Default rules can only toggle ``is_active``; all other fields
    are blocked for default rules.
    """

    name: str | None = None
    is_active: bool | None = None
    yaml_content: str | None = None


class MatchRuleClone(BaseModel):
    """Input schema for cloning a default rule."""

    name: str | None = None  # Override name; defaults to "<original> (copy)"


class ReorderInput(BaseModel):
    """Input schema for reordering match rules.

    Only the id is read: the new priority is the item's position in the
    submitted list. A ``priority`` field is deliberately not accepted, because
    a value the server recomputes would be silently ignored.
    """

    id: int


class TrackTestInput(BaseModel):
    """Input schema for a track to test against rules."""

    title: str | None = None
    artist_name: str | None = None
    album_name: str | None = None
    duration_ms: int | None = None
    source_id: str | None = None
    mbid: str | None = None
    artist_mbid: str | None = None
    album_mbid: str | None = None


class TestRequest(BaseModel):
    """Input schema for testing match rules."""

    track: TrackTestInput
    rule_ids: list[int] | None = None
    target_id: str | None = None


class MatchRuleTestResult(BaseModel):
    """Result of testing a track against match rules."""

    rule_id: int
    rule_name: str
    rule_priority: int
    matched: bool
    result: dict[str, Any] | None = None
    error: str | None = None


class MatchRuleTestResponse(BaseModel):
    """Response from testing match rules."""

    traces: list[dict[str, Any]]
    matches: list[MatchRuleTestResult]
    match_results: list[dict[str, Any]]


class MatchRuleDeleteResponse(BaseModel):
    """Response after deleting a match rule."""

    success: bool
