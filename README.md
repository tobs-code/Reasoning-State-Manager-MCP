# Reasoning State Manager (RSM)

RSM is a deterministic state and control kernel for reasoning-based workflows.
It gives LLM-driven agents a structured, auditable memory of *what is currently
believed, decided, evidenced, and pending* — independent of any model, provider,
or agent framework.

An LLM or external agent may **propose** changes. Only the deterministic core
decides, against explicit rules, whether a change is permitted — and persists
it atomically with its justification.

## Why not just chat history?

Chat history is unstructured, unverifiable, and lossy. RSM replaces it with:

- an **append-only event log** that is the authoritative history;
- **materialized projections** (tasks, items, evidence, relationships) that can
  always be reconstructed and verified by replay;
- **explicit status transitions** with version checks, evidence references, and
  mandatory reasons;
- **idempotent mutations**, so retries and duplicate submissions cannot create
  double effects;
- a **validation/execution boundary**: proposals, approvals, and executions are
  separate, checkable steps — never implicit.

RSM does not judge whether a statement is *true*. It manages *which statements
exist, what status they have, and which evidence is attached* — traceably.

## Design principles

- **The event log is authoritative.** Projections are derived state; replay
  must always be able to reconstruct them (`verify_replay`).
- **The core controls all persistent mutations.** Storage is a dumb adapter;
  agents never write to it directly.
- **Read-only analysis is deterministic.** Context reconstruction, dependency
  and impact analysis, conflict detection, and policy evaluation change
  nothing and produce no events.
- **Proposals are not approvals.** A transition proposal is read-only advice,
  not a permission.
- **Approvals are not executions.** `APPROVED_CONSISTENT` means the handoff
  documents are structurally consistent — it is not authorization.
- **Agents propose; the core decides.** External agents cannot bypass core
  validation.
- **No implicit cascades.** No automatic conflict resolution, no hidden status
  propagation.

## Architecture

```mermaid
flowchart LR
    subgraph External["External agent / LLM"]
        Agent["Agent client"]
    end

    subgraph Adapter["Transport adapter (optional)"]
        MCP["MCP server (stdio)<br/>3 tools"]
    end

    subgraph Gateway["AgentGateway"]
        GC["get_context<br/>(read-only)"]
        SV["submit_change_request<br/>(validation only)"]
        EX["execute_change_request<br/>(idempotent execute)"]
    end

    subgraph Core["ReasoningStateManager (deterministic core)"]
        MUT["Mutations:<br/>tasks, items, evidence,<br/>links, relationships,<br/>transitions"]
        POL["Policy / simulation /<br/>conflict / graph analysis"]
    end

    subgraph Store["SQLiteStore (SQLite, WAL)"]
        DB[("Projections +<br/>append-only event log +<br/>idempotency records")]
    end

    Agent -->|"tool calls"| MCP
    Agent -.->|"direct Python API"| Gateway
    MCP --> Gateway
    GC --> Core
    SV --> Core
    EX --> Core
    MUT --> Store
    POL --> Store
    Store --> DB
```

Trust boundaries:

- **MCP is only a transport adapter.** It holds no logic of its own and shares
  one `AgentGateway` instance with any direct Python usage.
- **The gateway orchestrates, never mutates.** All writes go through public
  core methods inside a single SQLite transaction (projection + event +
  idempotency record commit atomically or not at all).
- **Validation is not execution.** `submit_change_request` returns a check
  matrix; only `execute_change_request` can commit — and it re-validates
  everything itself.

## Current capabilities

**State management**

- Tasks, items (`FACT`, `HYPOTHESIS`, `DECISION`, `CONSTRAINT`, `OPEN`),
  evidence, evidence links (`SUPPORTS` / `CONTRADICTS` / `CONTEXT`), and typed
  relationships (`RELATES_TO`, `DEPENDS_ON`, `REQUIRES`, `CONTRADICTS`)
- Defined status transitions with optimistic version checks and mandatory
  reasons/evidence
- Idempotent mutations keyed by `(operation, idempotency_key)` with canonical
  request hashing

**History and reconstruction**

- Append-only event log with per-task monotone `event_seq`
- `get_snapshot`, `get_events`, `reconstruct_context`,
  `reconstruct_historical_context` (point-in-time)
- `verify_replay` — deterministic reconstruction compared against stored
  projections; reports inconsistencies, never auto-repairs

**Analysis (all read-only)**

- Transitive dependencies and impact, direct dependencies, impact candidates
- Conflict detection (`analyze_conflicts`, `analyze_historical_conflicts`)
- Policy evaluation (`evaluate_policy`), change/proposal simulation
  (`simulate_changes`, `simulate_proposals`)

**Agent integration**

- `AgentGateway.get_context` — structured, bounded context documents
- `AgentGateway.submit_change_request` — full validation report (check matrix,
  freshness, handoff consistency); never mutates
- `AgentGateway.execute_change_request` — idempotent execution envelope with
  replay probes, stale-context detection, and explicit handling of unknown
  commit outcomes
- MCP server over stdio exposing exactly three tools:
  `rsm_get_context`, `rsm_submit_change_request`,
  `rsm_execute_change_request`

## What RSM does NOT do

- **Does not decide truth.** `SUPPORTS`/`CONTRADICTS` are relationships, not
  proof. RSM tracks *status and provenance*, not correctness.
