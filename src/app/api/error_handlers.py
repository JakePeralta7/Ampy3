"""Single mapping from domain errors to HTTP responses."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from src.app.core.errors import AppError

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach the domain-error handler to *app*.

    Every service raises :class:`AppError` subclasses instead of
    ``HTTPException``; this is the only place that decides a status code, so
    routes stop inventing their own mappings (and stop mapping unexpected
    exceptions to plausible-looking 4xx responses).
    """

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        payload: dict[str, Any] = {"detail": exc.message}
        if exc.details:
            payload["errors"] = exc.details
        if exc.status_code >= 500:
            logger.error("Domain error on %s %s: %s", request.method, request.url.path, exc.message)
        return JSONResponse(status_code=exc.status_code, content=payload)
