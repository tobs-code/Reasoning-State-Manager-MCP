from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from . import conflicts
from .canonical import canonical_json as _json, request_hash as _request_hash
from .clock import Clock, SystemClock, iso_now
from .errors import (
    CrossTaskReferenceError,
    DuplicateRelation,
    DuplicateRelationship,
    EvidenceNotFound,
    IdempotencyConflict,
    IntegrityViolation,
    InvalidTransition,
    InvalidRelationshipChange,
    ItemNotFound,
    MissingEvidenceOrReason,
    TaskNotFound,
    RelationshipNotFound,
    ValidationError,
    VersionConflict,
)
from .models import (AnalysisResult, ContextEvent, ContextEvidence, ContextHistory, ContextItem,
                     ContextItemEvidence, ContextObject, ContextProvenance,
                     ContextRelationship, ContextSnapshot, ContextTask,
                     ConflictReport, CoverageCompletenessReport, CoverageLink,
                     CoverageReport, CoverageStatus, CoverageVerificationLink,
                     DecisionDependencyState, DecisionDependencyValidity, DependencyResult,
                     DependencyValidityReport, ForkLinkMapping, ForkProvenance,
                     GraphAnalysisResult, HistoricalContextObject, ImpactResult, ItemStatus, ItemType,
                     NonconformingVerifiesLink, NonconformingVerifiesReason,
                     PrerequisiteAssessment,
                     RelationshipType, ReplayRecord, ReplayResult, RequirementCoverage,
                     RequirementCoverageEntry, RequirementCoverageState, Snapshot,
                     TaskListPage, TransitionProposal)
from .transitions import FINAL_REQUIRING_SUPPORT, validate_transition
from .traversal import traverse_detailed

if TYPE_CHECKING:
    import sqlite3
    from .storage import SQLiteStore


_EVENT_CONTRACTS = MappingProxyType({
    "TASK_CREATED": ("TASK", "task"),
    "ITEM_CREATED": ("ITEM", "item"),
    "EVIDENCE_CREATED": ("EVIDENCE", "evidence"),
    "ITEM_EVIDENCE_LINKED": ("ITEM_EVIDENCE", "item_evidence"),
    "ITEM_TRANSITIONED": ("ITEM", "item"),
    "RELATIONSHIP_CREATED": ("RELATIONSHIP", "relationship"),
    "RELATIONSHIP_CHANGED": ("RELATIONSHIP", "relationship"),
    "RELATIONSHIP_REVOKED": ("RELATIONSHIP", "relationship"),
    "TASK_FORK_RECORDED": ("TASK", "fork"),
    "ITEM_FORKED": ("ITEM", "item"),
    "EVIDENCE_FORKED": ("EVIDENCE", "evidence"),
    "ITEM_EVIDENCE_FORKED": ("ITEM_EVIDENCE", "item_evidence"),
    "RELATIONSHIP_FORKED": ("RELATIONSHIP", "relationship"),
})
_TASK_PAYLOAD_FIELDS = frozenset({"task_id", "title", "status", "created_at", "updated_at", "last_event_seq"})
_ITEM_PAYLOAD_FIELDS = frozenset({"item_id", "task_id", "item_type", "status", "content", "content_revision", "metadata", "created_at", "updated_at", "version"})
_EVIDENCE_PAYLOAD_FIELDS = frozenset({"evidence_id", "task_id", "kind", "locator", "content", "content_hash", "provenance", "metadata", "created_at"})
_LINK_REQUIRED_FIELDS = frozenset({"item_id", "item_task_id", "evidence_id", "evidence_task_id", "relation", "created_at"})
_EVENT_REQUIRED_FIELDS = frozenset({"task_id", "aggregate_id", "aggregate_type", "event_type", "previous_status", "new_status", "previous_version", "new_version", "reason", "evidence_refs", "created_at"})
_RELATIONSHIP_EVENT_REQUIRED_FIELDS = _EVENT_REQUIRED_FIELDS | {"actor"}
_EVENT_STRING_FIELDS = ("task_id", "aggregate_id", "aggregate_type", "event_type", "reason", "created_at")
_EVENT_HEADER_FIELDS = ("aggregate_id", "aggregate_type", "event_type", "previous_status", "new_status", "previous_version", "new_version", "reason", "created_at")
_ITEM_TYPE_VALUES = frozenset(item_type.value for item_type in ItemType)
_ITEM_STATUS_VALUES = frozenset(item_status.value for item_status in ItemStatus)
_RELATIONSHIP_PAYLOAD_FIELDS = frozenset({"relationship_id", "task_id", "source_item_id", "source_item_task_id", "target_item_id", "target_item_task_id", "relation_type", "status", "relationship_version", "created_at", "updated_at", "created_by", "revoked_at", "revoked_reason"})
_RELATIONSHIP_PAYLOAD_STRING_FIELDS = ("relationship_id", "task_id", "source_item_id", "source_item_task_id", "target_item_id", "target_item_task_id", "relation_type", "status", "created_at", "updated_at", "created_by")
_RELATIONSHIP_TYPE_VALUES = frozenset(rel_type.value for rel_type in RelationshipType)
_RELATIONSHIP_STATUS_VALUES = frozenset({"ACTIVE", "REVOKED"})
_RELATIONSHIP_IMMUTABLE_FIELDS = ("relationship_id", "task_id", "source_item_id", "source_item_task_id", "target_item_id", "target_item_task_id", "created_at", "created_by")
_SYMMETRIC_RELATION_TYPES = frozenset({"RELATES_TO", "CONTRADICTS"})
_ITEM_LIFECYCLE_EVENT_TYPES = frozenset({"ITEM_CREATED", "ITEM_TRANSITIONED", "ITEM_FORKED"})
_CREATED_EVENT_TYPES = frozenset({"ITEM_CREATED", "EVIDENCE_CREATED", "ITEM_EVIDENCE_LINKED"})
_LINK_RELATION_VALUES = frozenset({"SUPPORTS", "CONTRADICTS", "CONTEXT"})
_FORK_RECORD_FIELDS = frozenset({"task_id", "source_task_id", "source_sequence", "forked_at", "schema_version"})
_FORK_ENTITY_REF_FIELDS = frozenset({"source_task_id", "source_sequence", "source_entity_id"})
_FORK_LINK_REF_FIELDS = frozenset({"source_task_id", "source_sequence", "source_item_id", "source_evidence_id", "fork_item_id", "fork_evidence_id", "relation"})
_FORK_REF_EVENT_TYPES = frozenset({"ITEM_FORKED", "EVIDENCE_FORKED", "ITEM_EVIDENCE_FORKED", "RELATIONSHIP_FORKED"})

# Dispatcher für die Core-Request-Builder (Implementierungsschritt 1).
# Schlüssel = Core-Methodenname = operation in idempotency_records.
_CORE_REQUEST_BUILDERS = {
    "create_task": "_core_request_create_task",
    "add_item": "_core_request_add_item",
    "apply_transition": "_core_request_apply_transition",
    "add_evidence": "_core_request_add_evidence",
    "link_evidence": "_core_request_link_evidence",
    "create_relationship": "_core_request_create_relationship",
    "change_relationship": "_core_request_change_relationship",
    "revoke_relationship": "_core_request_revoke_relationship",
    "fork_task": "_core_request_fork_task",
}


def _loads(value: str) -> Any:
    try:
        return json.loads(value)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as exc:
        raise IntegrityViolation("invalid stored JSON") from exc


# Versionierter Idempotency-Response-Wrapper (Implementierungsschritt 3).
# ``format`` ist ein reservierter Schlüssel: Entity-Responses der acht
# Mutationen enthalten ihn nicht (siehe tests/test_idempotency_response_wrapper.py).
_IDEM_RESPONSE_FORMAT = "rsm-idem-response"
_IDEM_RESPONSE_VERSION = 2


def _parse_stored_response(raw: str) -> tuple[dict[str, Any], int | None]:
    """Parse ``idempotency_records.response_json`` -> (Entity, Sequenz).

    Interne Kategorien (kein öffentlicher Vertrag):
    - LEGACY_RESPONSE: Dict ohne ``format``-Marker -> (entity, None)
    - VERSION_2_RESPONSE: exakter Marker, ``version == 2``, gültige
      ``executed_at_sequence`` (int, kein bool, >= 0), Dict-``response``
      -> (entity, seq)
    - UNSUPPORTED_RESPONSE_VERSION: fremder ``format``-Wert oder
      numerisch andere ``version`` -> IntegrityViolation
    - CORRUPT_RESPONSE_RECORD: ungültiges JSON, nicht-Dict, fehlende oder
      falsch typisierte Felder -> IntegrityViolation

    Beschädigte oder nicht unterstützte Records werden niemals als
    Legacy-Response oder erfolgreicher Replay interpretiert.
    """
    data = _loads(raw)
    if not isinstance(data, dict):
        raise IntegrityViolation("corrupt idempotency response record: not an object")
    if "format" not in data:
        return data, None
    if data["format"] != _IDEM_RESPONSE_FORMAT:
        raise IntegrityViolation("unsupported idempotency response format")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise IntegrityViolation("corrupt idempotency response record: invalid version")
    if version != _IDEM_RESPONSE_VERSION:
        raise IntegrityViolation(f"unsupported idempotency response version: {version}")
    seq = data.get("executed_at_sequence")
    if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
        raise IntegrityViolation("corrupt idempotency response record: invalid executed_at_sequence")
    response = data.get("response")
    if not isinstance(response, dict):
        raise IntegrityViolation("corrupt idempotency response record: invalid response")
    return response, seq


def _new_id() -> str:
    return str(uuid.uuid4())


def _impact_candidate(item_id: str, relationship: dict[str, Any]) -> dict[str, Any] | None:
    if relationship["relation_type"] not in _TRAVERSABLE_RELATION_TYPES:
        return None
    relation_type = relationship["relation_type"]
    if relation_type in {"DEPENDS_ON", "REQUIRES"}:
        if relationship["target_item_id"] != item_id:
            return None
        affected_item_id = relationship["source_item_id"]
        role = "target"
    else:
        if relationship["source_item_id"] == item_id:
            affected_item_id = relationship["target_item_id"]
        elif relationship["target_item_id"] == item_id:
            affected_item_id = relationship["source_item_id"]
        else:
            return None
        role = "endpoint"
    return {"affected_item_id": affected_item_id, "relationship_id": relationship["relationship_id"], "changed_item_role": role, "impact_kind": "POTENTIAL_DIRECT_CANDIDATE"}


def _analysis_adjacency(relationships: Iterable[dict[str, Any]], analysis: str) -> dict[str, list[tuple[str, str]]]:
    adjacency: dict[str, list[tuple[str, str]]] = {}
    for relationship in relationships:
        if relationship["status"] != "ACTIVE":
            continue
        relation_type = relationship["relation_type"]
        if relation_type not in _TRAVERSABLE_RELATION_TYPES:
            continue
        source_id, target_id = relationship["source_item_id"], relationship["target_item_id"]
        relationship_id = relationship["relationship_id"]
        if analysis == "dependencies":
            if relation_type in ("DEPENDS_ON", "REQUIRES"):
                adjacency.setdefault(source_id, []).append((target_id, relationship_id))
        elif relation_type in ("DEPENDS_ON", "REQUIRES"):
            adjacency.setdefault(target_id, []).append((source_id, relationship_id))
        else:
            adjacency.setdefault(source_id, []).append((target_id, relationship_id))
            adjacency.setdefault(target_id, []).append((source_id, relationship_id))
    for neighbors in adjacency.values():
        neighbors.sort()
    return adjacency


def _analysis_results(entries: tuple, analysis: str) -> tuple:
    if analysis == "dependencies":
        return tuple(DependencyResult(entry.item_id, entry.distance, entry.path_item_ids, entry.path_relationship_ids) for entry in entries)
    return tuple(ImpactResult(entry.item_id, entry.distance, entry.path_item_ids, entry.path_relationship_ids) for entry in entries)


def _validate_analysis_limits(max_depth: int | None, max_nodes: int | None) -> None:
    if max_depth is not None and (type(max_depth) is not int or max_depth < 0):
        raise ValidationError("invalid max_depth")
    if max_nodes is not None and (type(max_nodes) is not int or max_nodes < 1):
        raise ValidationError("invalid max_nodes")


def _coverage_ids(values: Any, field: str) -> tuple[str, ...]:
    if (
        isinstance(values, (str, bytes, Mapping))
        or not isinstance(values, Iterable)
    ):
        raise ValidationError(f"{field} must be an iterable of item IDs")
    normalized: list[str] = []
    for value in values:
        if type(value) is not str or not value:
            raise ValidationError(f"{field} must contain non-empty strings")
        normalized.append(value)
    if not normalized:
        raise ValidationError(f"{field} must not be empty")
    if len(set(normalized)) != len(normalized):
        raise ValidationError(f"{field} must not contain duplicate item IDs")
    return tuple(sorted(normalized))


# Integritätsvalidierung akzeptiert jeden gültigen RelationshipType;
# die Traversierungsmengen sind bewusst enger gefasst.
_ANALYSIS_RELATION_TYPES = frozenset(rel_type.value for rel_type in RelationshipType)
_ANALYSIS_SYMMETRIC_TYPES = {"RELATES_TO", "CONTRADICTS"}
# Relationship-Typen mit generischer Graph-Semantik. VERIFIES ist gültig und
# integrations-akzeptiert, wird aber in DEPENDENCIES/IMPACT nicht
# traversiert und ist kein Impact-Kandidat (Coverage Completeness wertet es
# gezielt aus).
_TRAVERSABLE_RELATION_TYPES = frozenset({"RELATES_TO", "DEPENDS_ON", "REQUIRES", "CONTRADICTS"})
# Requirement-Status, die einer Coverage-Bewertung unterliegen.
_ASSESSED_REQUIREMENT_STATUSES = frozenset({
    ItemStatus.ACTIVE,
    ItemStatus.UNDER_REVIEW,
    ItemStatus.CONFIRMED,
})
_ANALYSIS_RELATIONSHIP_FIELDS = (
    "relationship_id", "task_id", "source_item_id", "source_item_task_id",
    "target_item_id", "target_item_task_id", "relation_type", "status",
    "relationship_version", "created_at", "updated_at", "created_by",
    "revoked_at", "revoked_reason",
)
_ANALYSIS_TEXT_FIELDS = (
    "relationship_id", "task_id", "source_item_id", "source_item_task_id",
    "target_item_id", "target_item_task_id", "created_at", "updated_at",
)


