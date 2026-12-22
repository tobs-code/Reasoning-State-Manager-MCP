# Reasoning State Manager (RSM)

RSM is a deterministic state and control kernel for reasoning-based workflows.
It gives LLM-driven agents a structured, auditable memory of *what is currently
believed, decided, evidenced, and pending* — independent of any model, provider,
or agent framework.

An LLM or external agent may **propose** changes. Only the deterministic core
decides, against explicit rules, whether a change is permitted — and persists
it atomically with its justification.

## What can RSM be used for?

RSM is designed for applications where AI agents or other automated systems
need to work with persistent state — while keeping changes controlled,
traceable, and verifiable.

It is not tied to a specific industry, model, or agent framework. Its data
model provides generic building blocks for representing tasks, facts,
hypotheses, decisions, evidence, dependencies, and state changes.

Typical application areas include:

### AI agent workflows

Give multiple agents a shared, persistent state instead of relying on
separate chat histories or loosely synchronized memory files.

- Track what an agent has discovered, proposed, decided, or left unresolved.
- Preserve the evidence and context behind individual statements.
- Detect conflicting information and structural dependencies.
- Prevent agents from silently overwriting each other's state.
- Keep a verifiable history of changes across sessions and agents.

### Project and task management

Use RSM as a structured state backend for projects involving multiple tasks,
requirements, decisions, and dependencies.

- Track requirements, implementation steps, decisions, and open questions.
- Represent dependencies between tasks and work items.
- Analyze which items may be affected by a proposed change.
- Reconstruct the project state at an earlier point in time.
- Maintain an auditable record of changes.

### Engineering and maintenance workflows

Manage the documented state surrounding technical systems, equipment, and
maintenance processes.

- Record observations, faults, inspections, and maintenance findings.
- Attach measurement records, reports, and other evidence.
- Link components, dependencies, and related findings.
- Identify conflicting reports or incomplete information.
- Track proposed and executed changes.

RSM manages the documented workflow and its consistency. It does not replace
machine diagnostics, safety controllers, or domain-specific engineering
logic.

### Requirements and change management

Use RSM to track how requirements and technical decisions relate to each
other over time.

- Maintain traceability between requirements, evidence, and decisions.
- Identify dependencies and potential change impact.
- Detect explicitly represented structural conflicts.
- Validate proposed changes before execution.
- Reconstruct the state that a change was originally based on.

### Research and evidence management

Organize evolving investigations where findings, hypotheses, and evidence
must remain distinguishable.

- Track facts, hypotheses, decisions, and unresolved questions.
- Associate sources and observations with individual findings.
- Represent supporting and contradicting evidence.
- Identify conflicting findings.
- Preserve the history of how an investigation evolved.

RSM tracks evidence and its relationships. It does not determine whether a
source is reliable or a claim is scientifically true.

### Risk, incident, and compliance tracking

Use RSM as a traceable state layer for processes that require documented
findings, dependencies, decisions, and corrective actions.

Examples include IT incidents, risk assessments, audit findings, corrective
actions, and change-control processes.

---

**The common principle:** RSM does not need to understand the domain itself.
The application defines what its tasks, items, evidence, and relationships
mean. RSM provides the deterministic state management, validation, history,
and control mechanisms around them.

RSM is infrastructure for building controlled, stateful workflows — not a
ready-made project management, maintenance, or compliance application.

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
  documents are structurally consistent — it is not authorization, grants
  no permission, and does not substitute for an external approval process.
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
        MCP["MCP server (stdio)<br/>11 tools + contract resource"]
    end

    subgraph Gateway["AgentGateway"]
        CT["create_task<br/>(idempotent execute)"]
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
    CT --> Core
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

- Tasks, items (`FACT`, `HYPOTHESIS`, `DECISION`, `CONSTRAINT`, `OPEN`,
  `REQUIREMENT`, `VERIFICATION`),
  evidence, evidence links (`SUPPORTS` / `CONTRADICTS` / `CONTEXT`), and typed
  relationships (`RELATES_TO`, `DEPENDS_ON`, `REQUIRES`, `CONTRADICTS`,
  `VERIFIES`)
