# Signed local skills (R5/R9, partial)

A GAIA v1 skill selects a transformation already implemented by the runtime. The
only operation is `citation.count`: count occurrences of ASCII `[1]` through
`[999999]` in UTF-8 text. Repeats count; `[0]`, `[01]` and `[1, 2]` do not.
This does not validate citations, open referenced documents, or fetch anything.
There is no interpreter, template engine, dynamic import, model, subprocess,
filesystem adapter, browser, network client, or agent-selected dispatch.

## Try it from the checkout

Install the project's normal Python dependencies, then run these commands from
the repository root. Start with a new, dedicated database for this demonstration:
revocation is permanent within that database.

```bash
db=.gaia/skills-demo.sqlite3
ref=citation-count@1.0.0
package=examples/skills/citation-count-1.0.0.json
gaia skills verify "$package"
gaia skills --db "$db" --allow "$ref" install "$package"
gaia skills --db "$db" inspect "$ref"
printf 'Evidence [1], [2], and [1].' | gaia skills --db "$db" --allow "$ref" invoke "$ref" doc1
gaia skills --db "$db" receipt doc1
```

The receipt has `citation_count: 3`. The same request id and the same exact
bytes return the original receipt (including its timestamp) across processes.
Using `doc1` with different bytes, even just an extra newline, is a conflict.
Neither install nor invoke accepts wildcards. The local OS operator explicitly
grants **only the named command** for that version using `--allow`. Signature
verification needs no grant and does not open the skill database.

## Trusted-local API

With the same database, before revocation:

```bash
gaia serve --skills-db "$db" --allow-skill "$ref"
# In another terminal, with ref=citation-count@1.0.0:
curl -sS http://127.0.0.1:8000/tools/status
curl -sS "http://127.0.0.1:8000/skills/$ref"
curl -sS -H 'Content-Type: text/plain' --data-binary 'Evidence [1], [2], and [1].' \
  "http://127.0.0.1:8000/skills/$ref/invoke/doc1"
curl -sS http://127.0.0.1:8000/skills/receipts/doc1
```

The HTTP client supplies **text**, never a server-side path, URL, signer, or
grant. Installation and revocation are CLI operations. The default runtime
doesn't open a skills database (`503` on skill endpoints). With `--skills-db`
alone it can inspect, but cannot invoke. Repeat `--allow-skill id@version`
at **operator startup** for each permitted version; no grants are recovered
from the database. `/tools/status` adds only visible, currently verified,
non-revoked versions and reports their live availability without invoking them.

Permission checks use `package.install`, `skill.invoke`, `skill.revoke` and
`kernel.read` on `skill:<id>@<version>`. Both install and invoke require a
human-approved allow rule. The server uses the same policy and process-local
kill switch as `/security`; invocation (including replay) is denied when
paused. A separate CLI is a local operator process, not a client of that
in-memory switch. To stop a version across processes and restarts:

```bash
gaia skills --db "$db" --allow "$ref" revoke "$ref"
gaia skills --db "$db" inspect "$ref"
gaia skills --db "$db" receipt doc1
```

Reinstalling or invoking a revoked version (including `doc1`) now fails,
even with explicit approval. Retrying revoke returns the original timestamp.
Disabling does not require the suspect package to pass signature verification.
HTTP returns `403` for missing authority, `404` for an unknown authorized
version/receipt, `409` for revoked versions or retry conflicts, `415` for a
non-text invocation, `413` for exceeding the hard HTTP byte cap and `422` for
invalid data or exceeding the manifest limit. The service is single-operator
and assumes a trusted loopback deployment, not an authenticated network gateway.

## Manifest and trust contract

The [signed example](../../examples/skills/citation-count-1.0.0.json) contains
only `manifest` and a lowercase hex Ed25519 `signature` (64 signature bytes).
The UTF-8 JSON envelope is at most 4,096 bytes. No unknown or duplicate fields
are accepted. Seven signed fields are required:

| Field | v1 contract |
|---|---|
| `schema` | `gaia.skill.v1`, the compatible adapter contract |
| `id`, `signer` | Lowercase ASCII identifiers, `[a-z][a-z0-9-]{0,47}` |
| `version` | Three decimal components of 1–6 digits each; no leading zeros except `0` |
| `operation`, `permission` | Exactly `citation.count` and `skill.invoke` |
| `max_input_bytes` | Integer 1–16,384 inclusive; the bundled version declares 1,024 |

The signed message is ASCII `gaia.skill.v1`, a single zero byte, then the
manifest object's canonical ASCII JSON (keys sorted lexicographically,
no insignificant whitespace, decimal integer). All fields are ASCII and the
only number is a bounded integer. `manifest_sha256` hashes this same message.
Outer JSON whitespace and key order aren't significant. The runtime verifies
with `cryptography`'s Ed25519 implementation; it never signs.

The default trust set contains the public key for `gaia-example-v1` only.
To provision another offline issuer, supply a regular local UTF-8 JSON file
mapping signer ids to 32-byte Ed25519 **public** keys in lowercase hex. Use
`gaia skills --trust-file PATH ...` for each CLI command, and
`gaia serve --skill-trust-file PATH --skills-db ...` for the server. It
**replaces** the defaults; `{}` trusts nobody. Up to 16 entries / 4,096 bytes.
The operator controls this file; it is not part of a package or HTTP request.
Restart the service after changing trust. Removing a signer prevents reuse of
its packages, even cached retries; independent receipts remain inspectable.
Keep signing keys outside GAIA. No private key ships with the example.

## State and limits

SQLite schema v1 stores immutable version envelopes, install timestamps,
revocation tombstones and receipts. Other applications' databases and unknown
schema versions are rejected. Install, revoke and invoke serialize under
SQLite transactions. Install is idempotent for the same signed manifest;
a different digest at the same `id@version` cannot replace it. Each read for
execution rechecks trust, the stored digest and version identity. A receipt
commits before success is returned. A failed receipt write rolls back; a retry
after a lost response retrieves the original result. Receipt ids are global
within this database: 1–64 ASCII letters/digits/`_`/`-`, first alphanumeric.

Receipts store version, manifest and input hashes, byte count, numeric result,
request id and completion timestamp, **not input text**. Use opaque request ids:
these and the hashes are not secrets (low-entropy input can be guessed).
The normal GAIA permission audit logs decisions, not input text. The local
operator controls the DB, trust configuration, backups and filesystem ACLs;
receipts and tombstones are not externally signed or resistant to OS-level
tampering. For an offline backup, stop writers and copy the dedicated database.
Restore with invocation grants withheld and reconcile later revocations before
granting any version: an older database cannot know newer tombstones. Removing
this dedicated DB while all users are stopped discards its local skill state;
the shared GAIA permission audit has separate retention.

Each invocation is one bounded scan with constant-size result, not a general
sandbox. Explicitly invoking an older *still trusted, enabled* version is
possible; no automatic rollback, reactivation or mutable `latest` exists.
Forge generation, evaluation/promotion history, issuer rotation services,
durable multi-user approvals, receipt retention/quotas, desktop management,
general-purpose tools and computer use are outside this increment.
