# Reproduce an offline research campaign

Question: do two sample catalog cards for item P-17 agree on item type, shelf and finish?
The primary sources are the two UTF-8 files alongside this guide. They are fixtures, not
claims about a real catalog. No model, network connection or command executor is involved.

## Try it

With the project's `gaia` CLI installed, start in the repository root. The shell function
is just shorthand for the CLI options. All reads and writes are local; pick a different
`--db` path if desired. The API and CLI default to `.gaia/research.sqlite3` relative to the
process's working directory; use the same absolute path to share a store.

```sh
r() { gaia research --owner ana --project catalog --db .gaia/catalog-demo.sqlite3 "$@"; }
fixtures=examples/research-campaign
r create trial "$fixtures/plan.json"
r attach trial card-a "$fixtures/card-a.txt"
r submit trial 1
r export trial 1
```

Revision 1 lists all three findings as `incomplete`: card B has not been supplied.
After reading it, record a sample review and complete the collection:

```sh
r review trial 1 bea changes_requested 'Attach card B.'
r attach trial card-b "$fixtures/card-b.txt"
r submit trial 2
r export trial 2
```

Both `card-a:L2` and `card-b:L2` say `item: postcard`. The shelf finding is `conflicting`
(`card-a:L3` says `cedar`; `card-b:L3` says `elm`). The finish finding is `incomplete`:
only `card-a:L4` gives a finish. If the report accurately represents the evidence, an
operator can record acceptance **of the report**, not of the hypotheses:

```sh
r review trial 2 bea accepted 'Gaps and conflict are reported.'
r show trial
r list
r export trial 2 --format json > catalog-report.json
r verify catalog-report.json
```

`export` defaults to standalone plain text. JSON also carries the full baseline, original
source texts, exact quotes/line numbers, versioned protocol, checksums and review record.
`verify` recomputes findings and checks hashes offline without needing the original files
or SQLite. A digest checks consistency, not authenticity; keep the submission receipt's
snapshot digest separately if comparing a later export to a particular submission.

## A different inquiry

Use your own campaign id and a plan shaped like `plan.json`. Freeze a question, one or
more `field` / `predicted` hypotheses, and the expected source ids, origin labels and
SHA-256 digests of the **original bytes** (e.g. `sha256sum` on your own files). The
origin is descriptive only; GAIA does not resolve a path or fetch a URL. Attach files
explicitly. A checksum mismatch, even a changed line ending, is rejected.

`gaia-field-comparison-v1` looks for lines beginning with the exact field id followed by
`:`. It trims surrounding whitespace from nonempty values, compares case-sensitively and
quotes the original line without its line ending. It does not interpret prose, units or
causality. All observations, including multiple values within a single source, are kept:

- Distinct observed values → `conflicting`; any coverage gaps are still listed.
- No conflict but at least one source or field missing → `incomplete` (also with no sources).
- Full coverage with one observed value → `matches_prediction` or `differs_from_prediction`.

The frozen input budget is at most 12 distinct sources and 8 hypotheses. Each source is
limited to 16,384 UTF-8 bytes, 256 lines, 1,024 characters per line, LF or CRLF and no
terminal control characters other than tabs/newlines. Duplicate ids, duplicate source
digests and duplicate hypothesis fields are rejected. Ids are 1–64 lowercase ASCII letters,
digits, `_` or `-`, starting with a letter. Start a new campaign to change a frozen plan.

## Lifecycle and API

Create, attach, submit and review are atomic. Retrying an identical operation returns its
original receipt even after restart. A changed baseline, wrong file, changed review, or
out-of-sequence revision is rejected. Submitting closes collection until `changes_requested`;
only additional *planned* sources may then be attached. A new revision requires additional
evidence. Earlier reports retain the exact evidence and review for their own revision.
`accepted` is terminal; it does not change policy, promote code or resolve evidence gaps.

Use `gaia serve --research-db /absolute/path/to/research.sqlite3` for the HTTP API;
`/docs` describes the schemas. With `B=/research/{owner}/{project}/campaigns/{campaign}`:

| Method and path | Request / result |
|---|---|
| `PUT B` | Plan JSON → frozen baseline receipt |
| `GET B` | Plan, attached source ids, state and revision history |
| `GET /research/{owner}/{project}/campaigns` | Campaign ids in this scope |
| `PUT B/sources/{source}` | `{"text":"exact UTF-8 contents"}` → verified source digest |
| `PUT B/reports/{revision}` | No body → freeze findings and return a receipt, starting at revision 1 |
| `GET B/reports/{revision}` or `…/{revision}/text` | Re-verified JSON package or plain text report |
| `PUT B/reports/{revision}/review` | `{"reviewer":"bea","decision":"accepted","note":"Reason."}` |

This is a trusted-local tool: owner/project are storage namespaces, not access control.
Reviewer ids must differ from the owner but are self-declared; neither identity nor
independence is authenticated. The research DB and exported sources are plaintext.
There is no arbitrary paper ingestion, sandbox execution, statistical inference, compute
scheduler, signed attestation or promotion in this slice.
