# GAIA Capability Implementation Register

This register is the authoritative engineering backlog for turning GAIA from an unfinished foundation into the local-first Cognitive Operating System defined by the project.

A feature is **not implemented** merely because a document, route stub, class name, UI panel, provider placeholder, or deterministic fallback exists.

## Completion standard

A capability may be marked `IMPLEMENTED` only when all applicable requirements are satisfied:

1. production-oriented source code exists behind typed public interfaces;
2. the capability is wired into the canonical runtime composition root;
3. durable state has a schema, migration, backup, restore, and deletion path;
4. permissions, threat boundaries, audit events, and rollback are defined;
5. unit, integration, failure, security, and regression tests pass;
6. an API and desktop surface exist when operator interaction is required;
7. configuration is validated and secrets are not embedded in code;
8. model, dataset, library, and transitive licenses are recorded;
9. placeholder output is not presented as a completed operation;
10. documentation describes actual behavior rather than planned behavior.

Allowed states:

- `RECOVERY`: existing code is being repaired and validated;
- `PARTIAL`: useful working code exists but completion criteria are unmet;
- `SCAFFOLD`: interfaces or placeholders exist without complete operation;
- `MISSING`: no coherent implementation exists;
- `IMPLEMENTED`: all completion criteria are met;
- `DEFERRED`: intentionally postponed with a recorded reason;
- `REJECTED`: excluded by architecture or safety policy.

## Platform capabilities

