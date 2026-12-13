"""Additive R4 schema. The original workspace rows and schema remain untouched."""

import sqlite3

_DDL = (
    """
    CREATE TABLE project_nodes (
        workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
        record_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK(kind IN ('requirement', 'decision', 'evidence')),
        created_at TEXT NOT NULL,
        PRIMARY KEY(workspace_id, record_id),
        UNIQUE(workspace_id, record_id, kind)
    )
    """,
    # One ordered log for two event shapes: a full record revision OR a directed link.
    # The source and target FKs include their workspace and kind; neither can be forged.
    """
    CREATE TABLE project_changes (
        sequence INTEGER PRIMARY KEY,
        workspace_id TEXT NOT NULL,
        record_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        at TEXT NOT NULL,
        operation_id TEXT,
        revision INTEGER,
        title TEXT,
        description TEXT,
        detail TEXT,
        target_id TEXT,
        target_kind TEXT,
        relation TEXT,
        FOREIGN KEY(workspace_id,record_id,kind)
            REFERENCES project_nodes(workspace_id,record_id,kind),
        FOREIGN KEY(workspace_id,target_id,target_kind)
            REFERENCES project_nodes(workspace_id,record_id,kind),
        CHECK (
            (revision IS NOT NULL AND revision >= 1 AND operation_id IS NOT NULL
             AND title IS NOT NULL AND description IS NOT NULL AND detail IS NOT NULL
             AND target_id IS NULL AND target_kind IS NULL AND relation IS NULL)
            OR
            (revision IS NULL AND operation_id IS NULL
             AND title IS NULL AND description IS NULL AND detail IS NULL
             AND target_id IS NOT NULL AND target_kind IS NOT NULL AND relation IS NOT NULL
             AND ((kind='decision' AND relation='addresses' AND target_kind='requirement')
               OR (kind='evidence' AND relation='supports'
                   AND target_kind IN ('requirement','decision'))))
        ),
        UNIQUE(workspace_id, operation_id),
        UNIQUE(workspace_id, record_id, revision),
        UNIQUE(workspace_id, record_id, target_id, relation)
    )
    """,
    "CREATE INDEX project_timeline ON project_changes(workspace_id, sequence)",
    "CREATE INDEX project_outgoing ON project_changes(workspace_id, record_id, sequence)",
    "CREATE INDEX project_incoming ON project_changes(workspace_id, target_id, sequence)"
    " WHERE target_id IS NOT NULL",
)


def migrate_project_schema(db: sqlite3.Connection) -> None:
    """Run on a fresh connection inside its commit/rollback context."""
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        "CREATE TABLE IF NOT EXISTS project_schema ("
        "singleton INTEGER PRIMARY KEY CHECK(singleton=1), version INTEGER NOT NULL)"
    )
    row = db.execute("SELECT version FROM project_schema WHERE singleton=1").fetchone()
    if row is None:
        for ddl in _DDL:
            db.execute(ddl)
        db.execute("INSERT INTO project_schema VALUES (1, 1)")
    elif row[0] != 1:
        raise ValueError(f"unsupported workspace project schema version: {row[0]}")

    # Independent extension: no change to the v1 project tables, events, or version.
    # A standalone R4 process can still open and write its original graph.
    db.execute("""
        CREATE TABLE IF NOT EXISTS project_report_pins (
            pin_id TEXT PRIMARY KEY NOT NULL,
            workspace_id TEXT NOT NULL,
            record_id TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'evidence' CHECK(kind='evidence'),
            evidence_revision INTEGER NOT NULL,
            owner TEXT NOT NULL, project TEXT NOT NULL, campaign TEXT NOT NULL,
            revision INTEGER NOT NULL,
            snapshot_sha256 TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(workspace_id, record_id, evidence_revision, owner, project, campaign, revision),
            FOREIGN KEY(workspace_id, record_id, kind)
                REFERENCES project_nodes(workspace_id, record_id, kind),
            FOREIGN KEY(workspace_id, record_id, evidence_revision)
                REFERENCES project_changes(workspace_id, record_id, revision)
        )
    """)
