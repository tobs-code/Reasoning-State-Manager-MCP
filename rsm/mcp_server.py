"""Phase 8 — optionaler MCP-Referenzadapter (docs/rsm-phase-8-draft.md §11.3).

Reine Transport- und Übersetzungsschicht: leitet MCP-Argumente unverändert an
genau eine AgentGateway-Methode weiter und reicht das Ergebnis serialisiert
zurück. `rsm_create_task` ist die einzige Gateway-Operation ohne
ChangeRequest-Vertrag; alle anderen Tools bilden den bestehenden
Context-/ChangeRequest-Pfad oder read-only Diagnoseoperationen ab
(`rsm_verify_replay`, `rsm_list_tasks`, `rsm_analyze_item_graph`,
`rsm_analyze_coverage`, `rsm_analyze_dependency_validity`,
`rsm_analyze_coverage_completeness`, Phase 10+).
Keine Fachlogik, keine Storage-Zugriffe,
keine Zustandsänderungen.

Sicherheitsgrenze: stdio ist der einzige implementierte Transport. Er
reduziert die Netzwerkangriffsfläche, ersetzt aber weder Authentifizierung
noch Autorisierung. Ein lokaler MCP-Client kann weiterhin fehlerhafte und
ressourcenintensive Anfragen senden; die verbindlichen Schutzmechanismen sind
ausschließlich die AgentGateway-Validierung und die ContextLimits.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sqlite3
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from rsm.agent import ContextLimits
    from rsm.core import ReasoningStateManager


_REQUEST_CONTRACT_URI = "rsm://docs/request-contract/v1"
_REQUEST_CONTRACT_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "rsm-mcp-request-contract.md"
)


def build_server(
    manager: "ReasoningStateManager",
    *,
    limits: "ContextLimits | None" = None,
) -> Any:
    """Erzeugt den MCP-Server mit genau sieben RSM-Tools.

    Args:
        manager: ReasoningStateManager für den AgentGateway.
        limits: Optionale ContextLimits für den AgentGateway.

    Returns:
        Konfigurierter FastMCP-Server.

    Raises:
        RuntimeError: Wenn das optionale MCP-SDK nicht installiert ist.
    """
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError as exc:
        raise RuntimeError(
            "Das optionale MCP-SDK ist nicht installiert. "
            "Installation: pip install -r requirements-mcp.txt"
        ) from exc

    from rsm.agent import AgentGateway

    gateway = AgentGateway(manager, limits=limits)
    server = FastMCP("rsm")

    @server.resource(
        _REQUEST_CONTRACT_URI,
        name="rsm-request-contract",
        title="RSM MCP Request Contract",
        description=(
            "Complete request and response contract for the eleven RSM MCP "
            "tools, including request schemas, JSON examples, idempotency, "
            "submit/execute semantics, and error codes."
        ),
        mime_type="text/markdown",
    )
    def rsm_request_contract() -> str:
        return _REQUEST_CONTRACT_PATH.read_text(encoding="utf-8")

    @server.tool()
    def rsm_create_task(request: str) -> dict:
        """Creates a new RSM task — the container for items, evidence and relationships.

        `request` is a JSON-serialized CreateTaskRequest document — a
        single JSON object with `schema_version` (must be 1), `title`
        (non-empty string) and an optional `idempotency_key`; duplicate
        keys, NaN/Infinity, and non-object roots are rejected. This is a
        persistent mutation: on success the task and its TASK_CREATED
        event are committed atomically with the idempotency record.

        Idempotency scope is `(create_task, idempotency_key)`. Without an
        explicit key a deterministic `agent:`-derived key is used, so a
        retry of the same logical request replays the stored result
        instead of creating a second task; the same key with a different
        normalized request is rejected with IDEMPOTENCY_CONFLICT.
        Concurrent identical requests are not coalesced.

        The response is an execution envelope: `executed`, `replayed`,
        `result`, `executed_at_sequence`, `request_hash`, `operation`
        ("CREATE_TASK"), `task_id`, `idempotency_key`, `validation`, and
        `error`. `result` contains the created task identity (`task_id`)
        needed for subsequent `rsm_get_context` and ChangeRequest
        operations. Task creation only creates the empty task container —
        it does not create Items, Evidence or Relationships. This tool
        grants no additional authorization or authentication; all
        validation happens in the gateway and core.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.create_task(request)

    @server.tool()
    def rsm_fork_task(request: str) -> dict:
        """Forks an existing RSM task into a new, independent task.

        `request` is a JSON-serialized ForkTaskRequest document — a
        single JSON object with `schema_version` (must be 1),
        `source_task_id` (non-empty string), and optional
        `as_of_sequence` (integer watermark), `title` (non-empty
        override) and `idempotency_key`; duplicate keys, NaN/Infinity,
        and non-object roots are rejected.

        A fork creates a NEW task initialized from the complete
        reconstructed state of the source task at a specific event
        watermark: all items, evidence, evidence links and relationships
        are copied with fresh identities, preserving their historical
        status and version values and timestamps. Without an explicit
        `as_of_sequence` the source task's current state is used; an
        explicit value reconstructs the source state as of that event
        sequence. The source task remains completely unchanged — there
        is no automatic synchronization or merge between source and
        fork. Provenance points to the immediate source task only, and
        a fork can itself be forked again.

        This is a persistent mutation committed atomically with the
        idempotency record. Idempotency scope is
        `(fork_task, idempotency_key)`; without an explicit key a
        deterministic `agent:`-derived key is used, so a retry of the
        same logical request replays the stored result instead of
        creating a second fork; the same key with a different
        normalized request is rejected with IDEMPOTENCY_CONFLICT.
        Concurrent identical requests are not coalesced.

        The response is an execution envelope: `executed`, `replayed`,
        `result`, `executed_at_sequence`, `request_hash`, `operation`
        ("FORK_TASK"), `task_id` (the new fork's id), `idempotency_key`,
        `validation`, and `error`. `result` contains `task` (the fork's
        task identity), `fork` (provenance: source task, source
        watermark, fork timestamp) and `id_map` (source-to-fork entity
        ID mapping). This tool grants no additional authorization or
        authentication; all validation happens in the gateway and core.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.fork_task(request)

    @server.tool()
    def rsm_get_context(request: str) -> dict:
        """Returns the structured RSM state for an existing task.

        Use this to inspect the current (or a historical, point-in-time)
        task state before reasoning about changes. `request` is a
        JSON-serialized ContextRequest document; strict parsing rejects
        duplicate keys, NaN/Infinity, and non-object roots. The response
        is a context document (or a structured RequestError document)
        containing the task, items, evidence, links, relationships,
        optional event history, and sequence watermarks.

        Watermarks: for kind=CURRENT, `snapshot_sequence` and
        `issued_at_sequence` both report the task's current event
        watermark. For kind=HISTORICAL, `snapshot_sequence` is the
        as-of sequence and `issued_at_sequence` is the watermark at
        issuance time; the as-of value is not a freshness reference.
        A change request may pin its basis via `based_on`, whose
        `sequence` must equal the task's current watermark at execution
        time — otherwise the request is rejected with STALE_CONTEXT.

        Read-only: a successful call never mutates persistent state,
        writes no events, and records no idempotency entries. Calling it
        is not required before submit or execute.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.get_context(request)

    @server.tool()
    def rsm_verify_replay(request: str) -> dict:
        """Verifies that a task's event log and projection are consistent.

        `request` is a JSON-serialized VerifyReplayRequest document — a
        single JSON object with `schema_version` (must be 1) and `task_id`.
        Duplicate keys, NaN/Infinity, and non-object roots are rejected.

        The gateway delegates to the deterministic core replay
        verification: the stored projection is compared against a state
        reconstructed from the task's complete event log inside one
        consistent read snapshot. On success the response reports
        `kind: "REPLAY_VERIFICATION"`, `consistent: true`, `event_count`,
        and `evaluated_at_sequence` — the task event watermark covered by
        the verification at read time. `evaluated_at_sequence` is not a
        database-wide sequence and does not guarantee the task remains at
        that watermark afterwards; events committed after the read
        transaction began are not covered.

        Consistency is limited to the checks actually implemented by the
        core replay (event contiguity, payload contracts, aggregate
        lifecycles, projection equality). A successful verification does
        NOT establish that recorded content is true, that original
        decisions were correct, or that evidence is externally valid. It
        detects internal inconsistency only; it is not an approval, not a
        transition prerequisite, and not an execution.

        Read-only: a successful call never mutates tasks, items, evidence,
        relationships, events or idempotency records, and writes no events.
        Detected inconsistencies are reported as structured
        `INTEGRITY_VIOLATION` error documents, never as a successful
        `consistent: false` result.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.verify_replay(request)

    @server.tool()
    def rsm_list_tasks(request: str) -> dict:
        """Lists RSM tasks for discovery, in deterministic keyset pages.

        `request` is a JSON-serialized ListTasksRequest document — a
        single JSON object with `schema_version` (must be 1), an optional
        `limit` (integer 1..1000, default 100) and an optional `cursor`
        object `{created_at, task_id}` taken verbatim from a previous
        response's `next_cursor`. Duplicate keys, NaN/Infinity, and
        non-object roots are rejected.

        Tasks are returned in `(created_at, task_id)` ascending order.
        Each entry carries only discovery fields: `task_id`, `title`,
        `status`, `created_at`, `updated_at`, `last_event_seq` — no
        items, evidence, links, relationships or event history. The
        response reports `kind: "TASK_LIST"`, `count` (entries returned,
        never a total), `limit`, `has_more`, `next_cursor`,
        `consistency: "single_read_snapshot"`, `contract_versions`, a
        `trust` block, and `limitations`.

        `has_more` is determined inside the same read snapshot by an
        internal `limit + 1` probe; `next_cursor` is derived exclusively
        from the last returned entry — never from the probe row. The
        cursor's `created_at` is an opaque position marker: echo
        `next_cursor` verbatim, including non-canonical stored values
        from legacy rows. Structural violations (missing/extra members,
        empty or non-string values) are rejected with
        `VALIDATION_ERROR`; a malformed cursor never falls back to the
        first page.

        Pagination is best-effort across calls: each request reads one
        consistent snapshot, but no snapshot is held between requests.
        A task created during pagination may appear in a later page, and
        a task whose `(created_at, task_id)` sort key is at or before the
        supplied cursor at commit time may never be listed. There is no
        ordering or completeness guarantee spanning multiple responses.

        Read-only: a successful call never mutates tasks or any other
        state, writes no events, and records no idempotency entries.
        This is a discovery listing only — presence in the result is not
        a recommendation, approval, or assessment of task relevance. This
        tool grants no additional authorization or authentication; all
        validation happens in the gateway and core.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.list_tasks(request)

    @server.tool()
    def rsm_analyze_item_graph(request: str) -> dict:
        """Analyzes the item relationship graph of one task — read-only.

        `request` is a JSON-serialized AnalyzeItemGraphRequest document —
        a single JSON object with `schema_version` (must be 1), `task_id`,
        `item_id`, `analysis` (`"DEPENDENCIES"` or `"IMPACT"`, exact
        uppercase), and optional `max_depth` (int 0..1000, default 64)
        and `max_nodes` (int 1..1000, default 500; counts the start item).
        Duplicate keys, NaN/Infinity, and non-object roots are rejected.

        The two modes are genuinely different traversals, not inverses:
        DEPENDENCIES follows ACTIVE DEPENDS_ON/REQUIRES edges in
        source-to-target direction (what this item depends on);
        IMPACT follows them reversed plus ACTIVE RELATES_TO/CONTRADICTS
        edges in both directions. Only ACTIVE relationships participate —
        REVOKED edges are invisible (use `rsm_get_context` for the full
        relationship state). Results are structural reachability only:
        they are not a causal claim, not a truth or status assessment,
        and not a recommendation.

        The response reports `kind: "ITEM_GRAPH_ANALYSIS"`, the resolved
        `analysis`, `evaluated_at_sequence` (the task watermark of the
        same read snapshot the graph was analyzed from), `results` with
        per-mode entry fields (`item_id` for DEPENDENCIES,
        `affected_item_id` for IMPACT) carrying `distance` and one
        canonical shortest `path_item_ids`/`path_relationship_ids`
        witness path per reachable item, `result_count`, `complete`,
        `incomplete_reasons` (canonically ordered subset of
        `"max_depth"`/`"max_nodes"`, empty iff `complete`), the resolved
        `limits`, `consistency: "single_read_snapshot"`,
        `contract_versions`, a `trust` block, and `limitations`.
        `complete=false` is not an error — `results` is then a subset
        truncated by the reported bounds; narrow the scope and retry.
        An empty `results` array with `complete=true` is a successful
        "no reachable items" answer.

        Read-only: a successful call never mutates tasks, items,
        evidence, relationships, events or idempotency records, and
        writes no events. The payload contains RSM projection
        identifiers and paths only — no item content, evidence, or
        agent-supplied text. This analysis is not an approval, not a
        transition prerequisite, and not an execution; it does not
        constitute approval or authorization.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.analyze_item_graph(request)

    @server.tool()
    def rsm_analyze_coverage(request: str) -> dict:
        """Analyzes structural coverage between caller-selected items — read-only.

        `request` is a JSON-serialized AnalyzeCoverageRequest document —
        a single JSON object with `schema_version` (must be 1), `task_id`,
        `requirement_item_ids` and `verification_item_ids` (non-empty
        lists of non-empty strings without duplicates; the two sets must
        be disjoint) and `relation_type` (one of `RELATES_TO`,
        `DEPENDS_ON`, `REQUIRES`, `CONTRADICTS` — no default). Duplicate
        keys, NaN/Infinity, and non-object roots are rejected.

        The caller alone determines which items are requirements and
        which are verifications, and which relationship type is
        evaluated — the tool performs no role inference. Only direct
        ACTIVE relationships of the selected type count: REVOKED
        relationships are invisible, relationship direction is ignored
        for coverage assignment (reported verbatim), and no transitive
        coverage is derived. `COVERED`/`UNCOVERED` refer exclusively to
        the supplied ID sets and the chosen type — `UNCOVERED` makes no
        claim about unselected items.

        The response reports `kind: "COVERAGE_ANALYSIS"`, `task_id`,
        `relation_type`, `verification_item_ids`,
        `evaluated_at_sequence` (the task watermark of the same read
        snapshot), `requirements` entries (`requirement_item_id`,
        `status`, `links` with `relationship_id`,
        `verification_item_id`, `source_item_id`, `target_item_id`),
        `covered_count`/`uncovered_count`, `consistency:
        "single_read_snapshot"`, `contract_versions`, a `trust` block,
        and `limitations`.

        This is structural analysis only: it makes no statement about
        truth, quality, test success, requirement fulfillment or item
        status. Read-only: a successful call never mutates tasks, items,
        evidence, relationships, events or idempotency records, and
        writes no events. This analysis is not an approval, not a
        transition prerequisite, and not an execution; it does not
        constitute approval or authorization.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.analyze_coverage(request)

    @server.tool()
    def rsm_analyze_dependency_validity(request: str) -> dict:
        """Evaluates decision prerequisites — read-only.

        `request` is a JSON-serialized
        AnalyzeDependencyValidityRequest document — a single JSON object
        with `schema_version` (must be 1) and `task_id` (non-empty
        string). No other fields are allowed. Duplicate keys,
        NaN/Infinity, and non-object roots are rejected.

        The analysis examines every DECISION item of the task and only
        direct ACTIVE `REQUIRES` relationships with the decision as
        source (decision → prerequisite). DEPENDS_ON, other relationship
        types and REVOKED relationships are ignored; there is no
        transitive analysis. Each decision reports one of three
        structural states: `NO_ACTIVE_PREREQUISITES`,
        `ALL_PREREQUISITES_ACTIVE`, or `HAS_NON_ACTIVE_PREREQUISITE`,
        plus each prerequisite's `relationship_id`,
        `prerequisite_item_id`, the exact `prerequisite_status`, and a
        `finding` (`DECISION_HAS_NON_ACTIVE_PREREQUISITE` or null).

        `prerequisite_status` is reported verbatim: a non-ACTIVE status
        such as CONFIRMED or UNDER_REVIEW is a structural fact — it is
        NOT automatically invalid, rejected or wrong, and the decision
        status itself is never altered. No automatic status change, no
        cascade, no execution.

        The response reports `kind: "DEPENDENCY_VALIDITY_ANALYSIS"`,
        `task_id`, `relation_type` (`REQUIRES`),
        `evaluated_at_sequence` (the task watermark of the same read
        snapshot), `decisions`, `decision_count`, per-state
        `state_counts`, `consistency: "single_read_snapshot"`,
        `contract_versions`, a `trust` block, and `limitations`.
        Read-only: a successful call never mutates tasks, items,
        evidence, relationships, events or idempotency records, and
        writes no events. This analysis is not an approval, not a
        transition prerequisite, and not an execution; it does not
        constitute approval or authorization.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.analyze_dependency_validity(request)

    @server.tool()
    def rsm_analyze_coverage_completeness(request: str) -> dict:
        """Analyzes requirement coverage completeness — read-only.

        `request` is a JSON-serialized
        AnalyzeCoverageCompletenessRequest document — a single JSON
        object with `schema_version` (must be 1) and `task_id`
        (non-empty string). No other fields are allowed; the requirement
        inventory is derived from the task's own items, not supplied by
        the caller. Duplicate keys, NaN/Infinity, and non-object roots
        are rejected.

        The analysis examines every REQUIREMENT item of the task and
        only direct ACTIVE `VERIFIES` relationships of the form
        VERIFICATION -> REQUIREMENT. Each requirement reports one of
        three structural states: `COVERED` (at least one CONFIRMED
        VERIFICATION is linked), `UNCOVERED` (no confirmed verification
        linked), or `NOT_APPLICABLE` (the requirement's status is not
        among the assessed statuses ACTIVE/UNDER_REVIEW/CONFIRMED —
        e.g. REJECTED, INVALIDATED or RESOLVED). Exact item and
        relationship IDs and statuses are reported verbatim; REVOKED
        relationships are invisible and there is no transitive coverage.
        Requirements whose status makes coverage meaningless are
        classified `NOT_APPLICABLE` and counted separately.

        `nonconforming_links` lists ACTIVE `VERIFIES` relationships whose
        endpoints do not match the VERIFICATION -> REQUIREMENT shape —
        they are reported, never silently dropped.

        The response reports `kind: "COVERAGE_COMPLETENESS_ANALYSIS"`,
        `task_id`, `relation_type` (`VERIFIES`),
        `evaluated_at_sequence` (the task watermark of the same read
        snapshot), requirement/state counts, `state_counts`,
        `requirements` and `nonconforming_links` entries,
        `consistency: "single_read_snapshot"`, `contract_versions`, a
        `trust` block, and `limitations`.

        This is structural analysis only: `COVERED` is a structural fact
        about CONFIRMED verification items and active relationships — it
        is not a statement about test success, verification quality or
        requirement fulfillment. It is independent of
        `rsm_analyze_coverage`, which evaluates caller-selected item IDs
        with a caller-chosen relationship type. Read-only: a successful
        call never mutates tasks, items, evidence, relationships, events
        or idempotency records, and writes no events. This analysis is
        not an approval, not a transition prerequisite, and not an
        execution; it does not constitute approval or authorization.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. Reading the resource does
        not constitute approval or authorization.
        """
        return gateway.analyze_coverage_completeness(request)

    @server.tool()
    def rsm_submit_change_request(request: str) -> dict:
        """Validates a proposed change request without executing it.

        `request` is a JSON-serialized ChangeRequest document — a single
        JSON object with `schema_version` (must be 1), `operation`,
        `task_id`, `actor`, and `fields`, plus optional `based_on`,
        `handoff`, and `idempotency_key`. Supported operations:
        ADD_ITEM, ADD_EVIDENCE, LINK_EVIDENCE, CREATE_RELATIONSHIP,
        CHANGE_RELATIONSHIP, REVOKE_RELATIONSHIP, TRANSITION_ITEM.
        Per-operation `fields` (required and optional keys, types, enums):
        ADD_ITEM{task_id,item_type,content[,metadata]};
        ADD_EVIDENCE{task_id,kind,content[,locator,provenance,metadata]};
        LINK_EVIDENCE{item_id,evidence_id,relation[,created_by]};
        CREATE_RELATIONSHIP{source_item_id,target_item_id,relation_type,reason};
        CHANGE_RELATIONSHIP{relationship_id,expected_version,relation_type,reason};
        REVOKE_RELATIONSHIP{relationship_id,expected_version,reason};
        TRANSITION_ITEM{item_id,expected_version,target_status,reason[,evidence_refs]}.
        Enum domains: item_type=FACT/HYPOTHESIS/DECISION/CONSTRAINT/OPEN/
        REQUIREMENT/VERIFICATION;
        relation=SUPPORTS/CONTRADICTS/CONTEXT;
        relation_type=RELATES_TO/DEPENDS_ON/REQUIRES/CONTRADICTS/VERIFIES;
        target_status=ACTIVE/UNDER_REVIEW/CONFIRMED/REJECTED/INVALIDATED/RESOLVED.
        Full contract with examples: docs/rsm-mcp-request-contract.md.
        Duplicate keys, NaN/Infinity, and non-object roots are rejected.

        The response is a validation report with a check matrix, context
        freshness, and handoff consistency — or a structured RequestError
        document. `valid=true` means the request passed gateway validation
        at the evaluated watermark only; it is not an approval, not a
        reservation, and not an execution.

        Read-only: no mutation, no events, no idempotency records. This
        tool is not a prerequisite for execute —
        `rsm_execute_change_request` accepts the same ChangeRequest
        structure and performs its own current validation. Approval
        consistency (`APPROVED_CONSISTENT`) is structural consistency of
        the supplied documents, not authentication or authorization.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. This tool is read-only;
        reading the resource does not constitute approval or authorization.
        """
        return gateway.submit_change_request(request)

    @server.tool()
    def rsm_execute_change_request(request: str) -> dict:
        """Authoritatively executes a change request against current state.

        `request` is a JSON-serialized ChangeRequest document — the same
        structure accepted by `rsm_submit_change_request`: a single JSON
        object with `schema_version` (must be 1), `operation`, `task_id`,
        `actor`, and `fields`, plus optional `based_on`, `handoff`, and
        `idempotency_key`. Supported operations: ADD_ITEM, ADD_EVIDENCE,
        LINK_EVIDENCE, CREATE_RELATIONSHIP, CHANGE_RELATIONSHIP,
        REVOKE_RELATIONSHIP, TRANSITION_ITEM. Per-operation `fields`
        contracts and examples: docs/rsm-mcp-request-contract.md.
        Duplicate keys, NaN/Infinity, and non-object roots are rejected.
        The call re-validates against the live state and, on success,
        performs the mutation through the deterministic core — this can
        cause persistent state changes. Submit is not a prerequisite;
        validation happens here regardless.

        The response is an execute envelope: `executed`, `replayed`,
        `result`, `evaluated_at_sequence`, `executed_at_sequence`,
        `validation`, and `error`. Expected domain rejections
        (VALIDATION_ERROR, STALE_CONTEXT, IDEMPOTENCY_CONFLICT,
        COMMIT_OUTCOME_UNKNOWN, etc.) are structured data inside the
        envelope — they are not MCP transport errors.

        Idempotency scope is `(operation, idempotency_key)`. A retry of
        the same logical operation must reuse the same idempotency key
        and the same normalized request. Request equivalence is
        determined from the canonical Core representation, not raw JSON
        bytes. Core idempotency prevents
        duplicate persisted mutations for the same operation and key.
        `COMMIT_OUTCOME_UNKNOWN` (`executed: null`) means the commit
        outcome could not be determined — it does not mean the mutation
        failed; retry with the same key and request, never a new key.

        Concurrent identical requests are not coalesced and may return
        different gateway responses; the gateway does not offer full
        linearizability. An `executed: true` result does not necessarily
        mean this particular call performed the mutation.

        The complete request and response contract is available as the
        read-only MCP resource `rsm://docs/request-contract/v1`. Read it
        before constructing unfamiliar requests. This tool performs fresh
        validation and may mutate persistent state; reading the resource
        does not constitute approval or authorization.
        """
        return gateway.execute_change_request(request)

    return server


_VALIDATION_LOG_PREFIXES = (
    "Failed to validate request:",
    "Failed to validate notification:",
)


class _TruncateValidationLogFilter(logging.Filter):
    """Hält stderr klein genug für stdio-Clients ohne stderr-Drain.

    Der MCP-SDK protokolliert bei ungültigen JSON-RPC-Requests den
    vollständigen Pydantic-Validierungsfehler auf WARNING-Niveau. Dieser
    Dump kann die OS-Pipe-Puffergröße überschreiten; ein stdio-Client, der
    stderr per PIPE erfasst, ohne zu lesen, blockiert damit die
    Event-Loop des Servers und die Session wedged. Die JSON-RPC-
    Fehlerantwort an den Client bleibt unverändert; nur der Log-Datensatz
    wird gekürzt. Der vollständige Originaltext wird zusätzlich als
    DEBUG-Record dieses Moduls emittiert und ist damit bei aktiviertem
    DEBUG-Logging weiterhin verfügbar.
    """

    _SHORT_MESSAGE = (
        "Failed to validate protocol message "
        "(full validation details suppressed; enable DEBUG logging)"
    )

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - defekte LogRecords durchreichen
            return True
        if message.startswith(_VALIDATION_LOG_PREFIXES):
            logging.getLogger(__name__).debug(
                "suppressed MCP validation detail: %s", message)
            record.msg = self._SHORT_MESSAGE
            record.args = ()
        return True


_GUARD_INSTALLED = False


def _install_stdio_log_guard() -> None:
    """Installiert den Logging-Filter auf dem Root-Logger (idempotent).

    Das MCP-SDK nutzt `logging.warning(...)` (Root-Logger) für die
    Validierungsfehler; der Filter wird daher dort registriert. Ein
    Flag verhindert doppelte Filter bei wiederholtem Aufruf.
    """
    global _GUARD_INSTALLED
    if _GUARD_INSTALLED:
        return
    _GUARD_INSTALLED = True
    logging.getLogger().addFilter(_TruncateValidationLogFilter())


def main(argv: list[str] | None = None) -> int:
    """Startet den MCP-Server über stdio.

    Args:
        argv: Optionale Argumentliste (Standard: sys.argv).

    Returns:
        Exit-Code des Prozesses.
    """
    parser = argparse.ArgumentParser(
        prog="rsm-mcp",
        description="RSM MCP-Server (stdio). Exponiert elf Tools: "
        "rsm_create_task, rsm_get_context, rsm_verify_replay, "
        "rsm_list_tasks, rsm_analyze_item_graph, rsm_analyze_coverage, "
        "rsm_analyze_dependency_validity, "
        "rsm_analyze_coverage_completeness, "
        "rsm_submit_change_request und "
        "rsm_execute_change_request.",
    )
    parser.add_argument(
        "--db",
        required=True,
        help="Pfad zur SQLite-Datenbank des Reasoning State Manager",
    )
    args = parser.parse_args(argv)

    _install_stdio_log_guard()

    from rsm.clock import SystemClock
    from rsm.core import ReasoningStateManager
    from rsm.errors import StorageError
    from rsm.storage import SQLiteStore

    try:
        store = SQLiteStore(args.db)
    except (sqlite3.Error, StorageError) as exc:
        print(
            f"rsm-mcp: Datenbank konnte nicht geöffnet werden "
            f"(--db {args.db!r}): {exc}",
            file=sys.stderr,
        )
        return 2

    with store:
        manager = ReasoningStateManager(store, SystemClock())
        server = build_server(manager)
        asyncio.run(server.run_stdio_async())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
