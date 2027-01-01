"""API presentation for integration settings responses."""

from __future__ import annotations

from dataclasses import asdict

from app.models import DispatchArtistTask
from app.schemas.integrations import (
    IntegrationConnectionOut,
    IntegrationManagedTaskOut,
    IntegrationOut,
    IntegrationPreviewResponse,
    IntegrationPushResponse,
    IntegrationResolveResponse,
    IntegrationRetryResponse,
    IntegrationTestResponse,
)
from app.services.integration_domain import (
    ConnectionView,
    IntegrationMetadata,
    PreviewResultView,
    PushAccepted,
    ResolveResultView,
    RetryReset,
    TestResultView,
)


def integration_out(meta: IntegrationMetadata) -> IntegrationOut:
    return IntegrationOut(**asdict(meta))


def connection_out(view: ConnectionView) -> IntegrationConnectionOut:
    # Nested last_reconcile coerces from its dict form in the schema.
    return IntegrationConnectionOut(**asdict(view))


def test_result_out(view: TestResultView) -> IntegrationTestResponse:
    return IntegrationTestResponse(**asdict(view))


def push_out(accepted: PushAccepted) -> IntegrationPushResponse:
    return IntegrationPushResponse(**asdict(accepted))


def preview_out(view: PreviewResultView) -> IntegrationPreviewResponse:
    return IntegrationPreviewResponse(**asdict(view))


def retry_out(reset: RetryReset) -> IntegrationRetryResponse:
    return IntegrationRetryResponse(**asdict(reset))


def resolve_out(view: ResolveResultView) -> IntegrationResolveResponse:
    return IntegrationResolveResponse(**asdict(view))


def managed_task_out(row: DispatchArtistTask) -> IntegrationManagedTaskOut:
    return IntegrationManagedTaskOut.model_validate(row)
