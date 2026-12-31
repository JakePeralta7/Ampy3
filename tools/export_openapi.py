"""Write the API schema the web UI's TypeScript types are generated from.

    python tools/export_openapi.py            # rewrite contracts/openapi-v1.json
    python tools/export_openapi.py --check    # exit 1 when the file is stale

The schema is never served at runtime; this is the only way it leaves the app.
After rewriting it, run `pnpm run gen:api` in web/ to refresh schema.d.ts.

Runs with dummy, non-secret env only (mirroring tests/conftest.py): importing
the app constructs Settings, which requires DATABASE_USERNAME/DATABASE_PASSWORD,
but no database connection is made -- the lifespan never runs here.

Generic deterministic JSON rendering/checks and the write-versus-check export
come from the exact-pinned ``quoin-devtools`` package (``quoin_devtools.openapi``);
Ampy3 keeps its bootstrap env, repo-root paths and SPA catch-all route filter,
and the ``--check`` exit status. The package owns the write/check diagnostics:
``wrote ...`` and ``... is up to date`` go to stdout, stale messages go to
stderr.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

from quoin_devtools.openapi import (
    build_openapi,
    export_openapi,
    render_json,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATABASE_USERNAME", "ampy3-test")
os.environ.setdefault("DATABASE_PASSWORD", "ampy3-test-password")
os.environ.setdefault("APP_ENV", "development")

from app.main import app  # noqa: E402 - needs the repo root and dummy env above

TARGET = ROOT / "contracts" / "openapi-v1.json"


def _drop_spa_catchall() -> None:
    # app/main.py registers serve_spa (GET /{path:path}) only when web/dist
    # exists at import time, so a built local tree would export a schema CI's
    # fresh checkout cannot reproduce. The exported schema is the API surface
    # of a fresh checkout; drop the catch-all (and its static mount cannot
    # appear in OpenAPI) so the output is identical either way.
    for route in list(app.router.routes):
        if getattr(route, "path", "") == "/{path:path}":
            app.router.routes.remove(route)


def _load_app() -> object:
    _drop_spa_catchall()
    return app


def render() -> str:
    return render_json(build_openapi(_load_app))


def _display() -> str:
    return TARGET.relative_to(ROOT).as_posix() if TARGET.is_relative_to(ROOT) else str(TARGET)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    return export_openapi(
        TARGET,
        _load_app,
        check="--check" in arguments,
        display=_display(),
    )


if __name__ == "__main__":
    raise SystemExit(main())
