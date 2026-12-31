"""Ratchet and parity for the Ampy3 quoin-web adoption (ADR 0030).

The problem envelope, validation flattening, FastAPI response plumbing,
logging field primitives, redaction policy/filter, request-id contextvar/filter
and ASGI request-id middleware come from the exact-pinned ``quoin-web``
package. Ampy3 keeps only host extensions: its status-code catalog, documented
response models, OpenAPI injection, error hierarchy and handler registration,
the exact log vocabulary extension (always-present worker context fields and
``exc_info`` null) and the scoped setup-token exemption.
"""

from __future__ import annotations

import inspect
import tomllib
from pathlib import Path
from typing import Any

import quoin_web
import quoin_web.fastapi
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from quoin_web import ProblemPolicy, status_code
from starlette.exceptions import HTTPException as StarletteHTTPException

import app.api.error_handlers as error_handlers
import app.core.errors as errors
import app.core.http_middleware as http_middleware
import app.core.problems as problems
import app.log_config as log_config
import app.log_redaction as log_redaction
from app.log_config import request_id_var

ROOT = Path(__file__).resolve().parents[1]
EXACT_PIN = "quoin-web[fastapi]==0.1.0"


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _lock() -> dict[str, Any]:
    return tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))


def test_dependency_is_the_exact_published_pin() -> None:
    dependencies = _pyproject()["project"]["dependencies"]
    quoin = [
        dependency
        for dependency in dependencies
        if dependency.lower().replace("_", "-").startswith("quoin-web")
    ]
    assert quoin == [EXACT_PIN]
    assert quoin_web.__version__ == "0.1.0"
    for name in ("requirements.lock", "requirements-dev.lock"):
        assert "quoin-web==0.1.0" in (ROOT / name).read_text(encoding="utf-8")


def test_uv_lock_resolves_quoin_web_from_pypi_not_a_local_path() -> None:
    packages = _lock()["package"]
    matches = [package for package in packages if package["name"] == "quoin-web"]
    assert len(matches) == 1
    package = matches[0]
    assert package["version"] == "0.1.0"
    assert package["source"] == {"registry": "https://pypi.org/simple"}
    artifacts = [package["sdist"], *package["wheels"]]
    assert artifacts
    assert all(
        artifact["url"].startswith("https://files.pythonhosted.org/") for artifact in artifacts
    )
    assert package["wheels"][0]["hash"] == (
        "sha256:b6947d7dacd559bfa2f8a642bbe3af63d1d5e1c3b5489b30effe32ed13c61929"
    )


def test_fastapi_extra_is_satisfied_without_a_major_upgrade() -> None:
    fastapi = next(package for package in _lock()["package"] if package["name"] == "fastapi")
    major, minor, patch = (int(part) for part in fastapi["version"].split("."))
    assert (major, minor, patch) >= (0, 168, 1)
    assert major < 1


def test_problem_module_delegates_to_quoin_web_without_local_duplicates() -> None:
    source = inspect.getsource(problems)
    assert "from quoin_web import" in source
    assert "from quoin_web.fastapi import" in source
    for symbol in (
        "ProblemPolicy",
        "FastAPIProblemConfig",
        "LocationPolicy",
        "_package_problem_payload",
        "_package_problem_response",
        "_package_status_code",
        "_package_status_title",
    ):
        assert symbol in source, symbol
    for duplicate in (
        "HTTPStatus(",
        "json.dumps",
        'b"content-type"',
        'b"application/problem+json"',
    ):
        assert duplicate not in source, duplicate

    assert problems.PROBLEM_CONTENT_TYPE is quoin_web.PROBLEM_CONTENT_TYPE
    assert problems.PROBLEM_TYPE == quoin_web.DEFAULT_PROBLEM_TYPE


def test_host_catalog_policy_and_request_id_context_stay_ampy3_owned() -> None:
    policy = problems._PROBLEM_POLICY
    assert isinstance(policy, ProblemPolicy)
    assert policy.request_id_provider is problems.current_request_id
    for status in (400, 401, 403, 404, 405, 409, 413, 415, 422, 429, 500, 502, 503, 504, 418, 599):
        assert status_code(status, policy=policy) == problems.error_code_for_status(status)
    assert problems._STATUS_CODES[502] == "upstream_unavailable"
    assert problems._STATUS_CODES[504] == "upstream_timeout"

    config = problems._FASTAPI_CONFIG
    assert isinstance(config, quoin_web.fastapi.FastAPIProblemConfig)
    assert config.status_codes == problems._STATUS_CODES
    assert config.validation_location_policy is problems._LOCATION_POLICY
    assert config.unhandled_logger_name == "app.api.error_handlers"

    token = request_id_var.set("corr-adoption")
    try:
        assert problems.current_request_id() == "corr-adoption"
        assert problems.problem_payload(status=400, detail="bad")["request_id"] == "corr-adoption"
    finally:
        request_id_var.reset(token)


def test_validation_location_policy_preserves_ampy3_paths() -> None:
    policy = problems._LOCATION_POLICY
    assert policy.field_for(("body", "items", 0, "name")) == "items.0.name"
    assert policy.field_for(("body", "mapping", "planted-tag-key")) == "mapping.planted-tag-key"
    assert policy.field_for(("query", "path", "limit")) == "limit"
    assert policy.field_for(()) == ""


