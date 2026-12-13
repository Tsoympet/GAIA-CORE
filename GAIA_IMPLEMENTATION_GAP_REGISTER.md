# GAIA Implementation Gap Register

## Purpose

This register is the authoritative bridge between the recovered May 2026 repository and the complete GAIA Cognitive Operating System discussed through July 2026.

A feature is not considered implemented merely because a route, class name, configuration entry, placeholder client, scaffold, or architecture document exists. A feature reaches `IMPLEMENTED` only when production code, permission boundaries, persistence, tests, observability, rollback behavior, and operator documentation exist.

## Status definitions

- `RECOVERED`: coherent foundation restored from merge corruption.
- `SCAFFOLDED`: interfaces or placeholders exist but the capability is not operational.
- `PARTIAL`: some real behavior exists, but major production requirements remain.
- `MISSING`: no usable implementation exists.
- `EXPERIMENTAL`: sandbox-only implementation; production actions are prohibited.
- `IMPLEMENTED`: complete, tested, governed, and documented.

## Cumulative candidate, not main

The [implementation register](CAPABILITY_IMPLEMENTATION_REGISTER.md#platform-capabilities) distinguishes the tested candidate from main at `31c960e`. The column below records working slices, not completion of their roadmap phases or a packaged release.

| Capability | Status | Current evidence | Required completion work |
|---|---|---|---|
| Deterministic planner and DAG | RECOVERED | Canonical `TaskStep`, validated graph, one node per capability | Durable runs, branch parallelism, streaming events, cancellation, retries |
| Capability router | RECOVERED | Agent/model/tool metadata and approval signal | Scored registry, health/cost/privacy constraints, provider failover |
| Agent execution | RECOVERED | One agent invocation per node | Sandboxed tool runtime, budgets, cancellation, retries, trace persistence |
| Result aggregation and reflection | RECOVERED | Structured response and internal reflection | Independent verification agents, evidence scoring, contradiction handling |
| Runtime event memory | PARTIAL | Append-only in-memory records | Durable persistence, project/session binding, encryption, migrations |
| Scoped memory | PARTIAL | Durable scoped recall and facts; owner-matched citation/dispute receipts survive restart. Revoked consent denies writes and retries, not inspection. | Source authentication, derived-data deletion and calibrated confidence |
| Workspace persistence | PARTIAL | Legacy workspace descriptors preserved alongside versioned project records and links | Workspace access control and cross-project lifecycle management |
| Model fabric | PARTIAL | Local readiness probe and tested deterministic fallback; no real neural generation verified | Installed-model evaluation and resource routing |
| Security and permissions | PARTIAL | Permission manager, guards, kill switch and policy scaffolding | Unified policy engine, signed approvals, sandbox profiles, audit persistence |
| Voice | PARTIAL | Opt-in stock FFmpeg-Flite PCM synthesis and text fallback | Local STT, microphone/speaker, streaming, duplex, consent and distinctive voice |
| Self-model and metacognition | SCAFFOLDED | Confidence and critique primitives | Capability calibration, limitation tracking, contradiction and failure models |
| Dream Laboratory | EXPERIMENTAL | Fixed synthetic forecast with per-pass budget, replay-gated review and simulator-only baseline rollback | General scheduling and external validation; no production promotion |
| Self-evolution | SCAFFOLDED | Signed registry accepts an existing allowlisted transform; the simulator cannot change production state | GAIA Forge, candidate generation, evaluation and approval pipeline |
| Cognitive Kernel | IMPLEMENTED | Unified `gaia.kernel` control plane with persistence, SSE, resume, backup/restore, permissions, desktop surface | Optional WebSocket transport and richer graph UX in later desktop phases |
| Cognitive Continuity | PARTIAL | Explicit model-change receipts and verified local rollback/materialization; current authority and budget gates still apply on resume | Signed checkpoints; no external-effect, process or worktree rollback |
| Memory Organism | PARTIAL | Reviewed promotion, hybrid retrieval and transactional deletion of live dependent memories and postings | Neural embeddings, calibrated confidence; deletion does not erase raw evidence, exports or backups |
| Evidence and Provenance Ledger | PARTIAL | Insert-only headers, body purge, checkpoint digest citations, optional field encryption | Signatures and cryptographic immutability |
| Living Project Intelligence | PARTIAL | Versioned requirements/decisions/evidence, typed edges and research report pins | Files, repositories, tests, risks and project-wide versions |
| Skill Registry | PARTIAL | [Bounded local v1](docs/architecture/local-skills.md): Ed25519 signatures, immutable versions, operator grants and restart-safe revocation | Dependencies, evaluation history, promotion, governed rollback and desktop management |
| GAIA Forge | MISSING | No operational skill creation pipeline | Workflow discovery, candidate generation, sandbox evaluation and promotion review |
| Research Laboratory | PARTIAL | Frozen source manifests, reproducible cited field comparisons and reviewed revisions | Arbitrary paper ingestion, statistical validation, branches and compute budgets |
| Tool runtime | PARTIAL | Signed citation-count adapter, byte bounds, permission and kill-switch enforcement, idempotent invocation receipts | General sandboxed tools, dry-run, cancellation, resource quotas and rollback of side effects |
| Computer use | MISSING | No production desktop/browser controller | Screen state, accessibility APIs, action confirmation, recovery and injection defense |
| Retrieval and deep research | SCAFFOLDED | Research agent placeholder | Source connectors, provenance, citation graph, freshness and contradiction checks |
| Multimodal vision | SCAFFOLDED | Agent and routing labels | Real local vision model, evidence storage, image/video pipelines and evaluation |
| Document intelligence | PARTIAL | Local TXT/MD and DOCX main-body text, bounded extraction, locators and digest receipts | PDF, OCR, spreadsheets, structured editing and indexing |
| Coding and repository intelligence | SCAFFOLDED | Deterministic capability agent | Real repository tools, isolated execution, test/CI analysis and patch workflow |
| CAD/CAE engineering integration | SCAFFOLDED | CAD/engineering labels | File adapters, geometry metadata, solver interfaces, simulation provenance |
| Robotics and physical AI | MISSING | Passive-room simulation only; no physical interfaces | Robotics adapters, safety interlocks, deterministic controller and operator presence |
| Desktop mission-control application | PARTIAL | Projects inspector pins an accepted report by scoped ID, revision and digest; old graph and pin survive restart | Phase 4 memory, skill management, permissions and rollback UI |
| Packaging and updates | PARTIAL | Earlier Ubuntu amd64 client `.deb` only; no cumulative installer verified here | Candidate packaging, backend/Windows installers, signed releases and safe updater |
| Observability | PARTIAL | Response artifacts and basic logs | Persistent traces, metrics, resource use, security events and operator diagnostics |

## Original recovery roadmap

The targets below are historical planning notes, not a second status register. For current phase numbering and remaining work, use the [implementation register](CAPABILITY_IMPLEMENTATION_REGISTER.md#implementation-order-after-recovery-r0).

### R0 — Repository recovery

- Remove merge corruption and stale contracts.
- Establish compile, lint, strict typing and complete test gates.
- Publish a versioned clean baseline.

### R1 — Cognitive Kernel foundation

Implement:

- `gaia/kernel/goal_manager.py`
- `gaia/kernel/context_manager.py`
- `gaia/kernel/resource_budget.py`
- `gaia/kernel/policy_coordinator.py`
- `gaia/kernel/verification_coordinator.py`
- `gaia/kernel/interrupt_controller.py`
- typed kernel state and APIs

No external autonomy is enabled in R1.

### R2 — Cognitive Continuity

Implement:

- signed session checkpoints;
- task graph and repository-state snapshots;
- safe restart/resume;
- stale resource and permission validation;
- model-switch continuity;
- rollback to the last verified checkpoint.

Candidate schema v5 records explicit model migrations and guarded local restore receipts. Resume is separate: drift, missing current authority or insufficient remaining budget prevents execution, including after restart. A receipt neither switches a model nor restores an approval.

### R3 — Memory Organism and Provenance Ledger

The organism supports local hybrid retrieval, reviewed promotion and digest citations of checkpoints. The separate symbolic fact store retains caller-supplied citations and explicit disputes, not verified evidence or calibrated confidence. Owner IDs select data; they do not authenticate users.

### R4 — Living Project Intelligence

Implement project graphs connecting requirements, decisions, repositories, files, versions, risks, experiments, tests and unresolved questions.

### R5 — Tool Runtime and Computer Use

Implement permission-scoped tools with dry-run, sandbox, budgets, cancellation, logs and rollback. Browser and desktop control remain approval-gated.

### R6 — Skill Registry and GAIA Forge

Implement immutable signed skill packages, candidate generation, evaluation, adversarial testing, approval, promotion, deprecation and rollback.

### R7 — Research Laboratory

Implement reproducible research campaigns, paper ingestion, experiment branches, metric ledgers, budgets and independent validation.

### R8 — Voice and Multimodal Runtime

Replace placeholders with operational local-first STT/TTS, duplex voice sessions, interruption handling, vision/document pipelines and privacy controls.

### R9 — Desktop Mission Control

Connect the Tauri/React interface to live kernel, project, memory, agent, model, permission, research, Forge, dream and rollback services.

### R10 — Engineering and Physical-AI adapters

Add CAD/CAE, digital-twin, visual maintenance and simulation-only robotics adapters. Physical actuation remains prohibited until independent safety certification.

## Definition of done for every capability

Every implemented feature must include:

1. Typed interfaces and schemas.
2. A real implementation rather than a placeholder response.
3. Explicit permission and privacy behavior.
4. Persistent state where continuity is required.
5. Unit, integration, security and failure-path tests.
6. Structured logs and audit records.
7. Resource and timeout limits.
8. A rollback or safe-disable path.
9. Operator documentation and configuration.
10. CI enforcement.

## Prohibited shortcuts

- Counting a route or empty class as an implemented capability.
- Merging generated code without tests and review.
- Enabling unrestricted shell, network, GitHub or desktop access.
- Allowing experimental or dream outputs to modify production state.
- Depending on one model provider for GAIA identity or continuity.
- Storing sensitive project data in external services by default.
- Automatically promoting self-generated skills or code.
