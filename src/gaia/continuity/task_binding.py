"""Find the verified execution environment of a task, not of its latest observer."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from gaia.continuity.codec import json_object
from gaia.continuity.errors import ContinuityIntegrityError
from gaia.continuity.records import Checkpoint
from gaia.continuity.snapshots import ProcessObservation, RepositoryObservation

if TYPE_CHECKING:
    from gaia.continuity.store import ContinuityStore


def task_bindings(
    store: ContinuityStore, db: sqlite3.Connection, ids: set[str]
) -> dict[str, Checkpoint]:
    """Ordinary publications cannot rebind old tasks. Only a verified migration can."""
    bindings: dict[str, Checkpoint] = {}
    if not ids:
        return bindings
    for row in store._published_rows(db):
        cp = store._checkpoint_from_row(row, include_payload=True)
        payload = json_object(cp.payload_json or "")
        present = {t["task_id"] for t in payload["task_runs"]} & ids
        if not present:
            continue
        for task_id in present:
            bindings.setdefault(task_id, cp)
        if "model_migration" not in payload:
            continue
        migration = store._migration_index_on(db, cp, payload)
        if migration is None:
            raise ContinuityIntegrityError("task model migration is not verified")
        if migration.automatic:
            # Old stacks could publish this before a resume completed. It is
            # a valid observation, but it does not attest operator intent.
            continue
        # A migration may only move a task from its own bound environment,
        # never from that of an unrelated task observed in the same journal.
        repository = RepositoryObservation.model_validate(payload["repository"])
        process = ProcessObservation.model_validate(payload["process"])
        target = store._migration_process_on(db, cp, payload, repository, process)
        if (target.model_id, target.model_configuration_sha256) != (
            migration.to_model_id,
            migration.to_model_configuration_sha256,
        ):
            raise ContinuityIntegrityError("migration target model differs from its observation")
        for task_id in present:
            anchor = bindings[task_id]
            old = store._migration_process_on(
                db, anchor, json_object(anchor.payload_json or ""), repository, process
            )
            if (old.model_id, old.model_configuration_sha256) != (
                migration.from_model_id,
                migration.from_model_configuration_sha256,
            ):
                raise ContinuityIntegrityError("migration source differs from task binding")
            bindings[task_id] = cp
    if bindings.keys() != ids:
        raise ContinuityIntegrityError("task has no published checkpoint binding")
    return bindings