This table describes the [cumulative candidate](https://github.com/Tsoympet/GAIA-CORE/compare/31c960e3de54c56ecbeac2e96dd30fa68d18306c...eeaaf88d1c5a63f775cee1570d6ecb3586b2ab50), not a release. The [main baseline at `31c960e`](https://github.com/Tsoympet/GAIA-CORE/tree/31c960e3de54c56ecbeac2e96dd30fa68d18306c) already had kernel/continuity, scoped recall and durable symbolic facts. The verified restore, fact citations, Projects/research workflow, local skills and multimodal additions, and forecast lab below are candidate additions.

| Capability | Current state | Existing foundation | Required implementation work |
|---|---|---|---|
| Repository integrity and CI | RECOVERY | Recovery PR, compile/lint/type/test workflow | Complete repository scan, obtain green validation, release clean baseline |
| Cognitive Kernel | IMPLEMENTED | Typed kernel package, runtime wiring, `/kernel` API, SQLite persistence/migrations, SSE events, resume, backup/restore/delete/purge, permissions, desktop kernel page, config, regression tests | Later platform work may extend streaming transport (WebSocket) and richer desktop graph views without reopening R1 |
| Cognitive Continuity | PARTIAL | [Journal v5](docs/architecture/cognitive_continuity.md): task-bound environment, explicit model-change receipt, guarded checkpoint restore/branch materialization. Resume rechecks live authority and remaining budget after restart; restore does not refund usage or revive approvals. | Signed checkpoints; no restoration of processes, worktrees, external effects or model weights |
| Task planning and DAG execution | PARTIAL | Deterministic planner, graph, router, executor, aggregator | Real decomposition, branch scheduling, retries, timeouts, cancellation, persistent runs, streaming events, approval nodes |
| Agent runtime | PARTIAL | Registry and deterministic capability agents | Typed specialist implementations, model/tool bindings, budgets, isolation, verifier agents, lifecycle and telemetry |
| Model Fabric | PARTIAL | Local Ollama readiness checks and labeled deterministic fallback; fallback ran live, successful neural generation was tested with doubles only | Real-model qualification, additional providers and hardware-aware routing |
| Working memory | PARTIAL | Runtime event memory, scoped in-memory records, and organism working memories with `valid_until` | Kernel-bound limits, compression, trace linkage, encryption |
| Episodic memory | PARTIAL | Durable episodic records bound to evidence ids, owner, and optional project. Checkpoint citations are evidence digests, not episodic copies of the payload. Local hybrid retrieval ranks them with BM25 and character n-grams | Neural embeddings and calibrated confidence |
| Semantic memory | PARTIAL | Durable scoped Phase 4 records and hashed vectors under `gaia serve`; separate organism index and reviewed semantic promotion | Neural embeddings, calibrated confidence, model/version metadata |
| Procedural memory | PARTIAL | Organism procedural candidates with the same promotion rules as semantic memory | Link procedures to specific skill versions, execution evidence and rollback |
| Correction memory | PARTIAL | Append-only correction memories; original content and hash stay unchanged | Regression linkage and automatic revalidation of approved dependents |
| Identity memory | PARTIAL | Organism identity candidates cite an observation, survive validation, and replace an older approved identity by contradiction. Approval does not set approved knowledge or change policy | Capability and limitation state, and calibrated confidence |
| Preference memory | PARTIAL | Organism preference candidates cite an observation. Approval does not set approved knowledge or change policy. A later approved preference contradicts only a cited preference for the same owner. Default hybrid search still hides preference unless opted in | Calibrated confidence |
| Simulation memory | PARTIAL | Organism simulation entries cannot be promoted to facts; the forecast lab keeps a separate local experiment ledger | General simulation retention and expiry beyond `valid_until` |
| Provenance and Evidence Ledger | PARTIAL | Hash-linked ledger and checkpoint digest citations. Separately, [symbolic facts](docs/architecture/memory-system.md) accept owner-matched citation receipts and explicit contradiction links; both claims stay unverified. | Source authentication, signed evidence and derived lineage; fact excerpts are plaintext |
| Living Project Intelligence | PARTIAL | [Versioned requirements, decisions and evidence](docs/architecture/project-intelligence.md), typed links, history/search and accepted research-report pins | Repository/file, dependency, risk and test graphs; project-wide versions and authorization |
| Security policy engine | PARTIAL | Objective policy, permissions, guards, audit log, shared kill switch | Scoped grants, expiry, approval records, sandbox policies, policy persistence, event correlation, red-team tests |
| Tool Runtime | PARTIAL | Opt-in `citation.count` pure text transform; exact-version grant, input bound, kill switch and durable idempotent receipt | General sandbox, quotas, dry-run, cancellation and rollback for side effects |
| File and terminal tools | MISSING | Functional guards only | Sandboxed implementations, workspace mounts, command allowlists, output capture and rollback |
| Browser and computer use | MISSING | None | Browser adapter, desktop accessibility layer, prompt-injection defense, confirmation gates and replay logs |
| Git and GitHub tools | MISSING | None in local runtime | Read/write adapters, branch policy, signed commits, PR workflow, approval and rollback |
| Document and spreadsheet tools | PARTIAL | [Bounded TXT/MD and DOCX main-body extraction](docs/architecture/local-multimodal.md) with source hashes and locators; uploads are not retained | PDF/OCR, spreadsheets, rendering and structured editing |
| CAD/CAE integration | MISSING | CAD agent name only | AegisCAD adapters, geometry/artifact contracts, simulation jobs, result verification and project linkage |
| Voice identity | PARTIAL | Stock FFmpeg-Flite speech rendered locally to PCM WAV; typed text fallback remains distinct from speech recognition | Distinctive consented voice, local STT, device playback and duplex audio |
| Realtime voice interaction | SCAFFOLD | Microphone, speaker, wake-word and session placeholders | Full-duplex streaming, interruption, VAD, cancellation, local fallback and privacy controls |
| Vision and multimodal routing | SCAFFOLD | Agent names and provider-neutral concepts | Image/video model adapters, evidence capture, OCR fallback, local routing and evaluation |
| Self-model | SCAFFOLD | Typed simulation components | Kernel capability map, limitation registry, calibration evidence, versioned approved state |
| Metacognition | PARTIAL | Reflection loop and scaffold modules | Independent verification, contradiction detection, confidence calibration, failure taxonomy and benchmarks |
| Dream Laboratory | PARTIAL | [Fixed passive-room simulator](docs/architecture/room-forecast-lab.md): bounded run, matching replay, explicit review and rollback of its own next-trial baseline | General simulation, scheduling and independent validation; no production promotion |
| Skill Registry | PARTIAL | [Local registry](docs/architecture/local-skills.md): Ed25519-verified v1 manifests, exact-version grants, immutable installs and persistent revocation | Evaluation history, promotion, governed rollback and desktop management |
| GAIA Forge | MISSING | Self-evolve concept only | Workflow discovery, candidate generation, sandbox tests, adversarial evaluation, approval-gated promotion |
| Research Laboratory | PARTIAL | [Scoped offline campaigns](examples/research-campaign/README.md): frozen input digests, deterministic field comparison, cited report revisions, review and reproducible export | Statistical inference, paper-to-code, experiment branching and compute scheduling |
| Automated science | MISSING | None | Dataset and experiment governance, statistical checks, reproducibility, critic and human review |
| Desktop mission control | PARTIAL | Kernel, continuity, organism, voice and Projects panels. Operators can preview a report and pin its accepted revision/digest to one evidence revision without copying source documents. | Phase 4 memory, skills, security and restore controls; broader research authoring |
| Observability | MISSING | Basic logging | Structured event schema, OpenTelemetry, metrics, traces, dashboards, privacy controls and retention |
| Plugin ecosystem | MISSING | None | Signed manifests, capability declarations, dependency isolation, license checks and governance |
| Deployment and installers | PARTIAL | Earlier Ubuntu 24.04 amd64 desktop client package tested; not a package of this cumulative candidate | Candidate packaging/installation, backend and Windows installers, updates and rollback |
| Backup, restore and migration | PARTIAL | SQLite workspace, continuity, organism, and evidence files can be copied. Continuity, organism, and evidence each have a forced downgrade to an empty version 0. Organism and evidence downgrades do not drop each other's tables | Encrypted backups, selective restore of individual memories, and disaster-recovery tests |
| Robotics and physical AI | DEFERRED | Forecast comparison uses a fixed synthetic thermal fixture, not a robotics adapter | Hardware/sensor integration, independent safety validation and interlocks before actuation |

## Implementation order after Recovery R0

1. `R1 Cognitive Kernel`
2. `R2 Cognitive Continuity`
3. `R3 Memory Organism and Evidence Ledger`
4. `R4 Living Project Intelligence`
5. `R5 Skill Registry and GAIA Forge`
6. `R6 Research Laboratory`
7. `R7 Model Fabric, voice and multimodal runtime`
8. `R8 Desktop mission control`
9. `R9 Secure Tool Runtime and computer use`
10. `R10 Dream Laboratory and controlled improvement`
11. `R11 Physical-AI simulation adapters`
12. `R12 Production deployment, plugins and installers`

## Mandatory implementation rule

Future work must not close a capability item by adding only placeholders, fake provider results, static status messages, empty UI panels, or documentation. Partial delivery must remain labelled `PARTIAL` or `SCAFFOLD` until the completion standard is met.
