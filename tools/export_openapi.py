"""Write the API schema the web UI's TypeScript types are generated from.

    python tools/export_openapi.py            # rewrite web/src/api/openapi.json
    python tools/export_openapi.py --check    # exit 1 when the file is stale

The schema is never served at runtime; this is the only way it leaves the app.
After rewriting it, run `pnpm run gen:api` in web/ to refresh schema.d.ts.

Runs with dummy, non-secret env only (mirroring tests/conftest.py): importing
the app constructs Settings, which requires DATABASE_USERNAME/DATABASE_PASSWORD,
but no database connection is made -- the lifespan never runs here.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATABASE_USERNAME", "ampy3-test")
os.environ.setdefault("DATABASE_PASSWORD", "ampy3-test-password")
os.environ.setdefault("APP_ENV", "development")

from src.main import app  # noqa: E402 - needs the repo root and dummy env above

TARGET = ROOT / "web" / "src" / "api" / "openapi.json"


def _drop_spa_catchall() -> None:
    # src/main.py registers serve_spa (GET /{path:path}) only when web/dist
    # exists at import time, so a built local tree would export a schema CI's
    # fresh checkout cannot reproduce. The exported schema is the API surface
    # of a fresh checkout; drop the catch-all (and its static mount cannot
    # appear in OpenAPI) so the output is identical either way.
    for route in list(app.router.routes):
        if getattr(route, "path", "") == "/{path:path}":
            app.router.routes.remove(route)


def render() -> str:
    _drop_spa_catchall()
    return json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"


def main() -> int:
    current = render()
    if "--check" in sys.argv[1:]:
        stored = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if stored != current:
            print(f"{TARGET.relative_to(ROOT)} is stale; run tools/export_openapi.py")
            return 1
        return 0
    TARGET.write_text(current, encoding="utf-8", newline="\n")
    print(f"wrote {TARGET.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
