"""Retry classification, backoff and budgets."""

from __future__ import annotations

import pytest

from ampy3_client.errors import ConfigurationError
from ampy3_client.retry import RetryPolicy


def test_method_retry_matrix() -> None:
    policy = RetryPolicy()
    for method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        assert policy.method_retryable(method)
    assert not policy.method_retryable("POST")
    assert not policy.method_retryable("PATCH")
    assert not policy.method_retryable("PUT")
    assert policy.method_retryable("PUT", retry_safe=True)
    assert not policy.method_retryable("DELETE")
    assert policy.method_retryable("DELETE", retry_safe=True)


def test_condition_retry_matrix() -> None:
    policy = RetryPolicy()
    assert policy.condition_retryable(transport_error=True)
    for status in (429, 502, 503, 504):
        assert policy.condition_retryable(status=status)
    for status in (400, 401, 403, 404, 409, 422, 500, 501):
        assert not policy.condition_retryable(status=status)


def test_backoff_is_bounded_and_jittered() -> None:
    policy = RetryPolicy(base=0.5, cap=2.0)
    assert policy.backoff(1, rand=lambda: 1.0) == 0.5
    assert policy.backoff(3, rand=lambda: 1.0) == 2.0
    assert policy.backoff(3, rand=lambda: 0.0) == 0.0
    with pytest.raises(ValueError):
        policy.backoff(0)


def test_get_retries_transient_statuses() -> None:
    decision = RetryPolicy().decide(
        method="GET", attempts=1, elapsed=0.0, status=503, rand=lambda: 0.5
    )
    assert decision.retry
    assert decision.delay == 0.25


def test_post_never_retries() -> None:
    decision = RetryPolicy().decide(method="POST", attempts=1, elapsed=0.0, status=503)
    assert not decision.retry
    assert "not retryable" in decision.reason


def test_put_retries_only_when_the_operation_is_retry_safe() -> None:
    policy = RetryPolicy()
    assert not policy.decide(method="PUT", attempts=1, elapsed=0.0, status=503).retry
    assert policy.decide(method="PUT", retry_safe=True, attempts=1, elapsed=0.0, status=503).retry


def test_retry_after_is_honoured_and_capped() -> None:
    policy = RetryPolicy(retry_after_cap=10.0)
    decision = policy.decide(method="GET", attempts=1, elapsed=0.0, status=429, retry_after=42.0)
    assert decision.retry
    assert decision.delay == 10.0


def test_attempt_and_elapsed_budgets_stop_retries() -> None:
    policy = RetryPolicy(max_attempts=3, max_elapsed=30.0)
    assert not policy.decide(method="GET", attempts=3, elapsed=0.0, status=503).retry
    assert not policy.decide(method="GET", attempts=1, elapsed=30.0, status=503).retry
    near_budget = policy.decide(
        method="GET", attempts=1, elapsed=29.9, status=503, rand=lambda: 1.0
    )
    assert not near_budget.retry
    assert "budget" in near_budget.reason


def test_transport_errors_are_retryable_for_safe_methods() -> None:
    decision = RetryPolicy().decide(
        method="GET", attempts=1, elapsed=0.0, transport_error=True, rand=lambda: 0.0
    )
    assert decision.retry
    assert decision.reason == "transport error"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_attempts": 0},
        {"max_attempts": True},
        {"max_elapsed": 0},
        {"base": -1},
        {"cap": float("inf")},
        {"retry_after_cap": -1},
    ],
)
def test_invalid_policies_are_rejected(kwargs) -> None:
    with pytest.raises(ConfigurationError):
        RetryPolicy(**kwargs)


def test_retry_after_is_used_only_for_429() -> None:
    policy = RetryPolicy(base=0.5, cap=0.5, retry_after_cap=60.0)
    retry_429 = policy.decide(
        method="GET",
        attempts=1,
        elapsed=0.0,
        status=429,
        retry_after=7.0,
        rand=lambda: 1.0,
    )
    retry_503 = policy.decide(
        method="GET",
        attempts=1,
        elapsed=0.0,
        status=503,
        retry_after=7.0,
        rand=lambda: 1.0,
    )
    assert retry_429.retry
    assert retry_429.delay == 7.0
    assert retry_503.retry
    assert retry_503.delay == 0.5
