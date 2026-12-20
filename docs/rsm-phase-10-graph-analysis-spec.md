# Phase 10 — Implementation Specification: `rsm_analyze_item_graph`

Status: DESIGN SPECIFICATION — no implementation in this document.
Basis: repository state at `a0e73a5` (post `rsm_list_tasks` merge).
Design rationale source: `docs/rsm-phase-10-draft.md` §4.3 (Kandidat C),
verified line-by-line against the actual implementation. Where this
specification and the code disagree, the code is authoritative and this
specification must be corrected.

---

## 1. Purpose and Scope

`rsm_analyze_item_graph` is a read-only, task-scoped MCP tool that lets an
external agent structurally explore the item relationship graph of one
task: which items an item depends on (`DEPENDENCIES`) and which items may
be structurally affected by it (`IMPACT`).

The tool is exclusively:

- read-only (no events, no mutations, no idempotency records);
- deterministic for the same evaluated state and parameters;
- task-scoped;
- bounded and explainable (`complete` flag + effective limits);
- free of status interpretation, truth assessment, approval, or
  execution semantics.

`DEPENDENCIES` and `IMPACT` name **two genuinely different traversals**
(§5.1) — they are not inverse spellings of one walk. The shared envelope
is justified because both modes share request shape, snapshot semantics,
bounds, and error contract; the per-mode edge semantics are documented
separately and must not be "unified" artificially.

Explicitly out of scope (per draft §4.3 / §6 decisions, reaffirmed here):

- `analyze_historical_context` — requires a `HistoricalContextObject`
  that cannot be constructed over MCP (IMPLEMENTED constraint,
  `core.py:498-500`);
- `get_potential_impact_candidates` — different result shape
  (`POTENTIAL_DIRECT_CANDIDATE`, `changed_item_role`); covered
  practically by `IMPACT` + `max_depth=1` (YAGNI, draft §Kandidat C);
- `get_direct_dependencies` — identical to `DEPENDENCIES` +
  `max_depth=1` (IMPLEMENTED, `core.py:482-483`);
- `analyze_conflicts`, `evaluate_policy`, handoff building — not
  JSON-serializable contracts (draft §Kandidat D).

## 2. Current Architecture — verified facts (IMPLEMENTED)

All claims below were verified against the code at `a0e73a5`.

### 2.1 Core analysis pipeline

| Component | Location | Fact |
|---|---|---|
| Public entry points | `core.py:476-483` | `get_transitive_dependencies`, `get_transitive_impact` → `_graph_analysis(analysis="dependencies"|"impact")`; `get_direct_dependencies` = dependencies with `max_depth=1` |
| `_graph_analysis` | `core.py:485-496` | One `_read_transaction`: `_task(conn, task_id)` (→ `TaskNotFound`), item lookup with `item["task_id"] != task_id` → `ItemNotFound` (cross-task items are reported as not-found), then loads **all** `relationships` rows of the task (`ORDER BY relationship_id`) and all `item_id`s of the task. Validation + traversal run on the materialized rows |
| `_validate_analysis_relationships` | `core.py:212-251` | Strict integrity gate over the whole task graph: required fields, non-blank text fields, `task_id`/endpoint task match, `relation_type ∈ {RELATES_TO, DEPENDS_ON, REQUIRES, CONTRADICTS}`, `status ∈ {ACTIVE, REVOKED}`, `relationship_version ≥ 1`, no self-relationships, both endpoints must exist in the task's item set, symmetric types (`RELATES_TO`, `CONTRADICTS`) must have canonically ordered endpoints (`source_id < target_id`), ACTIVE ⇒ no revocation fields, REVOKED ⇒ `revoked_at`/`revoked_reason` present and bounded. Any violation → `IntegrityViolation` |
| `_analysis_adjacency` | `core.py:160-178` | Builds directed adjacency **only from `status == "ACTIVE"` rows**; REVOKED relationships are invisible to traversal. Neighbor lists are sorted tuples `(neighbor_id, relationship_id)` → deterministic adjacency |
| `traverse` | `traversal.py:21-88` | Pure, SQLite-free, level-synchronous BFS. Per-level canonical path selection (`min` over `(path_item_ids, path_relationship_ids)`), stage sort, deterministic entry order `(distance, item_id, path_item_ids, path_relationship_ids)`. Cycle-safe via `confirmed` set (each node entered once). See §5.3 for exact `max_depth`/`max_nodes`/`complete` semantics |
| Result models | `models.py:176-196` | `DependencyResult(item_id, distance, path_item_ids, path_relationship_ids)`; `ImpactResult(affected_item_id, distance, …)` — **different ID field name per mode**; `AnalysisResult(analysis_id ∈ {"dependencies","impact"}, start_item_id, results, complete)` |

