# Cognitive Continuity (R2, partial)

Cognitive continuity keeps a hash-linked journal of kernel goals, working
context, and task state on the local machine so a restarted process can inspect
what happened and resume only when that is safe.

`KernelStore` is the live goal, context, and budget store. It is always
attached (`:memory:` in tests, `.gaia/kernel.sqlite3` for the CLI). The
continuity journal is optional and sits on top of that store. Pass
`continuity_path` or `--continuity-db` to record task transitions, redacted
context, checkpoints, and crash recovery. On startup the kernel hydrates
`KernelStore` first. When a journal is configured, recovery overlays live
goals and contexts, then those live rows are written back to `KernelStore`.

## What is durable

- Goals, bounded working context, and task runs in a local SQLite file.
- An explicit task state machine:
  `created → classified → planned → approved_if_required → executing → verifying → completed`,
  plus `blocked`, `waiting_for_user`, `cancelled`, `failed`, `quarantined`,
  `rolled_back`, and `interrupted`.
- Append-only transition history.
- Hash-linked checkpoints published in one SQLite transaction.
- Work branches that record a parent checkpoint, snapshot hashes, model
  configuration, and tool policy.
- Approval audit events that are marked non-reusable.
- Read-only repository and process observations linked to the checkpoint that
  recorded them. The git worktree itself is not stored.

## Recovery rules

Opening a runtime with a continuity path recovers the journal before new work
starts:

- Draft checkpoints that were never published are quarantined.
- Published checkpoints whose payload does not match the stored digest are
  quarantined. The hash chain is not treated as proof of cryptographic
  immutability.
- Goals left `active`, and tasks left `executing` or `verifying`, become
  `interrupted`. They are not continued automatically.
- `approved_if_required` becomes `waiting_for_user`. Approval does not survive
  restart.
- Sensitive metadata and context keys (`approval_token`, `api_key`, `password`,
  and similar names) are redacted before they are stored and again on recovery.
- A second live process that holds the journal lock is not interrupted.

Both resume routes recheck the saved objective and capabilities before clearing
an interrupt or changing the task. Capabilities that name permissions (such as
`file.read`) must still be allowed by the live permission manager. Routing
labels such as `reasoning` do not require a grant. This is a goal-level check:
the goal does not identify a concrete file or tool target, so a scoped grant
alone or a blanket grant with a newer denial is insufficient. A waiting task also
requires the current process's approval for the action fingerprint; neither a
stored approval event nor a new grant of a different permission suffices.

A rerun keeps the counters already charged to this goal. Its limits are the
minimum of the saved limits, the current runtime's configured limits, and any
fields supplied in the optional `budget` request. Admission checks that the
remaining allowance covers the deterministic plan's steps and model calls,
its working context and memory writes, and that wall time remains. Actual
elapsed time is still metered during execution. An existing exhaustion marker
or a missing budget ledger prevents resume. With only a durable journal, the
kernel restores the task's last recorded budget instead of creating a fresh one.

A refused resume returns HTTP 409 with a reason; the goal, task, budget,
pending interrupts, and execution history remain unchanged. Permission checks
still write security audit entries. Retry after correcting the cause.

## Sessions

A configured runtime persists the session id, user id, workspace id, creation
time, and metadata when a task is submitted. Restart restores those fields.
Secret metadata keys are redacted before they are stored and again on recovery.
Approval grants are not part of the session record.

Published checkpoints since v2 include session rows. Rollback restores redacted
metadata only if the session's user, workspace and creation time still match;
it never reassigns identity or drops sessions created later. If an old checkpoint
has no session section, current sessions remain in place.

## Schema

Schema version 5 is applied automatically. Version 2 adds `workspace_id` and
`metadata_json` to `sessions`. Version 3 adds repository and process
observation tables. Version 4 is compatible with the earlier recovery stack's
model-migration table. Version 5 adds a pending restore receipt linking
the journal commit to its live-kernel projection. Older published bytes and
digests are not rewritten. `rollback_schema(2)` drops observation and migration
indexes and keeps checkpoint payloads. Re-opening the database
rebuilds the observation rows from those payloads. `rollback_schema(1)` drops
the version 2 session columns and keeps the version 1 session id, user id, and
creation time. `rollback_schema(0, force=True)` drops continuity tables.
Rollback below the current version is refused while published checkpoints
exist unless `force` is set, because a downgrade can destroy history. Export
an audit bundle first.

Live goal deletion removes the working rows and writes a tombstone with the
goal id and reason. It does not rewrite published checkpoints.

## Verified restore and model changes

