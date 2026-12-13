# Workspace project graph (R4, partial)

In Mission Control, open **Projects**, select or create a workspace, then record a
requirement and its acceptance criterion. Record the decision that addresses it and
the evidence that supports it. Inspect a record to see its incoming and outgoing
links. A revision preserves the prior text; searching shows only current records.

The local API and desktop share the existing `SQLiteWorkspaceStore` at
`.gaia/workspaces.sqlite3` (relative to the backend's working directory). Restart
the runtime from the same directory to reopen the same projects. There is no
new service, indexer, model, or dependency.

## HTTP contract

The existing `/workspaces` routes still work. `POST /workspaces` optionally accepts
a caller-generated UUID `workspace_id`; retrying the same descriptor returns the
same workspace. Omitting it retains the existing server-generated ID behavior.

Below, `P` means `/workspaces/{workspace_id}/project`. All mutations are `POST`
and return the committed result as JSON. For example, send this to `P/records`:

```json
{
  "operation_id": "56634135-e06d-422c-9c70-4d61d47fb480",
  "content": {
    "kind": "requirement",
    "title": "Offline inspection",
    "acceptance": "An operator can reopen this project after restarting the runtime."
  }
}
```

- `POST P/records`: content has a title, optional description, and **one** required
  kind-specific field: `acceptance` (requirement), `rationale` (decision), or `source`
  (evidence). A source is an operator-entered citation; GAIA does not fetch files/URLs,
  run commands, verify a claim, or copy data into the R3 evidence ledger.
- `POST P/links`: `{source_id, relation, target_id}`. A decision `addresses` a
  requirement; evidence `supports` a requirement or decision. Both IDs must belong to
  this workspace. The same directed edge returns its original timestamp on retry.
- `GET P/records/{id}`: current full record plus links incident on either end.
- `GET P/records?kind=decision&q=offline&limit=100&offset=0`: literal Unicode
  case-folded substring search across title, description and kind-specific text,
  in stable creation order. `kind` and `q` can be used independently.
- `POST P/records/{id}/revisions`: send a fresh `operation_id`, the `expected_revision`
  you inspected, and the complete replacement `content`. The initial revision is 1.
  Stale edits conflict; refresh and reconcile before submitting a new change.
  Kind changes and empty/no-op revisions are rejected.
- `GET P/history`: newest-first events containing the complete record as it was
  written or the added edge. Filter with `record_id` (includes both ends of a
  link); page with `before=<last sequence on page>`. Both list endpoints default
  to 100 and accept `limit=1..200`. Sequence numbers are opaque ordering cursors.

Generate one `operation_id` per create/revision intent and retain it across
network retries. Even after later edits or a process restart, an identical replay
returns the original snapshot, not an extra revision. Reusing the key with a
different payload, target or precondition returns 409. Invalid content/edges
return 422 and out-of-scope/missing records or workspaces return 404. Graph
operations are scoped to one workspace; that scope is not user authentication.

## Cite an accepted research report

Start the runtime with the same research database used for the
[offline catalog inquiry](../../examples/research-campaign/README.md), for example
`gaia serve --research-db .gaia/catalog-demo.sqlite3`. In **Projects**, select
your destination workspace and open an **evidence** record. Use its research
reports panel to look up owner `ana`, research project `catalog`, campaign
`trial`. Preview revision 1 to see why changes were requested; preview the accepted
revision 2 and pin it. Use the evidence record's existing **supports** link to
connect it to a requirement or decision.

The research namespace is explicitly selected; it is not guessed from a
workspace name or UUID. The server verifies the frozen baseline, source hashes,
findings, exact snapshot digest and accepted review. The pin contains only
coordinates and creation time, **not** source bodies, findings, review notes,
or a copy of the workspace. An accepted report may itself document incomplete
or conflicting findings. Pinning does not endorse a hypothesis.

With `B = P/records/{evidence_id}/report-pins`:

- `POST B`: `{owner, project, campaign, revision, snapshot_sha256, evidence_revision}`.
  `revision` is the report revision; `evidence_revision` must be the current
  record revision for a new pin. An identical retry returns the original pin,
  even after a later edit. Missing IDs return 404, non-evidence destinations
  return 422, and stale revisions, mismatched digests or unaccepted reviews
  return 409. Corrupt stored research fails verification rather than being cited.
- `GET B`: list this record's durable pins, each with its own `pin_id` and the
  **original** evidence revision. A later edit doesn't move its citation.
- `GET B/{pin_id}/text`: re-read and re-verify the pinned revision from the
  research store, then return a plain-text report. A pin can be listed with
  the research store offline, but it is not an offline copy of the report.

The independent citation table adds no new variant to R4's existing record,
edge, or history responses. Backup both SQLite stores to preserve resolvable
citations. Scopes are trusted-local namespaces, not authenticated identities;
integrity checks do not attest authorship.

## Storage and limits

Opening a pre-R4 database transactionally adds version 1 project tables without
rewriting any workspace descriptor. Unknown project schema versions are refused.
Each graph write, retry key, and history entry commit together. Foreign keys
include workspace and kind; a unique constraint binds each revision and edge.
Links attach to a stable record identity, **not** to one revision. History is
append-only through the API, not tamper-proof against someone who owns the file.
Use SQLite's online backup API (or stop the backend before copying the database)
to back up the **whole** workspace store. Restore that backup with the backend
stopped. A pre-upgrade backup also restores the pre-R4 state.

This is not full R4. Objectives, repository/file graphs, general dependencies,
risks, test records, questions and next actions are not modeled here. Project-wide
named versions/diffs, source ingestion and verification, retraction/deletion,
selective restore/rollback and per-principal access control are also outstanding.