### 2.2 Mode semantics — the actual edge rules (IMPLEMENTED)

`_analysis_adjacency` (`core.py:160-178`):

- `analysis == "dependencies"`: **only** `DEPENDS_ON` and `REQUIRES`
  edges are followed, direction `source → target`. Reading: "the items
  this item depends on / requires" (outgoing directed edges).
  `RELATES_TO` and `CONTRADICTS` are **ignored entirely** — an item
  related only via `RELATES_TO` has *no* dependency neighbors.
- `analysis == "impact"`: `DEPENDS_ON`/`REQUIRES` edges are followed
  **reversed** (`target → source`: who depends on/requires this item);
  `RELATES_TO`/`CONTRADICTS` are followed **both directions** (they are
  the symmetric class, `_SYMMETRIC_RELATION_TYPES`, `core.py:68`).

Consequences that must be documented, not smoothed over:

- The two modes are **not** inverses: `DEPENDENCIES` never sees
  `RELATES_TO`/`CONTRADICTS`; `IMPACT` sees all four types.
- `DEPENDS_ON` and `REQUIRES` have **identical** traversal treatment in
  both modes — the type distinction is preserved in
  `path_relationship_ids` but carries no different weight.
- Traversal is **structural reachability only**. `impact_kind` in the
  separate `get_potential_impact_candidates` helper is
  `"POTENTIAL_DIRECT_CANDIDATE"` — the word "impact" denotes
  reachability, not causality, necessity, or truth.
- REVOKED relationships never participate (ACTIVE filter, §2.1).

### 2.3 Traversal bounds — exact semantics (IMPLEMENTED, `traversal.py`)

- `max_depth`: maximum path length in **edges/hops**. `distance` field =
  hop count (direct neighbors have `distance == 1`). `max_depth=None` →
  unbounded; `max_depth=0` → empty result, and `complete=false` whenever
  the start item has any reachable neighbor (verified:
  `test_max_depth_zero_returns_empty_incomplete_result`,
  `tests/test_phase5.py:181-191`). Core validation: `type() is int`,
  `>= 0`; `bool` rejected (`core.py:187-191`).
- `max_nodes`: counts the **start item** as one confirmed node
  (`traversal.py:31-35`); capacity is allocated per BFS level in canonical
  stage order — truncation is deterministic: the same nodes are always
  kept, the same are always dropped. `complete=false` iff at least one
  candidate was excluded (`excluded` flag) **or** the walk stopped at
  `max_depth` with confirmed-but-unexpanded nodes that still have
  unconfirmed neighbors (`traversal.py:75-85`). `max_nodes=None` →
  unbounded; validation `type() is int`, `>= 1`.
- `complete=true` is therefore a precise statement: "the traversal
  explored every node reachable under the requested bounds" — not "the
  graph is small".
- Result entries carry **full provenance**: `path_item_ids` (start…end,
  inclusive) and `path_relationship_ids` (the chosen canonical shortest
  path per node). Paths are the lexicographically minimal
  `(path_item_ids, path_relationship_ids)` among equal-distance
  candidates (`traversal.py:54-58`).

### 2.4 Snapshot and consistency (IMPLEMENTED)

- `_graph_analysis` performs all DB reads inside **one**
  `_read_transaction` (`core.py:487-493`); the integrity validation and
  BFS then run on the already-materialized rows — no second snapshot is
  taken, so the analysis is internally consistent by construction.
- Concurrent commits during the call are invisible (WAL read snapshot,
  same boundary as `verify_replay`/`list_tasks`).
- `_graph_analysis` currently **discards** the task watermark: the
  `tasks` row is fetched (`_task`) but only used for existence; its
  `last_event_seq` is not returned. §7.1 specifies the minimal additive
  change needed to expose `evaluated_at_sequence` **from the same
  snapshot** — a second `get_snapshot` call would open a different read
  transaction and could observe a newer watermark (forbidden).

### 2.5 Error surface (IMPLEMENTED)

Reachable from `_graph_analysis` today: `TaskNotFound` (unknown
`task_id`), `ItemNotFound` (missing item **or** item belonging to a
different task — `core.py:489-491`), `ValidationError` (bad
`max_depth`/`max_nodes` types/values), `IntegrityViolation` (any graph
invariant breach detected by `_validate_analysis_relationships`),
`StorageBusy`/`StorageError` (from `_read_transaction`), plus gateway
`VALIDATION_ERROR`/`UNKNOWN_FIELD`/`UNSUPPORTED_SCHEMA_VERSION`/
`REQUEST_TOO_LARGE`/`INTERNAL_ERROR`.