def test_error_hierarchy_subclasses_quoin_web_app_error() -> None:
    assert issubclass(errors.AppError, quoin_web.fastapi.AppError)
    assert issubclass(errors.NotFoundError, errors.AppError)
    assert errors.UnknownTargetError.code == "unknown_target"
    assert errors.TargetNotConfiguredError.code == "target_not_configured"
    assert errors.RuleConfigError.code == "rule_config_error"

    not_found = errors.NotFoundError("sync 7 not found")
    assert isinstance(not_found, quoin_web.fastapi.AppError)
    assert not_found.status_code == not_found.status == 404
    assert not_found.code == "not_found"
    assert str(not_found) == "sync 7 not found"

    invalid = errors.ValidationFailedError("bad field", details={"base_url": "Invalid URL"})
    assert invalid.status_code == invalid.status == 422
    assert invalid.code == "validation_error"
    assert invalid.errors == [{"field": "base_url", "code": "invalid", "detail": "Invalid URL"}]


def test_error_handlers_use_package_helpers_and_keep_registration_shape() -> None:
    source = inspect.getsource(error_handlers)
    assert "_package_app_error_handler" in source
    assert "_package_validation_error_handler" in source
    assert "from app.core.problems import" in source
    for duplicate in ("def _canonical_errors", "def _clean_field", "json.dumps"):
        assert duplicate not in source, duplicate

    app = FastAPI()
    error_handlers.register_exception_handlers(app)
    assert {
        errors.AppError,
        RequestValidationError,
        StarletteHTTPException,
    } <= set(app.exception_handlers)
    # Ampy3 keeps unhandled 500s in RequestIdMiddleware, not a bare Exception handler.
    assert Exception not in app.exception_handlers


def test_openapi_problem_injection_keeps_host_models_and_422_shape() -> None:
    app = FastAPI()
    error_handlers.register_exception_handlers(app)

    @app.get("/items/{item_id}")
    def get_item(item_id: int) -> dict[str, int]:
        return {"item_id": item_id}

    schema = app.openapi()
    response = schema["paths"]["/items/{item_id}"]["get"]["responses"]["422"]
    assert response == {
        "description": "Validation Error",
        "content": {
            "application/problem+json": {"schema": {"$ref": "#/components/schemas/ProblemDetails"}}
        },
    }
    components = schema["components"]["schemas"]
    assert set(components["ProblemDetails"]["required"]) == {"title", "status", "detail", "code"}
    assert "ProblemFieldError" in components
    assert components["ProblemDetails"]["properties"]["detail"]["type"] == "string"


def test_logging_and_redaction_build_on_quoin_web_with_host_extensions() -> None:
    assert issubclass(log_config.JsonFormatter, quoin_web.JsonFormatter)
    assert log_config.RequestIdFilter is quoin_web.RequestIdFilter
    assert log_config.request_id_var is quoin_web.request_id_var
    assert log_config.RESERVED is quoin_web.RESERVED
    assert log_redaction.RESERVED is quoin_web.RESERVED
    assert issubclass(log_redaction.RedactionFilter, quoin_web.RedactionFilter)
    assert log_redaction.RedactionFilter is not quoin_web.RedactionFilter

    policy = log_redaction.REDACTION_POLICY
    assert isinstance(policy, quoin_web.RedactionPolicy)
    assert len(policy.exemptions) == 1
    exemption = policy.exemptions[0]
    assert isinstance(exemption, quoin_web.LogExemption)
    assert exemption.logger_name == "app.startup"
    assert exemption.message_template == log_redaction._BOOTSTRAP_TEMPLATE
    assert set(quoin_web.CORE_KEYS) <= log_config.CORE_KEYS
    assert {"exc_info", "exception"} <= log_config.CORE_KEYS

    redaction_source = inspect.getsource(log_redaction)
    for package_owned in (
        "import re",
        "re.compile",
        "_SENSITIVE_KEY",
        "_URL_USERINFO",
        "_BEARER",
        "_QUOTED",
        "_QUOTED_SECRET",
        "def filter(",
    ):
        assert package_owned not in redaction_source, package_owned

    config_source = inspect.getsource(log_config)
    for package_owned in (
        "class RequestIdFilter",
        "class RedactionFilter",
        "request_id_var: ContextVar",
        "request_id_var = ContextVar",
    ):
        assert package_owned not in config_source, package_owned


def test_request_id_middleware_wraps_quoin_web_with_host_responder() -> None:
    assert issubclass(http_middleware.RequestIdMiddleware, quoin_web.RequestIdMiddleware)
    assert http_middleware.RequestIdMiddleware is not quoin_web.RequestIdMiddleware
    source = inspect.getsource(http_middleware)
    for local_duplicate in (
        "import uuid",
        "uuid.uuid4",
        "send_with_request_id",
        'b"x-request-id"',
    ):
        assert local_duplicate not in source, local_duplicate
    assert "_request_id_error_responder" in source
    assert "error_responder" in source
