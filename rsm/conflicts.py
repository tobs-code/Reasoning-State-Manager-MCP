"""Internal deterministic conflict analysis for Phase 6.

Pure and SQLite-independent: callers supply an already-loaded, structurally
validated canonical snapshot (task + items + relationships + item_evidence +
evidence as plain dicts) plus pre-registered rules. This module never touches
the database, never writes, and produces a deterministic ``ConflictReport``.
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from typing import Any, Iterable, NamedTuple

from .errors import IntegrityViolation, RuleEvaluationError, ValidationError
from .models import (
    ConflictAnalysisInput,
    ConflictFinding,
    ConflictReport,
    ContextItem,
    ContextItemEvidence,
    ContextEvidence,
    ContextRelationship,
    ContextSnapshot,
    ContextTask,
    HistoricalContextObject,
    RuleFinding,
)


# ---------------------------------------------------------------------------
# Vocabularies (Abschnitt 2.2)
# ---------------------------------------------------------------------------

_KIND_MARKER = "EXPLICIT_CONTRADICTION_MARKER"
_KIND_RULE = {"STRUCTURAL_INCONSISTENCY", "RULE_BASED_INCOMPATIBILITY", "POTENTIAL_INCOMPATIBILITY"}
_BASIS_REL = "CONTRADICTS_RELATIONSHIP"
_BASIS_EVIDENCE = "CONTRADICTS_EVIDENCE_LINK"
_BASIS_RULE = "EXTERNAL_RULE"

_ITEM_TYPES = {"FACT", "HYPOTHESIS", "DECISION", "CONSTRAINT", "OPEN", "REQUIREMENT", "VERIFICATION"}
_ITEM_STATUSES = {"ACTIVE", "UNDER_REVIEW", "CONFIRMED", "REJECTED", "INVALIDATED", "RESOLVED"}
_LINK_RELATIONS = {"SUPPORTS", "CONTRADICTS", "CONTEXT"}

_TASK_FIELDS = {"task_id", "title", "status", "created_at", "updated_at", "last_event_seq"}
_ITEM_FIELDS = {
    "item_id", "task_id", "item_type", "status", "content", "content_revision",
    "metadata", "created_at", "updated_at", "version",
}
_EVIDENCE_FIELDS = {
    "evidence_id", "task_id", "kind", "locator", "content", "content_hash",
    "provenance", "metadata", "created_at",
}
_LINK_FIELDS = {
    "item_id", "item_task_id", "evidence_id", "evidence_task_id",
    "relation", "created_at", "created_by",
}

_ITEM_RULE_FIELDS = ("item_id", "task_id", "item_type", "status", "content", "metadata")
_REL_RULE_FIELDS = (
    "relationship_id", "task_id", "source_item_id", "target_item_id",
    "relation_type", "status",
)
_LINK_RULE_FIELDS = (
    "item_id", "item_task_id", "evidence_id", "evidence_task_id", "relation",
)
_EVIDENCE_RULE_FIELDS = (
    "evidence_id", "task_id", "kind", "locator", "content", "provenance", "metadata",
)


# ---------------------------------------------------------------------------
# Canonical snapshot container
# ---------------------------------------------------------------------------


class _CanonicalSnapshot(NamedTuple):
    task: dict[str, Any]
    items: tuple[dict[str, Any], ...]
    relationships: tuple[dict[str, Any], ...]
    item_evidence: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class _RegisteredRule:
    """Einmalig erfasste, unveränderliche Regelidentität für einen Analyseaufruf."""

    rule_id: str
    rule_version: int
    evaluate: Any  # Callable[[ConflictAnalysisInput], Iterable[RuleFinding]]


# ---------------------------------------------------------------------------
# Rule registration (Abschnitt 4.2)
# ---------------------------------------------------------------------------


def prepare_rules(rules: Iterable[Any]) -> tuple[_RegisteredRule, ...]:
    """Materialisiert und validiert ``rules`` vollständig vor jeder Analyse.

    ``rules``-Iterables, die nicht iterierbar sind oder während der Iteration
    fehlschlagen, sowie jede Verletzung des Regelvertrags (inkl. Fehler beim
    Lesen von ``rule_id``/``rule_version``/``evaluate``) führen zu
    ``ValidationError``.
    """
    try:
        materialized = tuple(rules)
    except Exception as exc:
        raise ValidationError("rules must be a finite iterable of conflict rules") from exc

    registered: list[_RegisteredRule] = []
    seen_ids: set[str] = set()
    for rule in materialized:
        try:
            rule_id = rule.rule_id
            rule_version = rule.rule_version
            evaluate = rule.evaluate
        except Exception as exc:
            raise ValidationError("rule attribute access failed during registration") from exc
        if type(rule_id) is not str or not rule_id or rule_id != rule_id.strip():
            raise ValidationError("invalid rule_id")
        if type(rule_version) is not int or rule_version < 1:
            raise ValidationError("invalid rule_version")
        if not callable(evaluate):
            raise ValidationError("rule evaluate is not callable")
        if rule_id in seen_ids:
            raise ValidationError("duplicate rule_id")
        seen_ids.add(rule_id)
        registered.append(_RegisteredRule(rule_id, rule_version, evaluate))

    registered.sort(key=lambda entry: (entry.rule_id, entry.rule_version))
    return tuple(registered)


# ---------------------------------------------------------------------------
# Canonicalization of both data sources (Abschnitt 3.2)
# ---------------------------------------------------------------------------


def canonical_from_current(snapshot: Any) -> _CanonicalSnapshot:
    """Bildet den aktuellen ``Snapshot`` auf die kanonische Repräsentation ab."""
    return _CanonicalSnapshot(
        task=dict(snapshot.task),
        items=tuple(dict(item) for item in sorted(snapshot.items, key=lambda v: v["item_id"])),
        relationships=tuple(
            dict(rel) for rel in sorted(snapshot.relationships, key=lambda v: v["relationship_id"])
        ),
        item_evidence=tuple(
            dict(link)
            for link in sorted(
                snapshot.item_evidence,
                key=lambda v: (v["item_id"], v["evidence_id"], v["relation"]),
            )
        ),
        evidence=tuple(
            dict(ev) for ev in sorted(snapshot.evidence, key=lambda v: v["evidence_id"])
        ),
    )


def canonical_from_historical(context: HistoricalContextObject) -> tuple[_CanonicalSnapshot, int]:
    """Validiert den ``HistoricalContextObject`` und bildet ihn kanonisch ab.

    Alle Cursor-Invarianten und Strukturverletzungen werden kontrolliert als
    ``IntegrityViolation`` behandelt; es findet kein Datenbankzugriff statt.
    Gibt ``(canonical, as_of_sequence)`` zurück.
    """
    try:
        as_of_sequence = context.as_of_sequence
        snapshot_last = context.snapshot.last_event_seq
        watermark = context.current_watermark
        task_last = context.task.data["last_event_seq"]
    except (AttributeError, KeyError, TypeError) as exc:
        raise IntegrityViolation("historical context cursor is structurally invalid") from exc

    if type(as_of_sequence) is not int or as_of_sequence < 1:
        raise IntegrityViolation("invalid historical as_of_sequence")
    if type(snapshot_last) is not int or snapshot_last != as_of_sequence:
        raise IntegrityViolation("historical snapshot cursor disagrees with as_of_sequence")
    if type(watermark) is not int or watermark < as_of_sequence:
        raise IntegrityViolation("historical watermark is invalid")
    if type(task_last) is not int or task_last != snapshot_last:
        raise IntegrityViolation("historical task cursor disagrees with snapshot")

    if not isinstance(context.task, ContextTask) or not isinstance(context.task.data, dict):
        raise IntegrityViolation("historical context task is invalid")
    if not isinstance(context.snapshot, ContextSnapshot):
        raise IntegrityViolation("historical context snapshot is invalid")

    task_data = dict(context.task.data)

    items = _context_entries(
        context.snapshot.items, ContextItem, "historical context item"
    )
    evidence = _context_entries(
        context.snapshot.evidence, ContextEvidence, "historical context evidence"
    )
    links = _context_entries(
        context.snapshot.item_evidence, ContextItemEvidence, "historical context item-evidence link"
    )
    relationships = _context_entries(
        context.snapshot.relationships, ContextRelationship, "historical context relationship"
    )

    # Sort keys are accessed before validate_conflict_snapshot runs; damaged
    # .data payloads must fail controlled as IntegrityViolation, never as raw
    # KeyError/TypeError (Abschnitt 7/8.1).
    _require_str_data_fields(items, ("item_id",), "historical context item")
    _require_str_data_fields(evidence, ("evidence_id",), "historical context evidence")
    _require_str_data_fields(
        links, ("item_id", "evidence_id", "relation"), "historical context item-evidence link"
    )
    _require_str_data_fields(
        relationships, ("relationship_id",), "historical context relationship"
    )

    canonical = _CanonicalSnapshot(
        task=task_data,
        items=tuple(dict(entry.data) for entry in sorted(items, key=lambda e: e.data["item_id"])),
        relationships=tuple(
            dict(entry.data)
            for entry in sorted(relationships, key=lambda e: e.data["relationship_id"])
        ),
        item_evidence=tuple(
            dict(entry.data)
            for entry in sorted(
                links, key=lambda e: (e.data["item_id"], e.data["evidence_id"], e.data["relation"])
            )
        ),
        evidence=tuple(
            dict(entry.data) for entry in sorted(evidence, key=lambda e: e.data["evidence_id"])
        ),
    )
    return canonical, as_of_sequence


def _context_entries(entries: Any, entry_type: type, label: str) -> tuple[Any, ...]:
    if not isinstance(entries, tuple):
        raise IntegrityViolation(f"{label} collection is invalid")
    result = []
    for entry in entries:
        if not isinstance(entry, entry_type) or not isinstance(entry.data, dict):
            raise IntegrityViolation(f"{label} is invalid")
        result.append(entry)
    return tuple(result)


def _require_str_data_fields(
    entries: tuple[Any, ...], keys: tuple[str, ...], label: str
) -> None:
    for entry in entries:
        for key in keys:
            if key not in entry.data or type(entry.data[key]) is not str:
                raise IntegrityViolation(f"{label} field {key!r} is invalid")


# ---------------------------------------------------------------------------
# Snapshot validation (Abschnitt 8.1 + JSON invariant 3.2)
# ---------------------------------------------------------------------------


def validate_conflict_snapshot(snapshot: _CanonicalSnapshot) -> None:
    """Strukturelle Validierung der kanonischen Snapshot-Daten.

    Alle Verletzungen sind ``IntegrityViolation`` — sie belegen fehlerhafte
    Snapshot-Daten, nicht Regel- oder Parameterfehler.
    """
    active: set[int] = set()
    for entity in (
        (snapshot.task,)
        + snapshot.items
        + snapshot.relationships
        + snapshot.item_evidence
        + snapshot.evidence
    ):
        _validate_json_compatible(entity, active)

    task = snapshot.task
    if not isinstance(task, dict) or set(task) != _TASK_FIELDS:
        raise IntegrityViolation("task fields are invalid")
    if (
        not _nonempty_str(task.get("task_id"))
        or not _nonempty_str(task.get("title"))
        or task.get("status") != "ACTIVE"
        or not _nonempty_str(task.get("created_at"))
        or not _nonempty_str(task.get("updated_at"))
        or type(task.get("last_event_seq")) is not int
        or task["last_event_seq"] < 1
    ):
        raise IntegrityViolation("task values are invalid")
    task_id = task["task_id"]

    item_ids: set[str] = set()
    for item in snapshot.items:
        if not isinstance(item, dict) or set(item) != _ITEM_FIELDS:
            raise IntegrityViolation("item fields are invalid")
        if (
            not _nonempty_str(item.get("item_id"))
            or not _nonempty_str(item.get("created_at"))
            or not _nonempty_str(item.get("updated_at"))
            or not _nonempty_str(item.get("task_id"))
            or item["task_id"] != task_id
            or item.get("item_type") not in _ITEM_TYPES
            or item.get("status") not in _ITEM_STATUSES
            or type(item.get("content")) is not str
            or type(item.get("content_revision")) is not int
            or item["content_revision"] != 1
            or type(item.get("metadata")) is not dict
            or type(item.get("version")) is not int
            or item["version"] < 1
        ):
            raise IntegrityViolation("item values are invalid")
        if item["item_id"] in item_ids:
            raise IntegrityViolation("duplicate item_id")
        item_ids.add(item["item_id"])

    evidence_ids: set[str] = set()
    for evidence in snapshot.evidence:
        if not isinstance(evidence, dict) or set(evidence) != _EVIDENCE_FIELDS:
            raise IntegrityViolation("evidence fields are invalid")
        if (
            not _nonempty_str(evidence.get("evidence_id"))
            or not _nonempty_str(evidence.get("kind"))
            or not _nonempty_str(evidence.get("content_hash"))
            or not _nonempty_str(evidence.get("created_at"))
            or not _nonempty_str(evidence.get("task_id"))
            or evidence["task_id"] != task_id
            or (evidence.get("locator") is not None and type(evidence["locator"]) is not str)
            or type(evidence.get("content")) is not str
            or type(evidence.get("provenance")) is not dict
            or type(evidence.get("metadata")) is not dict
        ):
            raise IntegrityViolation("evidence values are invalid")
        if evidence["evidence_id"] in evidence_ids:
            raise IntegrityViolation("duplicate evidence_id")
        evidence_ids.add(evidence["evidence_id"])

    seen_links: set[tuple[str, str, str]] = set()
    for link in snapshot.item_evidence:
        if not isinstance(link, dict) or set(link) != _LINK_FIELDS:
            raise IntegrityViolation("item-evidence link fields are invalid")
        if (
            not _nonempty_str(link.get("item_id"))
            or not _nonempty_str(link.get("item_task_id"))
            or not _nonempty_str(link.get("evidence_id"))
            or not _nonempty_str(link.get("evidence_task_id"))
            or not _nonempty_str(link.get("relation"))
            or not _nonempty_str(link.get("created_at"))
            or (link.get("created_by") is not None and not _nonempty_str(link["created_by"]))
            or link["relation"] not in _LINK_RELATIONS
        ):
            raise IntegrityViolation("item-evidence link values are invalid")
        if link["item_id"] not in item_ids or link["evidence_id"] not in evidence_ids:
            raise IntegrityViolation("item-evidence link references a missing object")
        if link["item_task_id"] != task_id or link["evidence_task_id"] != task_id:
            raise IntegrityViolation("item-evidence link crosses task boundaries")
        key = (link["item_id"], link["evidence_id"], link["relation"])
        if key in seen_links:
            raise IntegrityViolation("duplicate item-evidence link")
        seen_links.add(key)

    from .core import _validate_analysis_relationships

    _validate_analysis_relationships(task_id, item_ids, snapshot.relationships)


def _nonempty_str(value: Any) -> bool:
    return type(value) is str and bool(value.strip())


def _validate_json_compatible(value: Any, active: set[int]) -> None:
    """JSON-Invariante (Abschnitt 3.2): exakte Builtins, endliche floats,
    str-Dict-Schlüssel, Zykluserkennung über den aktuellen Rekursionspfad.
    Geteilte, nicht zyklische Referenzen sind zulässig."""
    value_type = type(value)
    if value_type is dict:
        if id(value) in active:
            raise IntegrityViolation("cyclic reference in snapshot data")
        active.add(id(value))
        try:
            for key, item in value.items():
                if type(key) is not str:
                    raise IntegrityViolation("non-string dict key in snapshot data")
                _validate_json_compatible(item, active)
        finally:
            active.discard(id(value))
    elif value_type is list:
        if id(value) in active:
            raise IntegrityViolation("cyclic reference in snapshot data")
        active.add(id(value))
        try:
            for item in value:
                _validate_json_compatible(item, active)
        finally:
            active.discard(id(value))
    elif value_type is float:
        if not math.isfinite(value):
            raise IntegrityViolation("non-finite float in snapshot data")
    elif value_type not in (type(None), bool, int, str):
        raise IntegrityViolation("unsupported type in snapshot data")


# ---------------------------------------------------------------------------
# Rule input projection (Abschnitt 4.1)
# ---------------------------------------------------------------------------


def _build_rule_input(snapshot: _CanonicalSnapshot) -> ConflictAnalysisInput:
    return ConflictAnalysisInput(
        task_id=snapshot.task["task_id"],
        items=tuple({key: item[key] for key in _ITEM_RULE_FIELDS} for item in snapshot.items),
        relationships=tuple(
            {key: rel[key] for key in _REL_RULE_FIELDS}
            for rel in snapshot.relationships
            if rel["status"] == "ACTIVE"
        ),
        item_evidence=tuple(
            {key: link[key] for key in _LINK_RULE_FIELDS} for link in snapshot.item_evidence
        ),
        evidence=tuple(
            {key: ev[key] for key in _EVIDENCE_RULE_FIELDS} for ev in snapshot.evidence
        ),
    )


# ---------------------------------------------------------------------------
# Marker extraction (Abschnitt 6.2)
# ---------------------------------------------------------------------------


def _context_evidence_ids(snapshot: _CanonicalSnapshot, item_ids: tuple[str, ...]) -> tuple[str, ...]:
    wanted = set(item_ids)
    return tuple(
        sorted({link["evidence_id"] for link in snapshot.item_evidence if link["item_id"] in wanted})
    )


def _marker_findings(snapshot: _CanonicalSnapshot) -> list[ConflictFinding]:
    findings: list[ConflictFinding] = []

    # Marker A: ACTIVE CONTRADICTS relationships, deduplicated per canonical pair
    pairs: dict[tuple[str, str], list[str]] = {}
    for rel in snapshot.relationships:
        if rel["relation_type"] == "CONTRADICTS" and rel["status"] == "ACTIVE":
            pair = tuple(sorted((rel["source_item_id"], rel["target_item_id"])))
            pairs.setdefault(pair, []).append(rel["relationship_id"])
    for pair in sorted(pairs):
        rel_ids = tuple(sorted(pairs[pair]))
        item_a, item_b = pair
        explanation = (
            f"active CONTRADICTS relationship marker between items {item_a}, {item_b}: "
            + ", ".join(rel_ids)
        )
        findings.append(
            ConflictFinding(
                conflict_kind=_KIND_MARKER,
                detection_basis=_BASIS_REL,
                item_ids=pair,
                relationship_ids=rel_ids,
                evidence_ids=(),
                context_evidence_ids=_context_evidence_ids(snapshot, pair),
                rule_id=None,
                rule_version=None,
                explanation=explanation,
            )
        )

    # Marker B: item_evidence links with relation == CONTRADICTS (no lifecycle)
    seen_links: set[tuple[str, str]] = set()
    for link in snapshot.item_evidence:
        if link["relation"] != "CONTRADICTS":
            continue
        key = (link["item_id"], link["evidence_id"])
        if key in seen_links:
            continue
        seen_links.add(key)
        item_id, evidence_id = key
        findings.append(
            ConflictFinding(
                conflict_kind=_KIND_MARKER,
                detection_basis=_BASIS_EVIDENCE,
                item_ids=(item_id,),
                relationship_ids=(),
                evidence_ids=(evidence_id,),
                context_evidence_ids=_context_evidence_ids(snapshot, (item_id,)),
                rule_id=None,
                rule_version=None,
                explanation=(
                    f"CONTRADICTS evidence link between item {item_id} "
                    f"and evidence {evidence_id}"
                ),
            )
        )

    return findings


# ---------------------------------------------------------------------------
# Rule finding validation + canonicalization (Abschnitte 4.3, 8.2, 9)
# ---------------------------------------------------------------------------


def _validate_rule_finding(value: Any) -> RuleFinding:
    if type(value) is not RuleFinding:
        raise ValidationError("rule returned a non-RuleFinding object")
    finding = value
    if type(finding.conflict_kind) is not str or finding.conflict_kind not in _KIND_RULE:
        raise ValidationError("invalid rule conflict_kind")
    for field in (finding.item_ids, finding.relationship_ids, finding.evidence_ids):
        if type(field) is not tuple:
            raise ValidationError("rule finding id fields must be tuples")
        for element in field:
            if type(element) is not str or not element.strip():
                raise ValidationError("rule finding id elements must be non-empty strings")
    if not finding.item_ids:
        raise ValidationError("rule finding item_ids must not be empty")
    if type(finding.explanation) is not str or not finding.explanation.strip():
        raise ValidationError("rule finding explanation must be a non-empty string")
    return finding


def _canonicalize_ids(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def _validate_finding_references(
    snapshot: _CanonicalSnapshot,
    item_ids: tuple[str, ...],
    relationship_ids: tuple[str, ...],
    evidence_ids: tuple[str, ...],
) -> None:
    item_set = {item["item_id"] for item in snapshot.items}
    evidence_set = {ev["evidence_id"] for ev in snapshot.evidence}
    relationship_map = {rel["relationship_id"]: rel for rel in snapshot.relationships}

    for item_id in item_ids:
        if item_id not in item_set:
            raise ValidationError("finding references an unknown item")
    for relationship_id in relationship_ids:
        rel = relationship_map.get(relationship_id)
        if rel is None:
            raise ValidationError("finding references an unknown relationship")
        if rel["status"] != "ACTIVE":
            raise ValidationError("finding references a revoked relationship")
        if (
            rel["source_item_id"] not in item_ids
            or rel["target_item_id"] not in item_ids
        ):
            raise ValidationError("finding relationship endpoints are not covered by item_ids")
    for evidence_id in evidence_ids:
        if evidence_id not in evidence_set:
            raise ValidationError("finding references an unknown evidence")


def _evaluate_rule(
    rule: _RegisteredRule,
    snapshot: _CanonicalSnapshot,
    analysis_input: ConflictAnalysisInput,
) -> list[ConflictFinding]:
    rule_input = copy.deepcopy(analysis_input)
    try:
        returned = rule.evaluate(rule_input)
        raw_findings = tuple(returned)
    except Exception as exc:
        raise RuleEvaluationError(rule.rule_id, rule.rule_version) from exc

    findings: list[ConflictFinding] = []
    seen: set[tuple] = set()
    for value in raw_findings:
        rule_finding = _validate_rule_finding(value)
        item_ids = _canonicalize_ids(rule_finding.item_ids)
        relationship_ids = _canonicalize_ids(rule_finding.relationship_ids)
        evidence_ids = _canonicalize_ids(rule_finding.evidence_ids)
        _validate_finding_references(snapshot, item_ids, relationship_ids, evidence_ids)
        key = (
            rule_finding.conflict_kind,
            item_ids,
            relationship_ids,
            evidence_ids,
            rule_finding.explanation,
        )
        if key in seen:
            continue
        seen.add(key)
        findings.append(
            ConflictFinding(
                conflict_kind=rule_finding.conflict_kind,
                detection_basis=_BASIS_RULE,
                item_ids=item_ids,
                relationship_ids=relationship_ids,
                evidence_ids=evidence_ids,
                context_evidence_ids=_context_evidence_ids(snapshot, item_ids),
                rule_id=rule.rule_id,
                rule_version=rule.rule_version,
                explanation=rule_finding.explanation,
            )
        )
    return findings


# ---------------------------------------------------------------------------
# Report assembly (Abschnitte 5.3, 9)
# ---------------------------------------------------------------------------


def _finding_sort_key(finding: ConflictFinding) -> tuple:
    return (
        finding.conflict_kind,
        finding.detection_basis,
        finding.item_ids,
        finding.relationship_ids,
        finding.rule_id or "",
        finding.rule_version or 0,
        finding.evidence_ids,
        finding.context_evidence_ids,
        finding.explanation,
    )


def run_conflict_analysis(
    snapshot: _CanonicalSnapshot,
    rules: tuple[_RegisteredRule, ...],
    snapshot_source: str,
    snapshot_sequence: int,
) -> ConflictReport:
    """Führt Marker-Extraktion, Regel-Orchestrierung und Berichtserzeugung aus."""
    findings = _marker_findings(snapshot)
    analysis_input = _build_rule_input(snapshot)
    for rule in rules:
        findings.extend(_evaluate_rule(rule, snapshot, analysis_input))
    findings.sort(key=_finding_sort_key)
    return ConflictReport(
        task_id=snapshot.task["task_id"],
        snapshot_source=snapshot_source,
        snapshot_sequence=snapshot_sequence,
        findings=tuple(findings),
    )
