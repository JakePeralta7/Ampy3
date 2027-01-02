"""Adoption, parity and golden-fixture tests for Ampy3's redaction hook.

Ampy3's part of the shared observability core (XAPP-05) now uses the
exact-pinned ``quoin-web`` redaction policy/filter. ``app/log_redaction.py``
keeps only the host-owned policy piece (the exact setup-token log exemption)
and thin wrappers; it never imports from ``app``. ``app/log_config.py``
re-exports the public names the JSON formatter, handlers and uvicorn config
still use.

The fleet fixtures are the URL/DSN/secret vocabulary also pinned by
Dossier (tests/test_log_redaction.py), mcp-gateway
(tests/static/test_logging_redaction.py) and Dispatch
(tests/test_log_redaction.py): they pin current behavior, not a license to
change the policy.
"""

from __future__ import annotations

import ast
import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import quoin_web

from app import __version__, log_config, log_redaction
from app.log_redaction import (
    RESERVED,
    RedactionFilter,
    _is_bootstrap_emission,
    redact_text,
    redact_value,
)

APP_ROOT = Path(__file__).resolve().parents[1] / "app"
REDACTION_OWNER = "log_redaction.py"

#: Host-owned symbols defined in app/log_redaction.py (the thin policy
#: wrappers/exemption). The credential regexes and filter algorithm belong to
#: quoin-web and must not be duplicated locally.
HOST_REDACTION_SYMBOLS = {
    "_BOOTSTRAP_LOGGER",
    "_BOOTSTRAP_TEMPLATE",
    "_BOOTSTRAP_EXEMPTION",
    "REDACTION_POLICY",
    "_is_bootstrap_emission",
    "redact_text",
    "redact_value",
    "RedactionFilter",
}

#: Package-owned rule/filter symbols that must not be redefined in app/.
PACKAGE_REDACTION_SYMBOLS = {
    "RESERVED",
    "_SENSITIVE_KEY",
    "_SENSITIVE_VALUE",
    "_URL_USERINFO",
    "_BEARER",
    "_QUOTED",
    "_QUOTED_SECRET",
    "_redact_quoted",
}


def _defined_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def _resolved_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    resolved: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            resolved.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = "." * node.level + (node.module or "")
            if module:
                resolved.add(module)
            for alias in node.names:
                resolved.add(f"{module}.{alias.name}" if module else alias.name)
    return resolved


# --------------------------------------------------------------- ownership


@pytest.mark.slow
def test_redaction_ownership_is_thin_host_policy_over_quoin_web() -> None:
    owners: dict[str, set[str]] = {}
    package_duplicates: dict[str, set[str]] = {}
    for path in sorted(APP_ROOT.rglob("*.py")):
        defined = _defined_names(ast.parse(path.read_text(encoding="utf-8")))
        owned = defined & HOST_REDACTION_SYMBOLS
        if owned:
            owners.setdefault(path.name, set()).update(owned)
        duplicates = defined & PACKAGE_REDACTION_SYMBOLS
        if duplicates:
            package_duplicates.setdefault(path.name, set()).update(duplicates)

    assert set(owners) == {REDACTION_OWNER}, f"redaction symbols defined in {owners}"
    assert owners[REDACTION_OWNER] == HOST_REDACTION_SYMBOLS
    assert package_duplicates == {}, (
        f"package-owned redaction symbols redefined: {package_duplicates}"
    )


def test_log_config_reexports_the_public_hook() -> None:
    assert log_config.redact_text is log_redaction.redact_text
    assert log_config.redact_value is log_redaction.redact_value
    assert log_config.RedactionFilter is log_redaction.RedactionFilter
    assert log_config.RESERVED is log_redaction.RESERVED
    assert log_redaction.RESERVED is quoin_web.RESERVED


def test_host_policy_wraps_quoin_web_with_only_the_setup_token_exemption() -> None:
    assert isinstance(log_redaction.REDACTION_POLICY, quoin_web.RedactionPolicy)
    exemptions = log_redaction.REDACTION_POLICY.exemptions
    assert len(exemptions) == 1
    exemption = exemptions[0]
    assert isinstance(exemption, quoin_web.LogExemption)
    assert exemption.logger_name == log_redaction._BOOTSTRAP_LOGGER == "app.startup"
    assert exemption.message_template == log_redaction._BOOTSTRAP_TEMPLATE
    assert issubclass(RedactionFilter, quoin_web.RedactionFilter)
    assert RedactionFilter is not quoin_web.RedactionFilter


def test_redaction_module_imports_only_stdlib_and_quoin_web() -> None:
    imports = _resolved_imports(APP_ROOT / REDACTION_OWNER)

    assert not {name for name in imports if name == "app" or name.startswith("app.")}, imports
    roots = {name.split(".")[0] for name in imports}
    allowed = set(sys.stdlib_module_names) | {"quoin_web"}
    assert roots <= allowed, roots - allowed


# ------------------------------------------------------------ golden text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "connect postgres://user:hunter2@db/app",
            "connect postgres://user:[REDACTED]@db/app",
        ),
        ("Bearer sk-live-abc.DEF_123", "Bearer [REDACTED]"),
        ("password=hunter2 user=alice", "password=[REDACTED] user=alice"),
        ("api_key: abc123", "api_key: [REDACTED]"),
        ("short 'identifier' stays", "short 'identifier' stays"),
        ("request handled in 12ms", "request handled in 12ms"),
    ],
)
def test_redact_text_golden(raw: str, expected: str) -> None:
    assert redact_text(raw) == expected