**Gap found (DECIDED resolution, §7.2):** `_map_storage_error`
(`agent.py:2346-2360`) maps `TaskNotFound`, `ValidationError`,
`IntegrityViolation`, `StorageBusy`, `StorageError`, and a catch-all
`RSMError → INTERNAL_ERROR`. It does **not** map `ItemNotFound` — it
would surface as `INTERNAL_ERROR`, which is wrong for this tool. The
shared mapper is **not** modified (five call sites, regression risk);
the new gateway method maps `ItemNotFound → ITEM_NOT_FOUND` locally.

## 3. Request Contract (PROPOSED)

`AnalyzeItemGraphRequest`, `schema_version: 1`. All transport rules of
contract §1 apply unchanged (strict JSON, no duplicate keys, no
NaN/Infinity, depth ≤ 100, ≤ 1 MiB raw and canonical, `null` ≡ omitted
for optional fields, `UNKNOWN_FIELD` at any level, no silent fallbacks).

| Field | Required | Type | Constraints | Description |
|---|---|---|---|---|
| `schema_version` | yes | int | `== 1` (bool/float/str rejected) | Contract version |
| `task_id` | yes | str | non-empty (`_require_id`) | Task owning the item and the graph |
| `item_id` | yes | str | non-empty (`_require_id`) | Start item; must exist **and belong to `task_id`** |
| `analysis` | yes | str | exactly `"DEPENDENCIES"` or `"IMPACT"` (case-sensitive enum) | Traversal mode |
| `max_depth` | no | int | `0 ≤ max_depth ≤ 1000`; default `64`; `null` ≡ default | Maximum hops from start |
| `max_nodes` | no | int | `1 ≤ max_nodes ≤ 1000`; default `500`; `null` ≡ default | Maximum confirmed nodes **including the start item** |

Binding decisions (DECIDED — sign-off incorporated, see §11):

- **`max_nodes`: default `500`, hard cap `1000`.** Bounds response size
  deterministically; 500 nodes × path arrays stays far below the
  8 MiB context-document ceiling and is ample for agent exploration;
  `complete=false` + `incomplete_reasons` tells the client to narrow
  the query.
- **`max_depth`: default `64`, hard cap `1000`.** DECIDED — no
  unbounded traversal (explicit requirement). Rationale: chains deeper
  than ~64 hops are pathological for this domain; the default keeps
  every call bounded even if `max_nodes` were raised; clients needing
  more pass an explicit larger value up to the cap. `max_depth=0` is
  legal and returns the documented empty/incomplete result (§5.3).
- **`max_nodes`/`max_depth` type strictness:** `type(value) is int` —
  `true`, `1.0`, `"5"` rejected (same convention as `limit` in
  `list_tasks`, `agent.py` `_require_int`-style checks).
- **`analysis` enum:** exact uppercase strings only; `"dependencies"`,
  `"Dependencies"`, `"IMPACT "` → `VALIDATION_ERROR`. No case folding —
  the wire contract is explicit.
- **No `relation_type` filter, no `include_revoked`, no direction
  override, no `offset`:** the core semantics are fixed; exposing
  partial variants would create a second, divergent contract (YAGNI).
- **No content fields in the request** — IDs only; nothing
  agent-supplied is interpreted.

```json
{"schema_version": 1, "task_id": "<task_id>", "item_id": "<item_id>",
 "analysis": "IMPACT", "max_depth": 3, "max_nodes": 200}
```

## 4. Response Contract (PROPOSED)

Success document (no `ok` field — read-tool convention):

```json
{
  "schema_version": 1,
  "kind": "ITEM_GRAPH_ANALYSIS",
  "task_id": "<task_id>",
  "item_id": "<item_id>",
  "analysis": "IMPACT",
  "evaluated_at_sequence": 15,
  "results": [
    {"affected_item_id": "<item_id>", "distance": 1,
     "path_item_ids": ["<start>", "<item_id>"],
     "path_relationship_ids": ["<rel_id>"]}
  ],
  "result_count": 1,
  "complete": true,
  "incomplete_reasons": [],
  "limits": {"max_depth": 3, "max_nodes": 200},
  "consistency": "single_read_snapshot",
  "contract_versions": {"item_graph_analysis": 1},
  "trust": {
    "state_origin": "RSM_PROJECTION",
    "content_trust": "NO_AGENT_CONTENT",
    "note": "results contain RSM projection identifiers and paths only — no item content, evidence, or agent-supplied text; no untrusted_scope field is emitted because the payload contains no agent-supplied content at all"
  },
  "limitations": ["..."]
}
```