`POST /kernel/continuity/rollback` accepts `{"checkpoint_id":"…","expected_head_id":"…"}`.
Use the `published_head` from the status response as the optional precondition.
After a successful guarded restore, an exact retry against its receipt returns
the same checkpoint without undoing newly granted approvals. If the head has
advanced again the request conflicts (`409`). Earlier clients may still send
only `checkpoint_id`; that requests a new rollback, not a replay. Branch
materialization uses the same path and accepts `expected_head_id` in the query.
Both require the current `kernel.admin` permission for the source checkpoint.

A rollback removes later goals, not external effects. It verifies the full chain,
source revision, current session/action bindings, observed clean repository and
model/policy. It refuses to resurrect a removed goal, reverse a terminal or
waiting decision, erase kernel-only work, restore while a run is active, or
restore unfinished work without a verifiable environment and current budget.
When the same goal has surviving budget ledgers, each counter takes the maximum,
limits take the minimum, and exhaustion persists. It does not import permission
rules, revive a process or restore an approval. It expires prior approvals
and preserves the global interrupt latch. Resume is a separate admitted run.

The normalized journal rows, hash-linked child checkpoint, and marker for the
live kernel commit are written together. The kernel projection is another
atomic SQLite transaction. If the process stops between commits, restart
completes the marked projection before accepting work. A different kernel DB
path or a divergent kernel state is not silently overwritten.

`POST /kernel/continuity/model-migrations` with `{"from_checkpoint_id":"…"}`
records a change to the model configuration the current runtime *already uses*.
It requires `kernel.admin`, a verified latest environment checkpoint matching
the live journal, and a model-only change (no active run, repository or policy
drift). The child and migration receipt commit together. The same request
can be replayed while still current. No model is downloaded or selected and
no task is executed. New migrations are explicit; historical v4 automatic
records remain readable and distinct. Use `GET` on the same path to inspect
both. To confirm the latest v4 automatic transition for *unfinished* work,
submit its original `from_checkpoint_id`. Both sides must still match the
live journal and the current model/configuration must match the v4 destination.
This creates an explicit receipt; it does not reinterpret or rewrite the old one.
Existing tasks are checked against their own first observed checkpoint or
verified migration, not an unrelated task's more recent publication. New
goals record their initial binding before execution. Historical unfinished
work with no demonstrable environment can be inspected but not rerun by guess.

## Operator API

- `GET /kernel/continuity`
- `GET /kernel/continuity/checkpoints`
- `POST /kernel/continuity/checkpoints`
- `GET /kernel/continuity/checkpoints/{checkpoint_id}`
- `POST /kernel/continuity/checkpoints/{checkpoint_id}/verify`
- `POST /kernel/continuity/rollback`
- `GET /kernel/continuity/tasks`
- `POST /kernel/continuity/tasks/{goal_id}/resume`
- `POST /kernel/continuity/tasks/{goal_id}/approval`
- `GET|POST /kernel/continuity/branches`
- `POST /kernel/continuity/branches/{branch_id}/materialize`
- `GET /kernel/continuity/audit`
- `POST /kernel/continuity/goals/{goal_id}/delete`
- `GET /kernel/continuity/events/stream`
- `GET /kernel/continuity/snapshots`

If no journal is configured, `GET /kernel/continuity` returns status
`unavailable`. It does not report a durable journal that is not there.

`gaia continuity --db <path>` inspects an existing file and does not run
recovery. `gaia run` and `gaia serve` accept `--continuity-db` and
`--repository-root`. Without a repository root, the snapshot records that no
worktree was configured.

## Current limitations

- Storage is local SQLite. Secret JSON is sealed with AES-GCM only when a
  data key is configured. The hash chain is unchanged by that seal.
- The hash chain detects corruption and naive edits. A privileged local writer
  can recompute it. GAIA does not claim cryptographic immutability.
- Internal orchestrator planning is recorded as `classified → executing` when
  the kernel does not receive a separate plan object. `planned` remains a
  valid state for callers that do.
- Desktop mission control can inspect status, publish a checkpoint, verify the
  hash chain, list task runs, follow the live event stream, and show the latest
  repository and process observation. The stream is process-local. It is not a
  second durable ledger, and it does not present the chain as cryptographic
  immutability.
- Repository and process snapshots record git HEAD, a redacted change list, and
  hashes of the model and tool policy. They do not store file contents or
  remote URLs. Rollback does not check out commits. Resume does not revive the
  publishing process. If the worktree, model, or tool policy differs from the
  task's bound observation, resume is refused. GAIA does not switch models to make
  that resume succeed.
- Restored sessions do not carry process-local approval grants.
- When an organism is configured on the same runtime, published checkpoints
  are cited in the evidence ledger by digest. The payload stays in the
  continuity journal. Do not put goal state in the organism file.
