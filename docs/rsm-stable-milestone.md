# RSM Stable Milestone — Consolidated Overview

This document is the consolidated inventory of the RSM stable milestone:
what the system does, where the boundaries lie, what is proven by tests,
and what is explicitly not guaranteed. It summarizes; it does not replace
the per-phase specifications and the wire contract listed at the end.

State: `main` after `4986483` ("Expose coverage completeness analysis
through MCP"), covering Phases 1–10 plus the coverage, dependency
validity, forking, and coverage completeness extensions.

## 1. What RSM is

RSM is a deterministic state and control kernel for reasoning-based
workflows. It manages tasks, items (facts, hypotheses, decisions,
constraints, open points, requirements, verifications), evidence,
evidence links and typed relationships in an append-only event history
with materialized projections. An LLM or external agent may propose
changes; only the deterministic core decides — from explicit rules —
whether a change is permitted.

Design priorities (descending): state integrity, atomicity, deterministic
behavior, idempotency, reconstructability, minimal complexity.

## 2. Architecture and responsibility boundaries

| Layer | Responsibility | Must not |
|---|---|---|
| `rsm/storage.py` | SQLite persistence: projections, append-only `events`, `idempotency_records`, indexes, triggers, `user_version` migration | contain domain logic |
| `rsm/core.py` | All state validation and mutations; single-writer semantics per task; event emission; read transactions for analyses | be bypassed by any caller |
| `rsm/transitions.py`, `rsm/traversal.py`, `rsm/canonical.py` | Pure transition matrix, bounded graph traversal, canonicalization | touch storage |
| `rsm/policy.py`, `rsm/conflicts.py`, `rsm/simulation.py`, `rsm/approval.py` | Storage-free evaluation, conflict rules, simulation, proposal approval checks | read or write the database |
| `rsm/agent.py` (`AgentGateway`) | Request validation, context documents, change-request submit/execute envelopes, read-only analyses | mutate state itself or touch storage directly |
| `rsm/mcp_server.py` | stdio transport; each tool delegates verbatim to exactly one gateway method | contain domain logic or call core/storage directly |

Verified properties:

- **Append-only history.** `events` rejects UPDATE/DELETE via triggers;
  aggregate-consistency triggers enforce same-task references.
- **Atomic commits.** Projection + events + idempotency record commit
  together or not at all (crash-tested on file-backed SQLite).
- **Idempotency.** `(operation, idempotency_key)` with a canonical
  request hash: identical replay returns the stored result, divergent
  reuse yields `IdempotencyConflict`.
- **Reconstructability.** `verify_replay` rebuilds state from the event
  log and compares it with the stored projection.
- **Forking.** `fork_task` copies the complete reconstructed state of a
  source task (optionally at a watermark) into a new independent task
  with its own event history and provenance link. There is no merge or
  synchronization between source and fork.

## 3. Function inventory

### Core (`ReasoningStateManager`)

- **Tasks:** `create_task`, `fork_task`, `list_tasks`, `get_snapshot`,
  `get_fork_provenance`.
- **Mutations:** `add_item`, `add_evidence`, `link_evidence`,
  `create_relationship`, `change_relationship`, `revoke_relationship`,
  `apply_transition` — all idempotent via `idempotency_key`.
- **Reads:** `get_item`, `list_items`, `get_relationship`,
  `list_relationships`, `get_events`, `reconstruct_context`,
  `reconstruct_historical_context`.
- **Analyses:** `analyze_item_graph`, `analyze_coverage`,
  `analyze_coverage_completeness`, `analyze_dependency_validity`,
  `analyze_historical_context`, `analyze_conflicts`,
  `analyze_historical_conflicts`, `get_transitive_dependencies`,
  `get_transitive_impact`, `get_direct_dependencies`,
  `get_potential_impact_candidates`.
- **Integrity/validation:** `verify_replay`, `idempotent_replay`,
  `validate_change`, `propose_transition`.

### AgentGateway (11 methods)

`get_context`, `submit_change_request`, `execute_change_request`,
`create_task`, `fork_task`, `verify_replay`, `list_tasks`,
`analyze_item_graph`, `analyze_coverage`,
`analyze_dependency_validity`, `analyze_coverage_completeness`.

Every method accepts `Mapping | str | bytes`, enforces size/nesting
limits, returns structured documents, and maps storage/integrity errors
to stable error codes. The four `analyze_*` methods and `verify_replay`,
`list_tasks`, `get_context`, `submit_change_request` are read-only: no
mutation, no events, no idempotency records.

### MCP (stdio transport)

Eleven tools, each taking a single `request: str` argument (a
JSON-serialized request document; duplicate keys, NaN/Infinity and
non-object roots are rejected):

| Tool | Gateway method | Mutates |
|---|---|---|
| `rsm_create_task` | `create_task` | yes |
| `rsm_fork_task` | `fork_task` | yes |
| `rsm_get_context` | `get_context` | no |
| `rsm_verify_replay` | `verify_replay` | no |
| `rsm_list_tasks` | `list_tasks` | no |
| `rsm_analyze_item_graph` | `analyze_item_graph` | no |
| `rsm_analyze_coverage` | `analyze_coverage` | no |
| `rsm_analyze_dependency_validity` | `analyze_dependency_validity` | no |
| `rsm_analyze_coverage_completeness` | `analyze_coverage_completeness` | no |
| `rsm_submit_change_request` | `submit_change_request` | no (validation only) |
| `rsm_execute_change_request` | `execute_change_request` | yes |

One read-only resource: `rsm://docs/request-contract/v1`
(`text/markdown`) serving `docs/rsm-mcp-request-contract.md`.

## 4. Analysis semantics (contract-level)

- **`analyze_coverage`** — structural coverage between
  caller-selected requirement/verification item IDs under a
  caller-chosen `relation_type`. Direct ACTIVE relationships only;
  direction ignored for assignment; no transitive coverage.
- **`analyze_coverage_completeness`** — derives the requirement
  inventory from the task's own `REQUIREMENT` items and evaluates only
  direct ACTIVE `VERIFIES` edges of the form `VERIFICATION →
  REQUIREMENT`. Only `CONFIRMED` verifications count as `COVERED`;
  requirements outside the assessed status set report
  `NOT_APPLICABLE`; non-conforming `VERIFIES` edges are reported in
  `nonconforming_links`, never dropped. `COVERED` is a structural fact —
  not a statement about test success or requirement fulfillment.
- **`analyze_dependency_validity`** — direct ACTIVE `REQUIRES`
  prerequisites of `DECISION` items only; three structural states;
  prerequisite statuses reported verbatim (a non-`ACTIVE` status is a
  fact, not a judgment).
- **`analyze_item_graph`** — bounded `DEPENDENCIES`/`IMPACT`
  reachability with explicit `complete`/`incomplete_reasons`.
- **`analyze_conflicts` / `analyze_historical_conflicts`** —
  rule-based conflict detection on current or historical snapshots;
  rules are caller-supplied.
- **`evaluate_policy` / `simulate_changes` / `simulate_proposals` /
  `validate_approved_proposal`** — pure, storage-free functions over
  supplied snapshots and proposals.

`VERIFIES` is directed and excluded from generic dependency/impact
traversal. No analysis mutates state, writes events, or records
idempotency entries.

## 5. Proven guarantees (code + tests)

- Atomicity of projection + events + idempotency record, including
  crash scenarios on file-backed SQLite.
- Idempotent replay semantics per `(operation, idempotency_key)`;
  canonical request hashing; `IdempotencyConflict` on divergent reuse.
- Deterministic transitions restricted to `transitions.py`;
  `expected_version` optimistic concurrency.
- Monotone `event_seq` per task with `(task_id, event_seq)` uniqueness.
- `verify_replay` consistency checking.
- `user_version`-based SQLite migration (0→1) preserving data, indexes,
  foreign keys and triggers, including `legacy_alter_table` handling
  for trigger reparse safety; multi-process initialization serialized
  via `BEGIN IMMEDIATE`.
- MCP adapter purity: AST-enforced single gateway delegation; no
  storage or core write access.
- Read-only guarantee of all analysis paths (state-dump comparisons in
  tests).

## 6. Test status

Suite: **1311 tests + 789 subtests, all passing** (Python
`pytest tests/`). Coverage includes unit, integration, gateway, MCP
(including real stdio sessions), fork, replay, crash-recovery,
concurrency, migration and multi-process initialization tests.

Not covered: very large task performance, long-running operation,
transports other than stdio.

## 7. Known limitations (explicitly not guaranteed)

- No authentication or authorization — stdio MCP is a local transport;
  gateway validation is the only enforcement boundary.
- `actor`/`approved_by`/`created_by` are caller-declared strings, not
  identity proofs. `APPROVED_CONSISTENT` is structural consistency of
  handoff documents, not an access-control decision.
- No gateway linearizability: snapshot reads and gate evaluation are
  not linearized against concurrent commits; correctness rests on
  idempotency probes and atomic core checks.
- No single-flight coalescing: parallel identical requests are
  serialized safely but both callers may observe `executed: true`.
- Coverage completeness sees only registered `REQUIREMENT` items;
  requirements existing outside RSM cannot be detected.
- `COVERED`/`UNCOVERED` are structural statements only — no claim about
  truth, test success, verification quality, or requirement fulfillment.
- Dependency validity is not transitive; no status cascades; no
  automatic conflict resolution.
- Forks never merge or synchronize with their source.
- No power-loss or hardware-level durability guarantee beyond SQLite
  transaction semantics.

## 8. References

- Wire contract (authoritative for MCP requests):
  `docs/rsm-mcp-request-contract.md` — also exposed as
  `rsm://docs/request-contract/v1`.
- Analysis specs: `docs/rsm-coverage-analysis-spec.md`,
  `docs/rsm-coverage-completeness-spec.md`,
  `docs/rsm-dependency-validity-spec.md`.
- Feature specs: `docs/rsm-task-forking-spec.md`,
  `docs/rsm-phase-10-graph-analysis-spec.md`,
  `docs/rsm-phase-10-list-tasks-spec.md`,
  `docs/rsm-phase-10-verify-replay-spec.md`.
- Architecture drafts: `docs/rsm-agent-execution-architecture.md`,
  `docs/rsm-phase-8-draft.md` (§11.3 MCP adapter), phase drafts
  `rsm-phase-*-draft.md`.
- Working rules for coding agents: `AGENTS.MD`.