@pytest.mark.parametrize(
    ("raw", "secret"),
    [
        # URL userinfo and a full DSN.
        ("postgresql://dispatch:hunter2@db:5432/dispatch", "hunter2"),
        ("DATABASE_URL=postgresql://dispatch:hunter2@db:5432/dispatch", "hunter2"),
        ("database_url=postgres://user:hunter2@db/app", "hunter2"),
        # Key/value secrets, including the fleet-added key vocabulary.
        ("master_key=abc123", "abc123"),
        ("client_secret=s3cr3t", "s3cr3t"),
        ("Authorization=Bearer abc.def-123", "abc.def-123"),
        ("dispatch_session=xyzsecret", "xyzsecret"),
        ("csrf=csrfsecret1", "csrfsecret1"),
        ("private_key=abc123", "abc123"),
        ("session=sesssecret1", "sesssecret1"),
        ("postgres://user:hunter@2@db/app", "hunter@2"),
        # Quoted literals that name a secret.
        ('value "my token is hunter2" end', "hunter2"),
    ],
)
def test_redact_text_fleet_fixture_vocabulary(raw: str, secret: str) -> None:
    redacted = redact_text(raw)
    assert secret not in redacted, redacted
    assert "[REDACTED]" in redacted


def test_redact_text_leaves_plain_text_alone() -> None:
    text = "GET /api/v1/tasks/6f1c -> 200 in 12.5ms"
    assert redact_text(text) == text


# ------------------------------------------------------------ golden value


def test_redact_value_golden() -> None:
    value = {
        "api_key": "x",
        "note": "token=abc",
        "nested": {"password": "y"},
        "items": ["secret=z"],
        "ok": 3,
    }
    assert redact_value(value) == {
        "api_key": "[REDACTED]",
        "note": "token=[REDACTED]",
        "nested": {"password": "[REDACTED]"},
        "items": ["secret=[REDACTED]"],
        "ok": 3,
    }


def test_redact_value_keeps_container_types_and_scalars() -> None:
    redacted = redact_value(("token=abc", 1, True, None))
    assert isinstance(redacted, tuple)
    assert redacted == ("token=[REDACTED]", 1, True, None)


# ----------------------------------------------------------------- filter


def _record(
    *,
    name: str = "ampy3.test",
    level: int = logging.INFO,
    msg: str = "hello",
    args: tuple[object, ...] | dict[str, object] | None = None,
    created: float | None = None,
    exc_info: Any = None,
) -> logging.LogRecord:
    record = logging.LogRecord(name, level, __file__, 1, msg, args, exc_info)
    if created is not None:
        record.created = created
    return record


def _payload(record: logging.LogRecord) -> dict[str, Any]:
    return json.loads(log_config.JsonFormatter().format(record))


def test_filter_redacts_tuple_arguments() -> None:
    record = _record(msg="%s", args=("password=hunter2",))
    assert RedactionFilter().filter(record) is True
    assert record.args == ("password=[REDACTED]",)


def test_filter_redacts_dict_arguments() -> None:
    record = _record(msg="%(api_key)s", args=({"api_key": "abc123"},))
    assert RedactionFilter().filter(record) is True
    assert record.args == {"api_key": "[REDACTED]"}


def test_filter_redacts_secret_extras_only() -> None:
    record = _record()
    record.api_key = "abc123"
    record.note = "plain note"
    record.request_id = "corr-123"
    assert RedactionFilter().filter(record) is True
    assert record.api_key == "[REDACTED]"
    assert record.note == "plain note"
    assert record.request_id == "corr-123"


# -------------------------------------------------------------- formatter


def test_formatter_redacts_exception_text() -> None:
    try:
        raise ValueError("boom api_key=abc123")
    except ValueError:
        exc_info = sys.exc_info()
    payload = _payload(_record(msg="failed", exc_info=exc_info))
    assert "api_key=abc123" not in str(payload["exc_info"])
    assert "api_key=[REDACTED]" in str(payload["exc_info"])


def test_golden_non_sensitive_log_line_is_unchanged() -> None:
    created = datetime(2026, 12, 15, 1, 2, 3, 456000, tzinfo=UTC).timestamp()
    record = _record(
        msg="wrote 3 events to valkey",
        created=created,
    )
    record.sink = "valkey"
    record.count = 3
    expected = {
        "timestamp": "2026-12-15T01:02:03.456Z",
        "level": "INFO",
        "logger": "ampy3.test",
        "service": "ampy3",
        "version": __version__,
        "message": "wrote 3 events to valkey",
        "task_id": "-",
        "task_name": "-",
        "sync_id": "-",
        "target_id": "-",
        "sink": "valkey",
        "count": 3,
        "exc_info": None,
    }

    line = log_config.JsonFormatter().format(record)

    assert json.loads(line) == expected
    assert line == json.dumps(expected, ensure_ascii=False, default=str)


# ------------------------------------------------- setup-token exemption


def test_bootstrap_exemption_unit() -> None:
    logger = log_redaction._BOOTSTRAP_LOGGER
    template = log_redaction._BOOTSTRAP_TEMPLATE
    assert _is_bootstrap_emission(_record(name=logger, msg=template, args=("tok",)))
    assert not _is_bootstrap_emission(_record(name="ampy3.test", msg=template, args=("tok",)))
    assert not _is_bootstrap_emission(
        _record(name=logger, msg="setup_token=%s other_token=%s", args=("a", "b"))
    )
