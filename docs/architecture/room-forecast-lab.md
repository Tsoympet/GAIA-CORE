# Passive room forecast lab (R10/R11 increment)

`gaia forecast-lab` compares two one-step indoor temperature forecasts. It is an
explicit, offline experiment: there is no sensor input, actuator output, worker
queue, model download, shell, or programmable adapter. Acceptance changes one
thing: which model **this simulator** uses as the baseline for the next trial in
the same owner/project scope.

## Try it

From the repository with GAIA installed, use a fresh local database for this
example. Each line below starts a new GAIA process; no server is needed.

```bash
lab() { gaia forecast-lab --owner ana --project thermal --db .gaia/forecast-demo.sqlite3 "$@"; }
lab scenario
lab freeze trial --divisor 4 --budget 24
lab run trial
lab replay trial 1
```

Inspect the manifest, forecasts, errors and matching replay digest. On this
fresh scope, persistence has sum/peak absolute errors of **763/98**, and passive
relaxation has **24/4**, in hundredths of a degree Celsius. The 12 candidate
forecasts start with 19.00°C given 20.00°C inside and 16.00°C outside. The
first synthetic observed target is 19.02°C. The demo result SHA-256 below
includes the manifest digest, which binds the scope and baseline generation.
For a different trial, use its own `run` result `sha256`.

```bash
lab review trial 09ef0c32efed57f2981718585b7e2b7c697c6bc23035c1fe516b16710586b004 \
  bea accepted 'Compared forecast errors against the fixture and verified the replay.'
lab active                       # generation 1: passive-relaxation, divisor 4
lab freeze next --divisor 6
lab run next                     # baseline now produces the previous candidate's forecasts
lab rollback trial bea 'Restore the original forecast model.'
lab active                       # generation 2: persistence
lab show trial                   # manifest → result → replay → decision → rollback, with receipts
```

Use `changes_requested` instead of `accepted` to close an experiment without
changing the config. Freeze a different trial ID for a revised experiment.
An identical retry returns the original receipt; replay slot 2 requests another
actual recomputation, including after a restart. Old review/rollback retries
never reactivate a config. A rollback must target the currently active accepted
trial. If several trials were accepted, undo newest first.

## Protocol and evidence

- `synthetic-room-v1`: 13 fixed `(indoor, outdoor)` pairs; `scenario` prints
  their integer values and content digest. To predict the next indoor value,
  persistence returns the **current** indoor value. Passive relaxation returns
  `indoor + floor((outdoor − indoor) / divisor)`. The only tunable parameter is
  a whole-number divisor from 2 through 16; there is no fitting or randomness.
- `room-forecast-v1`: `freeze` records the fixture digest, current baseline,
  candidate, 12-step comparison, metrics, pass budget and review rule before
  scoring. Lower summed absolute error **and** no worse peak error are needed
  for acceptance. The future observations are used only for scoring.
- One run and at most two numbered replays per immutable trial. The fixed loop
  needs 24 predictions per pass (12 per model). A smaller frozen budget refuses
  scoring *before* prediction; larger budgets, unknown commands/models/parameters
  and skipped replay numbers are refused. There are no background runs. A
  divergent completed replay consumes its slot and blocks acceptance.
- The idle-cognition `NoActionGuard` gates simulation and writing internal
  notes. The lab uses the research scope, review schema and canonical snapshot
  digest contract, not the research text-field comparison algorithm. A
  distinct local reviewer ID, exact result digest, matching replay and unchanged
  baseline generation are required to accept. Only an explicit operator
  command can record that decision.
- Default store: `.gaia/forecast-lab.sqlite3`. This is a local, plaintext lab
  database. Use a dedicated file and do not put secrets in review notes. Every
  manifest, result, replay, decision and rollback has a hash-linked
  `EvidenceLedger` receipt. The event index and evidence append commit in one
  SQLite transaction; the scoped active config is derived from these events.
  `show` verifies each returned record's header and body, not the authority of
  its author. Evidence IDs and timestamps vary; identical inputs produce the
  same result digest regardless of them.

## What this does not establish

Results remain **untrusted simulation** even after review. Local reviewer IDs
are operator assertions, not authentication or proof that two humans participated.
A successful replay proves reproducibility, not real-world predictive accuracy.
Budgets bound one trial, not the number of trials a local operator can create.
There is no production config promotion, model training, autonomous idle
scheduling, general digital twin, robotics adapter, hardware interlock or
certification. Neither R10 nor R11 as a whole is complete.