- **Does not provide agent intelligence.** It stores and governs state; it
  does not reason for the agent.
- **Does not authenticate or authorize.** `APPROVED_CONSISTENT` is structural
  consistency of handoff documents — not an access-control decision. Application
  security remains the application's responsibility.
- **Does not guarantee concurrent request coalescing.** Parallel identical
  requests are serialized safely by the core, but both callers may observe
  `executed: true`; there is no single-flight guarantee at the gateway.
- **Does not guarantee gateway linearizability.** Snapshot reads and gate
  evaluation are not linearized against concurrent commits; correctness is
  enforced by the idempotency probes and the core's atomic checks instead.
- **Does not resolve conflicts automatically.** Conflicts are reported, not
  settled; there are no implicit status cascades.
- **Does not protect against power loss or hardware failure.** Crash safety is
  tested at process-abort level on file-backed SQLite (WAL,
  `synchronous=FULL`); OS/hardware failure semantics are out of scope.

## Reliability and testing

The test suite verifies, among other things:

- **Atomicity** — a failed write leaves no partial state (projection, event,
  and idempotency record commit together or not at all).
- **Idempotency** — same key + same request replays the stored response; same
  key + different request is rejected with `IDEMPOTENCY_CONFLICT`.
- **Crash recovery** — real subprocess aborts on a shared file-backed
  database: six deterministic in-process abort points (during probe, during
  gates, mid-transaction, before commit, after commit, after read-back) plus
  repeated external process kills in the commit window, where the outcome
  (rollback *or* commit) is timing-dependent but always atomic. Every
  scenario ends in a consistent, replay-verifiable state.
- **Concurrency** — parallel identical and conflicting requests across
  independent connections; single mutation guaranteed, coalescing explicitly
  not claimed.
- **Replay** — `verify_replay` consistency checked independently after every
  scenario.

**Current regression:** `948 passed, 567 subtests` (`pytest tests/`, Python
3.14). Crash tests cover the `ADD_ITEM` operation as the representative
mutation path; other operations share the same transaction machinery.

Run the tests:

```bash
python -m pytest tests/
```

## Installation and usage

The core has **no third-party dependencies** (standard library only, Python
3.11+; developed and tested on Python 3.14).

```bash
git clone <repository-url>
cd rsm
```

The MCP adapter additionally requires the official MCP SDK:

```bash
pip install -r requirements-mcp.txt   # mcp==1.30.0
```

### Minimal core usage (verified against the current API)

```python
from rsm import ReasoningStateManager, SQLiteStore

with SQLiteStore("state.sqlite") as store:
    rsm = ReasoningStateManager(store)

    task = rsm.create_task(idempotency_key="t1", title="Investigation")
    item = rsm.add_item(
        idempotency_key="i1",
        task_id=task["task_id"],
        item_type="FACT",
        content="The sky is blue",
    )

    # Same key + same request -> stored response, no duplicate mutation.
    again = rsm.add_item(
        idempotency_key="i1",
        task_id=task["task_id"],
        item_type="FACT",
        content="The sky is blue",
    )
    assert again["item_id"] == item["item_id"]

    evidence = rsm.add_evidence(
        idempotency_key="e1",
        task_id=task["task_id"],
        kind="doc",
        content="source text",
    )
    rsm.link_evidence(
        idempotency_key="l1",
        item_id=item["item_id"],
        evidence_id=evidence["evidence_id"],
        relation="SUPPORTS",
    )

    rsm.verify_replay(task["task_id"]).consistent  # -> True
```

Every mutation takes an `idempotency_key`; read operations
(`get_snapshot`, `get_events`, `verify_replay`, analysis functions) never
mutate state.

### MCP server (stdio)

```bash
python -m rsm.mcp_server --db state.sqlite
```

The server exposes exactly three tools — `rsm_get_context`,
`rsm_submit_change_request`, `rsm_execute_change_request` — all delegating to
one shared `AgentGateway`. See
[docs/rsm-mcp-execute-integration.md](docs/rsm-mcp-execute-integration.md)
for the wire contract, including the FastMCP behavior that `dict` results are
returned as JSON text in `content[0].text` with `structuredContent=None`.

## Project status

The implementation through Phase 9 plus the Execute Gateway, MCP integration,
and robustness test phase is **stable and frozen** at commit `8eda2c9`. There
is no active development phase; further work happens only against a concrete,
justified requirement.

## Documentation

- [Agent Execution Architecture](docs/rsm-agent-execution-architecture.md) —
  design specification and verified implementation status of the gateway,
  idempotency, and execute path
- [Execute Implementation Plan](docs/rsm-agent-execution-implementation-plan.md)
  — step-by-step implementation record, audits, and deviations
- [MCP Execute Integration](docs/rsm-mcp-execute-integration.md) — MCP adapter
  contract and verification notes
- `AGENTS.MD` — binding architecture principles and working rules for
  contributors/agents
- `docs/rsm-phase-*-draft.md`, `docs/rsm-phase-*-final.md` — historical phase
  specifications (context, superseded where the consolidated documents say so)
- `benchmarks/README.md` — performance measurement harness notes

## License

Licensed under the [Apache License, Version 2.0](LICENSE). The core and all
bundled sources are original work; the only external dependency is the
optional `mcp` package (`requirements-mcp.txt`), which is not vendored and
remains under its own license terms.