Field definitions:

| Field | Definition |
|---|---|
| `kind` | `"ITEM_GRAPH_ANALYSIS"` — discriminator |
| `task_id`, `item_id` | Echo of validated request identifiers |
| `analysis` | Echo of the resolved mode: `"DEPENDENCIES"` or `"IMPACT"` |
| `evaluated_at_sequence` | `tasks.last_event_seq` **of the same read snapshot** the graph was analyzed from (§7.1). Task-scoped watermark, same semantics as `verify_replay`'s field — not a database-wide sequence |
| `results` | Array of per-mode entries. `DEPENDENCIES` entries carry `item_id`; `IMPACT` entries carry `affected_item_id` — the core field names are preserved verbatim (draft §4.3 decision; both shapes documented). Each entry: `distance` (hops, ≥ 1), `path_item_ids` (start…end inclusive), `path_relationship_ids` (canonical chosen path, length `distance`). Sorted by `(distance, item_id, path_item_ids, path_relationship_ids)` — the traversal's own deterministic order |
| `result_count` | `len(results)` — entries returned. Never a total of reachable nodes (unknowable under truncation) |
| `complete` | `true` iff the traversal exhausted all nodes reachable under the effective bounds. `false` ⇒ `results` is a **subset** — see `incomplete_reasons` |
| `incomplete_reasons` | Array, always present. Empty iff `complete` is `true`. Otherwise a non-empty, canonically ordered, deduplicated subset of `["max_depth", "max_nodes"]` (sorted alphabetically): `"max_nodes"` iff at least one BFS candidate was excluded by node capacity; `"max_depth"` iff expansion stopped at the depth bound with confirmed-but-unexpanded nodes still having unconfirmed neighbors. Both may co-occur. DECIDED — explicit reason beats client-side inference (§11 Q2) |
| `limits` | Effective bounds applied after defaults: `{"max_depth": <int>, "max_nodes": <int>}` — always concrete integers (defaults resolved), so the client knows exactly what `complete`/`incomplete_reasons` were measured against |
| `consistency` | `"single_read_snapshot"` — all graph data came from one `_read_transaction` |
| `contract_versions` | `{"item_graph_analysis": 1}` |
| `trust` | IDs/paths only — **no agent-supplied content is returned**, so the `trust` object carries `state_origin` + `content_trust` + `note` and **omits `untrusted_scope` entirely** (there is no untrusted content to scope; emitting `"none"` would imply the field has a defined enum semantics it does not have here — DECIDED, §11) |
| `limitations` | English strings; must state: ACTIVE-only edges (REVOKED invisible), reachability-not-causality semantics per mode, `complete=false` meaning, and that results carry no truth/status interpretation |

Semantics that must be explicit:

- An **empty `results` array with `complete: true`** is a successful
  "no reachable items" answer (isolated item, or `max_depth=0` on an
  item with no neighbors) — distinct from any error document.
- `max_depth=0` on an item **with** neighbors yields `results: []`,
  `complete: false` (IMPLEMENTED traversal behavior, §2.3).
- `complete: false` is **not an error**; `incomplete_reasons` states
  exactly which bound(s) truncated the result. The client narrows scope
  (lower `max_depth`, targeted `rsm_get_context`) and retries.
- `results` never includes the start item itself (BFS confirms only
  neighbors; the start is the implicit root of every path).
- Paths are **one canonical witness path per node**, not all paths —
  multiple routes to the same item collapse to the lexicographically
  minimal `(path_item_ids, path_relationship_ids)` (§2.3).

## 5. Traversal Semantics — what the modes mean (IMPLEMENTED, normative)

### 5.1 Mode definitions

- `DEPENDENCIES`: follow ACTIVE `DEPENDS_ON`/`REQUIRES` edges in
  `source → target` direction. Result = items this item directly or
  transitively depends on/requires. `RELATES_TO`/`CONTRADICTS` edges do
  not participate.
- `IMPACT`: follow ACTIVE `DEPENDS_ON`/`REQUIRES` edges **reversed**
  (`target → source`) plus ACTIVE `RELATES_TO`/`CONTRADICTS` edges in
  both directions. Result = items structurally reachable as potentially
  affected — a reachability statement, **not** a causal or severity
  claim.

