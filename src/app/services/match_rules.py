"""MatchRuleService — business logic for match rule management."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.app.constants import DEFAULT_TARGET
from src.app.core.errors import (
    ConflictError,
    NotFoundError,
    UnknownTargetError,
    ValidationFailedError,
)
from src.app.core.models import TrackMetadata
from src.app.core.services.matcher import MatchEngine, compile_rule_yaml
from src.app.db import AsyncSessionLocal, SessionLocal
from src.app.match_rules import ValidationError, validate_rule_yaml
from src.app.match_rules.schema import RuleDefinition
from src.app.models import MatchRule
from src.app.services import get_sync_target, list_sync_targets
from src.app.services.audit import log_event

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _session_scope(session: AsyncSession | None) -> AsyncIterator[AsyncSession]:
    """Use the caller's session when injected, otherwise open one.

    Routes pass the request session; background and test callers may omit it.
    An injected session is never closed here — its owner (the FastAPI
    dependency) is responsible for that — so it stays usable after the call.

    ``isinstance`` (not ``is not None``) matters: tests call route functions
    directly, which passes the ``Depends(...)`` marker rather than a session.
    """
    if isinstance(session, AsyncSession):
        yield session
    else:
        async with AsyncSessionLocal() as owned:
            yield owned


# Canonical starter graph. It is serialised (never hand-written in the UI) and
# asserted to validate in tests, so a new rule can always be created.
STARTER_RULE_GRAPH: dict[str, Any] = {
    "name": "New Rule",
    "description": "Search the target library, then match with fuzzy and album strategies.",
    "nodes": {
        "source": {"type": "track_source"},
        "search": {
            "type": "search",
            "config": {
                "fields": ["search_title", "search_artist", "search_album"],
                "max_results": 50,
            },
        },
        "match": {
            "type": "match_composite",
            "config": {
                "strategies": [
                    {
                        "type": "fuzzy",
                        "title_threshold": 0.75,
                        "title_weight": 0.6,
                        "artist_weight": 0.4,
                    },
                ],
                "require_all": False,
            },
        },
        "output": {"type": "match_output"},
    },
    "edges": [
        {"from": "source", "to": "search"},
        {
            "from": "search",
            "to": "match",
            "source_handle": "out",
            "target_handle": "candidates",
        },
        {"from": "match", "to": "output"},
    ],
}


def build_starter_rule_yaml(name: str = "New Rule") -> str:
    """Return a valid starter rule as YAML.

    Generated from :data:`STARTER_RULE_GRAPH` rather than pasted into the
    frontend, so the template cannot drift from the schema the API validates.
    """
    import yaml

    graph = {**STARTER_RULE_GRAPH, "name": name}
    return yaml.safe_dump(graph, sort_keys=False, allow_unicode=True)


async def get_active_rules(rule_ids: list[int] | None = None) -> list[MatchRule]:
    """Load active rules sorted by priority (async, for API/scheduler paths)."""
    async with AsyncSessionLocal() as session:
        stmt = select(MatchRule).where(MatchRule.is_active)
        if rule_ids:
            stmt = stmt.where(MatchRule.id.in_(rule_ids))
        stmt = stmt.order_by(MatchRule.priority)
        result = await session.execute(stmt)
        return list(result.scalars().all())


def get_active_rules_sync() -> list[MatchRule]:
    """Load active rules sorted by priority (sync version for Celery workers)."""
    session = SessionLocal()
    try:
        stmt = select(MatchRule).where(MatchRule.is_active).order_by(MatchRule.priority)
        result = session.execute(stmt)
        return list(result.scalars().all())
    finally:
        session.close()


def validate_savable_rule(yaml_content: str) -> RuleDefinition:
    """Validate a rule YAML and its node types against the live registry.

    The schema layer keeps ``NodeType`` static and free of core imports (no
    ``match_rules <-> core`` cycle); this save-time check is where a rule
    referencing an unregistered node type is rejected, so persisted rules
    always reference types the executor can actually instantiate.
    """
    rule_def = validate_rule_yaml(yaml_content)

    import src.app.core.nodes  # noqa: F401  (populates the registry)
    from src.app.core.nodes.registry import NodeRegistry

    registered = set(NodeRegistry.ids())
    unknown = sorted({str(node.type) for node in rule_def.nodes.values()} - registered)
    if unknown:
        raise ValidationError(
            [f"Unknown node type(s): {unknown}. Registered types: {sorted(registered)}"]
        )
    return rule_def


def list_node_types() -> list[dict[str, Any]]:
    """Return the node types the backend registry can execute, with capabilities."""
    import src.app.core.nodes  # noqa: F401  (populates the registry)
    from src.app.core.nodes.registry import NodeRegistry

    return NodeRegistry.list_nodes()


class MatchRuleService:
    """Service layer for match rule operations.

    Encapsulates all business logic for CRUD, validation, and testing.
    The API layer should only handle HTTP concerns.
    """

    # ── Internal Helpers ──────────────────────────────────────────

    @staticmethod
    def _model_to_out(rule: MatchRule) -> dict[str, Any]:
        """Convert a MatchRule ORM model to output dict (like schema)."""
        created_at_str = ""
        updated_at_str = ""

        if rule.created_at:
            try:
                created_at_str = rule.created_at.isoformat()
            except AttributeError, ValueError:
                created_at_str = str(rule.created_at)

        if rule.updated_at:
            try:
                updated_at_str = rule.updated_at.isoformat()
            except AttributeError, ValueError:
                updated_at_str = str(rule.updated_at)

        # Compute canvas from YAML; keep the row visible and report why it could
        # not be rendered instead of silently showing an empty canvas.
        canvas: dict[str, Any] = {"nodes": [], "edges": []}
        description: str | None = None
        errors: list[str] = []
        if rule.yaml_content:
            try:
                # Shared compile cache (core.services.matcher): repeated
                # list/get renders of an unchanged rule skip YAML
                # parse/validate/layout entirely.
                rule_def, canvas = compile_rule_yaml(rule.id, rule.yaml_content)
                description = rule_def.description
            except Exception as e:
                errors.append(str(e))
                logger.warning(
                    "Stored match rule id=%s (%s) has unparseable YAML: %s",
                    rule.id,
                    rule.name,
                    e,
                    exc_info=True,
                )

        return {
            "id": rule.id,
            "name": rule.name,
            "description": description,
            "priority": rule.priority,
            "is_active": rule.is_active,
            "is_default": rule.is_default,
            "yaml_content": rule.yaml_content or "",
            "canvas": canvas,
            "errors": errors,
            "created_at": created_at_str,
            "updated_at": updated_at_str,
        }

    async def _get_next_priority(self, session) -> int:
        """Get the next available priority (after max existing)."""
        max_priority = await session.execute(
            select(func.coalesce(func.max(MatchRule.priority), -1))
        )
        return max_priority.scalar() + 1

    # ── Public API ────────────────────────────────────────────────

    async def list_rules(self, *, session: AsyncSession | None = None) -> list[dict[str, Any]]:
        """List all match rules ordered by priority."""
        async with _session_scope(session) as session:
            stmt = select(MatchRule).order_by(MatchRule.priority)
            result = await session.execute(stmt)
            rules = result.scalars().all()
            return [self._model_to_out(r) for r in rules]

    async def get_rule(
        self, rule_id: int, *, session: AsyncSession | None = None
    ) -> dict[str, Any] | None:
        """Get a specific match rule by ID."""
        async with _session_scope(session) as session:
            stmt = select(MatchRule).where(MatchRule.id == rule_id)
            result = await session.execute(stmt)
            rule = result.scalars().first()
            if not rule:
                return None
            return self._model_to_out(rule)

    async def create_rule(
        self, name: str, yaml_content: str, *, session: AsyncSession | None = None
    ) -> dict[str, Any]:
        """Create a new user-defined match rule from a YAML definition."""
        # Validate YAML (and node types) before touching the DB
        try:
            validate_savable_rule(yaml_content)
        except ValidationError as exc:
            raise ValidationFailedError("Rule YAML is invalid", details=exc.errors) from exc

        async with _session_scope(session) as session:
            # Check name uniqueness
            existing = await session.execute(select(MatchRule).where(MatchRule.name == name))
            if existing.scalars().first() is not None:
                raise ConflictError(f"A rule named '{name}' already exists.")

            priority = await self._get_next_priority(session)

            rule = MatchRule(
                name=name,
                priority=priority,
                is_active=True,
                is_default=False,
                yaml_content=yaml_content,
            )
            session.add(rule)
            await session.commit()
            await session.refresh(rule)

            await log_event(
                event_type="match_rule.created",
                summary=f"Match rule created: {name}",
                resource_type="match_rule",
                resource_id=str(rule.id),
            )

            return self._model_to_out(rule)

    async def clone_rule(
        self, rule_id: int, name: str | None = None, *, session: AsyncSession | None = None
    ) -> dict[str, Any]:
        """Clone a rule (especially useful for immutable default rules)."""
        async with _session_scope(session) as session:
            stmt = select(MatchRule).where(MatchRule.id == rule_id)
            result = await session.execute(stmt)
            source = result.scalars().first()
            if not source:
                raise NotFoundError("Rule not found")

            # Determine clone name
            if name:
                new_name = name
                existing = await session.execute(
                    select(MatchRule.name).where(MatchRule.name == new_name)
                )
                if existing.scalars().first() is not None:
                    raise ConflictError(f"A rule named '{new_name}' already exists.")
            else:
                # Generated names must fit the String(100) column even when
                # the source name is already at the limit: truncate the base
                # so base + suffix never exceeds 100 chars.
                def _generated_name(suffix_text: str) -> str:
                    return f"{source.name[: 100 - len(suffix_text)]}{suffix_text}"

                new_name = _generated_name(" (copy)")
                suffix = 2
                while (
                    await session.execute(select(MatchRule.name).where(MatchRule.name == new_name))
                ).scalars().first() is not None:
                    new_name = _generated_name(f" (copy {suffix})")
                    suffix += 1

            priority = await self._get_next_priority(session)

            clone = MatchRule(
                name=new_name,
                priority=priority,
                is_active=True,
                is_default=False,
                yaml_content=source.yaml_content,
            )
            session.add(clone)
            await session.commit()
            await session.refresh(clone)

            await log_event(
                event_type="match_rule.cloned",
                summary=f"Match rule cloned: {source.name} → {new_name}",
                resource_type="match_rule",
                resource_id=str(clone.id),
                details={"source_rule_id": rule_id},
            )

            return self._model_to_out(clone)

    async def reorder_rules(
        self, rule_ids: list[int], *, session: AsyncSession | None = None
    ) -> list[dict[str, Any]]:
        """Reorder match rules by updating their priorities.

        Default rules keep their original priorities. Non-default rules are assigned
        sequential priorities starting after the highest default priority, in the
        order they appear in the request.
        """
        async with _session_scope(session) as session:
            all_rules_result = await session.execute(select(MatchRule))
            all_rules = {r.id: r for r in all_rules_result.scalars().all()}

            default_max = -1
            for r in all_rules.values():
                if r.is_default and r.priority > default_max:
                    default_max = r.priority

            requested_ids = [rid for rid in rule_ids if rid in all_rules]
            next_priority = default_max + 1

            for rule_id in requested_ids:
                rule = all_rules[rule_id]
                if not rule.is_default:
                    rule.priority = next_priority
                    next_priority += 1

            await session.commit()

            await log_event(
                event_type="match_rule.reordered",
                summary=f"Match rules reordered: {len(requested_ids)} rules",
                resource_type="match_rule",
                details={"rule_ids": requested_ids},
            )

            stmt = select(MatchRule).order_by(MatchRule.priority)
            result = await session.execute(stmt)
            rules = result.scalars().all()
            return [self._model_to_out(r) for r in rules]

    async def test_rules(
        self,
        track_data: dict[str, Any],
        rule_ids: list[int] | None = None,
        target_id: str | None = None,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """Test match rules against a track to preview matching behavior."""
        track = TrackMetadata(
            title=track_data.get("title", "") or "",
            artist_name=track_data.get("artist_name", "") or "",
            album_name=track_data.get("album_name", "") or "",
            duration_ms=track_data.get("duration_ms"),
            source_id=track_data.get("source_id"),
            isrc=track_data.get("isrc"),
            provider_ids=track_data.get("provider_ids") or {},
        )

        if rule_ids:
            async with _session_scope(session) as session:
                result = await session.execute(
                    select(MatchRule.id).where(MatchRule.id.in_(rule_ids))
                )
                found = set(result.scalars().all())
            missing = [rid for rid in rule_ids if rid not in found]
            if missing:
                raise NotFoundError(f"Rule(s) not found: {missing}")

        available = {t["id"] for t in await list_sync_targets()}
        resolved_target_id = target_id or DEFAULT_TARGET
        if resolved_target_id not in available:
            raise UnknownTargetError(
                f"Unknown target: {resolved_target_id}. "
                f"Available targets: {', '.join(sorted(available))}"
            )
        target = await get_sync_target(resolved_target_id)
        # The service owns DB access; the engine gets it through a loader.
        engine = MatchEngine(target, rule_loader=get_active_rules)

        traces = await engine.trace(track, rule_ids=rule_ids)

        matches = []
        for t in traces:
            match_step = None
            for step in t.get("steps") or []:
                if isinstance(step, dict) and step.get("outputs"):
                    match_step = step
            result = match_step.get("outputs", {}).get("out") if match_step else None
            matches.append(
                {
                    "rule_id": t["rule_id"],
                    "rule_name": t["rule_name"],
                    "rule_priority": t["rule_priority"],
                    "matched": result is not None,
                    "result": result,
                    "error": t.get("error"),
                }
            )

        match_results = []
        if not rule_ids:
            match_results = await engine.run(track)

        return {
            "traces": traces,
            "matches": matches,
            "match_results": match_results,
        }

    async def update_rule(
        self,
        rule_id: int,
        name: str | None = None,
        is_active: bool | None = None,
        yaml_content: str | None = None,
        session: AsyncSession | None = None,
    ) -> dict[str, Any]:
        """Update a match rule's name, active state, or YAML definition.

        Default rules are immutable — only ``is_active`` can be toggled.
        Clone them to create an editable copy.
        """
        async with _session_scope(session) as session:
            stmt = select(MatchRule).where(MatchRule.id == rule_id)
            result = await session.execute(stmt)
            rule = result.scalars().first()
            if not rule:
                raise NotFoundError("Rule not found")

            if rule.is_default:
                blocked = []
                if name is not None and name != rule.name:
                    blocked.append("name")
                if yaml_content is not None:
                    blocked.append("yaml_content")
                if blocked:
                    raise ConflictError(
                        f"Default rules are immutable — cannot modify: {', '.join(blocked)}. "
                        "Clone this rule to create an editable copy."
                    )

            # Validate YAML (and node types) before persisting
            if yaml_content is not None:
                try:
                    validate_savable_rule(yaml_content)
                except ValidationError as exc:
                    raise ValidationFailedError("Rule YAML is invalid", details=exc.errors) from exc

            old_name = rule.name
            old_active = rule.is_active

            if name is not None and name != rule.name:
                conflicting = await session.execute(
                    select(MatchRule.id).where(MatchRule.name == name)
                )
                if conflicting.scalars().first() is not None:
                    raise ConflictError(f"A rule named '{name}' already exists.")
                rule.name = name
            if is_active is not None:
                rule.is_active = is_active
            if yaml_content is not None:
                rule.yaml_content = yaml_content

            await session.commit()
            await session.refresh(rule)

            changes = []
            if is_active is not None and is_active != old_active:
                changes.append("activated" if is_active else "deactivated")
            if name is not None and name != old_name:
                changes.append(f"renamed to {name}")
            if yaml_content is not None:
                changes.append("YAML updated")

            if changes:
                summary = f"Match rule {', '.join(changes)}: {rule.name}"
            else:
                summary = f"Match rule updated: {rule.name}"

            await log_event(
                event_type="match_rule.updated",
                summary=summary,
                resource_type="match_rule",
                resource_id=str(rule_id),
                details={
                    "fields_updated": [
                        k
                        for k, v in {
                            "name": name,
                            "is_active": is_active,
                            "yaml_content": yaml_content,
                        }.items()
                        if v is not None
                    ]
                },
            )

            return self._model_to_out(rule)

    async def delete_rule(self, rule_id: int, *, session: AsyncSession | None = None) -> bool:
        """Delete a match rule (default rules cannot be deleted)."""
        async with _session_scope(session) as session:
            stmt = select(MatchRule).where(MatchRule.id == rule_id)
            result = await session.execute(stmt)
            rule = result.scalars().first()
            if not rule:
                raise NotFoundError("Rule not found")

            if rule.is_default:
                raise ConflictError(
                    "Default rules cannot be deleted. Disable or clone them instead."
                )

            rule_name = rule.name
            rule_id_str = str(rule.id)

            await session.delete(rule)
            await session.commit()

            await log_event(
                event_type="match_rule.deleted",
                summary=f"Match rule deleted: {rule_name}",
                resource_type="match_rule",
                resource_id=rule_id_str,
            )

            return True


# Module-level singleton
_match_rule_service: MatchRuleService | None = None


def get_match_rule_service() -> MatchRuleService:
    """Get the global MatchRuleService instance."""
    global _match_rule_service
    if _match_rule_service is None:
        _match_rule_service = MatchRuleService()
    return _match_rule_service


def reset_match_rule_service() -> None:
    """Reset the MatchRuleService instance (for testing)."""
    global _match_rule_service
    _match_rule_service = None
