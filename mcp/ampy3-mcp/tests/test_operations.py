"""The declarative tool table: coverage, annotations and invariants."""

from __future__ import annotations

import pytest
from ampy3_client import Scope, default_registry

from ampy3_mcp import operations


def test_table_is_valid() -> None:
    operations.validate()


def test_counts_match_the_design() -> None:
    assert len(operations.READ_TOOLS) == 28
    assert len(operations.WRITE_TOOLS) == 16
    assert len(operations.ALL_TOOLS) == 44


def test_names_and_operations_are_unique() -> None:
    names = [spec.name for spec in operations.ALL_TOOLS]
    operation_ids = [spec.operation_id for spec in operations.ALL_TOOLS]
    assert len(set(names)) == len(names)
    assert len(set(operation_ids)) == len(operation_ids)


def test_every_spec_maps_to_a_client_operation() -> None:
    registry_ids = set(default_registry().ids())
    for spec in operations.ALL_TOOLS:
        assert spec.operation_id in registry_ids


def test_reads_are_get_and_writes_are_write_scoped() -> None:
    for spec in operations.READ_TOOLS:
        declared = operations.operation(spec.operation_id)
        assert declared.method == "GET", spec.name
        assert declared.required_scope is Scope.READ, spec.name
    for spec in operations.WRITE_TOOLS:
        declared = operations.operation(spec.operation_id)
        assert declared.required_scope is Scope.WRITE, spec.name


def test_destructive_tools_require_confirmation() -> None:
    destructive = [spec for spec in operations.ALL_TOOLS if spec.annotation == "WRITE_DESTRUCTIVE"]
    assert {spec.name for spec in destructive} == {
        "delete_schedule",
        "bulk_delete_schedules",
        "delete_match_rule",
    }
    assert all(spec.confirm for spec in destructive)


def test_confirm_only_on_destructive_tools() -> None:
    for spec in operations.ALL_TOOLS:
        if spec.confirm:
            assert spec.annotation == "WRITE_DESTRUCTIVE", spec.name


def test_read_and_write_operation_sets_are_disjoint() -> None:
    assert operations.read_operation_ids() & operations.write_operation_ids() == frozenset()


def test_tools_cover_the_whole_bearer_registry() -> None:
    exposed = operations.read_operation_ids() | operations.write_operation_ids()
    assert exposed == frozenset(default_registry().ids())


def test_spec_for_name() -> None:
    assert operations.spec_for_name("get_version").operation_id == "system.version"
    with pytest.raises(KeyError):
        operations.spec_for_name("no_such_tool")