### 5.2 Properties (all IMPLEMENTED via `traversal.py` + `_analysis_adjacency`)

- Only `status == "ACTIVE"` relationships are traversed; REVOKED edges
  are invisible (they remain visible via `rsm_get_context`).
- Cycles terminate: each node is confirmed once; the `confirmed` set
  prevents re-entry.
- Parallel edges to the same neighbor collapse into candidate paths;
  the canonical minimum path wins.
- Self-relationships cannot exist (`_validate_analysis_relationships`
  rejects them; creation also forbids them).
- Missing/cross-task endpoints cannot exist in a valid graph — the
  integrity gate raises `IntegrityViolation` instead of traversing
  dangling references.

### 5.3 Bounds and `complete` (normative summary of §2.3)

- `max_depth` = max hops; `distance` = hops.
- `max_nodes` includes the start item; truncation keeps the canonical
  prefix deterministically.
- `complete=false` reasons are now **explicit** via
  `incomplete_reasons` (§4): `"max_nodes"` (capacity exhaustion) and/or
  `"max_depth"` (depth-bound stop with unexplored frontier). The
  traversal must therefore surface *why* it stopped — see §7.1 for the
  required internal plumbing (`traverse`/`_run_analysis` extension that
  preserves existing signatures).

## 6. Snapshot and Concurrency Guarantees

- One call = one `_read_transaction` = one consistent SQLite snapshot
  for task row, item check, all relationships, and all item IDs.
- Traversal is pure computation on that snapshot — no lazy re-reads.
- `evaluated_at_sequence` binds the response to the task watermark **of
  that same snapshot** (§7.1).
- No snapshot is held between requests: two consecutive calls may
  observe different graph states; there is no cross-request consistency
  claim (same honesty level as `list_tasks`).
- WAL semantics: commits during the call are invisible to it.

## 7. Implementation-Relevant Design Decisions

### 7.1 Core: watermark + truncation reasons from the same snapshot (DECIDED)

Two additive core changes, both preserving all existing signatures:

1. **Watermark exposure.** `_graph_analysis` already fetches the
   `tasks` row inside the read transaction but discards
   `last_event_seq`. Add a new public method, e.g.
   `analyze_item_graph(*, task_id, item_id, analysis, max_depth=None,
   max_nodes=None) -> GraphAnalysisResult`, where
   `GraphAnalysisResult(NamedTuple)` carries `result: AnalysisResult`,
   `evaluated_at_sequence: int`, and `incomplete_reasons:
   tuple[str, ...]`. The private `_graph_analysis` is refactored to also
   return the task row's `last_event_seq`; the existing
   `get_transitive_*` wrappers keep returning bare `AnalysisResult`
   (test-suite compatibility, `tests/test_phase5.py`).
   DECIDED: separate wrapper — `AnalysisResult` itself is **not**
   extended (it is shared with `analyze_historical_context`).

2. **Truncation reasons.** `traverse` (`traversal.py`) currently returns
   `(entries, complete)` and cannot say *why* it stopped. Extend it to
   also return the reason set — internally `(entries, complete,
   reasons)` where `reasons ⊆ {"max_depth", "max_nodes"}`:
   - `"max_nodes"` iff ≥1 BFS candidate was excluded by node capacity
     (the existing `excluded` flag);
   - `"max_depth"` iff the loop ended at the depth bound with
     confirmed-but-unexpanded nodes still having unconfirmed neighbors
     (the existing second-pass check, `traversal.py:76-85`).
   `_run_analysis` keeps returning `AnalysisResult` unchanged (drops
   reasons) for `analyze_historical_context` compatibility; a sibling
   internal path (e.g. `_run_analysis_detailed`) returns
   `(AnalysisResult, reasons)` for the new public method. Reasons are
   canonicalized: sorted, deduplicated tuple; empty iff `complete`.

   The gateway must **not** call `get_snapshot` for the watermark — that
   opens a second read transaction and can observe a newer sequence than
   the analyzed graph (§2.4). The core-level `analysis` parameter stays
   the lowercase internal form (`"dependencies"`/`"impact"`); the
   gateway maps the uppercase wire enum — no case-folding inside core.

### 7.2 Error mapping: `ItemNotFound` handled locally — shared mapper untouched (DECIDED)

