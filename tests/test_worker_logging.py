"""Unit tests for worker logging context helpers (app/worker/log.py)."""

import json
import logging

import pytest

from app.log_config import JsonFormatter, TaskContextFilter, task_context
from app.worker.log import task_scope, update_log_context


def test_update_log_context_merges_fields():
    token = task_context.set({})
    try:
        update_log_context(task_id="t-1", sync_id=7, target_id="Plex")
        update_log_context(task_name="sync_target_task")

        assert task_context.get() == {
            "task_id": "t-1",
            "task_name": "sync_target_task",
            "sync_id": "7",
            "target_id": "Plex",
        }
    finally:
        task_context.reset(token)


def test_update_log_context_keeps_existing_fields():
    token = task_context.set({"task_id": "t-1", "sync_id": "7"})
    try:
        update_log_context(target_id="Jellyfin")

        assert task_context.get()["task_id"] == "t-1"
        assert task_context.get()["sync_id"] == "7"
        assert task_context.get()["target_id"] == "Jellyfin"
    finally:
        task_context.reset(token)


def test_update_log_context_converts_int_sync_id():
    token = task_context.set({})
    try:
        update_log_context(sync_id=42)
        assert task_context.get()["sync_id"] == "42"
    finally:
        task_context.reset(token)


def test_task_scope_restores_previous_context():
    previous = {"task_id": "outer"}
    token = task_context.set(previous)
    try:
        with task_scope(task_id="inner", sync_id=42):
            assert task_context.get()["task_id"] == "inner"
            assert task_context.get()["sync_id"] == "42"

        assert task_context.get() == previous
    finally:
        task_context.reset(token)


def test_task_scope_restores_previous_context_on_exception():
    previous = {"task_id": "outer", "sync_id": "1"}
    token = task_context.set(previous)
    try:
        with (
            pytest.raises(RuntimeError, match="boom"),
            task_scope(task_id="inner", sync_id=99, target_id="Plex"),
        ):
            update_log_context(task_name="sync_target_task")
            raise RuntimeError("boom")

        assert task_context.get() == previous
    finally:
        task_context.reset(token)


def test_task_scope_does_not_leak_sync_id_after_exit():
    # Regression: a task_scope that sets sync_id (and a nested
    # update_log_context that overwrites it) must not leak into the next task.
    token = task_context.set({})
    try:
        with task_scope(task_id="t-1", sync_id=55, target_id="Plex"):
            update_log_context(sync_id=99)
            assert task_context.get()["sync_id"] == "99"

        ctx = task_context.get({})
        assert ctx == {}
        assert "sync_id" not in ctx
    finally:
        task_context.reset(token)


def test_task_scope_context_is_emitted_in_host_json_vocabulary():
    record = logging.LogRecord(
        "worker.test",
        logging.INFO,
        __file__,
        1,
        "sync finished",
        (),
        None,
    )
    with task_scope(
        task_id="t-7",
        task_name="sync_target_task",
        sync_id=42,
        target_id="Plex",
    ):
        assert TaskContextFilter().filter(record) is True

    payload = json.loads(JsonFormatter().format(record))
    assert payload["message"] == "sync finished"
    assert payload["task_id"] == "t-7"
    assert payload["task_name"] == "sync_target_task"
    assert payload["sync_id"] == "42"
    assert payload["target_id"] == "Plex"
    assert payload["exc_info"] is None
    assert "request_id" not in payload


def test_worker_context_fields_default_to_dash_outside_a_task():
    record = logging.LogRecord(
        "worker.test",
        logging.INFO,
        __file__,
        1,
        "idle",
        (),
        None,
    )
    assert TaskContextFilter().filter(record) is True
    payload = json.loads(JsonFormatter().format(record))
    assert payload["task_id"] == "-"
    assert payload["task_name"] == "-"
    assert payload["sync_id"] == "-"
    assert payload["target_id"] == "-"
