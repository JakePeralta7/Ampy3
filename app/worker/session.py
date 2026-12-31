"""Database session management and async bridge for Celery workers."""

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar

from celery.signals import worker_process_init, worker_shutdown
from sqlalchemy.orm import Session

from app.db import SessionLocal

logger = logging.getLogger(__name__)

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()
_loop_thread: threading.Thread | None = None
_loop_ready: threading.Event = threading.Event()


def _get_run_timeout_seconds() -> int:
    """Get timeout derived from Celery config: soft_time_limit - 3min buffer (min 60s)."""
    from app.worker.app import celery_app

    return max(60, (celery_app.conf.task_soft_time_limit or 3480) - 180)


@worker_process_init.connect
def _init_worker_loop(**kwargs) -> None:
    """Initialize a fresh event loop in each forked worker process.

    Prefork workers inherit the parent's memory but NOT the thread driving the
    event loop. Creating a new loop per process avoids the "inherited dead loop"
    problem where coroutines hang indefinitely on a loop with no driving thread.
    """
    global _loop, _loop_thread
    _loop = asyncio.new_event_loop()
    _loop_thread = threading.Thread(
        target=_loop.run_forever,
        name="ampy-worker-asyncio",
        daemon=True,
    )
    _loop_ready.set()
    _loop_thread.start()
    logger.debug("Initialized worker event loop in process %s", threading.current_thread().ident)


@worker_shutdown.connect
def _shutdown_worker_loop(**kwargs) -> None:
    """Stop the worker's event loop and join the driver thread."""
    global _loop, _loop_thread
    if _loop and not _loop.is_closed():
        _loop.call_soon_threadsafe(_loop.stop)
    if _loop_thread and _loop_thread.is_alive():
        _loop_thread.join(timeout=5)
    logger.debug("Shutdown worker event loop")


def _create_loop() -> None:
    """Create the persistent event loop and its driver thread."""
    global _loop, _loop_thread
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            _loop = asyncio.new_event_loop()
            _loop_thread = threading.Thread(
                target=_loop.run_forever,
                name="ampy-worker-asyncio",
                daemon=True,
            )
            _loop_thread.start()
            logger.debug(
                "Created worker event loop in process %s", threading.current_thread().ident
            )


def _worker_loop() -> asyncio.AbstractEventLoop:
    """Return the persistent event loop for this worker process.

    The loop is created by `_init_worker_loop` via the `worker_process_init`
    signal, which fires once per forked child process. Under pools that do not
    emit that signal (solo/threads), the loop is created lazily on first use.
    """
    global _loop
    if (_loop is None or _loop.is_closed()) and not _loop_ready.wait(timeout=1):
        _create_loop()
    loop = _loop
    if loop is None or loop.is_closed():
        raise RuntimeError("Worker event loop is not running")
    return loop


def run_async(coro):
    """Execute an async coroutine from a sync Celery worker context."""
    loop = _worker_loop()
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        return future.result(timeout=_get_run_timeout_seconds())
    except FuturesTimeoutError:
        future.cancel()
        timeout = _get_run_timeout_seconds()
        raise TimeoutError(f"Coroutine did not complete within {timeout}s") from None


@contextmanager
def session_scope() -> Iterator[Session]:
    """Provide a transactional database session scope.

    Commits on success, rolls back on exception, always closes.
    """
    session = SessionLocal()
    _t0 = time.monotonic()
    try:
        yield session
        session.commit()
        session.expire_all()  # Ensure objects are refreshed on next access
        logger.debug("Session committed in %.2fms", (time.monotonic() - _t0) * 1000)
    except Exception:
        session.rollback()
        logger.debug("Session rolled back", exc_info=True)
        raise
    finally:
        session.close()


class PipelineUOWError(RuntimeError):
    """Pipeline session requested outside an active pipeline unit of work.

    This is the loud forgotten-boundary tripwire (plan.md:277): pipeline
    helpers must run inside ``pipeline_uow()`` (``SyncPipeline.run_target``
    and the single-track match task enter one) so an accidental standalone
    call fails here instead of silently committing through a private
    session. Standalone boundaries that are deliberately outside the
    pipeline (fetch-before-dispatch, post-failure run recording) use
    ``session_scope()`` directly — see those call sites.
    """


_active_pipeline_session: ContextVar[Session | None] = ContextVar(
    "ampy3_pipeline_uow_session", default=None
)
_after_commit_sync_callbacks: ContextVar[list[Callable[[], None]] | None] = ContextVar(
    "ampy3_pipeline_uow_after_commit", default=None
)


