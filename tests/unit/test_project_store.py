import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from gaia.workspaces import SQLiteWorkspaceStore
from gaia.workspaces.project_models import CreateRecord, Requirement, ReviseRecord
from gaia.workspaces.project_store import ProjectConflict


def requirement(title: str) -> Requirement:
    return Requirement(
        kind="requirement", title=title, acceptance="Operator can inspect a revision"
    )


def test_concurrent_retries_and_preconditions(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    first = SQLiteWorkspaceStore(path)
    workspace = first.create("Operator console").workspace_id
    second = SQLiteWorkspaceStore(path)
    create = CreateRecord(operation_id=uuid4(), content=requirement("Revision lookup"))
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(s.projects.create, workspace, create) for s in (first, second)]
        record, replay = (f.result() for f in futures)
    assert record == replay

    def try_revise(store: SQLiteWorkspaceStore, title: str) -> bool:
        update = ReviseRecord(operation_id=uuid4(), expected_revision=1, content=requirement(title))
        try:
            store.projects.revise(workspace, record.record_id, update)
            return True
        except ProjectConflict:
            return False

    with ThreadPoolExecutor(2) as pool:
        results = [
            pool.submit(try_revise, first, "Record lookup"),
            pool.submit(try_revise, second, "Version lookup"),
        ]
    assert sorted(f.result() for f in results) == [False, True]
    assert [c.action for c in first.projects.history(workspace)] == ["revised", "created"]


def test_aborted_create_leaves_no_node_or_consumed_retry(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    store = SQLiteWorkspaceStore(path)
    workspace = store.create("Local project").workspace_id
    request = CreateRecord(operation_id=uuid4(), content=requirement("Recover on retry"))
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TRIGGER simulate_full_disk BEFORE INSERT ON project_changes"
            " BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        store.projects.create(workspace, request)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM project_nodes").fetchone() == (0,)
        db.execute("DROP TRIGGER simulate_full_disk")
    assert store.projects.history(workspace) == []
    assert store.projects.create(workspace, request).revision == 1
    assert len(store.projects.history(workspace)) == 1


def test_newer_schema_is_not_downgraded(tmp_path: Path) -> None:
    path = tmp_path / "workspace.db"
    SQLiteWorkspaceStore(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE project_schema SET version=2")
    with pytest.raises(ValueError, match="unsupported workspace project schema"):
        SQLiteWorkspaceStore(path)
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT version FROM project_schema").fetchone() == (2,)
