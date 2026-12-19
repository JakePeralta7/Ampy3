"""Ratchet: auth primitives come from the exact-pinned quoin-auth package.

Slice 8 of EAB-1 moved the duplicated primitives (signed CSRF codec, cookie
attribute block, constant-time compare and the setup-token policy) onto
``quoin_auth``. Host policy -- binding, key custody, TTL, cookie names/flags,
session storage and the setup-token process state -- stays in Ampy3.
"""

import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC = REPO_ROOT / "src"
PIN = "quoin-auth==0.1.0"


def _source(relative: str) -> str:
    return (SRC / relative).read_text(encoding="utf-8")


def test_exact_pin_in_project_dependencies():
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    dependencies = pyproject["project"]["dependencies"]
    assert PIN in dependencies
    assert [dep for dep in dependencies if dep.startswith("quoin-auth")] == [PIN]


def test_lockfiles_carry_the_pinned_version():
    uv_lock = (REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert re.search(r'name = "quoin-auth"\nversion = "0.1.0"', uv_lock)
    for name in ("requirements.lock", "requirements-dev.lock"):
        assert "quoin-auth==0.1.0" in (REPO_ROOT / name).read_text(encoding="utf-8")


def test_csrf_module_uses_the_package_codec():
    source = _source("app/auth/csrf.py")
    assert "CsrfCodec(" in source
    assert "constant_time_equals(" in source
    assert "cookie_args(" in source
    for local in ("hmac.", "hashlib", "secrets.compare_digest", "def _sign(", "def _cookie_args("):
        assert local not in source, local


def test_tokens_module_uses_the_package_compare():
    source = _source("app/auth/tokens.py")
    assert "constant_time_equals(" in source
    assert "hmac.compare_digest" not in source


def test_startup_uses_the_package_setup_policy():
    source = _source("app/startup.py")
    assert "SetupTokenPolicy(" in source
    assert "_SETUP_TOKEN_POLICY.mint(" in source
    assert "_SETUP_TOKEN_POLICY.verify(" in source
    assert "_SETUP_TOKEN_POLICY.record_failure(" in source
    assert "secrets.compare_digest" not in source
    assert "secrets.token_urlsafe" not in source
