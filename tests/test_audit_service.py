"""Audit log listing must stay scoped to the caller."""

from src.app.services import audit as audit_service


class _Result:
    def __init__(self, rows: list, total: int = 0) -> None:
        self._rows = rows
        self._total = total

    def scalars(self):
        return self

    def all(self):
        return self._rows

    def scalar_one(self):
        return self._total


class _Session:
    def __init__(self, captured: list) -> None:
        self.captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args) -> bool:
        return False

    async def execute(self, stmt):
        self.captured.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))
        if "count" in str(stmt).lower():
            return _Result([], total=1)
        return _Result([])


async def test_list_logs_scopes_to_the_actor_and_unattributed_rows(monkeypatch):
    captured: list[str] = []
    monkeypatch.setattr(audit_service, "AsyncSessionLocal", lambda: _Session(captured))

    logs, total = await audit_service.list_logs(actor_user_id="u1", limit=10, offset=0)

    assert logs == []
    assert total == 1
    # Both the page query and the count query must carry the same scope.
    assert len(captured) == 2
    for sql in captured:
        assert "actor_user_id = 'u1'" in sql
        assert "actor_user_id IS NULL" in sql


async def test_list_logs_filters_by_event_type(monkeypatch):
    captured: list[str] = []
    monkeypatch.setattr(audit_service, "AsyncSessionLocal", lambda: _Session(captured))

    await audit_service.list_logs(
        actor_user_id="u1", limit=10, offset=0, event_type="sync.completed"
    )

    assert all("event_type = 'sync.completed'" in sql for sql in captured)
