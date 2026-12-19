"""Write the frontend node-capability snapshot from the backend NodeRegistry.

    python -m scripts.export_node_capabilities            # rewrite the snapshot
    python -m scripts.export_node_capabilities --check    # exit 1 when stale

The registry is the single source of truth: each handler declares its config
model, input/output handles and match/reference capabilities, and this script
serialises them for the TypeScript contract test
(web/src/features/rules/nodeTypes.test.ts) which compares every curated
config field option/default with the backend JSON schema.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "web" / "src" / "features" / "rules" / "nodeTypes.snapshot.json"


def build_snapshot() -> dict[str, Any]:
    """Return the registry-derived snapshot payload."""
    import src.app.core.nodes  # noqa: F401  (populates the registry)
    from src.app.core.nodes.registry import NodeRegistry

    nodes: dict[str, Any] = {}
    for node_type, caps in NodeRegistry.capability_map().items():
        config_model = caps.config_model
        nodes[node_type] = {
            "name": NodeRegistry.get(node_type).__name__,
            "config_model": config_model.__name__ if config_model is not None else None,
            "config_schema": (
                config_model.model_json_schema() if config_model is not None else None
            ),
            "in_handles": sorted(caps.in_handles),
            "out_handles": sorted(caps.out_handles),
            "emits_match": caps.emits_match,
            "produces_candidates": caps.produces_candidates,
            "accepts_reference": caps.accepts_reference,
        }

    return {
        "_generated_by": "scripts/export_node_capabilities.py (backend NodeRegistry)",
        "types": NodeRegistry.ids(),
        "nodes": nodes,
    }


def render() -> str:
    """Return the exact snapshot file contents."""
    return json.dumps(build_snapshot(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    current = render()
    if "--check" in sys.argv[1:]:
        stored = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if stored != current:
            print(f"{TARGET.relative_to(ROOT)} is stale; run scripts.export_node_capabilities")
            return 1
        return 0
    TARGET.write_text(current, encoding="utf-8", newline="\n")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
