"""Dockerfile hygiene checked as text (Docker is not used by this suite)."""

from __future__ import annotations

import re
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "Dockerfile"
APP_DOCKERFILE = Path(__file__).resolve().parents[3] / "Dockerfile"
_DIGEST = re.compile(r"@sha256:[0-9a-f]{64}")


def _lines() -> list[str]:
    return [
        line.strip()
        for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def test_every_from_is_digest_pinned() -> None:
    from_lines = [line for line in _lines() if line.startswith("FROM ")]
    assert from_lines
    for line in from_lines:
        assert _DIGEST.search(line), line


def test_base_digest_matches_the_ampy3_app_image() -> None:
    app = APP_DOCKERFILE.read_text(encoding="utf-8")
    digests = set(re.findall(r"python:[\d.]+-slim@sha256:[0-9a-f]{64}", app))
    assert digests
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert any(digest in text for digest in digests)


def test_runs_as_a_non_root_user() -> None:
    user_lines = [line for line in _lines() if line.startswith("USER ")]
    assert user_lines
    assert user_lines[-1].split()[1] != "root"


def test_stdio_only_entrypoint() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "EXPOSE" not in text
    assert 'ENTRYPOINT ["python", "-m", "ampy3_mcp"]' in text
    assert "USER app" in text


def test_build_context_is_the_repository_root() -> None:
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "clients/python" in text
    assert "mcp/ampy3-mcp" in text