`_map_storage_error` (`agent.py:2346-2360`) maps unlisted `RSMError`s to
`INTERNAL_ERROR`, so `ItemNotFound` would surface incorrectly. It is
used by five call sites (context ×2, `verify_replay`, `list_tasks`,
`submit`'s `get_snapshot`, and the execute envelope at `agent.py:1235`)
— modifying it globally risks changing observable behavior on paths
where `ItemNotFound` might be reachable today (e.g. execute edge cases).

DECIDED: **do not modify `_map_storage_error`.** In the new
`_analyze_item_graph` method, catch `ItemNotFound` explicitly *before*
the generic `except Exception → _map_storage_error` chain and return
`ITEM_NOT_FOUND`; everything else delegates to the shared mapper
unchanged. Zero blast radius on existing tools. Regression safety is
enforced by test G6b (§10): existing gateway tests must stay green
unchanged, plus an explicit assertion that no other tool's error
mapping was touched.

### 7.3 Gateway validation (PROPOSED)

- `_check_fields` against `{schema_version, task_id, item_id, analysis,
  max_depth, max_nodes}` → `UNKNOWN_FIELD`.
- `schema_version` via `_require_int` + `== 1` →
  `UNSUPPORTED_SCHEMA_VERSION` / `VALIDATION_ERROR` (existing
  convention).
- `task_id`, `item_id` via `_require_id`.
- `analysis` via `_require_str` + exact enum membership →
  `VALIDATION_ERROR`.
- `max_depth`/`max_nodes`: absent/`null` → defaults (`64` / `500`);
  present → `type is int` + range check (`0..1000` / `1..1000`) →
  `VALIDATION_ERROR`. Resolved values (post-default) are passed to core
  and echoed in `limits`.
- Response builder assembles §4 verbatim; `results` entries map
  `DependencyResult.item_id` / `ImpactResult.affected_item_id`
  preserving the per-mode field name; `limits` echoes resolved values;
  `complete`, `incomplete_reasons`, `evaluated_at_sequence` pass
  through from the core wrapper.
- Core call wrapped in `try/except → _map_storage_error` (same pattern
  as `list_tasks`/`verify_replay`).

### 7.4 MCP adapter

`@server.tool() def rsm_analyze_item_graph(request: str) -> dict:` →
`gateway.analyze_item_graph(request)`; English docstring covering:
structural reachability only, both modes and their edge semantics,
ACTIVE-only, bounds/`complete` semantics, read-only, no
recommendation/approval, resource pointer, "does not constitute
approval or authorization". Tool inventory becomes **seven** tools —
all inventory/description/AST/gateway-instance tests updated
(`tests/test_mcp_server.py` patterns established by `list_tasks`).

## 8. Error Contract

| Code | Reachable when | Mapping |
|---|---|---|
| `VALIDATION_ERROR` | malformed JSON, non-object root, duplicate keys, wrong types, bad enum, out-of-range limits | `_parse_input` / validators |
| `UNKNOWN_FIELD` | unexpected field at request level | `_check_fields` |
| `UNSUPPORTED_SCHEMA_VERSION` | `schema_version != 1` | validator |
| `REQUEST_TOO_LARGE` | request > 1 MiB raw/canonical | `_parse_input` |
| `TASK_NOT_FOUND` | `task_id` does not exist | `_map_storage_error` |
| `ITEM_NOT_FOUND` | `item_id` missing **or belongs to another task** | local `except ItemNotFound` in the new method (§7.2) — shared `_map_storage_error` untouched |
| `INTEGRITY_VIOLATION` | corrupted graph data: dangling endpoint, self-relationship, non-canonical symmetric endpoints, inconsistent revocation fields, cross-task relationship rows | `_validate_analysis_relationships` → `_map_storage_error` |
| `STORAGE_BUSY` / `STORAGE_ERROR` | storage-layer failure inside `_read_transaction` | `_map_storage_error` |
| `INTERNAL_ERROR` | unexpected internal failure | catch-all |

`CONTEXT_TOO_LARGE` is **not** reachable (no context document is built).
No other codes.

## 9. Read-only and Trust Guarantees

- The call performs SELECTs only, inside one `_read_transaction`; the
  BFS is pure Python. No events, no idempotency records, no task/item/
  relationship mutation — same guarantee class as `verify_replay` and
  `list_tasks` (test: full-table state dump before/after, incl. error
  paths).
- The response contains **only RSM projection identifiers and paths** —
  no item content, evidence content, titles, or agent-supplied text.
  The `trust` object therefore omits `untrusted_scope` (no untrusted
  content exists in the payload); there is no prompt-injection surface.
- The analysis is **not** a policy evaluation, not an approval, not a
  transition prerequisite, and not evidence of causality or truth.
  `IMPACT` results mean "structurally reachable under the defined edge
  rules" — nothing stronger.

## 10. TDD Test Plan (for the later implementation)

Core level (`tests/test_phase5.py` conventions; new tests only where the
public wrapper is concerned — traversal itself is already covered):

| # | Test | Expected |
|---|---|---|
| C1 | `analyze_item_graph` returns result + watermark + reasons from one snapshot | `evaluated_at_sequence == task.last_event_seq`; identical to `get_snapshot` watermark when no concurrent write |
| C2 | Both modes on a mixed-type graph | DEPENDENCIES sees only DEPENDS_ON/REQUIRES outgoing; IMPACT sees reversed directed + symmetric types |
| C3 | REVOKED edge invisibility | revoked relationship contributes no adjacency in either mode |
| C4 | Cross-task item | `ItemNotFound` |
| C5 | Corrupted graph (raw SQL: dangling endpoint / self-rel / bad symmetric order) | `IntegrityViolation` |
| C6 | Truncation reasons | depth-cut chain → `incomplete_reasons == ("max_depth",)`; node-cap cut → `("max_nodes",)`; graph requiring both → both present, canonically ordered; complete walk → `()`; `max_depth=0` with neighbors → `("max_depth",)` |

Gateway level (`tests/test_agent.py`, `ListTasksGatewayTests`/
`VerifyReplayGatewayTests` patterns):

| # | Test | Expected |
|---|---|---|
| G1 | Happy path both modes | `kind`, echo fields, `result_count == len(results)`, per-mode ID field name, `complete`, `incomplete_reasons == []`, `limits` (resolved ints), `consistency`, `contract_versions`, `trust` (no `untrusted_scope` key), `limitations`; no `ok`/`error` |
| G2 | `max_depth` boundaries | omitted→default 64; `0`→empty+`complete:false`,`incomplete_reasons:["max_depth"]` (item with neighbors); `1`→direct only; `1000` ok; `-1`,`1001`,`true`,`1.5`,`"3"`→`VALIDATION_ERROR` |
| G3 | `max_nodes` boundaries | omitted→default 500; `1`→start-only budget ⇒ empty results `complete:false`,`incomplete_reasons:["max_nodes"]` when neighbors exist; `1000` ok; `0`,`-1`,`1001`,`true`→`VALIDATION_ERROR` |
| G4 | Truncation determinism | same graph + same limits → identical `results`/`complete`/`incomplete_reasons` across repeated calls; canonical prefix kept under `max_nodes` |
| G5 | `complete`/`incomplete_reasons` semantics | fully explorable graph → `true`+`[]`; depth-cut → `false`+`["max_depth"]`; node-cap cut → `false`+`["max_nodes"]`; both bounds hit → `false`+both reasons; isolated item → `true`+`[]` with `results:[]` |
| G6 | Errors | missing task→`TASK_NOT_FOUND`; missing/cross-task item→`ITEM_NOT_FOUND` (**not** `INTERNAL_ERROR` — local mapping per §7.2); bad `analysis`/types→`VALIDATION_ERROR`; extra field→`UNKNOWN_FIELD`; `schema_version` 0/2/"1"/true→`UNSUPPORTED_SCHEMA_VERSION`/`VALIDATION_ERROR`; bad JSON/dup keys/non-object/NaN→`VALIDATION_ERROR`; oversized→`REQUEST_TOO_LARGE` |
| G6b | Error-mapping regression | existing gateway error tests for `get_context`/`verify_replay`/`list_tasks`/`submit`/`execute` stay green **unchanged** — proof that `_map_storage_error` was not modified (§7.2) |
| G7 | Read-only | `_state_dump()` over all 7 tables before/after success **and** error calls → identical |
| G8 | Snapshot | `evaluated_at_sequence` equals watermark inside the same read; a concurrent `create_task` commit between calls may change results — per-call consistency only, never cross-call |
| G9 | Determinism | identical request twice → byte-identical document |
| G10 | Mapping/bytes input | `Mapping` and `bytes` payloads accepted |

MCP level (`tests/test_mcp_server.py`):

| # | Test | Expected |
|---|---|---|
| M1 | Inventory | exactly **seven** tools; `rsm_analyze_item_graph` present with single `request:string` arg |
| M2 | Description | English contract text incl. read-only, reachability-not-approval wording, resource URI, "does not constitute approval or authorization" |
| M3 | Parity | MCP result == direct gateway result; request passed verbatim (spy pattern) |
| M4 | Non-string arg | schema rejects without gateway call (extend existing matrix) |
| M5 | Side-effect freedom | added to `test_mcp_calls_leave_no_persistent_side_effects` |
| M6 | AST guard | tool body is single `return gateway.analyze_item_graph(request)` |
| M7 | stdio | real `ClientSession` call returns `ITEM_GRAPH_ANALYSIS`; inventory list updated |
| M8 | Contract resource | `rsm://docs/request-contract/v1` serves updated contract incl. new section |

## 11. Decisions and Remaining Limitations

All previously open questions are now **DECIDED** (sign-off incorporated):

1. **Limit values — DECIDED.** `max_nodes`: default `500`, cap `1000`.
   `max_depth`: default `64`, cap `1000`. No unbounded traversal; every
   call is doubly bounded. Revisit only with measured need.
2. **`incomplete_reasons` — DECIDED: included.** Always-present array,
   canonically ordered subset of `["max_depth","max_nodes"]`, empty iff
   `complete`. Requires the additive `traverse`/internal-runner
   extension of §7.1 — accepted cost for an explicit contract.
3. **`untrusted_scope` — DECIDED: omitted.** The payload contains no
   agent-supplied content, so the field has no defined semantics here;
   `trust` carries `state_origin`/`content_trust`/`note` only.
4. **`kind` — DECIDED.** `"ITEM_GRAPH_ANALYSIS"`.
5. **Watermark mechanism — DECIDED.** Separate core wrapper
   (`GraphAnalysisResult`); `AnalysisResult` unchanged.
6. **Historical analysis — DECIDED: excluded.** `HistoricalContextObject`
   is not constructible over MCP; any future support needs its own
   context-passing contract.
7. **Direct-only variants — DECIDED: not exposed.** `max_depth=1`
   covers the traversal case; `get_potential_impact_candidates`'s
   different shape stays internal (YAGNI).
8. **`ItemNotFound` mapping — DECIDED.** Local `except` in the new
   gateway method; shared `_map_storage_error` untouched (§7.2, test
   G6b guards the regression surface).

Remaining limitations (documented, accepted):

- Reachability ≠ causality ≠ completeness of real-world impact; the
  `limitations` field must say so.
- REVOKED edges invisible — a revoked dependency does not appear; the
  client must consult `rsm_get_context` for full relationship state.
- Path payloads grow with `max_nodes`; worst case bounded by cap.
- Adjacency construction loads **all** task relationships regardless of
  `max_nodes` (IMPLEMENTED, `core.py:492`) — memory-bound on very dense
  tasks; acceptable for Phase-10 scope (draft §7).
- No cross-request snapshot guarantee; concurrent writes may change
  results between calls.

## 12. Acceptance Criteria

1. `rsm_analyze_item_graph` registered; inventory exactly seven tools;
   all six existing tools behave byte-identically.
2. Request contract §3 implemented exactly (fields, types, defaults,
   caps, enum, error codes).
3. Response contract §4 implemented exactly, incl. per-mode result field
   names, `complete`/`incomplete_reasons`/`limits`/
   `evaluated_at_sequence` semantics, and the `trust` shape without
   `untrusted_scope`.
4. Mode semantics match §5.1 verbatim — no unified/invented edge rules.
5. `evaluated_at_sequence` comes from the **same** read snapshot as the
   analysis (no second `get_snapshot` call).
6. `ItemNotFound` surfaces as `ITEM_NOT_FOUND`, never `INTERNAL_ERROR`,
   via the local mapping of §7.2 — and `_map_storage_error` itself is
   byte-identical (no shared-path regression, test G6b).
7. Verifiably read-only (state-dump test incl. error paths).
8. Contract resource + README document the tool; resource test green.
9. All §10 tests pass; no regressions.
10. No changes outside §7-designated files; no commits of unrelated work.

## 13. Verdict

**DESIGN READY**

Justification: every semantic claim is grounded in verified code
(`traversal.py`, `_analysis_adjacency`,
`_validate_analysis_relationships`, `_graph_analysis`,
`_map_storage_error` call sites); both modes map cleanly onto existing
core methods; all previously open questions are now DECIDED with
concrete values (§11.1–11.8); the two integration gaps — watermark +
truncation-reason exposure (§7.1, additive, signature-preserving) and
the `ItemNotFound` mapping (§7.2, local-only, zero blast radius) — are
small, precisely scoped, and test-guarded (C6, G5, G6, G6b). The spec
is implementable without further API decisions.
