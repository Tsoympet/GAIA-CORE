# Memory System

GAIA's current memory foundation is local-first and divided into three compatible layers:

1. Runtime event memory for orchestration and reflection events.
2. Scoped Phase 4 memory for project, user, session, and timeline records.
3. Durable workspace metadata persisted in local SQLite.

This is a recovery-stage foundation. The opt-in Memory Organism in
`docs/architecture/memory_organism.md` is a separate partial store. It does
not replace the Phase 4 manager described below.

## Current Phase 4 capabilities

The scoped memory manager provides:

- project, user, session, and timeline scopes;
- local in-memory vector indexing and retrieval;
- symbolic fact storage;
- retention-policy checks;
- owner consent grant and revoke state;
- owner export grouped by scope;
- human-reviewable deletion requests;
- deletion of both scoped records and their indexed vector derivatives after approval.

The workspace store provides:

- local SQLite persistence;
- workspace create, list, and get operations;
- JSON metadata storage;
- operator status containing database path, workspace count, and durability state.

## User-facing review APIs

Memory routes:

- `GET /memory/status`
- `POST /memory`
- `GET /memory/review?owner_id=...&scope=...`
- `GET /memory/export/{owner_id}`
- `POST /memory/consent/grant`
- `POST /memory/consent/revoke`
- `POST /memory/deletion-requests`
- `POST /memory/deletion-requests/{request_id}/review`

Workspace routes:

- `GET /workspaces/status`
- `POST /workspaces`
- `GET /workspaces`
- `GET /workspaces/{workspace_id}`

### Cite or dispute a symbolic fact

`POST /memory/facts` still creates a claim, not verified knowledge. To cite an
existing claim, `POST /memory/facts/{fact_id}/evidence` with, for example:

```json
{
  "owner_id": "ada",
  "evidence_id": "inspection-7",
  "source_ref": "inspection-log:7",
  "excerpt": "The valve was closed at 14:05.",
  "contradicts_fact_id": "id-of-the-open-valve-claim"
}
```

Omit `contradicts_fact_id` for supporting evidence alone. If supplied, it
must identify a *different* fact belonging to the same owner. The source
reference is a label, not a URL GAIA fetches. GAIA stores the submitted
excerpt and its receipt time; it does not authenticate the source, infer
contradictions, promote a claim or recalibrate confidence.

`GET /memory/facts/{fact_id}/provenance?owner_id=ada` shows supporting
receipts, receipts challenging the claim, and whether either side explicitly
reported a dispute. Both claims remain unverified. An exact retry using the
same key on the same fact returns the original receipt; a changed payload
gets `409`. Revocation blocks writes and retries (`403`), not review.
Foreign, unowned and missing fact references return the same `404`.

`GET /memory/facts?owner_id=ada` filters the inventory; the legacy no-filter
inventory still lists all claims, including old rows without owners. Owner
ids select data on this local API; they do not authenticate the caller.
Legacy facts acquire no evidence on upgrade. `gaia serve` saves citations
in the existing `--fact-db`; without a fact database they are process-local.
Receipts are immutable through the API, not tamper-proof against database
edits. They are separate from scope deletion and the organism evidence ledger.

## Safety rules

- Revoked consent blocks new memory writes for that owner.
- Deletion is review-gated.
- Approved deletion removes the scoped source record and its indexed derivative.
- Export returns retained records grouped by scope.
- The bootstrap vector store is in-memory and performs no external API calls.
- Workspace persistence uses a local SQLite file and performs no network I/O.
- Simulation memory must remain separate from validated factual memory in later phases.

## Remaining work

- durable SQLite/PostgreSQL persistence for memory records;
- workspace-scoped memory binding and timeline events;
- provenance, confidence, contradiction, and derived-record lineage;
- audit events connected to the security ledger;
- production vector backend adapters;
- complete derived-data deletion across summaries, caches, backups, and future graph stores;
- migration, backup, restore, and integrity-check workflows;
- neural embeddings and calibrated confidence for the partial Memory Organism.
  Preference, identity, and timeline categories now live in that organism.
  Hybrid BM25 + character n-gram retrieval is local to that store.
  Phase 4 scoped memory still does not store them.