def savepoint(db):  # noqa: ANN001, ANN202
    """Per-batch savepoint when the session supports it (real DBs do).

    The single savepoint idiom for the worker pipeline: MatchPhase batches
    and nested-UoW joins both go through here (previously MatchPhase owned
    a private copy of this fallback shape).
    """
    begin_nested = getattr(db, "begin_nested", None)
    if callable(begin_nested):
        return begin_nested()
    return nullcontext()


def active_pipeline_session() -> Session:
    """Return the session bound by the enclosing ``pipeline_uow()``.

    Raises:
        PipelineUOWError: when no pipeline unit of work is active in this
            context (the forgotten-boundary tripwire).
    """
    session = _active_pipeline_session.get()
    if session is None:
        raise PipelineUOWError(
            "Pipeline session requested outside an active pipeline unit of work. "
            "Enter pipeline_uow() first (SyncPipeline.run_target and the "
            "single-track match task do); standalone boundaries that are "
            "deliberately outside the pipeline use session_scope() directly."
        )
    return session


# Generic (non-pipeline) name for the same tripwire accessor: sync service
# helpers that participate in a unit of work (services/audit.log_event_sync,
# services/scheduler._create_failed_run_sync) resolve the bound session
# through unit_of_work() below, whose generic name this mirrors. The
# pipeline-specific names above stay as the canonical spellings for the
# worker pipeline itself; behaviour is identical (T61b extraction-lite).
active_uow_session = active_pipeline_session


def has_active_pipeline_session() -> bool:
    """Whether an enclosing pipeline/sync unit of work owns the commit."""
    return _active_pipeline_session.get() is not None


def register_after_pipeline_commit(callback: Callable[[], None]) -> None:
    """Run *callback* after the outermost pipeline/sync UoW commits.

    Joined boundaries defer to the outermost boundary so callbacks never fire
    for a rolled-back transaction.
    """
    callbacks = _after_commit_sync_callbacks.get()
    if callbacks is None:
        raise PipelineUOWError(
            "register_after_pipeline_commit() called outside an active pipeline unit of work"
        )
    callbacks.append(callback)


def _run_after_pipeline_commit_callbacks(callbacks: list[Callable[[], None]]) -> None:
    for callback in callbacks:
        try:
            callback()
        except Exception:
            logger.warning("Pipeline UoW after-commit callback failed", exc_info=True)


@contextmanager
def pipeline_session() -> Iterator[Session]:
    """Join the active pipeline UoW: yield its shared session as-is.

    No commit, rollback, or close on exit — the outermost ``pipeline_uow()``
    owns the boundary. Durability checkpoints inside the pipeline (MatchPhase
    per-batch promotion, FinalizePhase auditable-counts commit) are explicit
    ``db.commit()`` calls on this shared session, preserving their documented
    semantics; see the T61a report for why those checkpoints are intentional.
    """
    yield active_pipeline_session()


@contextmanager
def pipeline_uow(session_factory=None) -> Iterator[Session]:  # noqa: ANN001
    """Unit-of-work-lite boundary for the worker pipeline.

    Outermost entry opens a session, binds it to a contextvar, yields it,
    and commits exactly once on successful exit (rolling back on any
    exception, always closing). Nested entry joins the outer transaction
    through a savepoint (``savepoint()``): no inner commit, and an inner
    exception rolls back to the savepoint so the outer block can catch it
    and continue with a usable session.

    ``expire_on_commit`` disposition: keep ``True``. The sync factory
    (``SessionLocal`` in ``app/db.py``) deliberately retains the global
    default recorded in the Task 13 audit — pipeline callers are written
    around expiry (ids captured before commit, rows refetched after) — so
    this boundary mirrors ``session_scope()`` (commit, then ``expire_all()``)
    and does not flip any session default. ``session_factory`` is injectable
    for tests; the default resolves the module-global ``SessionLocal`` at
    entry time, exactly like ``session_scope()``.
    """
    existing = _active_pipeline_session.get()
    if existing is not None:
        with savepoint(existing):
            yield existing
        return
    factory = session_factory if session_factory is not None else SessionLocal
    session = factory()
    token = _active_pipeline_session.set(session)
    callbacks: list[Callable[[], None]] = []
    cb_token = _after_commit_sync_callbacks.set(callbacks)
    _t0 = time.monotonic()
    try:
        yield session
        session.commit()
        session.expire_all()
        logger.debug("Pipeline UoW committed in %.2fms", (time.monotonic() - _t0) * 1000)
    except Exception:
        session.rollback()
        logger.debug("Pipeline UoW rolled back", exc_info=True)
        raise
    finally:
        _after_commit_sync_callbacks.reset(cb_token)
        _active_pipeline_session.reset(token)
        session.close()
    _run_after_pipeline_commit_callbacks(callbacks)


# Alias: both names are used in prose for the same boundary.
unit_of_work = pipeline_uow