- Defined status transitions with optimistic version checks and mandatory
  reasons/evidence
- Idempotent mutations keyed by `(operation, idempotency_key)` with canonical
  request hashing
- `fork_task` — atomic, idempotent fork of a task's complete historical
  state up to a chosen event watermark (`as_of_sequence`) into a new
  independent task with its own event history; provenance and ID mappings
  are stored as projections and fully verified by `verify_replay`;
  `get_fork_provenance` reads the provenance projection (a projection read,
  not an integrity proof)

**History and reconstruction**

- Append-only event log with per-task monotone `event_seq`
- `get_snapshot`, `get_events`, `reconstruct_context`,
  `reconstruct_historical_context` (point-in-time)
- `verify_replay` — deterministic reconstruction compared against stored
  projections; reports inconsistencies, never auto-repairs

**Analysis (all read-only)**

- Transitive dependencies and impact, direct dependencies, impact candidates
- Structural coverage analysis (`analyze_coverage`): direct ACTIVE
  relationships between explicitly supplied requirement and verification item
  IDs for an explicitly chosen relationship type; no role inference, item
  status evaluation, or transitive coverage
- Coverage completeness analysis (`analyze_coverage_completeness`):
  read-only, task-scoped inventory of all `REQUIREMENT` items and their
  coverage by `CONFIRMED` `VERIFICATION` items via directed `VERIFIES`
  relationships (`VERIFICATION → REQUIREMENT`); non-conforming `VERIFIES`
  links are reported separately, no transitive coverage
- Dependency validity analysis (`analyze_dependency_validity`): read-only
  status evaluation of direct active `REQUIRES` prerequisites of `DECISION`
  items; exact prerequisite status is preserved, no mutation or transitive
  analysis
- Conflict detection (`analyze_conflicts`, `analyze_historical_conflicts`)
- Policy evaluation (`evaluate_policy`), change/proposal simulation
  (`simulate_changes`, `simulate_proposals`)

**Agent integration**

- `AgentGateway.create_task` — idempotent task creation with the same
  replay/conflict semantics as execute; returns the task identity needed for
  all subsequent operations
- `AgentGateway.get_context` — structured, bounded context documents
- `AgentGateway.verify_replay` — read-only event-log/projection consistency
  verification (Phase 10)
- `AgentGateway.list_tasks` — read-only task discovery listing with keyset
  pagination (Phase 10)
- `AgentGateway.analyze_item_graph` — read-only, task-scoped structural
  analysis of the item relationship graph (`DEPENDENCIES`/`IMPACT` modes,
  bounded traversal with explicit `complete`/`incomplete_reasons`, Phase 10)
- `AgentGateway.analyze_coverage` — read-only structural coverage of
  explicitly selected requirement/verification item IDs under an explicitly
  chosen relationship type, with a single-read-snapshot watermark
- `AgentGateway.analyze_dependency_validity` — read-only status evaluation
  of direct active `REQUIRES` prerequisites of `DECISION` items, reporting
  exact prerequisite statuses (no mutation, no transitive analysis)
- `AgentGateway.analyze_coverage_completeness` — read-only coverage
  completeness derived from the task's own `REQUIREMENT` items and direct
  ACTIVE `VERIFIES` (VERIFICATION → REQUIREMENT) edges, with a
  single-read-snapshot watermark
- `AgentGateway.submit_change_request` — full validation report (check matrix,
  freshness, handoff consistency); never mutates
- `AgentGateway.execute_change_request` — idempotent execution envelope with
  replay probes, stale-context detection, and explicit handling of unknown
  commit outcomes