def _analysis_text(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _validate_analysis_relationships(task_id: str, item_ids: set[str], relationships: Iterable[dict[str, Any]]) -> None:
    for relationship in relationships:
        if not isinstance(relationship, dict):
            raise IntegrityViolation("relationship is not a mapping")
        if any(field not in relationship for field in _ANALYSIS_RELATIONSHIP_FIELDS):
            raise IntegrityViolation("relationship is missing required fields")
        for field in _ANALYSIS_TEXT_FIELDS:
            if not _analysis_text(relationship[field]):
                raise IntegrityViolation(f"invalid relationship {field}")
        created_by = relationship["created_by"]
        if not _analysis_text(created_by) or created_by != created_by.strip() or len(created_by) > 128:
            raise IntegrityViolation("invalid relationship created_by")
        if relationship["task_id"] != task_id:
            raise IntegrityViolation("relationship belongs to a different task")
        if relationship["source_item_task_id"] != task_id or relationship["target_item_task_id"] != task_id:
            raise IntegrityViolation("relationship endpoint task mismatch")
        relation_type = relationship["relation_type"]
        if relation_type not in _ANALYSIS_RELATION_TYPES:
            raise IntegrityViolation("unknown relationship type")
        status = relationship["status"]
        if status not in ("ACTIVE", "REVOKED"):
            raise IntegrityViolation("unknown relationship status")
        if type(relationship["relationship_version"]) is not int or relationship["relationship_version"] < 1:
            raise IntegrityViolation("invalid relationship version")
        source_id, target_id = relationship["source_item_id"], relationship["target_item_id"]
        if source_id == target_id:
            raise IntegrityViolation("self relationship")
        if source_id not in item_ids or target_id not in item_ids:
            raise IntegrityViolation("relationship endpoint is missing")
        if relation_type in _ANALYSIS_SYMMETRIC_TYPES and not source_id < target_id:
            raise IntegrityViolation("symmetric relationship endpoints are not canonical")
        if status == "ACTIVE":
            if relationship["revoked_at"] is not None or relationship["revoked_reason"] is not None:
                raise IntegrityViolation("active relationship has revocation fields")
        else:
            if not _analysis_text(relationship["revoked_at"]):
                raise IntegrityViolation("revoked relationship is missing revoked_at")
            revoked_reason = relationship["revoked_reason"]
            if not _analysis_text(revoked_reason) or revoked_reason != revoked_reason.strip() or len(revoked_reason) > 2000:
                raise IntegrityViolation("invalid revoked_reason")


def _run_analysis_detailed(item_id: str, relationships: Iterable[dict[str, Any]], analysis: str, *, max_depth: int | None, max_nodes: int | None) -> tuple[AnalysisResult, tuple[str, ...]]:
    entries, complete, reasons = traverse_detailed(item_id, _analysis_adjacency(relationships, analysis), max_depth=max_depth, max_nodes=max_nodes)
    return AnalysisResult(analysis, item_id, _analysis_results(entries, analysis), complete), reasons


def _run_analysis(item_id: str, relationships: Iterable[dict[str, Any]], analysis: str, *, max_depth: int | None, max_nodes: int | None) -> AnalysisResult:
    result, _reasons = _run_analysis_detailed(item_id, relationships, analysis, max_depth=max_depth, max_nodes=max_nodes)
    return result


class ReasoningStateManager:
    def __init__(self, store: SQLiteStore, clock: Clock | None = None) -> None:
        self.store = store
        self.clock = clock or SystemClock()

    def create_task(self, *, idempotency_key: str, title: str) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_create_task(title=title)
        title = request["title"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "create_task", idempotency_key, request)
            if old is not None:
                return old
            now = iso_now(self.clock)
            task_id = _new_id()
            task = {"task_id": task_id, "title": title, "status": "ACTIVE", "created_at": now, "updated_at": now, "last_event_seq": 1}
            conn.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)", tuple(task.values()))
            self._insert_event(conn, task_id, 1, "TASK", task_id, "TASK_CREATED", "task created", {"schema_version": 1, "task": task}, now)
            return self._save(conn, "create_task", idempotency_key, request, task, 1)

    def fork_task(
        self,
        *,
        idempotency_key: str,
        source_task_id: str,
        as_of_sequence: int | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        """Erzeugt atomar einen unabhängigen Fork eines historischen Task-Zustands."""
        self._require_key(idempotency_key)
        request = self._core_request_fork_task(
            source_task_id=source_task_id,
            as_of_sequence=as_of_sequence,
            title=title,
        )
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "fork_task", idempotency_key, request)
            if old is not None:
                return old
            historical = self._reconstruct_historical_on_conn(
                conn,
                request["source_task_id"],
                request["as_of_sequence"],
                allow_current=True,
            )
            source_sequence = historical.as_of_sequence
            now = iso_now(self.clock)
            fork_task_id = _new_id()
            fork_title = request["title"] if request["title"] is not None else historical.task.data["title"]
            task = {
                "task_id": fork_task_id,
                "title": fork_title,
                "status": "ACTIVE",
                "created_at": now,
                "updated_at": now,
                "last_event_seq": 1,
            }
            conn.execute(
                "INSERT INTO tasks (task_id, title, status, created_at, updated_at, last_event_seq) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                tuple(task.values()),
            )
            self._insert_event(
                conn, fork_task_id, 1, "TASK", fork_task_id, "TASK_CREATED",
                "task created", {"schema_version": 1, "task": task}, now,
            )

            items = [entry.data for entry in historical.snapshot.items]
            evidence = [entry.data for entry in historical.snapshot.evidence]
            links = [entry.data for entry in historical.snapshot.item_evidence]
            relationships = [entry.data for entry in historical.snapshot.relationships]
            item_map = {item["item_id"]: _new_id() for item in items}
            evidence_map = {ev["evidence_id"]: _new_id() for ev in evidence}
            relationship_map = {rel["relationship_id"]: _new_id() for rel in relationships}

            conn.execute(
                "INSERT INTO task_forks (fork_task_id, source_task_id, source_sequence, forked_at, schema_version) "
                "VALUES (?, ?, ?, ?, ?)",
                (fork_task_id, request["source_task_id"], source_sequence, now, 1),
            )
            fork_record = {
                "task_id": fork_task_id,
                "source_task_id": request["source_task_id"],
                "source_sequence": source_sequence,
                "forked_at": now,
                "schema_version": 1,
            }

            def advance() -> tuple[int, dict[str, Any]]:
                row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (fork_task_id,)).fetchone()
                return self._advance_task(conn, row, now)

            seq, task_projection = advance()
            self._insert_event(
                conn, fork_task_id, seq, "TASK", fork_task_id, "TASK_FORK_RECORDED",
                "task forked", {"schema_version": 1, "fork": fork_record, "task": task_projection}, now,
            )
            final_task = task_projection

            for source in items:
                fork_item_id = item_map[source["item_id"]]
                item = {
                    **source,
                    "item_id": fork_item_id,
                    "task_id": fork_task_id,
                }
                conn.execute(
                    "INSERT INTO items (item_id, task_id, item_type, status, content, content_revision, "
                    "metadata_json, created_at, updated_at, version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        item["item_id"], item["task_id"], item["item_type"], item["status"],
                        item["content"], item["content_revision"], _json(item["metadata"]),
                        item["created_at"], item["updated_at"], item["version"],
                    ),
                )
                seq, task_projection = advance()
                fork_ref = {
                    "source_task_id": request["source_task_id"],
                    "source_sequence": source_sequence,
                    "source_entity_id": source["item_id"],
                }
                self._insert_event(
                    conn, fork_task_id, seq, "ITEM", fork_item_id, "ITEM_FORKED",
                    "item forked",
                    {"schema_version": 1, "item": item, "task": task_projection, "fork_ref": fork_ref},
                    now, None, item["status"], None, item["version"],
                )
                final_task = task_projection

            for source in evidence:
                fork_evidence_id = evidence_map[source["evidence_id"]]
                ev = {
                    **source,
                    "evidence_id": fork_evidence_id,
                    "task_id": fork_task_id,
                }
                conn.execute(
                    "INSERT INTO evidence (evidence_id, task_id, kind, locator, content, content_hash, "
                    "provenance_json, metadata_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ev["evidence_id"], ev["task_id"], ev["kind"], ev["locator"],
                        ev["content"], ev["content_hash"], _json(ev["provenance"]),
                        _json(ev["metadata"]), ev["created_at"],
                    ),
                )
                seq, task_projection = advance()
                fork_ref = {
                    "source_task_id": request["source_task_id"],
                    "source_sequence": source_sequence,
                    "source_entity_id": source["evidence_id"],
                }
                self._insert_event(
                    conn, fork_task_id, seq, "EVIDENCE", fork_evidence_id, "EVIDENCE_FORKED",
                    "evidence forked",
                    {"schema_version": 1, "evidence": ev, "task": task_projection, "fork_ref": fork_ref},
                    now,
                )
                final_task = task_projection

            for source in links:
                fork_item_id = item_map[source["item_id"]]
                fork_evidence_id = evidence_map[source["evidence_id"]]
                link = {
                    "item_id": fork_item_id,
                    "item_task_id": fork_task_id,
                    "evidence_id": fork_evidence_id,
                    "evidence_task_id": fork_task_id,
                    "relation": source["relation"],
                    "created_at": source["created_at"],
                    "created_by": source.get("created_by"),
                }
                conn.execute(
                    "INSERT INTO item_evidence (item_id, item_task_id, evidence_id, evidence_task_id, "
                    "relation, created_at, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        link["item_id"], link["item_task_id"], link["evidence_id"],
                        link["evidence_task_id"], link["relation"], link["created_at"],
                        link.get("created_by"),
                    ),
                )
                seq, task_projection = advance()
                fork_ref = {
                    "source_task_id": request["source_task_id"],
                    "source_sequence": source_sequence,
                    "source_item_id": source["item_id"],
                    "source_evidence_id": source["evidence_id"],
                    "fork_item_id": fork_item_id,
                    "fork_evidence_id": fork_evidence_id,
                    "relation": source["relation"],
                }
                self._insert_event(
                    conn, fork_task_id, seq, "ITEM_EVIDENCE", fork_item_id, "ITEM_EVIDENCE_FORKED",
                    "item-evidence link forked",
                    {"schema_version": 1, "item_evidence": link, "task": task_projection, "fork_ref": fork_ref},
                    now,
                )
                final_task = task_projection

            for source in relationships:
                fork_relationship_id = relationship_map[source["relationship_id"]]
                source_item_id = item_map[source["source_item_id"]]
                target_item_id = item_map[source["target_item_id"]]
                if self._relationship_class(source["relation_type"]) == "SYMMETRIC" and source_item_id >= target_item_id:
                    source_item_id, target_item_id = target_item_id, source_item_id
                relation = {
                    **source,
                    "relationship_id": fork_relationship_id,
                    "task_id": fork_task_id,
                    "source_item_id": source_item_id,
                    "source_item_task_id": fork_task_id,
                    "target_item_id": target_item_id,
                    "target_item_task_id": fork_task_id,
                }
                conn.execute(
                    "INSERT INTO relationships (relationship_id, task_id, source_item_id, source_item_task_id, "
                    "target_item_id, target_item_task_id, relation_type, status, relationship_version, "
                    "created_at, updated_at, created_by, revoked_at, revoked_reason) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        relation["relationship_id"], relation["task_id"], relation["source_item_id"],
                        relation["source_item_task_id"], relation["target_item_id"],
                        relation["target_item_task_id"], relation["relation_type"], relation["status"],
                        relation["relationship_version"], relation["created_at"], relation["updated_at"],
                        relation["created_by"], relation["revoked_at"], relation["revoked_reason"],
                    ),
                )
                seq, task_projection = advance()
                fork_ref = {
                    "source_task_id": request["source_task_id"],
                    "source_sequence": source_sequence,
                    "source_entity_id": source["relationship_id"],
                }
                self._insert_event(
                    conn, fork_task_id, seq, "RELATIONSHIP", fork_relationship_id, "RELATIONSHIP_FORKED",
                    "relationship forked",
                    {"schema_version": 1, "relationship": relation, "task": task_projection, "fork_ref": fork_ref},
                    now, None, relation["status"], None, relation["relationship_version"], actor="rsm-fork",
                )
                final_task = task_projection

            for old_id, new_id in item_map.items():
                conn.execute(
                    "INSERT INTO fork_id_map (fork_task_id, entity_type, source_entity_id, fork_entity_id) "
                    "VALUES (?, ?, ?, ?)",
                    (fork_task_id, "ITEM", old_id, new_id),
                )
            for old_id, new_id in evidence_map.items():
                conn.execute(
                    "INSERT INTO fork_id_map (fork_task_id, entity_type, source_entity_id, fork_entity_id) "
                    "VALUES (?, ?, ?, ?)",
                    (fork_task_id, "EVIDENCE", old_id, new_id),
                )
            for old_id, new_id in relationship_map.items():
                conn.execute(
                    "INSERT INTO fork_id_map (fork_task_id, entity_type, source_entity_id, fork_entity_id) "
                    "VALUES (?, ?, ?, ?)",
                    (fork_task_id, "RELATIONSHIP", old_id, new_id),
                )
            for source in links:
                conn.execute(
                    "INSERT INTO fork_link_map (fork_task_id, source_item_id, source_evidence_id, relation, "
                    "fork_item_id, fork_evidence_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        fork_task_id, source["item_id"], source["evidence_id"], source["relation"],
                        item_map[source["item_id"]], evidence_map[source["evidence_id"]],
                    ),
                )

            response = {
                "task": final_task,
                "fork": {
                    "fork_task_id": fork_task_id,
                    "source_task_id": request["source_task_id"],
                    "source_sequence": source_sequence,
                    "forked_at": now,
                },
                "id_map": {
                    "items": item_map,
                    "evidence": evidence_map,
                    "relationships": relationship_map,
                },
            }
            return self._save(
                conn, "fork_task", idempotency_key, request, response,
                final_task["last_event_seq"],
            )

    def add_item(self, *, idempotency_key: str, task_id: str, item_type: str, content: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_add_item(task_id=task_id, item_type=item_type, content=content, metadata=metadata)
        item_type = request["item_type"]
        content = request["content"]
        metadata = request["metadata"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "add_item", idempotency_key, request)
            if old is not None:
                return old
            task = self._task(conn, task_id)
            now = iso_now(self.clock)
            item_id = _new_id()
            seq, task_projection = self._advance_task(conn, task, now)
            item = {"item_id": item_id, "task_id": task_id, "item_type": item_type, "status": "ACTIVE", "content": content, "content_revision": 1, "metadata": metadata, "created_at": now, "updated_at": now, "version": 1}
            conn.execute("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (item_id, task_id, item_type, "ACTIVE", content, 1, _json(metadata), now, now, 1))
            self._insert_event(conn, task_id, seq, "ITEM", item_id, "ITEM_CREATED", "item created", {"schema_version": 1, "item": item, "task": task_projection}, now)
            return self._save(conn, "add_item", idempotency_key, request, item, seq)

    def add_evidence(self, *, idempotency_key: str, task_id: str, kind: str, content: str, locator: str | None = None, provenance: dict[str, Any] | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_add_evidence(task_id=task_id, kind=kind, content=content, locator=locator, provenance=provenance, metadata=metadata)
        kind = request["kind"]
        content = request["content"]
        locator = request["locator"]
        provenance = request["provenance"]
        metadata = request["metadata"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "add_evidence", idempotency_key, request)
            if old is not None:
                return old
            task = self._task(conn, task_id)
            now = iso_now(self.clock)
            evidence_id = _new_id()
            evidence = {"evidence_id": evidence_id, "task_id": task_id, "kind": kind, "locator": locator, "content": content, "content_hash": hashlib.sha256(content.encode()).hexdigest(), "provenance": provenance, "metadata": metadata, "created_at": now}
            seq, task_projection = self._advance_task(conn, task, now)
            conn.execute("INSERT INTO evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (evidence_id, task_id, kind, locator, content, evidence["content_hash"], _json(provenance), _json(metadata), now))
            self._insert_event(conn, task_id, seq, "EVIDENCE", evidence_id, "EVIDENCE_CREATED", "evidence created", {"schema_version": 1, "evidence": evidence, "task": task_projection}, now)
            return self._save(conn, "add_evidence", idempotency_key, request, evidence, seq)

    def link_evidence(self, *, idempotency_key: str, item_id: str, evidence_id: str, relation: str, created_by: str | None = None) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_link_evidence(item_id=item_id, evidence_id=evidence_id, relation=relation, created_by=created_by)
        relation = request["relation"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "link_evidence", idempotency_key, request)
            if old is not None:
                return old
            item = conn.execute("SELECT item_id, task_id FROM items WHERE item_id = ?", (item_id,)).fetchone()
            if item is None:
                raise ItemNotFound(item_id)
            evidence = conn.execute("SELECT evidence_id, task_id FROM evidence WHERE evidence_id = ?", (evidence_id,)).fetchone()
            if evidence is None:
                raise EvidenceNotFound(evidence_id)
            if item["task_id"] != evidence["task_id"]:
                raise CrossTaskReferenceError("item and evidence belong to different tasks")
            task = self._task(conn, item["task_id"])
            now = iso_now(self.clock)
            seq, task_projection = self._advance_task(conn, task, now)
            import sqlite3

            try:
                conn.execute("INSERT INTO item_evidence VALUES (?, ?, ?, ?, ?, ?, ?)", (item_id, item["task_id"], evidence_id, evidence["task_id"], relation, now, created_by))
            except sqlite3.IntegrityError as exc:
                raise DuplicateRelation("evidence relation already exists") from exc
            link = {"item_id": item_id, "item_task_id": item["task_id"], "evidence_id": evidence_id, "evidence_task_id": evidence["task_id"], "relation": relation, "created_at": now, "created_by": created_by}
            self._insert_event(conn, task["task_id"], seq, "ITEM_EVIDENCE", item_id, "ITEM_EVIDENCE_LINKED", "evidence linked", {"schema_version": 1, "item_evidence": link, "task": task_projection}, now)
            return self._save(conn, "link_evidence", idempotency_key, request, link, seq)

    def create_relationship(self, *, idempotency_key: str, source_item_id: str, target_item_id: str, relation_type: str, reason: str, actor: str) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_create_relationship(source_item_id=source_item_id, target_item_id=target_item_id, relation_type=relation_type, reason=reason, actor=actor)
        reason = request["reason"]
        actor = request["actor"]
        relation_type = request["relation_type"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "create_relationship", idempotency_key, request)
            if old is not None:
                return old
            source, target = self._relationship_items(conn, source_item_id, target_item_id)
            if source["task_id"] != target["task_id"]:
                raise CrossTaskReferenceError("relationship endpoints belong to different tasks")
            source_id, target_id = self._canonical_endpoints(source_item_id, target_item_id, relation_type)
            duplicate = conn.execute("SELECT 1 FROM relationships WHERE task_id = ? AND source_item_id = ? AND target_item_id = ? AND relation_type = ? AND status = 'ACTIVE'", (source["task_id"], source_id, target_id, relation_type)).fetchone()
            if duplicate is not None:
                raise DuplicateRelationship("relationship already exists")
            task = self._task(conn, source["task_id"])
            now = iso_now(self.clock)
            relationship_id = _new_id()
            seq, task_projection = self._advance_task(conn, task, now)
            relationship = {"relationship_id": relationship_id, "task_id": task["task_id"], "source_item_id": source_id, "source_item_task_id": task["task_id"], "target_item_id": target_id, "target_item_task_id": task["task_id"], "relation_type": relation_type, "status": "ACTIVE", "relationship_version": 1, "created_at": now, "updated_at": now, "created_by": actor, "revoked_at": None, "revoked_reason": None}
            conn.execute("INSERT INTO relationships VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", tuple(relationship.values()))
            self._insert_event(conn, task["task_id"], seq, "RELATIONSHIP", relationship_id, "RELATIONSHIP_CREATED", reason, {"schema_version": 1, "relationship": relationship, "task": task_projection}, now, new_status="ACTIVE", new_version=1, actor=actor)
            return self._save(conn, "create_relationship", idempotency_key, request, relationship, seq)

    def get_relationship(self, relationship_id: str) -> dict[str, Any]:
        with self.store._read_transaction() as conn:
            row = conn.execute("SELECT * FROM relationships WHERE relationship_id = ?", (relationship_id,)).fetchone()
            if row is None:
                raise RelationshipNotFound(relationship_id)
            return self._relationship(row)

    def list_relationships(self, *, task_id: str, item_id: str | None = None, relation_type: str | None = None, include_revoked: bool = False) -> list[dict[str, Any]]:
        with self.store._read_transaction() as conn:
            self._task(conn, task_id)
            clauses = ["task_id = ?"]
            params: list[Any] = [task_id]
            if item_id is not None:
                clauses.append("(source_item_id = ? OR target_item_id = ?)")
                params.extend((item_id, item_id))
            if relation_type is not None:
                clauses.append("relation_type = ?")
                params.append(self._relationship_type(relation_type))
            if not include_revoked:
                clauses.append("status = 'ACTIVE'")
            query = f"SELECT * FROM relationships WHERE {' AND '.join(clauses)} ORDER BY relationship_id"
            return [self._relationship(row) for row in conn.execute(query, params)]

    def change_relationship(self, *, idempotency_key: str, relationship_id: str, expected_version: int, relation_type: str, reason: str, actor: str) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_change_relationship(relationship_id=relationship_id, expected_version=expected_version, relation_type=relation_type, reason=reason, actor=actor)
        reason = request["reason"]
        actor = request["actor"]
        relation_type = request["relation_type"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "change_relationship", idempotency_key, request)
            if old is not None:
                return old
            row = conn.execute("SELECT * FROM relationships WHERE relationship_id = ?", (relationship_id,)).fetchone()
            if row is None:
                raise RelationshipNotFound(relationship_id)
            if row["status"] != "ACTIVE":
                raise ValidationError("cannot change a revoked relationship")
            if row["relationship_version"] != expected_version:
                raise VersionConflict(f"expected {expected_version}, actual {row['relationship_version']}")
            if self._relationship_class(row["relation_type"]) != self._relationship_class(relation_type):
                raise InvalidRelationshipChange("cannot change relationship direction class")
            duplicate = conn.execute("SELECT 1 FROM relationships WHERE task_id = ? AND source_item_id = ? AND target_item_id = ? AND relation_type = ? AND status = 'ACTIVE' AND relationship_id <> ?", (row["task_id"], row["source_item_id"], row["target_item_id"], relation_type, relationship_id)).fetchone()
            if duplicate is not None:
                raise DuplicateRelationship("relationship already exists")
            task = self._task(conn, row["task_id"])
            now = iso_now(self.clock)
            seq, task_projection = self._advance_task(conn, task, now)
            updated = conn.execute("UPDATE relationships SET relation_type = ?, updated_at = ?, relationship_version = ? WHERE relationship_id = ? AND relationship_version = ? AND status = 'ACTIVE'", (relation_type, now, expected_version + 1, relationship_id, expected_version))
            if updated.rowcount != 1:
                raise VersionConflict("relationship version changed during update")
            relationship = self._relationship(conn.execute("SELECT * FROM relationships WHERE relationship_id = ?", (relationship_id,)).fetchone())
            self._insert_event(conn, task["task_id"], seq, "RELATIONSHIP", relationship_id, "RELATIONSHIP_CHANGED", reason, {"schema_version": 1, "relationship": relationship, "task": task_projection}, now, previous_status="ACTIVE", new_status="ACTIVE", previous_version=expected_version, new_version=expected_version + 1, actor=actor)
            return self._save(conn, "change_relationship", idempotency_key, request, relationship, seq)

    def revoke_relationship(self, *, idempotency_key: str, relationship_id: str, expected_version: int, reason: str, actor: str) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_revoke_relationship(relationship_id=relationship_id, expected_version=expected_version, reason=reason, actor=actor)
        reason = request["reason"]
        actor = request["actor"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "revoke_relationship", idempotency_key, request)
            if old is not None:
                return old
            row = conn.execute("SELECT * FROM relationships WHERE relationship_id = ?", (relationship_id,)).fetchone()
            if row is None:
                raise RelationshipNotFound(relationship_id)
            if row["relationship_version"] != expected_version:
                raise VersionConflict(f"expected {expected_version}, actual {row['relationship_version']}")
            if row["status"] != "ACTIVE":
                raise ValidationError("relationship is already revoked")
            task = self._task(conn, row["task_id"])
            now = iso_now(self.clock)
            seq, task_projection = self._advance_task(conn, task, now)
            updated = conn.execute("UPDATE relationships SET status = 'REVOKED', updated_at = ?, relationship_version = ?, revoked_at = ?, revoked_reason = ? WHERE relationship_id = ? AND relationship_version = ? AND status = 'ACTIVE'", (now, expected_version + 1, now, reason, relationship_id, expected_version))
            if updated.rowcount != 1:
                raise VersionConflict("relationship version changed during revoke")
            relationship = self._relationship(conn.execute("SELECT * FROM relationships WHERE relationship_id = ?", (relationship_id,)).fetchone())
            self._insert_event(conn, task["task_id"], seq, "RELATIONSHIP", relationship_id, "RELATIONSHIP_REVOKED", reason, {"schema_version": 1, "relationship": relationship, "task": task_projection}, now, previous_status="ACTIVE", new_status="REVOKED", previous_version=expected_version, new_version=expected_version + 1, actor=actor)
            return self._save(conn, "revoke_relationship", idempotency_key, request, relationship, seq)

    def get_potential_impact_candidates(self, *, item_id: str, relation_types: Iterable[str] | None = None) -> list[dict[str, Any]]:
        with self.store._read_transaction() as conn:
            item = conn.execute("SELECT item_id, task_id FROM items WHERE item_id = ?", (item_id,)).fetchone()
            if item is None:
                raise ItemNotFound(item_id)
            types = None if relation_types is None else tuple(self._relationship_type(value) for value in relation_types)
            query = "SELECT * FROM relationships WHERE task_id = ? AND status = 'ACTIVE' AND (source_item_id = ? OR target_item_id = ?)"
            params: list[Any] = [item["task_id"], item_id, item_id]
            if types is not None:
                if not types:
                    return []
                query += " AND relation_type IN (" + ",".join("?" for _ in types) + ")"
                params.extend(types)
            query += " ORDER BY relationship_id"
            candidates = []
            for row in conn.execute(query, params):
                candidate = _impact_candidate(item_id, self._relationship(row))
                if candidate is not None:
                    candidates.append(candidate)
            return sorted(candidates, key=lambda value: (value["affected_item_id"], value["relationship_id"]))

    def get_transitive_dependencies(self, *, task_id: str, item_id: str, max_depth: int | None = None, max_nodes: int | None = None) -> AnalysisResult:
        return self._graph_analysis(task_id=task_id, item_id=item_id, max_depth=max_depth, max_nodes=max_nodes, analysis="dependencies").result

    def get_transitive_impact(self, *, task_id: str, item_id: str, max_depth: int | None = None, max_nodes: int | None = None) -> AnalysisResult:
        return self._graph_analysis(task_id=task_id, item_id=item_id, max_depth=max_depth, max_nodes=max_nodes, analysis="impact").result

    def get_direct_dependencies(self, *, task_id: str, item_id: str) -> AnalysisResult:
        return self.get_transitive_dependencies(task_id=task_id, item_id=item_id, max_depth=1)

    def analyze_item_graph(self, *, task_id: str, item_id: str, analysis: str, max_depth: int | None = None, max_nodes: int | None = None) -> GraphAnalysisResult:
        """Read-only Item-Graph-Analyse eines Tasks (Phase 10).

        Führt ``analysis`` (``"dependencies"`` oder ``"impact"``) innerhalb
        einer einzigen ``_read_transaction`` aus und liefert
        ``GraphAnalysisResult``: das unveränderte ``AnalysisResult``, den
        Task-Watermark ``evaluated_at_sequence`` und die kanonischen
        ``incomplete_reasons`` — alle drei aus demselben Read-Snapshot.
        Keine Events, keine Idempotenz-Records, keine Mutation.
        """
        if analysis not in ("dependencies", "impact"):
            raise ValidationError("invalid analysis")
        return self._graph_analysis(task_id=task_id, item_id=item_id, max_depth=max_depth, max_nodes=max_nodes, analysis=analysis)

    def _graph_analysis(self, *, task_id: str, item_id: str, max_depth: int | None, max_nodes: int | None, analysis: str) -> GraphAnalysisResult:
        _validate_analysis_limits(max_depth, max_nodes)
        with self.store._read_transaction() as conn:
            task = self._task(conn, task_id)
            item = conn.execute("SELECT task_id FROM items WHERE item_id = ?", (item_id,)).fetchone()
            if item is None or item["task_id"] != task_id:
                raise ItemNotFound(item_id)
            rows = conn.execute("SELECT * FROM relationships WHERE task_id = ? ORDER BY relationship_id", (task_id,)).fetchall()
            item_ids = {row["item_id"] for row in conn.execute("SELECT item_id FROM items WHERE task_id = ?", (task_id,))}
            evaluated_at_sequence = task["last_event_seq"]
        relationships = [self._relationship(row) for row in rows]
        _validate_analysis_relationships(task_id, item_ids, relationships)
        result, reasons = _run_analysis_detailed(item_id, relationships, analysis, max_depth=max_depth, max_nodes=max_nodes)
        return GraphAnalysisResult(result, evaluated_at_sequence, reasons)

    def analyze_coverage(self, *, task_id: str, requirement_ids: Iterable[str], verification_ids: Iterable[str], relation_type: str) -> CoverageReport:
        """Read-only strukturelle Coverage-Analyse über explizit gewählte Items.

        Requirements und Verifications werden ausschließlich über die
        übergebenen IDs bestimmt; ein aktiver Relationship-Typ wird explizit
        gewählt. Die Aussage ist auf diese Auswahl beschränkt und trifft keine
        Aussage über Verifikationserfolg, Erfüllung oder Item-Status.
        """
        requirements = _coverage_ids(requirement_ids, "requirement_ids")
        verifications = _coverage_ids(verification_ids, "verification_ids")
        if set(requirements) & set(verifications):
            raise ValidationError(
                "requirement_ids and verification_ids must be disjoint"
            )
        selected_type = self._relationship_type(relation_type)
        with self.store._read_transaction() as conn:
            task = self._task(conn, task_id)
            evaluated_at_sequence = task["last_event_seq"]
            item_ids = {
                row["item_id"]
                for row in conn.execute(
                    "SELECT item_id FROM items WHERE task_id = ?", (task_id,)
                )
            }
            for item_id in requirements + verifications:
                if item_id not in item_ids:
                    raise ItemNotFound(item_id)
            rows = conn.execute(
                "SELECT * FROM relationships WHERE task_id = ? ORDER BY relationship_id",
                (task_id,),
            ).fetchall()
        relationships = [self._relationship(row) for row in rows]
        _validate_analysis_relationships(task_id, item_ids, relationships)
        # Die Coverage-Analyse liest die aktuelle Projektion; dort erzwingt
        # der Unique-Index eindeutige aktive Identitäten. Eine korrupte
        # Projektion mit Duplikaten wird nicht stillschweigend dedupliziert.
        # Historische ContextObject-Snapshots bleiben von dieser Regel
        # unberührt (dort sind Dubletten bestehender Vertrag).
        active_identities: set[tuple[str, str, str]] = set()
        for relationship in relationships:
            if relationship["status"] != "ACTIVE":
                continue
            identity = (
                relationship["source_item_id"],
                relationship["target_item_id"],
                relationship["relation_type"],
            )
            if identity in active_identities:
                raise IntegrityViolation(
                    "duplicate active relationship identity"
                )
            active_identities.add(identity)

        requirement_set = set(requirements)
        verification_set = set(verifications)
        links_by_requirement: dict[str, dict[str, CoverageLink]] = {
            item_id: {} for item_id in requirements
        }
        for relationship in relationships:
            if (
                relationship["status"] != "ACTIVE"
                or relationship["relation_type"] != selected_type
            ):
                continue
            source_id = relationship["source_item_id"]
            target_id = relationship["target_item_id"]
            if source_id in requirement_set and target_id in verification_set:
                requirement_id, verification_id = source_id, target_id
            elif target_id in requirement_set and source_id in verification_set:
                requirement_id, verification_id = target_id, source_id
            else:
                continue
            relationship_id = relationship["relationship_id"]
            # Keyed by relationship_id: the same persisted edge can never
            # produce duplicate links or duplicate requirement results.
            links_by_requirement[requirement_id][relationship_id] = CoverageLink(
                relationship_id=relationship_id,
                verification_item_id=verification_id,
                source_item_id=source_id,
                target_item_id=target_id,
            )

        requirement_results: list[RequirementCoverage] = []
        for requirement_id in requirements:
            links = tuple(
                sorted(
                    links_by_requirement[requirement_id].values(),
                    key=lambda link: (
                        link.verification_item_id,
                        link.relationship_id,
                    ),
                )
            )
            status = (
                CoverageStatus.COVERED if links else CoverageStatus.UNCOVERED
            )
            requirement_results.append(
                RequirementCoverage(requirement_id, status, links)
            )
        return CoverageReport(
            task_id=task_id,
            relation_type=selected_type,
            verification_item_ids=verifications,
            evaluated_at_sequence=evaluated_at_sequence,
            requirements=tuple(requirement_results),
        )

    def analyze_coverage_completeness(self, *, task_id: str) -> CoverageCompletenessReport:
        """Read-only Coverage-Vollständigkeitsanalyse eines Tasks.

        Ermittelt das REQUIREMENT-Inventar selbstständig aus allen
        REQUIREMENT-Items des Tasks und prüft direkte aktive VERIFIES-
        Relationships (VERIFICATION -> REQUIREMENT). Nur CONFIRMED-
        Verifications zählen als abgeschlossene Coverage; ACTIVE und
        UNDER_REVIEW bleiben als sichtbare pending Links ausgewiesen.
        Keine Caller-IDs, keine Events, keine Mutation.
        """
        with self.store._read_transaction() as conn:
            task = self._task(conn, task_id)
            evaluated_at_sequence = task["last_event_seq"]
            item_rows = conn.execute(
                "SELECT item_id, item_type, status FROM items WHERE task_id = ? ORDER BY item_id",
                (task_id,),
            ).fetchall()
            rows = conn.execute(
                "SELECT * FROM relationships WHERE task_id = ? ORDER BY relationship_id",
                (task_id,),
            ).fetchall()
        items: dict[str, tuple[str, ItemStatus]] = {}
        for row in item_rows:
            item_id = row["item_id"]
            item_type = row["item_type"]
            raw_status = row["status"]
            if item_type not in _ITEM_TYPE_VALUES:
                raise IntegrityViolation("unknown item type")
            if raw_status not in _ITEM_STATUS_VALUES:
                raise IntegrityViolation("unknown item status")
            if item_id in items:
                raise IntegrityViolation("duplicate item id")
            items[item_id] = (item_type, ItemStatus(raw_status))
        relationships = [self._relationship(row) for row in rows]
        _validate_analysis_relationships(task_id, set(items), relationships)
        # Wie in analyze_coverage: die Analyse liest die aktuelle
        # Projektion; der Unique-Index garantiert eindeutige aktive
        # Identitäten. Korruptte Duplikate werden nicht stillschweigend
        # dedupliziert.
        active_identities: set[tuple[str, str, str]] = set()
        for relationship in relationships:
            if relationship["status"] != "ACTIVE":
                continue
            identity = (
                relationship["source_item_id"],
                relationship["target_item_id"],
                relationship["relation_type"],
            )
            if identity in active_identities:
                raise IntegrityViolation(
                    "duplicate active relationship identity"
                )
            active_identities.add(identity)

        links_by_requirement: dict[str, list[CoverageVerificationLink]] = {}
        nonconforming: list[NonconformingVerifiesLink] = []
        verifies_type = RelationshipType.VERIFIES.value
        for relationship in relationships:
            if (
                relationship["status"] != "ACTIVE"
                or relationship["relation_type"] != verifies_type
            ):
                continue
            source_id = relationship["source_item_id"]
            target_id = relationship["target_item_id"]
            source_type, source_status = items[source_id]
            target_type, _target_status = items[target_id]
            if (
                source_type == ItemType.VERIFICATION.value
                and target_type == ItemType.REQUIREMENT.value
            ):
                links_by_requirement.setdefault(target_id, []).append(
                    CoverageVerificationLink(
                        relationship_id=relationship["relationship_id"],
                        verification_item_id=source_id,
                        verification_status=source_status,
                        source_item_id=source_id,
                        target_item_id=target_id,
                    )
                )
            else:
                nonconforming.append(
                    NonconformingVerifiesLink(
                        relationship_id=relationship["relationship_id"],
                        source_item_id=source_id,
                        target_item_id=target_id,
                        source_item_type=ItemType(source_type),
                        target_item_type=ItemType(target_type),
                        reason=NonconformingVerifiesReason.NOT_VERIFICATION_TO_REQUIREMENT,
                    )
                )

        requirement_results: list[RequirementCoverageEntry] = []
        assessed_count = 0
        covered_count = 0
        uncovered_count = 0
        not_applicable_count = 0
        for item_id in sorted(items):
            item_type, item_status = items[item_id]
            if item_type != ItemType.REQUIREMENT.value:
                continue
            links = tuple(
                sorted(
                    links_by_requirement.get(item_id, ()),
                    key=lambda link: (
                        link.verification_item_id,
                        link.relationship_id,
                    ),
                )
            )
            if item_status in _ASSESSED_REQUIREMENT_STATUSES:
                assessed_count += 1
                if any(
                    link.verification_status == ItemStatus.CONFIRMED
                    for link in links
                ):
                    state = RequirementCoverageState.COVERED
                    covered_count += 1
                else:
                    state = RequirementCoverageState.UNCOVERED
                    uncovered_count += 1
            else:
                state = RequirementCoverageState.NOT_APPLICABLE
                not_applicable_count += 1
            requirement_results.append(
                RequirementCoverageEntry(
                    requirement_item_id=item_id,
                    requirement_status=item_status,
                    state=state,
                    links=links,
                )
            )
        return CoverageCompletenessReport(
            task_id=task_id,
            relation_type=RelationshipType.VERIFIES,
            evaluated_at_sequence=evaluated_at_sequence,
            requirement_count=len(requirement_results),
            assessed_count=assessed_count,
            covered_count=covered_count,
            uncovered_count=uncovered_count,
            not_applicable_count=not_applicable_count,
            requirements=tuple(requirement_results),
            nonconforming_links=tuple(
                sorted(nonconforming, key=lambda link: link.relationship_id)
            ),
        )

    def analyze_dependency_validity(self, *, task_id: str) -> DependencyValidityReport:
        """Read-only Statusauswertung aktiver direkter REQUIRES-Voraussetzungen.

        Untersucht alle ``DECISION``-Items eines Tasks und ausschließlich
        aktive ``REQUIRES``-Relationships mit der Entscheidung als Source.
        Ausgewertet wird lediglich, ob der exakte Item-Status der Voraussetzung
        ``ACTIVE`` ist; alle anderen Status werden unverändert berichtet.
        Keine Events, keine Idempotenz-Records, keine Mutation.
        """
        with self.store._read_transaction() as conn:
            task = self._task(conn, task_id)
            evaluated_at_sequence = task["last_event_seq"]
            item_rows = conn.execute(
                "SELECT item_id, item_type, status FROM items WHERE task_id = ? ORDER BY item_id",
                (task_id,),
            ).fetchall()
            rows = conn.execute(
                "SELECT * FROM relationships WHERE task_id = ? ORDER BY relationship_id",
                (task_id,),
            ).fetchall()
        items: dict[str, tuple[str, ItemStatus]] = {}
        for row in item_rows:
            item_id = row["item_id"]
            item_type = row["item_type"]
            raw_status = row["status"]
            if item_type not in _ITEM_TYPE_VALUES:
                raise IntegrityViolation("unknown item type")
            if raw_status not in _ITEM_STATUS_VALUES:
                raise IntegrityViolation("unknown item status")
            if item_id in items:
                raise IntegrityViolation("duplicate item id")
            items[item_id] = (item_type, ItemStatus(raw_status))
        relationships = [self._relationship(row) for row in rows]
        _validate_analysis_relationships(task_id, set(items), relationships)
        active_identities: set[tuple[str, str, str]] = set()
        for relationship in relationships:
            if relationship["status"] != "ACTIVE":
                continue
            identity = (
                relationship["source_item_id"],
                relationship["target_item_id"],
                relationship["relation_type"],
            )
            if identity in active_identities:
                raise IntegrityViolation(
                    "duplicate active relationship identity"
                )
            active_identities.add(identity)

        prerequisites_by_decision: dict[str, list[PrerequisiteAssessment]] = {}
        for relationship in relationships:
            if (
                relationship["status"] != "ACTIVE"
                or relationship["relation_type"] != RelationshipType.REQUIRES.value
            ):
                continue
            source_id = relationship["source_item_id"]
            target_id = relationship["target_item_id"]
            source_type, _source_status = items[source_id]
            if source_type != ItemType.DECISION.value:
                continue
            _target_type, target_status = items[target_id]
            finding = (
                None
                if target_status == ItemStatus.ACTIVE
                else "DECISION_HAS_NON_ACTIVE_PREREQUISITE"
            )
            prerequisites_by_decision.setdefault(source_id, []).append(
                PrerequisiteAssessment(
                    relationship_id=relationship["relationship_id"],
                    prerequisite_item_id=target_id,
                    prerequisite_status=target_status,
                    finding=finding,
                )
            )

        decision_results: list[DecisionDependencyValidity] = []
        for decision_id in sorted(items):
            item_type, decision_status = items[decision_id]
            if item_type != ItemType.DECISION.value:
                continue
            prerequisites = tuple(
                sorted(
                    prerequisites_by_decision.get(decision_id, ()),
                    key=lambda assessment: (
                        assessment.prerequisite_item_id,
                        assessment.relationship_id,
                    ),
                )
            )
            if not prerequisites:
                state = DecisionDependencyState.NO_ACTIVE_PREREQUISITES
            elif all(
                assessment.prerequisite_status == ItemStatus.ACTIVE
                for assessment in prerequisites
            ):
                state = DecisionDependencyState.ALL_PREREQUISITES_ACTIVE
            else:
                state = DecisionDependencyState.HAS_NON_ACTIVE_PREREQUISITE
            decision_results.append(
                DecisionDependencyValidity(
                    decision_item_id=decision_id,
                    decision_status=decision_status,
                    state=state,
                    prerequisites=prerequisites,
                )
            )
        return DependencyValidityReport(
            task_id=task_id,
            relation_type=RelationshipType.REQUIRES,
            evaluated_at_sequence=evaluated_at_sequence,
            decisions=tuple(decision_results),
        )

    def analyze_historical_context(self, *, context: HistoricalContextObject, item_id: str, analysis: str, max_depth: int | None = None, max_nodes: int | None = None):
        if not isinstance(context, HistoricalContextObject):
            raise ValidationError("context must be a HistoricalContextObject")
        if analysis not in ("direct_dependencies", "transitive_dependencies", "direct_impact", "transitive_impact"):
            raise ValidationError("invalid analysis")
        if analysis in ("direct_dependencies", "direct_impact") and (max_depth is not None or max_nodes is not None):
            raise ValidationError("max_depth and max_nodes are not supported for direct analyses")
        _validate_analysis_limits(max_depth, max_nodes)
        if not isinstance(context.task, ContextTask):
            raise IntegrityViolation("historical context task is invalid")
        task_data = context.task.data
        if not isinstance(task_data, dict) or not _analysis_text(task_data.get("task_id")):
            raise IntegrityViolation("historical context task data is invalid")
        context_task_id = task_data["task_id"]
        if not isinstance(context.snapshot, ContextSnapshot):
            raise IntegrityViolation("historical context snapshot is invalid")
        item_entries = context.snapshot.items
        relationship_entries = context.snapshot.relationships
        if not isinstance(item_entries, tuple) or not isinstance(relationship_entries, tuple):
            raise IntegrityViolation("historical context snapshot is invalid")
        item_ids: set[str] = set()
        for entry in item_entries:
            if not isinstance(entry, ContextItem):
                raise IntegrityViolation("historical context item is invalid")
            data = entry.data
            if not isinstance(data, dict) or not _analysis_text(data.get("item_id")):
                raise IntegrityViolation("historical context item is invalid")
            item_ids.add(data["item_id"])
        if item_id not in item_ids:
            raise ItemNotFound(item_id)
        relationships = []
        for entry in relationship_entries:
            if not isinstance(entry, ContextRelationship):
                raise IntegrityViolation("historical context relationship is invalid")
            data = entry.data
            if not isinstance(data, dict):
                raise IntegrityViolation("historical context relationship is invalid")
            relationships.append(data)
        _validate_analysis_relationships(context_task_id, item_ids, relationships)
        if analysis == "direct_impact":
            candidates = []
            for relationship in relationships:
                if relationship["status"] != "ACTIVE":
                    continue
                candidate = _impact_candidate(item_id, relationship)
                if candidate is not None:
                    candidates.append(candidate)
            return sorted(candidates, key=lambda value: (value["affected_item_id"], value["relationship_id"]))
        graph_analysis = "impact" if analysis == "transitive_impact" else "dependencies"
        effective_depth = 1 if analysis == "direct_dependencies" else max_depth
        return _run_analysis(item_id, relationships, graph_analysis, max_depth=effective_depth, max_nodes=max_nodes)

    def reconstruct_context(self, *, task_id: str, include_events: bool = False, event_after_sequence: int = 0, event_limit: int | None = None) -> ContextObject:
        if type(include_events) is not bool:
            raise ValidationError("include_events must be a boolean")
        if type(event_after_sequence) is not int or event_after_sequence < 0:
            raise ValidationError("invalid event_after_sequence")
        if event_limit is not None and (type(event_limit) is not int or event_limit < 1):
            raise ValidationError("invalid event_limit")
        try:
            with self.store._read_transaction() as conn:
                task_row = self._task(conn, task_id)
                task = dict(task_row)
                watermark = task["last_event_seq"]
                self._validate_context_projection(task, current := self._snapshot(conn, task_id, task_row), watermark)
                cursor_event = conn.execute("SELECT 1 FROM events WHERE task_id = ? AND event_seq = ? LIMIT 1", (task_id, watermark)).fetchone()
                if cursor_event is None:
                    raise IntegrityViolation("task watermark has no corresponding event")
                future_event = conn.execute("SELECT 1 FROM events WHERE task_id = ? AND event_seq > ? LIMIT 1", (task_id, watermark)).fetchone()
                if future_event is not None:
                    raise IntegrityViolation("task watermark disagrees with event history")
                provenance = ContextProvenance("projection", task_id)
                context_task = ContextTask(task, provenance)
                context_snapshot = ContextSnapshot(
                    watermark,
                    tuple(ContextItem(value, provenance) for value in current.items),
                    tuple(ContextEvidence(value, provenance) for value in current.evidence),
                    tuple(ContextItemEvidence(value, provenance) for value in current.item_evidence),
                    tuple(ContextRelationship(value, provenance) for value in current.relationships),
                )
                events: tuple[ContextEvent, ...] = ()
                included = include_events
                complete = False
                first_event_seq = last_event_seq = None
                if include_events:
                    query = "SELECT * FROM events WHERE task_id = ? AND event_seq > ? AND event_seq <= ? ORDER BY event_seq"
                    params: list[Any] = [task_id, event_after_sequence, watermark]
                    if event_limit is not None:
                        query += " LIMIT ?"
                        params.append(event_limit + 1)
                    rows = conn.execute(query, params).fetchall()
                    has_more = event_limit is not None and len(rows) > event_limit
                    if has_more:
                        rows = rows[:event_limit]
                    complete = not has_more
                    converted = []
                    for row in rows:
                        payload = _loads(row["payload_json"])
                        if not isinstance(payload, dict):
                            raise IntegrityViolation("event payload must be a JSON object")
                        self._validate_event_contract(row, payload, task_id, row["event_seq"])
                        converted.append(ContextEvent(dict(row), ContextProvenance("event_log", task_id, row["event_seq"], row["event_id"])))
                    events = tuple(converted)
                    if events:
                        first_event_seq = events[0].data["event_seq"]
                        last_event_seq = events[-1].data["event_seq"]
                history = ContextHistory(included, complete, event_after_sequence, first_event_seq, last_event_seq, events)
                return ContextObject(1, context_task, context_snapshot, history)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise IntegrityViolation("context data is structurally invalid") from exc

    @staticmethod
    def _validate_context_projection(task: dict[str, Any], snapshot: Snapshot, watermark: Any) -> None:
        task_id = task.get("task_id")
        required = {"task_id", "title", "status", "created_at", "updated_at", "last_event_seq"}
        if set(task) != required:
            raise IntegrityViolation("task projection fields are invalid")
        if (type(task_id) is not str or not task_id.strip()
                or type(task["title"]) is not str or not task["title"].strip()
                or task["status"] != "ACTIVE"
                or type(task["created_at"]) is not str or not task["created_at"].strip()
                or type(task["updated_at"]) is not str or not task["updated_at"].strip()
                or type(watermark) is not int or watermark < 0):
            raise IntegrityViolation("task projection is invalid")
        if any(value.get("task_id") != task_id for value in snapshot.items + snapshot.evidence):
            raise IntegrityViolation("projection contains a cross-task item or evidence")
        item_ids = {value["item_id"] for value in snapshot.items}
        evidence_ids = {value["evidence_id"] for value in snapshot.evidence}
        for link in snapshot.item_evidence:
            if link.get("item_id") not in item_ids or link.get("evidence_id") not in evidence_ids:
                raise IntegrityViolation("item-evidence link references a missing object")
            if link.get("item_task_id") != task_id or link.get("evidence_task_id") != task_id:
                raise IntegrityViolation("item-evidence link crosses task boundaries")
        for relationship in snapshot.relationships:
            if relationship.get("task_id") != task_id or relationship.get("source_item_task_id") != task_id or relationship.get("target_item_task_id") != task_id:
                raise IntegrityViolation("relationship crosses task boundaries")
            if relationship.get("source_item_id") not in item_ids or relationship.get("target_item_id") not in item_ids:
                raise IntegrityViolation("relationship references a missing item")

    def get_item(self, item_id: str) -> dict[str, Any]:
        with self.store._read_transaction() as conn:
            row = conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
            if row is None:
                raise ItemNotFound(item_id)
            result = self._item(row)
            result["evidence"] = [dict(r) for r in conn.execute("SELECT * FROM item_evidence WHERE item_id = ? ORDER BY evidence_id, relation", (item_id,))]
            return result

    def list_items(self, *, task_id: str, statuses: Iterable[str] | None = None, item_type: str | None = None) -> list[dict[str, Any]]:
        with self.store._read_transaction() as conn:
            self._task(conn, task_id)
            clauses = ["task_id = ?"]
            params: list[Any] = [task_id]
            if statuses is not None:
                values = [str(x) for x in statuses]
                if not values or any(x not in {s.value for s in ItemStatus} for x in values):
                    raise ValidationError("invalid status filter")
                clauses.append("status IN (" + ",".join("?" for _ in values) + ")")
                params.extend(values)
            if item_type is not None:
                try:
                    item_type = ItemType(item_type).value
                except ValueError as exc:
                    raise ValidationError("invalid item_type filter") from exc
                clauses.append("item_type = ?")
                params.append(item_type)
            rows = conn.execute(f"SELECT * FROM items WHERE {' AND '.join(clauses)} ORDER BY item_id", params)
            return [self._item(row) for row in rows]

    def propose_transition(self, *, item_id: str, target_status: str, reason: str, evidence_refs: Iterable[str] = ()) -> TransitionProposal:
        with self.store._read_transaction() as conn:
            row = conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
            if row is None:
                raise ItemNotFound(item_id)
            refs = tuple(evidence_refs)
            self._validate_transition(row, target_status, reason, refs)
            self._validate_refs(conn, row["task_id"], refs)
            return TransitionProposal(item_id, row["version"], row["status"], target_status, reason.strip(), refs)

    def apply_transition(self, *, idempotency_key: str, item_id: str, expected_version: int, target_status: str, reason: str, evidence_refs: Iterable[str] = ()) -> dict[str, Any]:
        self._require_key(idempotency_key)
        request = self._core_request_apply_transition(item_id=item_id, expected_version=expected_version, target_status=target_status, reason=reason, evidence_refs=evidence_refs)
        refs = request["evidence_refs"]
        with self.store.transaction() as conn:
            old = self._idempotent(conn, "apply_transition", idempotency_key, request)
            if old is not None:
                return old
            row = conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone()
            if row is None:
                raise ItemNotFound(item_id)
            if row["version"] != expected_version:
                raise VersionConflict(f"expected {expected_version}, actual {row['version']}")
            self._validate_transition(row, target_status, reason, refs)
            self._validate_refs(conn, row["task_id"], refs)
            task = self._task(conn, row["task_id"])
            now = iso_now(self.clock)
            new_version = row["version"] + 1
            seq, task_projection = self._advance_task(conn, task, now)
            updated = conn.execute("UPDATE items SET status = ?, updated_at = ?, version = ? WHERE item_id = ? AND version = ?", (target_status, now, new_version, item_id, expected_version))
            if updated.rowcount != 1:
                raise VersionConflict("item version changed during transition")
            item = self._item(conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,)).fetchone())
            payload = {"schema_version": 1, "item": item, "previous_status": row["status"], "previous_version": row["version"], "reason": reason.strip(), "evidence_refs": list(refs), "task": task_projection}
            self._insert_event(conn, task["task_id"], seq, "ITEM", item_id, "ITEM_TRANSITIONED", reason.strip(), payload, now, row["status"], target_status, row["version"], new_version, refs)
            return self._save(conn, "apply_transition", idempotency_key, request, item, seq)

    def idempotent_replay(self, *, operation: str, idempotency_key: str, request: Mapping[str, Any]) -> ReplayRecord | None:
        """Read-only Idempotenz-Probe (Implementierungsschritt 2).

        Sucht den Idempotenz-Record zu ``(operation, idempotency_key)`` in
        einer consistenten Read-Transaktion und vergleicht den Request-Hash
        mit ``_request_hash(request)`` — derselben Identität wie
        ``_idempotent``/``_save``. ``request`` ist das fertige
        Builder-Output-Dict; die Probe normalisiert nicht erneut.

        Rückgabe: ``ReplayRecord`` bei vorhandenem Record mit identischem
        Request, ``None`` bei fehlendem Record, ``IdempotencyConflict`` bei
        abweichendem Request-Hash. Storage- und Integritätsfehler
        propagieren unverändert. Die Probe ist read-only und ersetzt nicht
        die atomare Idempotenzkontrolle in den Mutationsmethoden.
        """
        self._require_key(idempotency_key)
        with self.store._read_transaction() as conn:
            return self._idempotent_record(conn, operation, idempotency_key, request)

    # ------------------------------------------------------------------
    # Phase 8 — read-only Change-Validierung (Rev. 1.5, §3.3/D8-2)
    #
    # ``validate_change`` prüft einen Change-Request gegen einen
    # caller-beschafften, task-scoped ``Snapshot``. Es führt keinen
    # Storage-Zugriff aus, öffnet keine Transaktion, mutiert nichts,
    # erzeugt keine Events und reserviert keine Idempotenz. Referenzen,
    # die nicht im Snapshot der deklarierten Task vorhanden sind, werden
    # als ``*_NOT_FOUND`` klassifiziert (Rev. 1.5 F1/D8-16); die
    # ``CrossTaskReferenceError``-Unterscheidung bleibt der
    # atomaren Core-Schreiboperation vorbehalten.
    # ------------------------------------------------------------------

    def validate_change(self, *, task_id: str, operation: str, fields: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        """Read-only Validierung eines Change-Requests gegen einen Snapshot.

        Liefert bei Erfolg die validierten/normalisierten Felder als dict.
        Wirft bei Verstoß dieselben typisierten Fehler wie die
        corresponding Schreiboperation (mit der dokumentierten
        task-scoped ``*_NOT_FOUND``-Semantik). Kein Storage-Zugriff,
        keine Transaktion, keine Mutation, kein Event, keine
        Idempotenzreservierung.
        """
        if not isinstance(snapshot, Snapshot):
            raise ValidationError("snapshot must be a Snapshot")
        if not isinstance(snapshot.task, dict):
            raise ValidationError("snapshot task must be a mapping")
        if snapshot.task.get("task_id") != task_id:
            raise TaskNotFound(task_id)
        if operation == "ADD_ITEM":
            return self._validate_change_add_item(task_id, fields)
        if operation == "ADD_EVIDENCE":
            return self._validate_change_add_evidence(task_id, fields)
        if operation == "LINK_EVIDENCE":
            return self._validate_change_link_evidence(task_id, fields, snapshot)
        if operation == "CREATE_RELATIONSHIP":
            return self._validate_change_create_relationship(task_id, fields, snapshot)
        if operation == "CHANGE_RELATIONSHIP":
            return self._validate_change_change_relationship(task_id, fields, snapshot)
        if operation == "REVOKE_RELATIONSHIP":
            return self._validate_change_revoke_relationship(task_id, fields, snapshot)
        if operation == "TRANSITION_ITEM":
            return self._validate_change_transition_item(task_id, fields, snapshot)
        raise ValidationError(f"unsupported change operation: {operation}")

    @staticmethod
    def _require_change_fields(fields: Any, required: tuple[str, ...], optional: tuple[str, ...] = ()) -> None:
        if not isinstance(fields, Mapping):
            raise ValidationError("fields must be a mapping")
        if any(not isinstance(key, str) for key in fields):
            raise ValidationError("field names must be strings")
        missing = [name for name in required if name not in fields]
        if missing:
            raise ValidationError(f"missing required fields: {', '.join(missing)}")
        extra = sorted(set(fields) - set(required) - set(optional))
        if extra:
            raise ValidationError(f"unknown fields: {', '.join(extra)}")

    def _validate_change_add_item(self, task_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        self._require_change_fields(fields, ("task_id", "item_type", "content"), ("metadata",))
        if fields["task_id"] != task_id:
            raise ValidationError("fields.task_id must equal task_id")
        content = self._text(fields["content"], "content")
        item_type = self._item_type(fields["item_type"])
        metadata = self._json_object(fields.get("metadata"))
        return {"task_id": task_id, "item_type": item_type, "content": content, "metadata": metadata}

    def _validate_change_add_evidence(self, task_id: str, fields: Mapping[str, Any]) -> dict[str, Any]:
        self._require_change_fields(
            fields, ("task_id", "kind", "content"), ("locator", "provenance", "metadata")
        )
        if fields["task_id"] != task_id:
            raise ValidationError("fields.task_id must equal task_id")
        kind = self._text(fields["kind"], "kind")
        content = self._text(fields["content"], "content")
        provenance = self._json_object(fields.get("provenance"))
        metadata = self._json_object(fields.get("metadata"))
        locator = self._evidence_locator(fields.get("locator"))
        return {
            "task_id": task_id,
            "kind": kind,
            "content": content,
            "locator": locator,
            "provenance": provenance,
            "metadata": metadata,
        }

    def _validate_change_link_evidence(self, task_id: str, fields: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        self._require_change_fields(fields, ("item_id", "evidence_id", "relation"), ("created_by",))
        # Unhashable Relationen (z. B. Listen) wirft der Core-Satztest als
        # TypeError; der Validierungspfad bildet sie wie O-5 als
        # ValidationError ab. Hashbare Werte behalten exakte Core-Semantik.
        try:
            relation = self._evidence_relation(fields["relation"])
        except TypeError as exc:
            raise ValidationError(f"invalid relation: {fields['relation']}") from exc
        item = self._snapshot_entity(snapshot.items, "item_id", fields["item_id"], task_id)
        if item is None:
            raise ItemNotFound(fields["item_id"])
        evidence = self._snapshot_entity(snapshot.evidence, "evidence_id", fields["evidence_id"], task_id)
        if evidence is None:
            raise EvidenceNotFound(fields["evidence_id"])
        for link in snapshot.item_evidence:
            if (link.get("item_id") == fields["item_id"]
                    and link.get("evidence_id") == fields["evidence_id"]
                    and link.get("relation") == relation):
                raise DuplicateRelation("evidence relation already exists")
        return {
            "item_id": fields["item_id"],
            "evidence_id": fields["evidence_id"],
            "relation": relation,
            "created_by": fields.get("created_by"),
        }

    def _validate_change_create_relationship(self, task_id: str, fields: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        self._require_change_fields(
            fields, ("source_item_id", "target_item_id", "relation_type", "reason", "actor")
        )
        reason = self._relationship_text(fields["reason"], "reason", 2000)
        actor = self._relationship_text(fields["actor"], "actor", 128)
        relation_type = self._relationship_type(fields["relation_type"])
        source = self._snapshot_entity(snapshot.items, "item_id", fields["source_item_id"], task_id)
        if source is None:
            raise ItemNotFound(fields["source_item_id"])
        target = self._snapshot_entity(snapshot.items, "item_id", fields["target_item_id"], task_id)
        if target is None:
            raise ItemNotFound(fields["target_item_id"])
        source_id, target_id = self._canonical_endpoints(
            fields["source_item_id"], fields["target_item_id"], relation_type
        )
        if self._snapshot_active_relationship(
            snapshot, task_id, source_id, target_id, relation_type
        ) is not None:
            raise DuplicateRelationship("relationship already exists")
        return {
            "source_item_id": source_id,
            "target_item_id": target_id,
            "relation_type": relation_type,
            "reason": reason,
            "actor": actor,
        }

    def _validate_change_change_relationship(self, task_id: str, fields: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        self._require_change_fields(
            fields, ("relationship_id", "expected_version", "relation_type", "reason", "actor")
        )
        reason = self._relationship_text(fields["reason"], "reason", 2000)
        actor = self._relationship_text(fields["actor"], "actor", 128)
        relation_type = self._relationship_type(fields["relation_type"])
        relationship = self._snapshot_entity(
            snapshot.relationships, "relationship_id", fields["relationship_id"], task_id
        )
        if relationship is None:
            raise RelationshipNotFound(fields["relationship_id"])
        if relationship["status"] != "ACTIVE":
            raise ValidationError("cannot change a revoked relationship")
        if relationship["relationship_version"] != fields["expected_version"]:
            raise VersionConflict(
                f"expected {fields['expected_version']}, actual {relationship['relationship_version']}"
            )
        if self._relationship_class(relationship["relation_type"]) != self._relationship_class(relation_type):
            raise InvalidRelationshipChange("cannot change relationship direction class")
        if self._snapshot_active_relationship(
            snapshot, task_id, relationship["source_item_id"], relationship["target_item_id"],
            relation_type, exclude_relationship_id=relationship["relationship_id"],
        ) is not None:
            raise DuplicateRelationship("relationship already exists")
        return {
            "relationship_id": fields["relationship_id"],
            "expected_version": fields["expected_version"],
            "relation_type": relation_type,
            "reason": reason,
            "actor": actor,
        }

    def _validate_change_revoke_relationship(self, task_id: str, fields: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        self._require_change_fields(
            fields, ("relationship_id", "expected_version", "reason", "actor")
        )
        reason = self._relationship_text(fields["reason"], "reason", 2000)
        actor = self._relationship_text(fields["actor"], "actor", 128)
        relationship = self._snapshot_entity(
            snapshot.relationships, "relationship_id", fields["relationship_id"], task_id
        )
        if relationship is None:
            raise RelationshipNotFound(fields["relationship_id"])
        if relationship["relationship_version"] != fields["expected_version"]:
            raise VersionConflict(
                f"expected {fields['expected_version']}, actual {relationship['relationship_version']}"
            )
        if relationship["status"] != "ACTIVE":
            raise ValidationError("relationship is already revoked")
        return {
            "relationship_id": fields["relationship_id"],
            "expected_version": fields["expected_version"],
            "reason": reason,
            "actor": actor,
        }

    @staticmethod
    def _snapshot_active_relationship(
        snapshot: Snapshot,
        task_id: str,
        source_item_id: str,
        target_item_id: str,
        relation_type: str,
        exclude_relationship_id: str | None = None,
    ) -> dict[str, Any] | None:
        for relationship in snapshot.relationships:
            if (
                relationship.get("task_id") == task_id
                and relationship.get("status") == "ACTIVE"
                and relationship.get("source_item_id") == source_item_id
                and relationship.get("target_item_id") == target_item_id
                and relationship.get("relation_type") == relation_type
                and relationship.get("relationship_id") != exclude_relationship_id
            ):
                return relationship
        return None

    def _validate_change_transition_item(self, task_id: str, fields: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        self._require_change_fields(
            fields, ("item_id", "expected_version", "target_status", "reason"), ("evidence_refs",)
        )
        refs = self._change_evidence_refs(fields.get("evidence_refs", ()))
        item = self._snapshot_entity(snapshot.items, "item_id", fields["item_id"], task_id)
        if item is None:
            raise ItemNotFound(fields["item_id"])
        if item["version"] != fields["expected_version"]:
            raise VersionConflict(f"expected {fields['expected_version']}, actual {item['version']}")
        self._validate_transition(item, fields["target_status"], fields["reason"], refs)
        self._validate_snapshot_evidence_refs(snapshot, task_id, refs)
        return {
            "item_id": fields["item_id"],
            "expected_version": fields["expected_version"],
            "target_status": fields["target_status"],
            "reason": fields["reason"],
            "evidence_refs": refs,
        }

    @staticmethod
    def _snapshot_entity(rows: Iterable[dict[str, Any]], key: str, entity_id: Any, task_id: str) -> dict[str, Any] | None:
        for row in rows:
            if row.get(key) == entity_id and row.get("task_id") == task_id:
                return row
        return None

    @staticmethod
    def _change_evidence_refs(value: Any) -> tuple[Any, ...]:
        # O-5 (Phase 8, Klärungsrunde): nicht-iterable Eingaben werden mit
        # ValidationError abgelehnt — abweichend vom rohen TypeError des
        # direkten Core-Aufrufs, dokumentiert und nur auf dem neuen
        # Validierungspfad. Duplikat-/Hashable-Prüfung erfolgt bewusst
        # erst in ``_validate_snapshot_evidence_refs`` (nach
        # ``_validate_transition``), um die Fehlerreihenfolge des
        # Core-Schreibpfads abzubilden.
        if value is None:
            raise ValidationError("evidence_refs must be an iterable")
        try:
            return tuple(value)
        except TypeError as exc:
            raise ValidationError("evidence_refs must be an iterable") from exc

    @staticmethod
    def _validate_snapshot_evidence_refs(snapshot: Snapshot, task_id: str, refs: tuple[Any, ...]) -> None:
        try:
            duplicate = len(set(refs)) != len(refs)
        except TypeError as exc:
            raise ValidationError("evidence_refs must contain hashable values") from exc
        if duplicate:
            raise ValidationError("duplicate evidence references")
        evidence_ids = {
            row["evidence_id"] for row in snapshot.evidence if row.get("task_id") == task_id
        }
        for evidence_id in refs:
            if evidence_id not in evidence_ids:
                raise EvidenceNotFound(evidence_id)

    def get_events(self, *, task_id: str, item_id: str | None = None, after_sequence: int = 0, limit: int | None = None) -> list[dict[str, Any]]:
        with self.store._read_transaction() as conn:
            self._task(conn, task_id)
            if after_sequence < 0 or (limit is not None and limit < 1):
                raise ValidationError("invalid event range")
            query = "SELECT * FROM events WHERE task_id = ? AND event_seq > ?"
            params: list[Any] = [task_id, after_sequence]
            if item_id is not None:
                query += " AND (aggregate_id = ? OR (aggregate_type = 'RELATIONSHIP' AND (json_extract(payload_json, '$.relationship.source_item_id') = ? OR json_extract(payload_json, '$.relationship.target_item_id') = ?)))"
                params.extend((item_id, item_id, item_id))
            query += " ORDER BY event_seq"
            if limit is not None:
                query += " LIMIT ?"
                params.append(limit)
            return [dict(row) for row in conn.execute(query, params)]

    def get_snapshot(self, task_id: str) -> Snapshot:
        with self.store._read_transaction() as conn:
            return self._snapshot(conn, task_id)

    def get_fork_provenance(self, *, task_id: str) -> ForkProvenance | None:
        """Liest die Provenienzprojektion in einem Read-Snapshot; keine Integritätsprüfung."""
        with self.store._read_transaction() as conn:
            self._task(conn, task_id)
            row = conn.execute(
                "SELECT * FROM task_forks WHERE fork_task_id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            item_map: dict[str, str] = {}
            evidence_map: dict[str, str] = {}
            relationship_map: dict[str, str] = {}
            targets = {
                "ITEM": item_map,
                "EVIDENCE": evidence_map,
                "RELATIONSHIP": relationship_map,
            }
            for mapping in conn.execute(
                "SELECT entity_type, source_entity_id, fork_entity_id FROM fork_id_map "
                "WHERE fork_task_id = ? ORDER BY entity_type, source_entity_id",
                (task_id,),
            ):
                targets[mapping["entity_type"]][mapping["source_entity_id"]] = mapping["fork_entity_id"]
            link_map = tuple(
                ForkLinkMapping(
                    link["source_item_id"], link["source_evidence_id"], link["relation"],
                    link["fork_item_id"], link["fork_evidence_id"],
                )
                for link in conn.execute(
                    "SELECT * FROM fork_link_map WHERE fork_task_id = ? "
                    "ORDER BY source_item_id, source_evidence_id, relation",
                    (task_id,),
                )
            )
            return ForkProvenance(
                fork_task_id=row["fork_task_id"],
                source_task_id=row["source_task_id"],
                source_sequence=row["source_sequence"],
                forked_at=row["forked_at"],
                schema_version=row["schema_version"],
                item_id_map=item_map,
                evidence_id_map=evidence_map,
                relationship_id_map=relationship_map,
                link_map=link_map,
            )

    def verify_replay(self, task_id: str) -> ReplayResult:
        with self.store._read_transaction() as conn:
            return self._verify_replay(conn, task_id)

    def list_tasks(
        self,
        *,
        cursor_created_at: str | None = None,
        cursor_task_id: str | None = None,
        limit: int = 100,
    ) -> TaskListPage:
        """Read-only Keyset-Listing aller Tasks, sortiert nach
        ``(created_at, task_id)`` aufsteigend.

        Liest innerhalb einer einzelnen ``_read_transaction`` höchstens
        ``limit + 1`` Zeilen; die Sonde bestimmt nur ``has_more`` und wird
        nicht zurückgegeben. Der Cursor ist eine exklusive Untergrenze —
        Seitenüberlappungen sind ausgeschlossen, übersprungene Inserts
        unter Parallelbetrieb sind möglich (siehe
        docs/rsm-phase-10-list-tasks-spec.md §5).
        """
        if type(limit) is not int or limit < 1:
            raise ValidationError("limit must be an int >= 1")
        if (cursor_created_at is None) != (cursor_task_id is None):
            raise ValidationError(
                "cursor_created_at and cursor_task_id must be supplied together"
            )
        if cursor_created_at is not None and (
            type(cursor_created_at) is not str
            or not cursor_created_at
            or type(cursor_task_id) is not str
            or not cursor_task_id
        ):
            raise ValidationError("cursor values must be non-empty strings")
        query = (
            "SELECT task_id, title, status, created_at, updated_at, "
            "last_event_seq FROM tasks"
        )
        params: list[Any] = []
        if cursor_created_at is not None:
            query += (
                " WHERE (created_at > ? OR (created_at = ? AND task_id > ?))"
            )
            params.extend(
                (cursor_created_at, cursor_created_at, cursor_task_id)
            )
        query += " ORDER BY created_at, task_id LIMIT ?"
        params.append(limit + 1)
        with self.store._read_transaction() as conn:
            rows = conn.execute(query, params).fetchall()
        page = tuple(dict(row) for row in rows[:limit])
        return TaskListPage(page, len(rows) > limit)

    def analyze_conflicts(self, *, task_id: str, rules: Iterable[Any]) -> ConflictReport:
        if type(task_id) is not str or not task_id.strip():
            raise ValidationError("invalid task_id")
        registered = conflicts.prepare_rules(rules)
        try:
            with self.store._read_transaction() as conn:
                snapshot = self._snapshot(conn, task_id)
            canonical = conflicts.canonical_from_current(snapshot)
            conflicts.validate_conflict_snapshot(canonical)
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise IntegrityViolation("conflict snapshot data is structurally invalid") from exc
        return conflicts.run_conflict_analysis(
            canonical, registered, "projection", canonical.task["last_event_seq"]
        )

    def analyze_historical_conflicts(self, *, context: HistoricalContextObject, rules: Iterable[Any]) -> ConflictReport:
        if not isinstance(context, HistoricalContextObject):
            raise ValidationError("context must be a HistoricalContextObject")
        registered = conflicts.prepare_rules(rules)
        canonical, as_of_sequence = conflicts.canonical_from_historical(context)
        conflicts.validate_conflict_snapshot(canonical)
        return conflicts.run_conflict_analysis(
            canonical, registered, "event_log", as_of_sequence
        )

    def reconstruct_historical_context(self, *, task_id: str, as_of_sequence: int) -> HistoricalContextObject:
        with self.store._read_transaction() as conn:
            return self._reconstruct_historical_on_conn(conn, task_id, as_of_sequence)

    def _reconstruct_historical_on_conn(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        as_of_sequence: int | None,
        *,
        allow_current: bool = False,
    ) -> HistoricalContextObject:
        task_row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if task_row is None:
            raise TaskNotFound(task_id)
        watermark = task_row["last_event_seq"]
        if type(watermark) is not int or watermark < 1:
            raise IntegrityViolation("task watermark is invalid")
        if conn.execute("SELECT 1 FROM events WHERE task_id = ? AND event_seq = ? LIMIT 1", (task_id, watermark)).fetchone() is None:
            raise IntegrityViolation("task watermark has no corresponding event")
        if conn.execute("SELECT 1 FROM events WHERE task_id = ? AND event_seq > ? LIMIT 1", (task_id, watermark)).fetchone() is not None:
            raise IntegrityViolation("task watermark disagrees with event history")
        if as_of_sequence is None and allow_current:
            target_sequence = watermark
        else:
            if type(as_of_sequence) is not int or as_of_sequence < 1 or as_of_sequence > watermark:
                raise ValidationError("invalid as_of_sequence")
            target_sequence = as_of_sequence
        rows = conn.execute(
            "SELECT * FROM events WHERE task_id = ? AND event_seq <= ? ORDER BY event_seq",
            (task_id, target_sequence),
        ).fetchall()
        rebuilt, provenance = self._replay_prefix(rows, task_id, target_sequence)
        task = dict(rebuilt["task"])
        task["last_event_seq"] = target_sequence
        task_context = ContextTask(task, provenance["task"])
        snapshot = ContextSnapshot(
            target_sequence,
            tuple(ContextItem(value, provenance["items"][key]) for key, value in sorted(rebuilt["items"].items())),
            tuple(ContextEvidence(value, provenance["evidence"][key]) for key, value in sorted(rebuilt["evidence"].items())),
            tuple(ContextItemEvidence(value, provenance["item_evidence"][key]) for key, value in sorted(rebuilt["item_evidence"].items(), key=lambda entry: entry[0])),
            tuple(ContextRelationship(value, provenance["relationships"][key]) for key, value in sorted(rebuilt["relationships"].items())),
        )
        return HistoricalContextObject(1, target_sequence, watermark, task_context, snapshot)

    def _snapshot(self, conn: sqlite3.Connection, task_id: str, task_row: sqlite3.Row | None = None) -> Snapshot:
        task = dict(task_row if task_row is not None else self._task(conn, task_id))
        items = tuple(self._item(row) for row in conn.execute("SELECT * FROM items WHERE task_id = ? ORDER BY item_id", (task_id,)))
        evidence = tuple(self._evidence(row) for row in conn.execute("SELECT * FROM evidence WHERE task_id = ? ORDER BY evidence_id", (task_id,)))
        links = tuple(dict(row) for row in conn.execute("SELECT * FROM item_evidence WHERE item_task_id = ? ORDER BY item_id, evidence_id, relation", (task_id,)))
        relationships = tuple(self._relationship(row) for row in conn.execute("SELECT * FROM relationships WHERE task_id = ? ORDER BY relationship_id", (task_id,)))
        return Snapshot(task, items, evidence, links, relationships)

    def _verify_replay(self, conn: sqlite3.Connection, task_id: str) -> ReplayResult:
        actual = self._snapshot(conn, task_id)
        rows = conn.execute("SELECT * FROM events WHERE task_id = ? ORDER BY event_seq", (task_id,)).fetchall()
        rebuilt = {"task": None, "items": {}, "evidence": {}, "item_evidence": {}, "relationships": {}}
        active_relationships: set[tuple[str, str, str, str]] = set()
        rebuilt, _ = self._replay_prefix(rows, task_id, len(rows), rebuilt=rebuilt, active_relationships=active_relationships)
        if not rows or rows[0]["event_seq"] != 1 or rows[0]["event_type"] != "TASK_CREATED":
            raise IntegrityViolation("TASK_CREATED must be the initial task event")
        if sum(row["event_type"] == "TASK_CREATED" for row in rows) != 1:
            raise IntegrityViolation("task history must contain exactly one TASK_CREATED event")
        if _json(actual.task) != _json(rebuilt["task"]):
            raise IntegrityViolation("task projection differs from replay")
        if _json(list(actual.items)) != _json(sorted(rebuilt["items"].values(), key=lambda x: x["item_id"])):
            raise IntegrityViolation("item projection differs from replay")
        if _json(list(actual.evidence)) != _json(sorted(rebuilt["evidence"].values(), key=lambda x: x["evidence_id"])):
            raise IntegrityViolation("evidence projection differs from replay")
        if _json(list(actual.item_evidence)) != _json(sorted(rebuilt["item_evidence"].values(), key=self._link_key)):
            raise IntegrityViolation("item_evidence projection differs from replay")
        if _json(list(actual.relationships)) != _json(sorted(rebuilt["relationships"].values(), key=lambda x: x["relationship_id"])):
            raise IntegrityViolation("relationship projection differs from replay")
        self._verify_fork_projection(conn, task_id, rebuilt)
        return ReplayResult(task_id, len(rows), True)

    def _verify_fork_projection(self, conn: sqlite3.Connection, task_id: str, rebuilt: dict[str, Any]) -> None:
        expected_fork = rebuilt["fork"]
        fork_row = conn.execute(
            "SELECT * FROM task_forks WHERE fork_task_id = ?", (task_id,)
        ).fetchone()
        actual_fork = dict(fork_row) if fork_row is not None else None
        if expected_fork is None:
            if actual_fork is not None:
                raise IntegrityViolation("fork provenance projection exists for a non-fork task")
        elif actual_fork is None or _json(actual_fork) != _json(expected_fork):
            raise IntegrityViolation("fork provenance projection differs from replay")
        actual_id_map = sorted(
            (row["entity_type"], row["source_entity_id"], row["fork_entity_id"])
            for row in conn.execute(
                "SELECT entity_type, source_entity_id, fork_entity_id FROM fork_id_map "
                "WHERE fork_task_id = ?", (task_id,)
            )
        )
        expected_id_map = sorted(
            (entity_type, source_id, fork_id)
            for (entity_type, source_id), fork_id in rebuilt["id_map"].items()
        )
        if actual_id_map != expected_id_map:
            raise IntegrityViolation("fork id map projection differs from replay")
        actual_link_map = sorted(
            (
                row["source_item_id"], row["source_evidence_id"], row["relation"],
                row["fork_item_id"], row["fork_evidence_id"],
            )
            for row in conn.execute(
                "SELECT source_item_id, source_evidence_id, relation, fork_item_id, "
                "fork_evidence_id FROM fork_link_map WHERE fork_task_id = ?",
                (task_id,),
            )
        )
        expected_link_map = sorted(
            (source_item, source_evidence, relation, fork_item, fork_evidence)
            for (source_item, source_evidence, relation), (fork_item, fork_evidence)
            in rebuilt["link_map"].items()
        )
        if actual_link_map != expected_link_map:
            raise IntegrityViolation("fork link map projection differs from replay")

    def _replay_prefix(self, rows: list[sqlite3.Row], task_id: str, target: int, *, rebuilt: dict[str, Any] | None = None, active_relationships: set[tuple[str, str, str, str]] | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
        rebuilt = rebuilt or {"task": None, "items": {}, "evidence": {}, "item_evidence": {}, "relationships": {}}
        rebuilt.setdefault("fork", None)
        rebuilt.setdefault("id_map", {})
        rebuilt.setdefault("id_map_reverse", set())
        rebuilt.setdefault("link_map", {})
        rebuilt.setdefault("link_map_reverse", set())
        rebuilt.setdefault("fork_group", 0)
        rebuilt.setdefault("fork_group_key", None)
        active_relationships = active_relationships or set()
        provenance = {"task": None, "items": {}, "evidence": {}, "item_evidence": {}, "relationships": {}}
        if len(rows) != target:
            raise IntegrityViolation("event sequence is not contiguous")
        for expected, row in enumerate(rows, 1):
            if row["event_seq"] != expected:
                raise IntegrityViolation("event sequence is not contiguous")
            payload = _loads(row["payload_json"])
            if not isinstance(payload, dict):
                raise IntegrityViolation("event payload must be a JSON object")
            self._validate_event_contract(row, payload, task_id, expected)
            event_type = row["event_type"]
            event_id = row["event_id"]
            if rebuilt["fork"] is not None and event_type not in _FORK_REF_EVENT_TYPES and event_type != "TASK_FORK_RECORDED":
                rebuilt["fork_group"] = 5
            if event_type in _FORK_REF_EVENT_TYPES:
                self._validate_fork_event_order(rebuilt, payload, event_type)
            if event_type == "TASK_CREATED":
                if rebuilt["task"] is not None:
                    raise IntegrityViolation("task history contains multiple TASK_CREATED events")
                rebuilt["task"] = payload["task"]
                provenance["task"] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "TASK_FORK_RECORDED":
                if rebuilt["fork"] is not None:
                    raise IntegrityViolation("task history contains multiple TASK_FORK_RECORDED events")
                if expected != 2:
                    raise IntegrityViolation("TASK_FORK_RECORDED must be the second task event")
                fork = payload["fork"]
                rebuilt["fork"] = {
                    "fork_task_id": fork["task_id"],
                    "source_task_id": fork["source_task_id"],
                    "source_sequence": fork["source_sequence"],
                    "forked_at": fork["forked_at"],
                    "schema_version": fork["schema_version"],
                }
                rebuilt["fork_group"] = 0
                rebuilt["fork_group_key"] = None
            elif event_type == "ITEM_CREATED" or event_type == "ITEM_TRANSITIONED":
                item = payload["item"]
                item_id = item["item_id"]
                if event_type == "ITEM_CREATED":
                    if item_id in rebuilt["items"]:
                        raise IntegrityViolation("item was created twice")
                else:
                    previous = rebuilt["items"].get(item_id)
                    if (previous is None or row["previous_status"] != previous["status"]
                            or row["previous_version"] != previous["version"]
                            or row["new_version"] != previous["version"] + 1
                            or item["version"] != previous["version"] + 1):
                        raise IntegrityViolation("item transition has no matching prior state")
                rebuilt["items"][item_id] = item
                provenance["items"][item_id] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "ITEM_FORKED":
                self._check_fork_event_reference(rebuilt, payload, event_type)
                item = payload["item"]
                item_id = item["item_id"]
                if item_id in rebuilt["items"]:
                    raise IntegrityViolation("item was created twice")
                source_id = payload["fork_ref"]["source_entity_id"]
                self._register_fork_id(rebuilt, "ITEM", source_id, item_id)
                rebuilt["items"][item_id] = item
                provenance["items"][item_id] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "EVIDENCE_CREATED" or event_type == "EVIDENCE_FORKED":
                evidence = payload["evidence"]
                evidence_id = evidence["evidence_id"]
                if evidence_id in rebuilt["evidence"]:
                    raise IntegrityViolation("evidence was created twice")
                if event_type == "EVIDENCE_FORKED":
                    self._check_fork_event_reference(rebuilt, payload, event_type)
                    self._register_fork_id(
                        rebuilt, "EVIDENCE", payload["fork_ref"]["source_entity_id"], evidence_id
                    )
                rebuilt["evidence"][evidence_id] = evidence
                provenance["evidence"][evidence_id] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "ITEM_EVIDENCE_LINKED":
                link = payload["item_evidence"]
                if link["item_id"] not in rebuilt["items"] or link["evidence_id"] not in rebuilt["evidence"]:
                    raise IntegrityViolation("item-evidence link references a future or missing aggregate")
                key = self._link_key(link)
                if key in rebuilt["item_evidence"]:
                    raise IntegrityViolation("item-evidence link was created twice")
                rebuilt["item_evidence"][key] = link
                provenance["item_evidence"][key] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "ITEM_EVIDENCE_FORKED":
                self._check_fork_event_reference(rebuilt, payload, event_type)
                link = payload["item_evidence"]
                ref = payload["fork_ref"]
                if link["item_id"] not in rebuilt["items"] or link["evidence_id"] not in rebuilt["evidence"]:
                    raise IntegrityViolation("item-evidence link references a future or missing aggregate")
                key = self._link_key(link)
                if key in rebuilt["item_evidence"]:
                    raise IntegrityViolation("item-evidence link was created twice")
                mapped_item = rebuilt["id_map"].get(("ITEM", ref["source_item_id"]))
                mapped_evidence = rebuilt["id_map"].get(("EVIDENCE", ref["source_evidence_id"]))
                if mapped_item is None or mapped_evidence is None:
                    raise IntegrityViolation("forked item-evidence link has no source mapping")
                if (mapped_item != link["item_id"] or mapped_evidence != link["evidence_id"]
                        or ref["fork_item_id"] != link["item_id"]
                        or ref["fork_evidence_id"] != link["evidence_id"]):
                    raise IntegrityViolation("forked item-evidence link mapping disagrees with entity")
                source_key = (ref["source_item_id"], ref["source_evidence_id"], ref["relation"])
                fork_key = (link["item_id"], link["evidence_id"], link["relation"])
                if source_key in rebuilt["link_map"] or fork_key in rebuilt["link_map_reverse"]:
                    raise IntegrityViolation("forked item-evidence link identity is duplicated")
                rebuilt["link_map"][source_key] = (link["item_id"], link["evidence_id"])
                rebuilt["link_map_reverse"].add(fork_key)
                rebuilt["item_evidence"][key] = link
                provenance["item_evidence"][key] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "RELATIONSHIP_CREATED":
                relationship = payload["relationship"]
                if relationship["relationship_id"] in rebuilt["relationships"]:
                    raise IntegrityViolation("relationship was created twice")
                self._apply_relationship_created(rebuilt, active_relationships, relationship)
                rebuilt["relationships"][relationship["relationship_id"]] = relationship
                provenance["relationships"][relationship["relationship_id"]] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type == "RELATIONSHIP_FORKED":
                self._check_fork_event_reference(rebuilt, payload, event_type)
                relationship = payload["relationship"]
                if relationship["relationship_id"] in rebuilt["relationships"]:
                    raise IntegrityViolation("relationship was created twice")
                self._apply_relationship_forked(rebuilt, active_relationships, relationship)
                self._register_fork_id(
                    rebuilt, "RELATIONSHIP", payload["fork_ref"]["source_entity_id"],
                    relationship["relationship_id"],
                )
                rebuilt["relationships"][relationship["relationship_id"]] = relationship
                provenance["relationships"][relationship["relationship_id"]] = ContextProvenance("event_log", task_id, expected, event_id)
            elif event_type in {"RELATIONSHIP_CHANGED", "RELATIONSHIP_REVOKED"}:
                relationship = payload["relationship"]
                previous = rebuilt["relationships"].get(relationship["relationship_id"])
                if previous is None:
                    raise IntegrityViolation("relationship lifecycle event has no prior relationship")
                if row["previous_status"] != previous["status"] or row["previous_version"] != previous["relationship_version"]:
                    raise IntegrityViolation("relationship lifecycle previous state disagrees with replay")
                if event_type == "RELATIONSHIP_CHANGED":
                    self._apply_relationship_changed(active_relationships, previous, relationship)
                else:
                    self._apply_relationship_revoked(active_relationships, previous, relationship)
                rebuilt["relationships"][relationship["relationship_id"]] = relationship
                provenance["relationships"][relationship["relationship_id"]] = ContextProvenance("event_log", task_id, expected, event_id)
            if payload.get("task") is not None:
                rebuilt["task"] = payload["task"]
                provenance["task"] = ContextProvenance("event_log", task_id, expected, event_id)
        if not rows or rows[0]["event_seq"] != 1 or rows[0]["event_type"] != "TASK_CREATED" or rebuilt["task"] is None:
            raise IntegrityViolation("TASK_CREATED must be the initial task event")
        if sum(row["event_type"] == "TASK_CREATED" for row in rows) != 1:
            raise IntegrityViolation("task history must contain exactly one TASK_CREATED event")
        return rebuilt, provenance

    @staticmethod
    def _validate_fork_event_order(rebuilt: dict[str, Any], payload: dict[str, Any], event_type: str) -> None:
        if rebuilt["fork"] is None:
            raise IntegrityViolation(f"{event_type} requires a recorded fork")
        rank = {
            "ITEM_FORKED": 1,
            "EVIDENCE_FORKED": 2,
            "ITEM_EVIDENCE_FORKED": 3,
            "RELATIONSHIP_FORKED": 4,
        }[event_type]
        current = rebuilt["fork_group"]
        if current >= 5 or rank < current:
            raise IntegrityViolation("fork events are out of canonical order")
        ref = payload["fork_ref"]
        if event_type == "ITEM_EVIDENCE_FORKED":
            key: Any = (ref["source_item_id"], ref["source_evidence_id"], ref["relation"])
        else:
            key = ref["source_entity_id"]
        if rank == current:
            if rebuilt["fork_group_key"] is not None and key <= rebuilt["fork_group_key"]:
                raise IntegrityViolation("fork events are not sorted by source identity")
        else:
            rebuilt["fork_group"] = rank
        rebuilt["fork_group_key"] = key

    @staticmethod
    def _check_fork_event_reference(rebuilt: dict[str, Any], payload: dict[str, Any], event_type: str) -> None:
        fork = rebuilt["fork"]
        ref = payload.get("fork_ref")
        if fork is None or not isinstance(ref, dict):
            raise IntegrityViolation(f"{event_type} requires a recorded fork")
        if (ref.get("source_task_id") != fork["source_task_id"]
                or ref.get("source_sequence") != fork["source_sequence"]):
            raise IntegrityViolation(f"{event_type} provenance disagrees with TASK_FORK_RECORDED")

    @staticmethod
    def _register_fork_id(rebuilt: dict[str, Any], entity_type: str, source_id: str, fork_id: str) -> None:
        key = (entity_type, source_id)
        reverse = (entity_type, fork_id)
        if key in rebuilt["id_map"] or reverse in rebuilt["id_map_reverse"]:
            raise IntegrityViolation("fork id mapping is duplicated")
        rebuilt["id_map"][key] = fork_id
        rebuilt["id_map_reverse"].add(reverse)

    def _apply_relationship_forked(
        self,
        rebuilt: dict[str, Any],
        active_relationships: set[tuple[str, str, str, str]],
        relationship: dict[str, Any],
    ) -> None:
        if (relationship["source_item_id"] not in rebuilt["items"]
                or relationship["target_item_id"] not in rebuilt["items"]):
            raise IntegrityViolation("relationship endpoint is missing during replay")
        if relationship["status"] == "ACTIVE":
            identity = self._relationship_identity(relationship)
            if identity in active_relationships:
                raise IntegrityViolation("duplicate active relationship identity")
            active_relationships.add(identity)

    def _validate_event_contract(self, row: sqlite3.Row, payload: dict[str, Any], task_id: str, sequence: int) -> None:
        if payload.get("schema_version") != 1:
            raise IntegrityViolation("unsupported event payload schema")
        event_type = row["event_type"]
        contract = _EVENT_CONTRACTS.get(event_type)
        if contract is None:
            raise IntegrityViolation(f"unknown event type: {event_type}")
        aggregate_type, entity_key = contract
        entity = payload.get(entity_key)
        task = payload.get("task")
        event_meta = payload.get("event")
        if not isinstance(entity, dict) or not isinstance(task, dict) or not isinstance(event_meta, dict):
            raise IntegrityViolation("event payload is incomplete")
        required_event_fields = (
            _RELATIONSHIP_EVENT_REQUIRED_FIELDS
            if event_type.startswith("RELATIONSHIP_")
            else _EVENT_REQUIRED_FIELDS
        )
        if not required_event_fields.issubset(event_meta):
            raise IntegrityViolation("event metadata is incomplete")
        if not isinstance(task.get("task_id"), str) or type(task.get("last_event_seq")) is not int:
            raise IntegrityViolation("task payload has invalid types")
        if set(task) != _TASK_PAYLOAD_FIELDS:
            raise IntegrityViolation("task payload fields are invalid")
        if any(type(task[field]) is not str or not task[field].strip() for field in ("task_id", "title", "created_at", "updated_at")) or task["status"] != "ACTIVE" or task["last_event_seq"] < 1:
            raise IntegrityViolation("task payload values are invalid")
        string_event_fields = _EVENT_STRING_FIELDS
        if any(not isinstance(event_meta[field], str) for field in string_event_fields):
            raise IntegrityViolation("event metadata has invalid string types")
        if event_type.startswith("RELATIONSHIP_"):
            actor = event_meta["actor"]
            if type(actor) is not str or actor != actor.strip() or not 1 <= len(actor) <= 128:
                raise IntegrityViolation("event actor is invalid")
            if type(event_meta["reason"]) is not str or event_meta["reason"] != event_meta["reason"].strip() or not 1 <= len(event_meta["reason"]) <= 2000:
                raise IntegrityViolation("event reason is invalid")
        if any(value is not None and not isinstance(value, str) for value in (event_meta["previous_status"], event_meta["new_status"])):
            raise IntegrityViolation("event metadata has invalid status types")
        if any(value is not None and type(value) is not int for value in (event_meta["previous_version"], event_meta["new_version"])):
            raise IntegrityViolation("event metadata has invalid version types")
        if not isinstance(event_meta["evidence_refs"], list) or any(not isinstance(ref, str) for ref in event_meta["evidence_refs"]):
            raise IntegrityViolation("event metadata has invalid evidence reference types")
        if task.get("task_id") != task_id or task.get("last_event_seq") != sequence:
            raise IntegrityViolation("event payload task does not match event sequence")
        entity_task_id = entity.get("task_id", entity.get("item_task_id"))
        if entity_task_id != task_id:
            raise IntegrityViolation("event payload entity belongs to another task")
        if event_type in {"ITEM_EVIDENCE_LINKED", "ITEM_EVIDENCE_FORKED"} and entity.get("evidence_task_id") != task_id:
            raise IntegrityViolation("linked evidence belongs to another task")
        if event_type in _ITEM_LIFECYCLE_EVENT_TYPES:
            if set(entity) != _ITEM_PAYLOAD_FIELDS:
                raise IntegrityViolation("item payload fields are invalid")
            if (type(entity["item_id"]) is not str or not entity["item_id"] or type(entity["item_type"]) is not str or entity["item_type"] not in _ITEM_TYPE_VALUES or type(entity["status"]) is not str or entity["status"] not in _ITEM_STATUS_VALUES or type(entity["content"]) is not str or type(entity["content_revision"]) is not int or entity["content_revision"] < 1 or type(entity["metadata"]) is not dict or type(entity["created_at"]) is not str or type(entity["updated_at"]) is not str or type(entity["version"]) is not int or entity["version"] < 1):
                raise IntegrityViolation("item payload values are invalid")
        elif event_type in {"EVIDENCE_CREATED", "EVIDENCE_FORKED"}:
            if set(entity) != _EVIDENCE_PAYLOAD_FIELDS:
                raise IntegrityViolation("evidence payload fields are invalid")
            if (type(entity["evidence_id"]) is not str or not entity["evidence_id"] or type(entity["kind"]) is not str or not entity["kind"] or (entity["locator"] is not None and type(entity["locator"]) is not str) or type(entity["content"]) is not str or type(entity["content_hash"]) is not str or not entity["content_hash"] or type(entity["provenance"]) is not dict or type(entity["metadata"]) is not dict or type(entity["created_at"]) is not str):
                raise IntegrityViolation("evidence payload values are invalid")
        if event_type in {"ITEM_EVIDENCE_LINKED", "ITEM_EVIDENCE_FORKED"}:
            if not _LINK_REQUIRED_FIELDS.issubset(entity):
                raise IntegrityViolation("item-evidence payload is incomplete")
            if event_type == "ITEM_EVIDENCE_FORKED":
                if set(entity) != _LINK_REQUIRED_FIELDS | {"created_by"}:
                    raise IntegrityViolation("forked item-evidence payload fields are invalid")
                if entity["created_by"] is not None and type(entity["created_by"]) is not str:
                    raise IntegrityViolation("forked item-evidence created_by is invalid")
            if any(not isinstance(entity[field], str) or not entity[field] for field in _LINK_REQUIRED_FIELDS):
                raise IntegrityViolation("item-evidence payload has invalid field types")
            if entity["relation"] not in _LINK_RELATION_VALUES:
                raise IntegrityViolation("item-evidence payload has invalid relation")
        if event_type == "TASK_FORK_RECORDED":
            if set(entity) != _FORK_RECORD_FIELDS:
                raise IntegrityViolation("fork provenance payload fields are invalid")
            if (type(entity["task_id"]) is not str or not entity["task_id"]
                    or entity["task_id"] != task_id
                    or type(entity["source_task_id"]) is not str or not entity["source_task_id"]
                    or entity["source_task_id"] == task_id
                    or type(entity["source_sequence"]) is not int or entity["source_sequence"] < 1
                    or type(entity["forked_at"]) is not str or not entity["forked_at"]
                    or entity["schema_version"] != 1
                    or entity["forked_at"] != row["created_at"]):
                raise IntegrityViolation("fork provenance payload values are invalid")
        elif event_type in _FORK_REF_EVENT_TYPES:
            ref = payload.get("fork_ref")
            required_ref_fields = (
                _FORK_LINK_REF_FIELDS
                if event_type == "ITEM_EVIDENCE_FORKED"
                else _FORK_ENTITY_REF_FIELDS
            )
            if not isinstance(ref, dict) or set(ref) != required_ref_fields:
                raise IntegrityViolation("fork event provenance is incomplete")
            if (type(ref["source_task_id"]) is not str or not ref["source_task_id"]
                    or ref["source_task_id"] == task_id
                    or type(ref["source_sequence"]) is not int or ref["source_sequence"] < 1):
                raise IntegrityViolation("fork event provenance values are invalid")
            if event_type == "ITEM_EVIDENCE_FORKED":
                if any(type(ref[field]) is not str or not ref[field] for field in required_ref_fields if field not in {"source_sequence", "relation"}):
                    raise IntegrityViolation("fork link provenance fields are invalid")
                if ref["relation"] not in _LINK_RELATION_VALUES:
                    raise IntegrityViolation("fork link provenance has invalid relation")
                if (ref["fork_item_id"] != entity["item_id"]
                        or ref["fork_evidence_id"] != entity["evidence_id"]
                        or ref["relation"] != entity["relation"]):
                    raise IntegrityViolation("fork link provenance disagrees with entity")
            else:
                if type(ref["source_entity_id"]) is not str or not ref["source_entity_id"]:
                    raise IntegrityViolation("fork entity provenance is invalid")
                entity_id = entity.get("relationship_id") or entity.get("item_id") or entity.get("evidence_id")
                if ref["source_entity_id"] == entity_id:
                    raise IntegrityViolation("fork source and target identity must differ")
        if event_meta.get("task_id") != row["task_id"]:
            raise IntegrityViolation("event header task_id disagrees with payload")
        header_fields = _EVENT_HEADER_FIELDS
        for field in header_fields:
            if event_meta.get(field) != row[field]:
                raise IntegrityViolation(f"event header field disagrees with payload: {field}")
        payload_refs = event_meta.get("evidence_refs", [])
        try:
            header_refs = _loads(row["evidence_refs_json"])
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise IntegrityViolation("invalid evidence_refs_json") from exc
        if payload_refs != header_refs:
            raise IntegrityViolation("event evidence references disagree with payload")
        if event_meta["aggregate_type"] != aggregate_type:
            raise IntegrityViolation("event aggregate type is invalid for event type")
        expected_id = entity.get("relationship_id") or entity.get("item_id") or entity.get("evidence_id") or entity.get("task_id")
        if event_type in {"ITEM_EVIDENCE_LINKED", "ITEM_EVIDENCE_FORKED"}:
            expected_id = entity.get("item_id")
        if event_meta["aggregate_id"] != expected_id:
            raise IntegrityViolation("event aggregate id is invalid for payload")
        if event_type.startswith("RELATIONSHIP_"):
            self._validate_relationship_payload(entity, task_id)
            if event_type == "RELATIONSHIP_CREATED":
                if row["previous_status"] is not None or row["previous_version"] is not None or row["new_status"] != "ACTIVE" or row["new_version"] != 1:
                    raise IntegrityViolation("invalid RELATIONSHIP_CREATED header")
                if entity["status"] != "ACTIVE" or entity["relationship_version"] != 1 or entity["created_at"] != row["created_at"] or entity["updated_at"] != entity["created_at"]:
                    raise IntegrityViolation("invalid RELATIONSHIP_CREATED projection")
            elif event_type == "RELATIONSHIP_CHANGED":
                if row["previous_status"] != "ACTIVE" or row["new_status"] != "ACTIVE" or type(row["previous_version"]) is not int or type(row["new_version"]) is not int or row["new_version"] != row["previous_version"] + 1:
                    raise IntegrityViolation("invalid RELATIONSHIP_CHANGED header")
                if entity["status"] != "ACTIVE" or entity["relationship_version"] != row["new_version"] or entity["updated_at"] != row["created_at"] or entity["revoked_at"] is not None or entity["revoked_reason"] is not None:
                    raise IntegrityViolation("invalid RELATIONSHIP_CHANGED projection")
            elif event_type == "RELATIONSHIP_REVOKED":
                if row["previous_status"] != "ACTIVE" or row["new_status"] != "REVOKED" or type(row["previous_version"]) is not int or type(row["new_version"]) is not int or row["new_version"] != row["previous_version"] + 1:
                    raise IntegrityViolation("invalid RELATIONSHIP_REVOKED header")
                if entity["status"] != "REVOKED" or entity["relationship_version"] != row["new_version"] or entity["updated_at"] != row["created_at"] or entity["revoked_at"] != row["created_at"]:
                    raise IntegrityViolation("invalid RELATIONSHIP_REVOKED projection")
            else:
                if (row["previous_status"] is not None or row["previous_version"] is not None
                        or row["new_status"] != entity["status"]
                        or row["new_version"] != entity["relationship_version"]):
                    raise IntegrityViolation("invalid RELATIONSHIP_FORKED header")
        elif event_type == "TASK_CREATED":
            if sequence != 1 or row["previous_status"] is not None or row["new_status"] is not None or row["previous_version"] is not None or row["new_version"] is not None:
                raise IntegrityViolation("invalid TASK_CREATED header")
            if task.get("created_at") != row["created_at"]:
                raise IntegrityViolation("TASK_CREATED timestamp disagrees with payload")
        elif event_type == "TASK_FORK_RECORDED":
            if (row["previous_status"] is not None or row["new_status"] is not None
                    or row["previous_version"] is not None or row["new_version"] is not None):
                raise IntegrityViolation("invalid TASK_FORK_RECORDED header")
        elif event_type in _CREATED_EVENT_TYPES:
            if any(row[field] is not None for field in ("previous_status", "new_status", "previous_version", "new_version")):
                raise IntegrityViolation(f"invalid {event_type} status/version header")
            entity_created_at = entity.get("created_at")
            if entity_created_at != row["created_at"]:
                raise IntegrityViolation(f"{event_type} timestamp disagrees with payload")
            if event_type == "ITEM_CREATED" and entity["version"] != 1:
                raise IntegrityViolation("ITEM_CREATED must start at version 1")
        elif event_type == "ITEM_FORKED":
            if (row["previous_status"] is not None or row["previous_version"] is not None
                    or row["new_status"] != entity["status"] or row["new_version"] != entity["version"]):
                raise IntegrityViolation("invalid ITEM_FORKED header")
        elif event_type in {"EVIDENCE_FORKED", "ITEM_EVIDENCE_FORKED"}:
            if any(row[field] is not None for field in ("previous_status", "new_status", "previous_version", "new_version")):
                raise IntegrityViolation(f"invalid {event_type} status/version header")
        else:
            if row["previous_status"] != payload.get("previous_status") or row["previous_version"] != payload.get("previous_version"):
                raise IntegrityViolation("transition previous state disagrees with payload")
            if row["new_status"] != entity.get("status") or row["new_version"] != entity.get("version"):
                raise IntegrityViolation("transition new state disagrees with payload")
            if entity.get("updated_at") != row["created_at"]:
                raise IntegrityViolation("transition timestamp disagrees with payload")

    @staticmethod
    def _relationship_text(value: Any, field: str, limit: int) -> str:
        if type(value) is not str:
            raise ValidationError(f"{field} must be a string")
        value = value.strip()
        if not value or len(value) > limit:
            raise ValidationError(f"{field} must contain 1 to {limit} characters")
        return value

    @staticmethod
    def _relationship_type(value: Any) -> str:
        if not isinstance(value, str):
            raise ValidationError("invalid relationship type")
        try:
            return RelationshipType(value.upper()).value
        except ValueError as exc:
            raise ValidationError(f"invalid relationship type: {value}") from exc

    @staticmethod
    def _relationship_class(value: str) -> str:
        return "SYMMETRIC" if value in {RelationshipType.RELATES_TO.value, RelationshipType.CONTRADICTS.value} else "DIRECTED"

    @staticmethod
    def _canonical_endpoints(source_item_id: str, target_item_id: str, relation_type: str) -> tuple[str, str]:
        if source_item_id == target_item_id:
            raise ValidationError("relationship cannot reference the same item twice")
        if ReasoningStateManager._relationship_class(relation_type) == "SYMMETRIC":
            return tuple(sorted((source_item_id, target_item_id)))
        return source_item_id, target_item_id

    @staticmethod
    def _item_type(value: Any) -> str:
        try:
            return ItemType(value).value
        except ValueError as exc:
            raise ValidationError(f"invalid item_type: {value}") from exc

    @staticmethod
    def _evidence_relation(value: Any) -> str:
        relation = value.upper() if isinstance(value, str) else value
        if relation not in {"SUPPORTS", "CONTRADICTS", "CONTEXT"}:
            raise ValidationError(f"invalid relation: {relation}")
        return relation

    @staticmethod
    def _evidence_locator(value: Any) -> str | None:
        if value is not None and type(value) is not str:
            raise ValidationError("locator must be a string or None")
        return value

    @staticmethod
    def _relationship_items(conn: sqlite3.Connection, source_item_id: str, target_item_id: str) -> tuple[sqlite3.Row, sqlite3.Row]:
        source = conn.execute("SELECT item_id, task_id FROM items WHERE item_id = ?", (source_item_id,)).fetchone()
        if source is None:
            raise ItemNotFound(source_item_id)
        target = conn.execute("SELECT item_id, task_id FROM items WHERE item_id = ?", (target_item_id,)).fetchone()
        if target is None:
            raise ItemNotFound(target_item_id)
        return source, target

    @staticmethod
    def _relationship(row: sqlite3.Row) -> dict[str, Any]:
        return {"relationship_id": row["relationship_id"], "task_id": row["task_id"], "source_item_id": row["source_item_id"], "source_item_task_id": row["source_item_task_id"], "target_item_id": row["target_item_id"], "target_item_task_id": row["target_item_task_id"], "relation_type": row["relation_type"], "status": row["status"], "relationship_version": row["relationship_version"], "created_at": row["created_at"], "updated_at": row["updated_at"], "created_by": row["created_by"], "revoked_at": row["revoked_at"], "revoked_reason": row["revoked_reason"]}

    @staticmethod
    def _relationship_identity(value: dict[str, Any]) -> tuple[str, str, str, str]:
        if value["relation_type"] in _SYMMETRIC_RELATION_TYPES and value["source_item_id"] >= value["target_item_id"]:
            raise IntegrityViolation("symmetric relationship endpoints are not canonical")
        return value["task_id"], value["source_item_id"], value["target_item_id"], value["relation_type"]

    def _validate_relationship_payload(self, relationship: dict[str, Any], task_id: str) -> None:
        required = _RELATIONSHIP_PAYLOAD_FIELDS
        if set(relationship) != required:
            raise IntegrityViolation("relationship payload fields are invalid")
        if relationship["task_id"] != task_id or relationship["source_item_task_id"] != task_id or relationship["target_item_task_id"] != task_id:
            raise IntegrityViolation("relationship payload task is invalid")
        if any(type(relationship[field]) is not str or not relationship[field] for field in _RELATIONSHIP_PAYLOAD_STRING_FIELDS):
            raise IntegrityViolation("relationship payload string fields are invalid")
        if relationship["relation_type"] not in _RELATIONSHIP_TYPE_VALUES or relationship["status"] not in _RELATIONSHIP_STATUS_VALUES or type(relationship["relationship_version"]) is not int or relationship["relationship_version"] < 1:
            raise IntegrityViolation("relationship payload enum or version is invalid")
        if relationship["source_item_id"] == relationship["target_item_id"]:
            raise IntegrityViolation("relationship cannot reference the same item twice")
        if relationship["created_by"] != relationship["created_by"].strip() or not 1 <= len(relationship["created_by"]) <= 128:
            raise IntegrityViolation("relationship created_by is invalid")
        if relationship["status"] == "ACTIVE":
            if relationship["revoked_at"] is not None or relationship["revoked_reason"] is not None:
                raise IntegrityViolation("active relationship has revoke fields")
        else:
            if type(relationship["revoked_at"]) is not str or not relationship["revoked_at"] or type(relationship["revoked_reason"]) is not str or not relationship["revoked_reason"].strip() or relationship["revoked_reason"] != relationship["revoked_reason"].strip() or len(relationship["revoked_reason"]) > 2000:
                raise IntegrityViolation("revoked relationship fields are invalid")
        self._relationship_identity(relationship)

    def _apply_relationship_created(self, rebuilt: dict[str, Any], active_relationships: set[tuple[str, str, str, str]], relationship: dict[str, Any]) -> None:
        if relationship["source_item_id"] not in rebuilt["items"] or relationship["target_item_id"] not in rebuilt["items"]:
            raise IntegrityViolation("relationship endpoint is missing during replay")
        if relationship["status"] != "ACTIVE" or relationship["relationship_version"] != 1:
            raise IntegrityViolation("invalid relationship creation state")
        identity = self._relationship_identity(relationship)
        if identity in active_relationships:
            raise IntegrityViolation("duplicate active relationship identity")
        active_relationships.add(identity)

    def _apply_relationship_changed(self, active_relationships: set[tuple[str, str, str, str]], previous: dict[str, Any], relationship: dict[str, Any]) -> None:
        if previous["status"] != "ACTIVE" or relationship["status"] != "ACTIVE" or relationship["relationship_version"] != previous["relationship_version"] + 1:
            raise IntegrityViolation("invalid relationship change state")
        self._assert_relationship_immutable_fields(previous, relationship)
        if self._relationship_class(previous["relation_type"]) != self._relationship_class(relationship["relation_type"]):
            raise IntegrityViolation("relationship direction class changed")
        previous_identity = self._relationship_identity(previous)
        new_identity = self._relationship_identity(relationship)
        if previous_identity not in active_relationships:
            raise IntegrityViolation("previous relationship identity is not active")
        active_relationships.remove(previous_identity)
        if new_identity in active_relationships:
            raise IntegrityViolation("duplicate active relationship identity")
        active_relationships.add(new_identity)

    def _apply_relationship_revoked(self, active_relationships: set[tuple[str, str, str, str]], previous: dict[str, Any], relationship: dict[str, Any]) -> None:
        if previous["status"] != "ACTIVE" or relationship["status"] != "REVOKED" or relationship["relationship_version"] != previous["relationship_version"] + 1:
            raise IntegrityViolation("invalid relationship revoke state")
        self._assert_relationship_immutable_fields(previous, relationship)
        if relationship["relation_type"] != previous["relation_type"]:
            raise IntegrityViolation("relationship type changed during revoke")
        identity = self._relationship_identity(previous)
        if identity not in active_relationships:
            raise IntegrityViolation("previous relationship identity is not active")
        active_relationships.remove(identity)

    @staticmethod
    def _assert_relationship_immutable_fields(previous: dict[str, Any], current: dict[str, Any]) -> None:
        if any(current[field] != previous[field] for field in _RELATIONSHIP_IMMUTABLE_FIELDS):
            raise IntegrityViolation("relationship immutable fields changed")

    # ------------------------------------------------------------------
    # Core-Request-Builder (Implementierungsschritt 1)
    #
    # Einzige Quelle der Core-Request-Identität: Probe und Mutation
    # verwenden dieselbe normalisierte Param→Request-Pipeline. Die
    # Normalisierung ist per Golden-Tests (tests/test_core_request_builders.py)
    # als Ist-Verhalten fixiert — keine semantische Bereinigung.
    # ------------------------------------------------------------------

    @staticmethod
    def _core_request(operation: str, params: Mapping[str, Any]) -> dict[str, Any]:
        name = _CORE_REQUEST_BUILDERS.get(operation)
        if name is None:
            raise ValidationError(f"unknown core request operation: {operation}")
        return getattr(ReasoningStateManager, name)(**params)

    @staticmethod
    def _core_request_create_task(*, title: str) -> dict[str, Any]:
        return {"title": ReasoningStateManager._text(title, "title")}

    @staticmethod
    def _core_request_add_item(*, task_id: str, item_type: Any, content: str, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        content = ReasoningStateManager._text(content, "content")
        item_type = ReasoningStateManager._item_type(item_type)
        metadata = ReasoningStateManager._json_object(metadata)
        return {"task_id": task_id, "item_type": item_type, "content": content, "metadata": metadata}

    @staticmethod
    def _core_request_apply_transition(*, item_id: str, expected_version: int, target_status: str, reason: str, evidence_refs: Iterable[str] = ()) -> dict[str, Any]:
        refs = tuple(evidence_refs)
        return {"item_id": item_id, "expected_version": expected_version, "target_status": target_status, "reason": reason, "evidence_refs": refs}

    @staticmethod
    def _core_request_add_evidence(*, task_id: str, kind: str, content: str, locator: str | None = None, provenance: dict[str, Any] | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        kind = ReasoningStateManager._text(kind, "kind")
        content = ReasoningStateManager._text(content, "content")
        provenance = ReasoningStateManager._json_object(provenance)
        metadata = ReasoningStateManager._json_object(metadata)
        locator = ReasoningStateManager._evidence_locator(locator)
        return {"task_id": task_id, "kind": kind, "content": content, "locator": locator, "provenance": provenance, "metadata": metadata}

    @staticmethod
    def _core_request_link_evidence(*, item_id: str, evidence_id: str, relation: Any, created_by: str | None = None) -> dict[str, Any]:
        return {"item_id": item_id, "evidence_id": evidence_id, "relation": ReasoningStateManager._evidence_relation(relation), "created_by": created_by}

    @staticmethod
    def _core_request_create_relationship(*, source_item_id: str, target_item_id: str, relation_type: Any, reason: str, actor: str) -> dict[str, Any]:
        reason = ReasoningStateManager._relationship_text(reason, "reason", 2000)
        actor = ReasoningStateManager._relationship_text(actor, "actor", 128)
        relation_type = ReasoningStateManager._relationship_type(relation_type)
        return {"source_item_id": source_item_id, "target_item_id": target_item_id, "relation_type": relation_type, "reason": reason, "actor": actor}

    @staticmethod
    def _core_request_change_relationship(*, relationship_id: str, expected_version: int, relation_type: Any, reason: str, actor: str) -> dict[str, Any]:
        reason = ReasoningStateManager._relationship_text(reason, "reason", 2000)
        actor = ReasoningStateManager._relationship_text(actor, "actor", 128)
        relation_type = ReasoningStateManager._relationship_type(relation_type)
        return {"relationship_id": relationship_id, "expected_version": expected_version, "relation_type": relation_type, "reason": reason, "actor": actor}

    @staticmethod
    def _core_request_revoke_relationship(*, relationship_id: str, expected_version: int, reason: str, actor: str) -> dict[str, Any]:
        reason = ReasoningStateManager._relationship_text(reason, "reason", 2000)
        actor = ReasoningStateManager._relationship_text(actor, "actor", 128)
        return {"relationship_id": relationship_id, "expected_version": expected_version, "reason": reason, "actor": actor}

    @staticmethod
    def _core_request_fork_task(
        *,
        source_task_id: str,
        as_of_sequence: int | None = None,
        title: str | None = None,
    ) -> dict[str, Any]:
        if type(source_task_id) is not str or not source_task_id.strip():
            raise ValidationError("source_task_id must be non-empty")
        if as_of_sequence is not None and type(as_of_sequence) is not int:
            raise ValidationError("invalid as_of_sequence")
        if title is not None:
            title = ReasoningStateManager._text(title, "title")
        return {
            "source_task_id": source_task_id,
            "as_of_sequence": as_of_sequence,
            "title": title,
        }

    def _idempotent_record(self, conn: sqlite3.Connection, operation: str, key: str, request: Any) -> ReplayRecord | None:
        row = conn.execute("SELECT request_hash, response_json FROM idempotency_records WHERE operation = ? AND idempotency_key = ?", (operation, key)).fetchone()
        if row is None:
            return None
        hash_value = _request_hash(request)
        if row["request_hash"] != hash_value:
            raise IdempotencyConflict(f"key already used for a different {operation} request")
        response, executed_at_sequence = _parse_stored_response(row["response_json"])
        return ReplayRecord(operation=operation, key=key, request_hash=hash_value, response=response, executed_at_sequence=executed_at_sequence)

    def _idempotent(self, conn: sqlite3.Connection, operation: str, key: str, request: Any) -> dict[str, Any] | None:
        record = self._idempotent_record(conn, operation, key, request)
        return None if record is None else record.response

    def _save(self, conn: sqlite3.Connection, operation: str, key: str, request: Any, response: dict[str, Any], executed_at_sequence: int) -> dict[str, Any]:
        stored = {"format": _IDEM_RESPONSE_FORMAT, "version": _IDEM_RESPONSE_VERSION, "executed_at_sequence": executed_at_sequence, "response": response}
        conn.execute("INSERT INTO idempotency_records VALUES (?, ?, ?, ?, ?)", (operation, key, _request_hash(request), _json(stored), iso_now(self.clock)))
        return response

    def _advance_task(self, conn: sqlite3.Connection, task: sqlite3.Row, now: str) -> tuple[int, dict[str, Any]]:
        seq = task["last_event_seq"] + 1
        conn.execute("UPDATE tasks SET updated_at = ?, last_event_seq = ? WHERE task_id = ? AND last_event_seq = ?", (now, seq, task["task_id"], task["last_event_seq"]))
        if conn.execute("SELECT changes()").fetchone()[0] != 1:
            raise IntegrityViolation("task cursor changed unexpectedly")
        return seq, {"task_id": task["task_id"], "title": task["title"], "status": task["status"], "created_at": task["created_at"], "updated_at": now, "last_event_seq": seq}

    @staticmethod
    def _insert_event(conn: sqlite3.Connection, task_id: str, seq: int, aggregate_type: str, aggregate_id: str, event_type: str, reason: str, payload: dict[str, Any], created_at: str, previous_status: str | None = None, new_status: str | None = None, previous_version: int | None = None, new_version: int | None = None, evidence_refs: Iterable[str] = (), actor: str | None = None) -> None:
        refs = list(evidence_refs)
        event = {"task_id": task_id, "aggregate_id": aggregate_id, "aggregate_type": aggregate_type, "event_type": event_type, "previous_status": previous_status, "new_status": new_status, "previous_version": previous_version, "new_version": new_version, "reason": reason, "evidence_refs": refs, "created_at": created_at}
        if actor is not None:
            event["actor"] = actor
        payload = {**payload, "event": event}
        conn.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (_new_id(), task_id, seq, aggregate_type, aggregate_id, event_type, previous_status, new_status, previous_version, new_version, reason, _json(refs), _json(payload), created_at))

    @staticmethod
    def _task(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
        if row is None:
            raise TaskNotFound(task_id)
        return row

    @staticmethod
    def _item(row: sqlite3.Row) -> dict[str, Any]:
        return {"item_id": row["item_id"], "task_id": row["task_id"], "item_type": row["item_type"], "status": row["status"], "content": row["content"], "content_revision": row["content_revision"], "metadata": _loads(row["metadata_json"]), "created_at": row["created_at"], "updated_at": row["updated_at"], "version": row["version"]}

    @staticmethod
    def _evidence(row: sqlite3.Row) -> dict[str, Any]:
        return {"evidence_id": row["evidence_id"], "task_id": row["task_id"], "kind": row["kind"], "locator": row["locator"], "content": row["content"], "content_hash": row["content_hash"], "provenance": _loads(row["provenance_json"]), "metadata": _loads(row["metadata_json"]), "created_at": row["created_at"]}

    @staticmethod
    def _link_key(value: dict[str, Any]) -> tuple[str, str, str]:
        return value["item_id"], value["evidence_id"], value["relation"]

    @staticmethod
    def _require_key(value: str) -> None:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError("idempotency_key must be non-empty")

    @staticmethod
    def _text(value: str, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(f"{field} must be non-empty")
        return value

    @staticmethod
    def _json_object(value: dict[str, Any] | None) -> dict[str, Any]:
        value = {} if value is None else value
        if not isinstance(value, dict):
            raise ValidationError("metadata and provenance must be objects")
        try:
            _json(value)
        except (TypeError, ValueError) as exc:
            raise ValidationError("metadata and provenance must be JSON serializable") from exc
        return value

    @staticmethod
    def _validate_transition(row: sqlite3.Row, target: str, reason: str, refs: tuple[str, ...]) -> None:
        try:
            target = ItemStatus(target).value
        except ValueError as exc:
            raise InvalidTransition(f"invalid target status: {target}") from exc
        if not isinstance(reason, str) or not reason.strip():
            raise MissingEvidenceOrReason("reason must be non-empty")
        validate_transition(row["item_type"], row["status"], target)
        if target in FINAL_REQUIRING_SUPPORT and not refs and not reason.strip():
            raise MissingEvidenceOrReason("final transition needs evidence or reason")

    @staticmethod
    def _validate_refs(conn: sqlite3.Connection, task_id: str, refs: tuple[str, ...]) -> None:
        if len(set(refs)) != len(refs):
            raise ValidationError("duplicate evidence references")
        for evidence_id in refs:
            row = conn.execute("SELECT task_id FROM evidence WHERE evidence_id = ?", (evidence_id,)).fetchone()
            if row is None:
                raise EvidenceNotFound(evidence_id)
            if row["task_id"] != task_id:
                raise CrossTaskReferenceError("evidence belongs to a different task")