- MCP server over stdio exposing exactly eleven tools:
  `rsm_create_task`, `rsm_fork_task`, `rsm_get_context`,
  `rsm_verify_replay`, `rsm_list_tasks`, `rsm_analyze_item_graph`,
  `rsm_analyze_coverage`, `rsm_analyze_dependency_validity`,
  `rsm_analyze_coverage_completeness`,
  `rsm_submit_change_request`,
  `rsm_execute_change_request`, plus one read-only resource containing the
  complete request contract at `rsm://docs/request-contract/v1`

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
- **Fork is a point-in-time copy, not a merge or sync.** `fork_task`
  snapshots the historical state of the source task; the source task stays
  unchanged and the fork evolves independently. There is no back-propagation
  of changes in either direction.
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

**Current regression:** `1254 passed, 770 subtests` (`pytest tests/`, Python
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

The server exposes exactly eleven tools — `rsm_create_task`,
`rsm_fork_task`, `rsm_get_context`, `rsm_verify_replay`, `rsm_list_tasks`,
`rsm_analyze_item_graph`, `rsm_analyze_coverage`,
`rsm_analyze_dependency_validity`, `rsm_analyze_coverage_completeness`,
`rsm_submit_change_request`,
`rsm_execute_change_request` — all delegating to
one shared `AgentGateway`. It also exposes the complete request contract as
the read-only MCP resource `rsm://docs/request-contract/v1` (`text/markdown`).
MCP clients can discover it through `resources/list` and retrieve the full
Markdown document through `resources/read`. See
[docs/rsm-mcp-execute-integration.md](docs/rsm-mcp-execute-integration.md)
for the wire contract, including the FastMCP behavior that `dict` results are
returned as JSON text in `content[0].text` with `structuredContent=None`.

## Using RSM with MCP Clients

RSM ships an optional MCP adapter (`rsm/mcp_server.py`) that exposes the agent
gateway to any MCP-compatible client. It uses **stdio transport only**: the
client launches the server as a local child process — there is no network
port, and no built-in authentication or authorization. Access control remains
the responsibility of the host application.

### Prerequisites

- Python 3.11 or newer (developed and tested on 3.14).
- A clone of this repository. The core has no third-party dependencies.
- The optional MCP SDK, installed into the same interpreter that will run the
  server:

```powershell
# from the repository root, Windows PowerShell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-mcp.txt   # mcp==1.30.0
```

A virtual environment is optional but recommended. Whichever interpreter you
choose must have the `mcp` package installed.

### Visual Studio Code (Windows)

VS Code can launch local MCP servers defined in `.vscode/mcp.json` at the
workspace root. Create that file inside the RSM checkout:

```json
{
  "servers": {
    "rsm": {
      "type": "stdio",
      "command": "python",
      "args": ["-m", "rsm.mcp_server", "--db", "state.sqlite"],
      "cwd": "C:/path/to/rsm"
    }
  }
}
```

- `cwd` must point at the repository root: it makes the `rsm` package
  importable and determines where `state.sqlite` is created (on first use;
  the file is not covered by `.gitignore`, so point `--db` elsewhere if you
  prefer not to keep it in the checkout).
- `command` must resolve to an interpreter that has `mcp` installed. If
  `python` on your `PATH` is not that interpreter, use the absolute path to
  the virtual-environment executable instead, e.g.
  `"command": "C:/path/to/rsm/.venv/Scripts/python.exe"`.
- `.vscode/` is gitignored, so this configuration stays local to your
  machine.

After saving the file, VS Code detects the new server and asks for trust.
Start or restart it via the **MCP: List Servers** command (Command Palette);
once running, the eleven tools are offered to Copilot Chat like any other MCP
tool.

Newer VS Code versions also offer a Copilot-native format (`mcpServers` in
`.mcp.json` or the user `mcp-config.json`); the `.vscode/mcp.json` format
shown here remains supported.

### Available tools

| Tool | Purpose | Mutates state? |
|---|---|---|
| `rsm_create_task` | Creates a new task container (`schema_version`, `title`, optional `idempotency_key`). Returns the `task_id` needed for all subsequent calls; creates no items, evidence or relationships | Yes |
| `rsm_fork_task` | Forks an existing task (`schema_version`, `source_task_id`, optional `as_of_sequence` watermark, `title` override, `idempotency_key`) into a new independent task copied from the reconstructed source state; the source task stays unchanged and no synchronization or merge occurs | Yes |
| `rsm_get_context` | Returns the structured task state (current or historical point-in-time) with sequence watermarks that can serve as `based_on` in change requests | No — read-only |
| `rsm_verify_replay` | Reconstructs the task state from its event log and compares it with the stored projection, reporting `consistent` or `INTEGRITY_VIOLATION` | No — read-only |
| `rsm_list_tasks` | Lists tasks for discovery in deterministic `(created_at, task_id)` order with keyset pagination (`limit`, `cursor`, `has_more`, `next_cursor`). Returns discovery fields only | No — read-only |
| `rsm_analyze_item_graph` | Analyzes the item relationship graph of one task: `DEPENDENCIES` (outgoing ACTIVE `DEPENDS_ON`/`REQUIRES`) or `IMPACT` (reversed directed + symmetric edges) reachability with bounded `max_depth`/`max_nodes`, explicit `complete`/`incomplete_reasons`, and the analyzed `evaluated_at_sequence` watermark | No — read-only |
| `rsm_analyze_coverage` | Structural coverage between caller-selected requirement/verification item IDs under an explicitly chosen `relation_type`: direct ACTIVE relationships only, no transitive coverage, no item-status or truth assessment | No — read-only |
| `rsm_analyze_dependency_validity` | Read-only status evaluation of direct active `REQUIRES` prerequisites of `DECISION` items: three structural states with exact prerequisite statuses — a non-`ACTIVE` status is reported verbatim, not judged | No — read-only |
| `rsm_analyze_coverage_completeness` | Read-only coverage completeness: derives `REQUIREMENT` items from the task itself and evaluates direct ACTIVE `VERIFIES` (VERIFICATION → REQUIREMENT) edges — `COVERED`/`UNCOVERED`/`NOT_APPLICABLE` states, nonconforming links reported verbatim; structural fact only, no fulfillment claim | No — read-only |
| `rsm_submit_change_request` | Optional preflight: validates a proposed change and returns a check matrix. `valid=true` means validation passed at the evaluated watermark — not approval, reservation, or execution | No — read-only |
| `rsm_execute_change_request` | Authoritative execution: re-validates against the live state and, on success, commits the mutation through the core | Yes |

Every tool takes a single `request` argument: a JSON-serialized request
document (duplicate keys, `NaN`/`Infinity`, and non-object roots are
rejected). The full request contract — envelope fields, per-operation
`fields` tables, JSON examples, idempotency, `based_on`, and error codes —
is documented in
[docs/rsm-mcp-request-contract.md](docs/rsm-mcp-request-contract.md) and
exposed read-only to MCP clients as the resource
`rsm://docs/request-contract/v1` with MIME type `text/markdown`. Clients can
discover it via `resources/list` and read it via `resources/read`; reading it
does not constitute approval or authorization. Domain rejections such as
`VALIDATION_ERROR`, `STALE_CONTEXT`, `IDEMPOTENCY_CONFLICT`, and
`COMMIT_OUTCOME_UNKNOWN` are returned as structured data inside the response
envelope — not as transport errors.

Execute is idempotent per `(operation, idempotency_key)`: retries of the
same logical operation must reuse the same key and request. `rsm_create_task`
follows the same rule under the `(create_task, idempotency_key)` scope —
without an explicit key a deterministic `agent:`-derived key is used, so
retrying the identical request replays the stored result instead of
creating a second task. On
`COMMIT_OUTCOME_UNKNOWN` (`executed: null`), retry with the same key — never
a new one. Approval consistency (`APPROVED_CONSISTENT`) is structural
consistency of handoff documents — it is not authentication or
authorization, grants no permission by itself, and does not substitute
for an external approval process. No MCP
tool produces `ActionProposal`/`Approval` documents: the optional `handoff`
field can only be supplied with documents produced by an external policy /
simulation flow or a trusted human process — an agent must not fabricate
approval by assertion, and omitting `handoff` is always valid.

Typical lifecycle: create a task with `rsm_create_task`, inspect it with
`rsm_get_context`, optionally preflight a change with
`rsm_submit_change_request`, then commit it with
`rsm_execute_change_request`. Submit is only validation — execution
always re-validates against the live state.

### Other MCP clients

Any MCP client that can spawn a local stdio process can host RSM: configure
it to run `python -m rsm.mcp_server --db <path-to-sqlite>` with the
repository root as the working directory, using an interpreter that has
`mcp` installed. The wire contract is documented in
[docs/rsm-mcp-execute-integration.md](docs/rsm-mcp-execute-integration.md).

### Troubleshooting

- **`ModuleNotFoundError: No module named 'rsm'`** — `cwd` is not the
  repository root, or the server was started from another directory.
- **`RuntimeError: ... The optional MCP SDK is not installed`** — the `mcp`
  package is missing in the interpreter named by `command`; run
  `pip install -r requirements-mcp.txt` with that interpreter.
- **Server starts but tools never appear** — restart the server via
  **MCP: List Servers** and confirm the trust/start prompt was accepted;
  check that `command` resolves to the intended interpreter.
- **Server exits immediately** — run the command manually from the repo
  root (`python -m rsm.mcp_server --db state.sqlite`); argparse and import
  errors print to stderr. An unusable `--db` path (missing parent directory,
  a directory instead of a file, or a non-SQLite file) is reported as
  `rsm-mcp: could not open database (--db '...'): <cause>`
  on stderr with exit code 2 — no MCP session is started and no traceback
  is printed. The server never creates missing parent directories.
- **Connection drops or garbled responses** — MCP stdio uses stdout as the
  protocol channel. The RSM adapter itself prints nothing, but do not wrap
  the launch in scripts or shells that write logging to stdout.

## Project status

The implementation through Phase 10 is stable at milestone commit `62a079e`;
the read-only coverage/dependency-validity analyses and task forking plus
their gateway/MCP exposure landed afterwards (current head `ddbb81a`).

The current regression suite reports **1254 passed tests and 770 subtests**.

There is no active development phase. Further changes are driven by concrete
requirements, reproducible defects, or demonstrated limitations rather than
speculative feature expansion.

## Documentation

- [Agent Execution Architecture](docs/rsm-agent-execution-architecture.md) —
  design specification and verified implementation status of the gateway,
  idempotency, and execute path
- [Execute Implementation Plan](docs/rsm-agent-execution-implementation-plan.md)
  — step-by-step implementation record, audits, and deviations
- [Coverage Analysis](docs/rsm-coverage-analysis-spec.md) — read-only
  structural coverage semantics and Gateway request/response contract
- [Coverage Completeness](docs/rsm-coverage-completeness-spec.md) — read-only
  task-wide requirement/verification inventory via `REQUIREMENT`,
  `VERIFICATION` item types and the directed `VERIFIES` relationship type,
  including schema migration semantics
- [Dependency Validity Analysis](docs/rsm-dependency-validity-spec.md) —
  read-only status evaluation of active direct `REQUIRES` prerequisites of
  `DECISION` items
- [Task Forking](docs/rsm-task-forking-spec.md) — historical state fork
  semantics, watermark reconstruction, fork events, provenance/mapping
  projections, and integrity verification
- [MCP Execute Integration](docs/rsm-mcp-execute-integration.md) — MCP adapter
  contract and verification notes
- [MCP Request Contract](docs/rsm-mcp-request-contract.md) — authoritative
  request schemas and JSON examples for all eleven MCP tools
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
