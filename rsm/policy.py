"""Phase 7.1/7.2 — deterministische Policy Evaluation und Action Proposals.

Reine Auswertungskomponente: kein Storage-/SQLite-Zugriff, keine Transaktionen,
keine Schreiboperationen, keine Snapshot-Beschaffung und keine Simulations- oder
Approval-Logik (Teilphasen 7.3–7.5).
"""

from __future__ import annotations

import copy
import math
from dataclasses import dataclass, fields, is_dataclass, replace
from typing import Any, Iterable

from .canonical import request_hash
from .conflicts import (
    _CanonicalSnapshot,
    _finding_sort_key,
    canonical_from_historical,
    validate_conflict_snapshot,
)
from .errors import (
    IntegrityViolation,
    PolicyEvaluationError,
    RSMError,
    ValidationError,
)
from .models import (
    ActionProposal,
    ActionTemplate,
    AnalysisBinding,
    AnalysisResult,
    AmbiguityRecord,
    ConditionStateRecord,
    ConflictFinding,
    ConflictReport,
    ContextItem,
    ContextItemEvidence,
    ContextEvidence,
    ContextObject,
    ContextRelationship,
    ContextSnapshot,
    ContextTask,
    DecisionReport,
    DependencyResult,
    HistoricalContextObject,
    ImpactResult,
    MatchedRuleRef,
    OutcomeRecord,
    Policy,
    PolicyAnalysisInput,
    PolicyCondition,
    PolicyOutcomeRecord,
    PolicyRule,
    ConflictingRecord,
    RuleEvaluation,
    SkippedPolicy,
    Snapshot,
    SupportingRule,
    UnevaluableRecord,
)


POLICY_PREDICATES_VERSION = 1
PROPOSAL_TEXT_VERSION = 2

# Outcome → target_status (Phase 7.2 §5, einzige Autorität; NO_ACTION ohne Mapping)
_ACTION_OUTCOME_TARGET = {
    "REVIEW_SUGGESTED": "UNDER_REVIEW",
    "CONFIRM_SUGGESTED": "CONFIRMED",
    "REJECT_SUGGESTED": "REJECTED",
    "INVALIDATE_SUGGESTED": "INVALIDATED",
    "RESOLVE_SUGGESTED": "RESOLVED",
}

_CONDITION_STATES = ("SATISFIED", "NOT_SATISFIED", "NOT_EVALUABLE", "CONFLICTING")
_OUTCOMES = {
    "REVIEW_SUGGESTED",
    "CONFIRM_SUGGESTED",
    "REJECT_SUGGESTED",
    "INVALIDATE_SUGGESTED",
    "RESOLVE_SUGGESTED",
    "NO_ACTION",
}
_SNAPSHOT_SOURCES = ("projection", "event_log")
_POLICY_STATUSES = ("ACTIVE", "RETIRED")

_ITEM_TYPES = {"FACT", "HYPOTHESIS", "DECISION", "CONSTRAINT", "OPEN", "REQUIREMENT", "VERIFICATION"}
_ITEM_STATUSES = {"ACTIVE", "UNDER_REVIEW", "CONFIRMED", "REJECTED", "INVALIDATED", "RESOLVED"}
_LINK_RELATIONS = {"SUPPORTS", "CONTRADICTS", "CONTEXT"}
_REL_TYPES = {"RELATES_TO", "DEPENDS_ON", "REQUIRES", "CONTRADICTS", "VERIFIES"}
_RELATIONSHIP_STATUSES = {"ACTIVE", "REVOKED"}
_TASK_STATUSES = {"ACTIVE"}
_CONFLICT_KINDS = {
    "EXPLICIT_CONTRADICTION_MARKER",
    "STRUCTURAL_INCONSISTENCY",
    "RULE_BASED_INCOMPATIBILITY",
    "POTENTIAL_INCOMPATIBILITY",
}
_CONFLICT_BASES = ("CONTRADICTS_RELATIONSHIP", "CONTRADICTS_EVIDENCE_LINK", "EXTERNAL_RULE")
_KINDS_FOR_BASIS_RULE = {
    "STRUCTURAL_INCONSISTENCY",
    "RULE_BASED_INCOMPATIBILITY",
    "POTENTIAL_INCOMPATIBILITY",
}

# Predicate-Signatur: predicate -> (subject, required_params, optional_params)
_PREDICATES: dict[str, tuple[str, frozenset[str], frozenset[str]]] = {
    "item_status_is": ("item", frozenset({"item_id", "status"}), frozenset()),
    "item_type_is": ("item", frozenset({"item_id", "item_type"}), frozenset()),
    "item_has_relation": (
        "item",
        frozenset({"item_id", "relation_type", "direction"}),
        frozenset(),
    ),
    "item_has_evidence_relation": (
        "item",
        frozenset({"item_id", "relation"}),
        frozenset(),
    ),
    "relationship_status_is": (
        "relationship",
        frozenset({"relationship_id", "status"}),
        frozenset(),
    ),
    "task_status_is": ("task", frozenset({"status"}), frozenset()),
    "conflict_finding_exists": (
        "conflict",
        frozenset({"conflict_kind"}),
        frozenset({"item_id"}),
    ),
    "impact_candidate_exists": (
        "analysis",
        frozenset({"analysis_ref"}),
        frozenset({"relation_types"}),
    ),
    "dependency_distance_lte": (
        "analysis",
        frozenset({"analysis_ref", "max_depth"}),
        frozenset(),
    ),
}

# DecisionReport.limitations (Phase 7.2 §6.4, Reihenfolge fixiert)
_LIMITATION_REPORT_BASE = "keine automatische Konfliktauflösung"
_LIMITATION_REPORT_PROPOSALS = "vorschläge sind nicht freigegeben"

# ActionProposal.limitations-Beiträge (Phase 7.2 §8.3)
_LIM_NO_CONFLICT_REPORT = "kein conflict_report übergeben"
_LIM_NO_BINDINGS = "keine analyse-bindings übergeben"
_LIM_NOT_EVALUABLE = "nicht alle regelbedingungen waren auswertbar"
_LIM_CONFLICTING = "konfliktbehaftete regelbedingungen vorhanden"
_LIM_HISTORICAL = "historischer kontext — nicht ausführbar"
_LIM_TRANSITION_UNCHECKED = "statusübergang nicht geprüft"
_LIM_PROPOSAL_INERT = "vorschlag ist nicht freigegeben und nicht ausgeführt"
_DETAIL_EMPTY = ""
_DETAIL_NOT_EVALUABLE = "rule_result=NOT_EVALUABLE"
_DETAIL_CONFLICTING = "rule_result=CONFLICTING"
_REASON_RETIRED = "status=RETIRED"


# ---------------------------------------------------------------------------
# JSON-Normalisierung (Abschnitt 15, 9)
# ---------------------------------------------------------------------------


def _normalize_json_value(value: Any, active: set[int]) -> Any:
    """Rekursive Kanonisierung: tuple→list, JSON-Invarianten auf jeder Ebene.

    Erlaubt: dict (str-Keys), list, tuple, str, bool, int (kein bool→int-
    Missbrauch, da type-Prüfung), endlicher float, None. Verboten: set,
    bytes, bytearray, eigene Objekte, Zyklen, nicht-endliche floats.
    """
    value_type = type(value)
    if value_type is dict:
        if id(value) in active:
            raise ValidationError("cyclic structure in params")
        active.add(id(value))
        try:
            result = {}
            for key, item in value.items():
                if type(key) is not str:
                    raise ValidationError("non-string dict key in params")
                result[key] = _normalize_json_value(item, active)
            return result
        finally:
            active.discard(id(value))
    if value_type is list or value_type is tuple:
        if id(value) in active:
            raise ValidationError("cyclic structure in params")
        active.add(id(value))
        try:
            return [_normalize_json_value(item, active) for item in value]
        finally:
            active.discard(id(value))
    if value_type is str or value_type is bool or value is None:
        return value
    if value_type is int:
        return value
    if value_type is float:
        if not math.isfinite(value):
            raise ValidationError("non-finite float in params")
        return value
    raise ValidationError(f"unsupported params value type: {value_type.__name__}")


def _normalize_params(params: Any) -> dict[str, Any]:
    if type(params) is not dict:
        raise ValidationError("condition params must be a dict")
    return _normalize_json_value(params, set())


# ---------------------------------------------------------------------------
# Prädikat-Parameterverträge (Abschnitt 4.3, 4.4)
# ---------------------------------------------------------------------------


def _is_id_str(value: Any) -> bool:
    """Strenge Identitätsregel (Spec 4.2): ``type is str``, nicht leer und
    kein Whitespace-Rand — nur für ``policy_id``/``rule_id``."""
    return type(value) is str and value != "" and value == value.strip()


def _is_nonempty_str(value: Any) -> bool:
    """Lockere String-Regel (Spec 1.15/8.2): ``type is str`` und nach
    ``strip()`` nicht leer — für ID-Parameter, Binding- und Finding-Felder."""
    return type(value) is str and bool(value.strip())


def _check_keys(params: dict[str, Any], required: frozenset[str], optional: frozenset[str]) -> None:
    keys = set(params)
    allowed = required | optional
    if not required <= keys or not keys <= allowed:
        raise ValidationError("predicate params do not match the catalog signature")


def _validate_condition_params(predicate: str, params: dict[str, Any]) -> dict[str, Any]:
    """Signaturprüfung + Wertekonventionen; liefert ggf. normalisierte params."""
    subject, required, optional = _PREDICATES[predicate]
    _check_keys(params, required, optional)

    def need_id(name: str) -> None:
        if not _is_nonempty_str(params.get(name)):
            raise ValidationError(f"invalid {name} parameter")

    if predicate == "item_status_is":
        need_id("item_id")
        if type(params["status"]) is not str or params["status"] not in _ITEM_STATUSES:
            raise ValidationError("invalid status parameter")
    elif predicate == "item_type_is":
        need_id("item_id")
        if type(params["item_type"]) is not str or params["item_type"] not in _ITEM_TYPES:
            raise ValidationError("invalid item_type parameter")
    elif predicate == "item_has_relation":
        need_id("item_id")
        if type(params["relation_type"]) is not str or params["relation_type"] not in _REL_TYPES:
            raise ValidationError("invalid relation_type parameter")
        if type(params["direction"]) is not str or params["direction"] not in ("source", "target", "any"):
            raise ValidationError("invalid direction parameter")
    elif predicate == "item_has_evidence_relation":
        need_id("item_id")
        if type(params["relation"]) is not str or params["relation"] not in _LINK_RELATIONS:
            raise ValidationError("invalid relation parameter")
    elif predicate == "relationship_status_is":
        need_id("relationship_id")
        if type(params["status"]) is not str or params["status"] not in _RELATIONSHIP_STATUSES:
            raise ValidationError("invalid status parameter")
    elif predicate == "task_status_is":
        # Task-Status-Vokabular: aktuell faktisch nur "ACTIVE" (Core-erweitert).
        if type(params["status"]) is not str or params["status"] not in _TASK_STATUSES:
            raise ValidationError("invalid status parameter")
    elif predicate == "conflict_finding_exists":
        if not _is_nonempty_str(params["conflict_kind"]):
            raise ValidationError("invalid conflict_kind parameter")
        if "item_id" in params and not _is_nonempty_str(params["item_id"]):
            raise ValidationError("invalid item_id parameter")
    elif predicate == "impact_candidate_exists":
        need_id("analysis_ref")
        if "relation_types" in params:
            rt = params["relation_types"]
            if type(rt) is not list or not rt:
                raise ValidationError("relation_types must be a non-empty list")
            for value in rt:
                if type(value) is not str or value not in _REL_TYPES:
                    raise ValidationError("invalid relation_types parameter")
            # Duplikat-Normalisierung bei Registrierung (Reihenfolge der ersten
            # Occurrence bleibt erhalten; Semantik ist eine Menge).
            seen: set[str] = set()
            deduped = []
            for value in rt:
                if value not in seen:
                    seen.add(value)
                    deduped.append(value)
            params["relation_types"] = deduped
    elif predicate == "dependency_distance_lte":
        need_id("analysis_ref")
        depth = params["max_depth"]
        if type(depth) is not int or depth < 0:
            raise ValidationError("invalid max_depth parameter")
    return params


# ---------------------------------------------------------------------------
# Policy-Registrierung und Normalisierung (Abschnitte 4.2, 15)
# ---------------------------------------------------------------------------


def _normalize_condition(condition: Any) -> PolicyCondition:
    if type(condition) is not PolicyCondition:
        raise ValidationError("rule conditions must contain PolicyCondition objects")
    if type(condition.predicate) is not str or condition.predicate not in _PREDICATES:
        raise ValidationError("unknown predicate")
    expected_subject, _, _ = _PREDICATES[condition.predicate]
    if type(condition.subject) is not str or condition.subject != expected_subject:
        raise ValidationError("condition subject does not match predicate signature")
    params = _normalize_params(condition.params)
    params = _validate_condition_params(condition.predicate, params)
    return PolicyCondition(
        predicate=condition.predicate,
        subject=condition.subject,
        params=params,
    )


def _normalize_template(template: Any) -> ActionTemplate | None:
    """Stufe-1-Strukturprüfung des ActionTemplate (Phase 7.2 §4.1).

    Nur Struktur — die Existenz des Ziel-Items wird in Stufe 2 geprüft.
    """
    if template is None:
        return None
    if type(template) is not ActionTemplate:
        raise ValidationError("action_template must be an ActionTemplate or None")
    if type(template.operation) is not str or template.operation != "TRANSITION_ITEM":
        raise ValidationError("invalid action_template operation")
    if not _is_nonempty_str(template.item_id):
        raise ValidationError("invalid action_template item_id")
    if (
        type(template.requires_evidence) is not bool
        or type(template.requires_reason) is not bool
    ):
        raise ValidationError("invalid action_template requires flags")
    return ActionTemplate(
        operation=template.operation,
        item_id=template.item_id,
        requires_evidence=template.requires_evidence,
        requires_reason=template.requires_reason,
    )


def _normalize_rule(rule: Any) -> PolicyRule:
    if type(rule) is not PolicyRule:
        raise ValidationError("policy rules must contain PolicyRule objects")
    if not _is_id_str(rule.rule_id):
        raise ValidationError("invalid rule_id")
    if type(rule.rule_version) is not int or rule.rule_version < 1:
        raise ValidationError("invalid rule_version")
    if type(rule.description) is not str or not rule.description.strip():
        raise ValidationError("invalid rule description")
    try:
        raw_conditions = tuple(rule.conditions)
    except Exception as exc:
        raise ValidationError("rule conditions must be a finite iterable") from exc
    if not raw_conditions:
        raise ValidationError("rule conditions must not be empty")
    conditions = tuple(_normalize_condition(c) for c in raw_conditions)
    if type(rule.outcome) is not str or rule.outcome not in _OUTCOMES:
        raise ValidationError("invalid rule outcome")
    if rule.priority is not None and (type(rule.priority) is not int or rule.priority < 1):
        raise ValidationError("invalid rule priority")
    action_template = _normalize_template(rule.action_template)
    return PolicyRule(
        rule_id=rule.rule_id,
        rule_version=rule.rule_version,
        description=rule.description,
        conditions=conditions,
        outcome=rule.outcome,
        priority=rule.priority,
        action_template=action_template,
    )


def _normalize_policy(policy: Any) -> Policy:
    if type(policy) is not Policy:
        raise ValidationError("policies must contain Policy objects")
    if not _is_id_str(policy.policy_id):
        raise ValidationError("invalid policy_id")
    if type(policy.policy_version) is not int or policy.policy_version < 1:
        raise ValidationError("invalid policy_version")
    if type(policy.status) is not str or policy.status not in _POLICY_STATUSES:
        raise ValidationError("invalid policy status")
    try:
        raw_rules = tuple(policy.rules)
    except Exception as exc:
        raise ValidationError("policy rules must be a finite iterable") from exc
    rules = tuple(_normalize_rule(r) for r in raw_rules)
    seen_rules: set[tuple[str, int]] = set()
    for rule in rules:
        key = (rule.rule_id, rule.rule_version)
        if key in seen_rules:
            raise ValidationError("duplicate (rule_id, rule_version) within policy")
        seen_rules.add(key)
    return Policy(
        policy_id=policy.policy_id,
        policy_version=policy.policy_version,
        rules=rules,
        status=policy.status,
    )


def _register_policies(raw_policies: tuple) -> tuple[Policy, ...]:
    """Vollständige Validierung + isolierte kanonische Normalform (Abschnitt 15)."""
    registered: list[Policy] = []
    seen: set[tuple[str, int]] = set()
    for policy in raw_policies:
        normalized = _normalize_policy(policy)
        key = (normalized.policy_id, normalized.policy_version)
        if key in seen:
            raise ValidationError("duplicate (policy_id, policy_version)")
        seen.add(key)
        registered.append(normalized)
    return tuple(registered)


# ---------------------------------------------------------------------------
# Snapshot-/Kontext-Ladung und isolierte kanonische Kopie (Abschnitte 6.2–6.4)
# ---------------------------------------------------------------------------


def _canonical_from_snapshot(snapshot: Snapshot) -> _CanonicalSnapshot:
    try:
        canonical = _CanonicalSnapshot(
            task=copy.deepcopy(dict(snapshot.task)),
            items=tuple(copy.deepcopy(dict(item)) for item in snapshot.items),
            relationships=tuple(copy.deepcopy(dict(rel)) for rel in snapshot.relationships),
            item_evidence=tuple(copy.deepcopy(dict(link)) for link in snapshot.item_evidence),
            evidence=tuple(copy.deepcopy(dict(ev)) for ev in snapshot.evidence),
        )
    except (TypeError, AttributeError, ValueError) as exc:
        raise IntegrityViolation("snapshot structure is invalid") from exc
    validate_conflict_snapshot(canonical)
    return canonical


def _canonical_from_context_object(context: ContextObject) -> tuple[_CanonicalSnapshot, int]:
    """ContextObject → kanonische Kopie; snapshot_sequence = snapshot.last_event_seq."""
    try:
        if not isinstance(context.task, ContextTask) or not isinstance(context.task.data, dict):
            raise IntegrityViolation("context task is invalid")
        if not isinstance(context.snapshot, ContextSnapshot):
            raise IntegrityViolation("context snapshot is invalid")
        sequence = context.snapshot.last_event_seq
        if type(sequence) is not int:
            raise IntegrityViolation("context snapshot sequence is invalid")
        canonical = _CanonicalSnapshot(
            task=copy.deepcopy(dict(context.task.data)),
            items=tuple(
                copy.deepcopy(dict(entry.data))
                for entry in _require_wrappers(
                    context.snapshot.items, ContextItem, "context item"
                )
            ),
            relationships=tuple(
                copy.deepcopy(dict(entry.data))
                for entry in _require_wrappers(
                    context.snapshot.relationships, ContextRelationship, "context relationship"
                )
            ),
            item_evidence=tuple(
                copy.deepcopy(dict(entry.data))
                for entry in _require_wrappers(
                    context.snapshot.item_evidence, ContextItemEvidence, "context item-evidence link"
                )
            ),
            evidence=tuple(
                copy.deepcopy(dict(entry.data))
                for entry in _require_wrappers(
                    context.snapshot.evidence, ContextEvidence, "context evidence"
                )
            ),
        )
    except IntegrityViolation:
        raise
    except (TypeError, AttributeError, KeyError, ValueError) as exc:
        raise IntegrityViolation("context structure is invalid") from exc
    validate_conflict_snapshot(canonical)
    return canonical, sequence


def _require_wrappers(entries: Any, entry_type: type, label: str) -> tuple:
    if not isinstance(entries, tuple):
        raise IntegrityViolation(f"{label} collection is invalid")
    result = []
    for entry in entries:
        if not isinstance(entry, entry_type) or not isinstance(entry.data, dict):
            raise IntegrityViolation(f"{label} is invalid")
        result.append(entry)
    return tuple(result)


def _load_snapshot(snapshot: Any) -> tuple[_CanonicalSnapshot, str, int]:
    """Liefert (kanonische isolierte Kopie, snapshot_source, snapshot_sequence)."""
    if isinstance(snapshot, Snapshot):
        return _canonical_from_snapshot(snapshot), "projection", int(snapshot.task["last_event_seq"])
    if isinstance(snapshot, ContextObject):
        canonical, sequence = _canonical_from_context_object(snapshot)
        return canonical, "projection", sequence
    if isinstance(snapshot, HistoricalContextObject):
        canonical, sequence = canonical_from_historical(snapshot)
        # canonical_from_historical liefert flache dict-Kopien; für die
        # verbindliche tiefe Isolation wird sie hier vollständig deepcopy't.
        isolated = _CanonicalSnapshot(
            task=copy.deepcopy(canonical.task),
            items=tuple(copy.deepcopy(item) for item in canonical.items),
            relationships=tuple(copy.deepcopy(rel) for rel in canonical.relationships),
            item_evidence=tuple(copy.deepcopy(link) for link in canonical.item_evidence),
            evidence=tuple(copy.deepcopy(ev) for ev in canonical.evidence),
        )
        validate_conflict_snapshot(isolated)
        return isolated, "event_log", sequence
    raise ValidationError("snapshot must be a Snapshot, ContextObject or HistoricalContextObject")


# ---------------------------------------------------------------------------
# Technische Sicht (Abschnitt 6.2) — in 7.1 aufgebaut, nicht weiterverwendet
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _TechnicalView:
    task_id: str
    last_event_seq: int
    item_versions: dict[str, int]
    relationship_versions: dict[str, int]


def _build_technical_view(canonical: _CanonicalSnapshot) -> _TechnicalView:
    return _TechnicalView(
        task_id=canonical.task["task_id"],
        last_event_seq=canonical.task["last_event_seq"],
        item_versions={item["item_id"]: item["version"] for item in canonical.items},
        relationship_versions={
            rel["relationship_id"]: rel["relationship_version"] for rel in canonical.relationships
        },
    )


# ---------------------------------------------------------------------------
# Template-Ziel-Existenzprüfung (Phase 7.2 §4.2 — Stufe 2, ACTIVE-only)
# ---------------------------------------------------------------------------


def _validate_template_targets(
    policies: tuple[Policy, ...],
    canonical: _CanonicalSnapshot,
    technical_view: _TechnicalView,
) -> None:
    """Existenz- und Versionsprüfung der Template-Ziel-Items.

    Fehlergrenze: fehlendes Item im kanonischen Snapshot → ``ValidationError``;
    Item vorhanden, aber fehlend in der technischen Sicht oder ohne gültiges
    ``version`` → ``IntegrityViolation``. Nur ACTIVE-Policies; RETIRED-Templates
    sind bereits strukturell validiert und blockieren nicht.
    """
    item_ids = {item["item_id"] for item in canonical.items}
    for policy in policies:
        if policy.status != "ACTIVE":
            continue
        for rule in policy.rules:
            template = rule.action_template
            if template is None:
                continue
            if template.item_id not in item_ids:
                raise ValidationError("action_template item_id does not exist in the snapshot")
            version = technical_view.item_versions.get(template.item_id)
            if version is None:
                raise IntegrityViolation("action_template item missing from technical view")
            if type(version) is not int or version < 1:
                raise IntegrityViolation("action_template item version is invalid")


# ---------------------------------------------------------------------------
# Predicate-Sicht (Abschnitt 6.1)
# ---------------------------------------------------------------------------

_TASK_VIEW_FIELDS = ("task_id", "title", "status")
_ITEM_VIEW_FIELDS = ("item_id", "task_id", "item_type", "status")
_REL_VIEW_FIELDS = (
    "relationship_id",
    "task_id",
    "source_item_id",
    "target_item_id",
    "relation_type",
    "status",
)
_LINK_VIEW_FIELDS = ("item_id", "evidence_id", "relation")
_EVIDENCE_VIEW_FIELDS = ("evidence_id", "task_id", "kind")


@dataclass(frozen=True)
class _EvalContext:
    view: PolicyAnalysisInput
    items_by_id: dict[str, dict[str, Any]]
    rels_by_id: dict[str, dict[str, Any]]
    rels_by_item: dict[str, tuple[dict[str, Any], ...]]
    links_by_item: dict[str, tuple[dict[str, Any], ...]]
    bindings_by_ref: dict[str, AnalysisBinding]
    findings: tuple[ConflictFinding, ...] | None


def _build_eval_context(
    canonical: _CanonicalSnapshot,
    source: str,
    sequence: int,
    task_id: str,
    conflict_report: ConflictReport | None,
    bindings: tuple[AnalysisBinding, ...],
) -> _EvalContext:
    view = PolicyAnalysisInput(
        task_id=task_id,
        snapshot_source=source,
        snapshot_sequence=sequence,
        task={key: canonical.task[key] for key in _TASK_VIEW_FIELDS},
        items=tuple(
            {key: item[key] for key in _ITEM_VIEW_FIELDS} for item in canonical.items
        ),
        relationships=tuple(
            {key: rel[key] for key in _REL_VIEW_FIELDS} for rel in canonical.relationships
        ),
        item_evidence=tuple(
            {key: link[key] for key in _LINK_VIEW_FIELDS} for link in canonical.item_evidence
        ),
        evidence=tuple(
            {key: ev[key] for key in _EVIDENCE_VIEW_FIELDS} for ev in canonical.evidence
        ),
        conflict_report=conflict_report,
        analysis_bindings=bindings,
    )

    items_by_id = {item["item_id"]: item for item in canonical.items}
    rels_by_id = {rel["relationship_id"]: rel for rel in canonical.relationships}
    rels_by_item: dict[str, list[dict[str, Any]]] = {}
    for rel in canonical.relationships:
        for endpoint in (rel["source_item_id"], rel["target_item_id"]):
            rels_by_item.setdefault(endpoint, []).append(rel)
    rels_by_item = {key: tuple(value) for key, value in rels_by_item.items()}
    links_by_item: dict[str, list[dict[str, Any]]] = {}
    for link in canonical.item_evidence:
        links_by_item.setdefault(link["item_id"], []).append(link)
    links_by_item = {key: tuple(value) for key, value in links_by_item.items()}

    return _EvalContext(
        view=view,
        items_by_id=items_by_id,
        rels_by_id=rels_by_id,
        rels_by_item=rels_by_item,
        links_by_item=links_by_item,
        bindings_by_ref={binding.analysis_ref: binding for binding in bindings},
        findings=conflict_report.findings if conflict_report is not None else None,
    )


# ---------------------------------------------------------------------------
# ConflictReport-Eingabevalidierung (Abschnitt 8.1)
# ---------------------------------------------------------------------------

_BASIS_KIND_RULES: dict[str, Any] = {
    "CONTRADICTS_RELATIONSHIP": "EXPLICIT_CONTRADICTION_MARKER",
    "CONTRADICTS_EVIDENCE_LINK": "EXPLICIT_CONTRADICTION_MARKER",
}


def _validate_id_tuple(value: Any, *, nonempty: bool, label: str) -> tuple[str, ...]:
    if type(value) is not tuple:
        raise ValidationError(f"{label} must be a tuple")
    for element in value:
        if type(element) is not str or not element.strip():
            raise ValidationError(f"{label} elements must be non-empty strings")
    if nonempty and not value:
        raise ValidationError(f"{label} must not be empty")
    canonical = tuple(sorted(set(value)))
    if value != canonical:
        raise ValidationError(f"{label} must be canonically sorted and deduplicated")
    return value


def _validate_finding(finding: Any, canonical: _CanonicalSnapshot) -> None:
    if type(finding) is not ConflictFinding:
        raise ValidationError("conflict findings must be ConflictFinding objects")
    if type(finding.conflict_kind) is not str or finding.conflict_kind not in _CONFLICT_KINDS:
        raise ValidationError("invalid conflict_kind")
    if type(finding.detection_basis) is not str or finding.detection_basis not in _CONFLICT_BASES:
        raise ValidationError("invalid detection_basis")
    basis = finding.detection_basis
    kind = finding.conflict_kind
    if basis == "EXTERNAL_RULE":
        if kind not in _KINDS_FOR_BASIS_RULE:
            raise ValidationError("conflict_kind does not match detection_basis")
        if finding.rule_id is None or finding.rule_version is None:
            raise ValidationError("EXTERNAL_RULE finding requires rule identity")
    else:
        if kind != "EXPLICIT_CONTRADICTION_MARKER":
            raise ValidationError("conflict_kind does not match detection_basis")
        if finding.rule_id is not None or finding.rule_version is not None:
            raise ValidationError("marker finding must not carry rule identity")
    if finding.rule_id is not None and not _is_nonempty_str(finding.rule_id):
        raise ValidationError("invalid rule_id")
    if finding.rule_version is not None and (
        type(finding.rule_version) is not int or finding.rule_version < 1
    ):
        raise ValidationError("invalid rule_version")
    item_ids = _validate_id_tuple(finding.item_ids, nonempty=True, label="item_ids")
    _validate_id_tuple(finding.relationship_ids, nonempty=False, label="relationship_ids")
    _validate_id_tuple(finding.evidence_ids, nonempty=False, label="evidence_ids")
    _validate_id_tuple(
        finding.context_evidence_ids, nonempty=False, label="context_evidence_ids"
    )
    if type(finding.explanation) is not str or not finding.explanation.strip():
        raise ValidationError("invalid explanation")

    # Referenzintegrität gegen den übergebenen Snapshot (Phase-6-Semantik
    # plus Phase-7-Regel für context_evidence_ids).
    item_set = {item["item_id"] for item in canonical.items}
    evidence_set = {ev["evidence_id"] for ev in canonical.evidence}
    rel_map = {rel["relationship_id"]: rel for rel in canonical.relationships}
    for item_id in item_ids:
        if item_id not in item_set:
            raise ValidationError("finding references an unknown item")
    for rel_id in finding.relationship_ids:
        rel = rel_map.get(rel_id)
        if rel is None:
            raise ValidationError("finding references an unknown relationship")
        if rel["status"] != "ACTIVE":
            raise ValidationError("finding references a revoked relationship")
        if rel["source_item_id"] not in item_ids or rel["target_item_id"] not in item_ids:
            raise ValidationError("finding relationship endpoints are not covered by item_ids")
    for ev_id in finding.evidence_ids:
        if ev_id not in evidence_set:
            raise ValidationError("finding references an unknown evidence")
    for ev_id in finding.context_evidence_ids:
        if ev_id not in evidence_set:
            raise ValidationError("finding references an unknown context evidence")


def _validate_conflict_report(
    conflict_report: Any,
    task_id: str,
    source: str,
    sequence: int,
    canonical: _CanonicalSnapshot,
) -> ConflictReport:
    if type(conflict_report) is not ConflictReport:
        raise ValidationError("conflict_report must be a ConflictReport")
    if type(conflict_report.task_id) is not str or not conflict_report.task_id.strip():
        raise ValidationError("invalid conflict_report task_id")
    if conflict_report.task_id != task_id:
        raise ValidationError("conflict_report belongs to a different task")
    if (
        type(conflict_report.snapshot_source) is not str
        or conflict_report.snapshot_source not in _SNAPSHOT_SOURCES
    ):
        raise ValidationError("invalid conflict_report snapshot_source")
    if conflict_report.snapshot_source != source:
        raise ValidationError("conflict_report snapshot_source mismatch")
    if type(conflict_report.snapshot_sequence) is not int:
        raise ValidationError("invalid conflict_report snapshot_sequence")
    if conflict_report.snapshot_sequence != sequence:
        raise ValidationError("conflict_report snapshot_sequence mismatch")
    findings = conflict_report.findings
    if type(findings) is not tuple:
        raise ValidationError("conflict_report findings must be a tuple")
    previous_key: tuple | None = None
    for finding in findings:
        _validate_finding(finding, canonical)
        key = _finding_sort_key(finding)
        if previous_key is not None and key < previous_key:
            raise ValidationError("conflict findings are not in canonical order")
        previous_key = key
    return conflict_report


# ---------------------------------------------------------------------------
# AnalysisBinding-Validierung (Abschnitt 8.2)
# ---------------------------------------------------------------------------


def _validate_result_entry(
    entry: Any,
    analysis_id: str,
    start_item_id: str,
    canonical: _CanonicalSnapshot,
) -> None:
    expected_type = DependencyResult if analysis_id == "dependencies" else ImpactResult
    if type(entry) is not expected_type:
        raise ValidationError("analysis result entry type does not match analysis_id")
    item_key = "item_id" if analysis_id == "dependencies" else "affected_item_id"
    if not _is_nonempty_str(getattr(entry, item_key)):
        raise ValidationError("invalid result item reference")
    distance = entry.distance
    if type(distance) is not int or distance < 1:
        raise ValidationError("invalid distance")
    for container, label in (
        (entry.path_item_ids, "path_item_ids"),
        (entry.path_relationship_ids, "path_relationship_ids"),
    ):
        if type(container) is not tuple:
            raise ValidationError(f"{label} must be a tuple")
        for element in container:
            if type(element) is not str or not element.strip():
                raise ValidationError(f"{label} elements must be non-empty strings")
    if len(entry.path_relationship_ids) != distance or len(entry.path_item_ids) != distance + 1:
        raise ValidationError("path length invariants violated")
    if entry.path_item_ids[0] != start_item_id:
        raise ValidationError("path does not start at start_item_id")
    if entry.path_item_ids[-1] != getattr(entry, item_key):
        raise ValidationError("path does not end at the result item")

    item_set = {item["item_id"] for item in canonical.items}
    rel_map = {rel["relationship_id"]: rel for rel in canonical.relationships}
    for path_item in entry.path_item_ids:
        if path_item not in item_set:
            raise ValidationError("path references an unknown item")

    symmetric = {"RELATES_TO", "CONTRADICTS"}
    directed = {"DEPENDS_ON", "REQUIRES"}
    for index, rel_id in enumerate(entry.path_relationship_ids):
        rel = rel_map.get(rel_id)
        if rel is None:
            raise ValidationError("path references an unknown relationship")
        if rel["status"] != "ACTIVE":
            raise ValidationError("path references a revoked relationship")
        a, b = entry.path_item_ids[index], entry.path_item_ids[index + 1]
        rt = rel["relation_type"]
        if rt in directed:
            if analysis_id == "dependencies":
                connected = rel["source_item_id"] == a and rel["target_item_id"] == b
            else:
                connected = rel["target_item_id"] == a and rel["source_item_id"] == b
        elif rt in symmetric:
            connected = {rel["source_item_id"], rel["target_item_id"]} == {a, b}
        else:
            raise IntegrityViolation("relationship type outside the Phase-5 vocabulary")
        if not connected:
            raise ValidationError("path relationship does not connect the path items")


def _validate_analysis_bindings(
    bindings: Any,
    task_id: str,
    source: str,
    sequence: int,
    canonical: _CanonicalSnapshot,
) -> tuple[AnalysisBinding, ...]:
    try:
        raw = tuple(bindings)
    except Exception as exc:
        raise ValidationError("analysis_bindings must be a finite iterable") from exc
    validated: list[AnalysisBinding] = []
    seen_refs: set[str] = set()
    for binding in raw:
        if type(binding) is not AnalysisBinding:
            raise ValidationError("analysis bindings must be AnalysisBinding objects")
        for name in ("analysis_ref", "start_item_id", "task_id"):
            if not _is_nonempty_str(getattr(binding, name)):
                raise ValidationError(f"invalid binding {name}")
        if type(binding.analysis_id) is not str or binding.analysis_id not in ("dependencies", "impact"):
            raise ValidationError("invalid binding analysis_id")
        if (
            type(binding.snapshot_source) is not str
            or binding.snapshot_source not in _SNAPSHOT_SOURCES
        ):
            raise ValidationError("invalid binding snapshot_source")
        if type(binding.snapshot_sequence) is not int:
            raise ValidationError("invalid binding snapshot_sequence")
        if not isinstance(binding.result, AnalysisResult):
            raise ValidationError("binding result must be an AnalysisResult")
        if type(binding.result.results) is not tuple:
            raise ValidationError("binding result results must be a tuple")
        if binding.result.analysis_id != binding.analysis_id:
            raise ValidationError("binding analysis_id does not match result")
        if binding.result.start_item_id != binding.start_item_id:
            raise ValidationError("binding start_item_id does not match result")
        if type(binding.result.complete) is not bool:
            raise ValidationError("invalid result complete flag")
        if binding.task_id != task_id:
            raise ValidationError("binding belongs to a different task")
        if binding.snapshot_source != source or binding.snapshot_sequence != sequence:
            raise ValidationError("binding snapshot provenance mismatch")
        if binding.analysis_ref in seen_refs:
            raise ValidationError("duplicate analysis_ref")
        seen_refs.add(binding.analysis_ref)
        for entry in binding.result.results:
            _validate_result_entry(entry, binding.analysis_id, binding.result.start_item_id, canonical)
        validated.append(binding)
    return tuple(sorted(validated, key=lambda b: b.analysis_ref))


# ---------------------------------------------------------------------------
# Prädikate (Abschnitte 7.2, 8.4)
# ---------------------------------------------------------------------------


def _eval_condition(condition: PolicyCondition, ctx: _EvalContext) -> str:
    params = condition.params
    predicate = condition.predicate

    if predicate == "item_status_is":
        item = ctx.items_by_id.get(params["item_id"])
        if item is None:
            return "NOT_EVALUABLE"
        return "SATISFIED" if item["status"] == params["status"] else "NOT_SATISFIED"

    if predicate == "item_type_is":
        item = ctx.items_by_id.get(params["item_id"])
        if item is None:
            return "NOT_EVALUABLE"
        return "SATISFIED" if item["item_type"] == params["item_type"] else "NOT_SATISFIED"

    if predicate == "item_has_relation":
        item_id = params["item_id"]
        if item_id not in ctx.items_by_id:
            return "NOT_EVALUABLE"
        direction = params["direction"]
        for rel in ctx.rels_by_item.get(item_id, ()):
            if rel["status"] != "ACTIVE" or rel["relation_type"] != params["relation_type"]:
                continue
            if direction == "source" and rel["source_item_id"] != item_id:
                continue
            if direction == "target" and rel["target_item_id"] != item_id:
                continue
            return "SATISFIED"
        return "NOT_SATISFIED"

    if predicate == "item_has_evidence_relation":
        item_id = params["item_id"]
        if item_id not in ctx.items_by_id:
            return "NOT_EVALUABLE"
        for link in ctx.links_by_item.get(item_id, ()):
            if link["relation"] == params["relation"]:
                return "SATISFIED"
        return "NOT_SATISFIED"

    if predicate == "relationship_status_is":
        rel = ctx.rels_by_id.get(params["relationship_id"])
        if rel is None:
            return "NOT_EVALUABLE"
        return "SATISFIED" if rel["status"] == params["status"] else "NOT_SATISFIED"

    if predicate == "task_status_is":
        return "SATISFIED" if ctx.view.task["status"] == params["status"] else "NOT_SATISFIED"

    if predicate == "conflict_finding_exists":
        if ctx.findings is None:
            return "NOT_EVALUABLE"
        wanted_kind = params["conflict_kind"]
        wanted_item = params.get("item_id")
        for finding in ctx.findings:
            if finding.conflict_kind != wanted_kind:
                continue
            if wanted_item is not None and wanted_item not in finding.item_ids:
                continue
            return "SATISFIED"
        return "NOT_SATISFIED"

    if predicate in ("impact_candidate_exists", "dependency_distance_lte"):
        binding = ctx.bindings_by_ref.get(params["analysis_ref"])
        if binding is None:
            return "NOT_EVALUABLE"
        required = "impact" if predicate == "impact_candidate_exists" else "dependencies"
        result = binding.result
        if result.analysis_id != required:
            return "NOT_EVALUABLE"
        if predicate == "impact_candidate_exists":
            relation_types = params.get("relation_types")
            if relation_types is None:
                hit = len(result.results) > 0
            else:
                allowed = set(relation_types)
                hit = any(
                    any(
                        ctx.rels_by_id[rel_id]["relation_type"] in allowed
                        for rel_id in entry.path_relationship_ids
                    )
                    for entry in result.results
                )
        else:
            max_depth = params["max_depth"]
            hit = any(entry.distance <= max_depth for entry in result.results)
        if hit:
            return "SATISFIED"
        return "NOT_SATISFIED" if result.complete else "NOT_EVALUABLE"

    raise PolicyEvaluationError("", 0, "", 0)  # unerreichbar: Katalog geschlossen


# ---------------------------------------------------------------------------
# Aggregation (Abschnitt 7.3)
# ---------------------------------------------------------------------------


def aggregate_condition_states(condition_states: tuple) -> str:
    """Vorrangregel: CONFLICTING > NOT_SATISFIED > NOT_EVALUABLE > SATISFIED."""
    states = set(condition_states)
    for state in states:
        if state not in _CONDITION_STATES:
            raise ValidationError("invalid condition state")
    if "CONFLICTING" in states:
        return "CONFLICTING"
    if "NOT_SATISFIED" in states:
        return "NOT_SATISFIED"
    if "NOT_EVALUABLE" in states:
        return "NOT_EVALUABLE"
    return "SATISFIED"


# ---------------------------------------------------------------------------
# Proposal-Erzeugung (Phase 7.2 §6–§9)
# ---------------------------------------------------------------------------


def _supporting_rule_sort_key(rule: SupportingRule) -> tuple:
    return (rule.policy_id, rule.policy_version, rule.rule_id, rule.rule_version)


def _proposal_content(proposal: ActionProposal) -> dict[str, Any]:
    """Vollständiger kanonischer Proposal-Inhalt ohne ID/Fingerprint/
    approval_status (Phase 7.2 §9.2)."""
    return {
        "task_id": proposal.task_id,
        "snapshot_source": proposal.snapshot_source,
        "snapshot_sequence": proposal.snapshot_sequence,
        "supporting_rules": [
            {
                "policy_id": rule.policy_id,
                "policy_version": rule.policy_version,
                "rule_id": rule.rule_id,
                "rule_version": rule.rule_version,
                "outcome": rule.outcome,
                "priority": rule.priority,
            }
            for rule in proposal.supporting_rules
        ],
        "operation": proposal.operation,
        "item_id": proposal.item_id,
        "target_status": proposal.target_status,
        "expected_version": proposal.expected_version,
        "requires_evidence": proposal.requires_evidence,
        "requires_reason": proposal.requires_reason,
        "preconditions": list(proposal.preconditions),
        "limitations": list(proposal.limitations),
        "explanation": proposal.explanation,
        "proposal_basis": proposal.proposal_basis,
        "proposal_text_version": proposal.proposal_text_version,
    }


def _finalize_proposal(fields: dict[str, Any]) -> ActionProposal:
    """Fingerprint/ID berechnen und ActionProposal montieren."""
    partial = ActionProposal(
        proposal_id="",
        proposal_fingerprint="",
        approval_status="PENDING",
        **fields,
    )
    fingerprint = request_hash(_proposal_content(partial))
    proposal_id = "proposal:" + request_hash(
        {"domain": "rsm.phase7.proposal_id.v1", "proposal_fingerprint": fingerprint}
    )
    return replace(
        partial, proposal_id=proposal_id, proposal_fingerprint=fingerprint
    )


def _proposal_limitations(
    *,
    has_conflict_report: bool,
    has_bindings: bool,
    has_unevaluable: bool,
    has_conflicting: bool,
    basis: str,
) -> tuple[str, ...]:
    """Generierungsregeln Phase 7.2 §8.3 — sortiert, dedupliziert."""
    contributions = {
        _LIM_TRANSITION_UNCHECKED,
        _LIM_PROPOSAL_INERT,
    }
    if not has_conflict_report:
        contributions.add(_LIM_NO_CONFLICT_REPORT)
    if not has_bindings:
        contributions.add(_LIM_NO_BINDINGS)
    if has_unevaluable:
        contributions.add(_LIM_NOT_EVALUABLE)
    if has_conflicting:
        contributions.add(_LIM_CONFLICTING)
    if basis == "HISTORICAL_CONTEXT":
        contributions.add(_LIM_HISTORICAL)
    return tuple(sorted(contributions))


def _generate_proposals(
    *,
    task_id: str,
    source: str,
    sequence: int,
    basis: str,
    matched: tuple[OutcomeRecord, ...],
    rules_by_key: dict[tuple[str, int, str, int], PolicyRule],
    item_versions: dict[str, int],
    has_conflict_report: bool,
    has_bindings: bool,
    has_unevaluable: bool,
    has_conflicting: bool,
) -> tuple[ActionProposal, ...]:
    """Deterministische Proposal-Erzeugung (Phase 7.2 §6.1).

    Läuft nur nach eindeutiger Outcome-Auflösung; ``AMBIGUOUS_RULE_SET`` geht
    der Gruppierung immer vor. Reine Funktion über dem Evaluationskontext.
    """
    outcomes = {record.outcome for record in matched}
    if len(outcomes) != 1:
        return ()
    outcome = next(iter(outcomes))
    target_status = _ACTION_OUTCOME_TARGET.get(outcome)
    if target_status is None:
        # "NO_ACTION" oder unbekanntes Outcome → kein Proposal
        return ()

    # Gruppen: Aktionsparameter-Menge → unterstützende Regeln
    groups: dict[tuple, list[tuple[PolicyRule, OutcomeRecord]]] = {}
    for record in matched:
        rule = rules_by_key[
            (record.policy_id, record.policy_version, record.rule_id, record.rule_version)
        ]
        if rule.action_template is None:
            continue
        template = rule.action_template
        expected_version = item_versions[template.item_id]
        key = (
            template.operation,
            template.item_id,
            target_status,
            expected_version,
            template.requires_evidence,
            template.requires_reason,
        )
        groups.setdefault(key, []).append((rule, record))

    limitations = _proposal_limitations(
        has_conflict_report=has_conflict_report,
        has_bindings=has_bindings,
        has_unevaluable=has_unevaluable,
        has_conflicting=has_conflicting,
        basis=basis,
    )

    proposals: list[ActionProposal] = []
    for key in sorted(groups):
        operation, item_id, group_target, expected_version, req_ev, req_reason = key
        members = groups[key]
        supporting = tuple(
            sorted(
                (
                    SupportingRule(
                        policy_id=record.policy_id,
                        policy_version=record.policy_version,
                        rule_id=record.rule_id,
                        rule_version=record.rule_version,
                        outcome=record.outcome,
                        priority=rule.priority,
                    )
                    for rule, record in members
                ),
                key=_supporting_rule_sort_key,
            )
        )
        # Dedup über die SupportingRule-Identität (kanonisch sortiert)
        supporting = tuple(
            dict.fromkeys(supporting)
        )
        descriptions: list[str] = []
        seen_desc: set[str] = set()
        for rule, _record in sorted(
            members, key=lambda pair: (
                pair[1].policy_id,
                pair[1].policy_version,
                pair[1].rule_id,
                pair[1].rule_version,
            )
        ):
            if rule.description not in seen_desc:
                seen_desc.add(rule.description)
                descriptions.append(rule.description)
        try:
            proposals.append(
                _finalize_proposal(
                    {
                        "task_id": task_id,
                        "snapshot_source": source,
                        "snapshot_sequence": sequence,
                        "supporting_rules": supporting,
                        "operation": operation,
                        "item_id": item_id,
                        "target_status": group_target,
                        "expected_version": expected_version,
                        "requires_evidence": req_ev,
                        "requires_reason": req_reason,
                        "preconditions": (),
                        "limitations": limitations,
                        "explanation": " | ".join(descriptions),
                        "proposal_basis": basis,
                        "proposal_text_version": PROPOSAL_TEXT_VERSION,
                    }
                )
            )
        except Exception as exc:
            first = supporting[0]
            raise PolicyEvaluationError(
                first.policy_id,
                first.policy_version,
                first.rule_id,
                first.rule_version,
            ) from exc
    return tuple(proposals)


# ---------------------------------------------------------------------------
# Report-Montage und report_id (Abschnitte 9, 9.3)
# ---------------------------------------------------------------------------


def _rule_sort_key(rule: PolicyRule) -> tuple:
    return (rule.rule_id, rule.rule_version)


def _policy_sort_key(policy: Policy) -> tuple:
    return (policy.policy_id, policy.policy_version)


def _evaluation_sort_key(ev: RuleEvaluation) -> tuple:
    return (ev.policy_id, ev.policy_version, ev.rule_id, ev.rule_version)


def _outcome_sort_key(outcome: OutcomeRecord) -> tuple:
    return (outcome.policy_id, outcome.policy_version, outcome.rule_id, outcome.rule_version)


def _evaluate_rule(
    policy: Policy,
    rule: PolicyRule,
    ctx: _EvalContext,
) -> RuleEvaluation:
    try:
        condition_states = tuple(
            ConditionStateRecord(
                predicate=condition.predicate,
                subject=condition.subject,
                params=copy.deepcopy(condition.params),
                state=_eval_condition(condition, ctx),
                detail=_DETAIL_EMPTY,
            )
            for condition in rule.conditions
        )
        rule_result = aggregate_condition_states(
            tuple(state.state for state in condition_states)
        )
    except RSMError:
        raise
    except Exception as exc:
        raise PolicyEvaluationError(
            policy.policy_id, policy.policy_version, rule.rule_id, rule.rule_version
        ) from exc
    return RuleEvaluation(
        policy_id=policy.policy_id,
        policy_version=policy.policy_version,
        rule_id=rule.rule_id,
        rule_version=rule.rule_version,
        condition_states=condition_states,
        rule_result=rule_result,
        outcome=rule.outcome if rule_result == "SATISFIED" else None,
        priority=rule.priority,
    )


def _canon(value: Any) -> Any:
    """Dataclass/NamedTuple → dict, tuple/list → list, dict → dict (reine Projektion)."""
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: _canon(getattr(value, f.name)) for f in fields(value)}
    if isinstance(value, tuple) and hasattr(value, "_fields"):
        return {name: _canon(getattr(value, name)) for name in value._fields}
    if isinstance(value, tuple):
        return [_canon(item) for item in value]
    if isinstance(value, list):
        return [_canon(item) for item in value]
    if isinstance(value, dict):
        return {key: _canon(item) for key, item in value.items()}
    return value


def evaluate_policy(
    *,
    task_id: str,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    policies: Iterable[Policy],
    conflict_report: ConflictReport | None = None,
    analysis_bindings: Iterable[AnalysisBinding] = (),
) -> DecisionReport:
    """Deterministische Policy-Evaluation gemäß Spezifikation Revision 1.17."""
    # 1. Parameter-Grundtypen
    if type(task_id) is not str or not task_id.strip():
        raise ValidationError("invalid task_id")

    # 2. policies materialisieren
    try:
        raw_policies = tuple(policies)
    except Exception as exc:
        raise ValidationError("policies must be a finite iterable") from exc

    # 3. Policies validieren und registrieren (vor Snapshot-Laden)
    registered = _register_policies(raw_policies)

    # 4. Snapshot validieren, isolierte kanonische Kopie + Sichten ableiten
    canonical, source, sequence = _load_snapshot(snapshot)
    if canonical.task["task_id"] != task_id:
        raise ValidationError("task_id does not match the snapshot task")
    _technical_view = _build_technical_view(canonical)  # 6.2: technische Sicht

    # 5. Template-Ziel-Items gegen Snapshot und technische Sicht (7.2 §4.2)
    _validate_template_targets(registered, canonical, _technical_view)

    # 6. Optionale Analyse-Inputs validieren
    validated_report = (
        _validate_conflict_report(conflict_report, task_id, source, sequence, canonical)
        if conflict_report is not None
        else None
    )
    validated_bindings = _validate_analysis_bindings(
        analysis_bindings, task_id, source, sequence, canonical
    )

    ctx = _build_eval_context(
        canonical, source, sequence, task_id, validated_report, validated_bindings
    )

    # 6. Evaluation (reine Funktion, keine Seiteneffekte)
    evaluations: list[RuleEvaluation] = []
    matched: list[OutcomeRecord] = []
    unevaluable: list[UnevaluableRecord] = []
    conflicting: list[ConflictingRecord] = []
    policy_outcomes: list[PolicyOutcomeRecord] = []
    skipped: list[SkippedPolicy] = []

    active_policies = sorted(
        (p for p in registered if p.status == "ACTIVE"), key=_policy_sort_key
    )
    for policy in registered:
        if policy.status == "RETIRED":
            skipped.append(
                SkippedPolicy(
                    policy_id=policy.policy_id,
                    policy_version=policy.policy_version,
                    status="RETIRED",
                    reason=_REASON_RETIRED,
                )
            )

    for policy in active_policies:
        satisfied_refs: list[MatchedRuleRef] = []
        satisfied_ids: list[tuple[str, int]] = []
        policy_matched: list[OutcomeRecord] = []
        for rule in sorted(policy.rules, key=_rule_sort_key):
            evaluation = _evaluate_rule(policy, rule, ctx)
            evaluations.append(evaluation)
            if evaluation.rule_result == "SATISFIED":
                satisfied_refs.append(
                    MatchedRuleRef(
                        rule_id=rule.rule_id,
                        rule_version=rule.rule_version,
                        outcome=rule.outcome,
                        priority=rule.priority,
                    )
                )
                satisfied_ids.append((rule.rule_id, rule.rule_version))
                policy_matched.append(
                    OutcomeRecord(
                        policy_id=policy.policy_id,
                        policy_version=policy.policy_version,
                        rule_id=rule.rule_id,
                        rule_version=rule.rule_version,
                        outcome=rule.outcome,
                        priority=rule.priority,
                    )
                )
            elif evaluation.rule_result == "NOT_EVALUABLE":
                predicates = _first_occurrence_predicates(
                    evaluation, "NOT_EVALUABLE"
                )
                unevaluable.append(
                    UnevaluableRecord(
                        policy_id=policy.policy_id,
                        policy_version=policy.policy_version,
                        rule_id=rule.rule_id,
                        rule_version=rule.rule_version,
                        not_evaluable_predicates=predicates,
                        detail=_DETAIL_NOT_EVALUABLE,
                    )
                )
            elif evaluation.rule_result == "CONFLICTING":
                predicates = _first_occurrence_predicates(evaluation, "CONFLICTING")
                conflicting.append(
                    ConflictingRecord(
                        policy_id=policy.policy_id,
                        policy_version=policy.policy_version,
                        rule_id=rule.rule_id,
                        rule_version=rule.rule_version,
                        conflicting_predicates=predicates,
                        detail=_DETAIL_CONFLICTING,
                    )
                )
        satisfied_refs.sort(key=lambda r: (r.rule_id, r.rule_version))
        satisfied_ids = sorted(set(satisfied_ids))
        policy_matched.sort(key=_outcome_sort_key)
        matched.extend(policy_matched)
        if not satisfied_refs:
            policy_outcome = "NO_MATCHING_RULE"
        else:
            outcomes = {ref.outcome for ref in satisfied_refs}
            policy_outcome = (
                next(iter(outcomes)) if len(outcomes) == 1 else "AMBIGUOUS_RULE_SET"
            )
        policy_outcomes.append(
            PolicyOutcomeRecord(
                policy_id=policy.policy_id,
                policy_version=policy.policy_version,
                status="ACTIVE",
                satisfied_rule_ids=tuple(satisfied_ids),
                policy_outcome=policy_outcome,
                matched_rule_refs=tuple(satisfied_refs),
            )
        )

    evaluations.sort(key=_evaluation_sort_key)
    matched.sort(key=_outcome_sort_key)
    unevaluable.sort(key=lambda r: (r.policy_id, r.policy_version, r.rule_id, r.rule_version))
    conflicting.sort(key=lambda r: (r.policy_id, r.policy_version, r.rule_id, r.rule_version))
    skipped.sort(key=lambda r: (r.policy_id, r.policy_version))

    # Ambiguitäten (Abschnitt 9): POLICY je intern ambiguer Policy,
    # REPORT genau dann, wenn globale outcome-Werte ≥ 2 verschiedene annehmen.
    ambiguities: list[AmbiguityRecord] = []
    for policy in active_policies:
        policy_records = [
            o for o in matched
            if o.policy_id == policy.policy_id and o.policy_version == policy.policy_version
        ]
        if len({o.outcome for o in policy_records}) >= 2:
            ambiguities.append(
                AmbiguityRecord(
                    scope="POLICY",
                    policy_id=policy.policy_id,
                    policy_version=policy.policy_version,
                    candidates=tuple(policy_records),
                )
            )
    if len({o.outcome for o in matched}) >= 2:
        ambiguities.append(
            AmbiguityRecord(
                scope="REPORT",
                policy_id=None,
                policy_version=None,
                candidates=tuple(matched),
            )
        )
    ambiguities.sort(
        key=lambda a: (
            a.scope,
            a.policy_id if a.policy_id is not None else "",
            a.policy_version if a.policy_version is not None else 0,
        )
    )

    # 7. Proposal-Erzeugung (7.2 §6.1) — nach Outcome-Auflösung, vor Montage
    rules_by_key = {
        (p.policy_id, p.policy_version, r.rule_id, r.rule_version): r
        for p in active_policies
        for r in p.rules
    }
    basis = "CURRENT_SNAPSHOT" if isinstance(snapshot, Snapshot) else "HISTORICAL_CONTEXT"
    try:
        proposals = _generate_proposals(
            task_id=task_id,
            source=source,
            sequence=sequence,
            basis=basis,
            matched=tuple(matched),
            rules_by_key=rules_by_key,
            item_versions=_technical_view.item_versions,
            has_conflict_report=validated_report is not None,
            has_bindings=bool(validated_bindings),
            has_unevaluable=bool(unevaluable),
            has_conflicting=bool(conflicting),
        )
    except RSMError:
        raise
    except Exception as exc:
        raise PolicyEvaluationError("", 0, "", 0) from exc

    report_limitations = (
        (_LIMITATION_REPORT_BASE, _LIMITATION_REPORT_PROPOSALS)
        if proposals
        else (_LIMITATION_REPORT_BASE,)
    )

    policy_set = tuple(
        sorted(
            {(p.policy_id, p.policy_version, p.status) for p in registered},
            key=lambda t: (t[0], t[1], t[2]),
        )
    )

    report_body = DecisionReport(
        report_id="",
        task_id=task_id,
        snapshot_source=source,
        snapshot_sequence=sequence,
        policy_set=policy_set,
        predicate_catalog_version=POLICY_PREDICATES_VERSION,
        evaluations=tuple(evaluations),
        policy_outcomes=tuple(policy_outcomes),
        matched_outcomes=tuple(matched),
        ambiguities=tuple(ambiguities),
        unevaluable=tuple(unevaluable),
        conflicting=tuple(conflicting),
        skipped_policies=tuple(skipped),
        limitations=report_limitations,
        proposals=proposals,
    )

    # report_id: kanonisches Eingabe-Dokument gemäß 9.3
    report_doc = {
        "decision_report": {
            "task_id": report_body.task_id,
            "snapshot_source": report_body.snapshot_source,
            "snapshot_sequence": report_body.snapshot_sequence,
            "policy_set": report_body.policy_set,
            "predicate_catalog_version": report_body.predicate_catalog_version,
            "evaluations": report_body.evaluations,
            "policy_outcomes": report_body.policy_outcomes,
            "matched_outcomes": report_body.matched_outcomes,
            "ambiguities": report_body.ambiguities,
            "unevaluable": report_body.unevaluable,
            "conflicting": report_body.conflicting,
            "skipped_policies": report_body.skipped_policies,
            "limitations": report_body.limitations,
            "proposals": report_body.proposals,
        },
        "conflict_report": validated_report,
        "analysis_bindings": validated_bindings,
        "predicate_catalog_version": POLICY_PREDICATES_VERSION,
    }
    report_id = request_hash(_canon(report_doc))

    return replace(report_body, report_id=report_id)


def _first_occurrence_predicates(evaluation: RuleEvaluation, state: str) -> tuple[str, ...]:
    """Katalognamen der Conditions im gegebenen Zustand; erste Occurrence
    in deklarierter Condition-Reihenfolge (Dedup-Regel, Abschnitt 9)."""
    seen: set[str] = set()
    result: list[str] = []
    for condition in evaluation.condition_states:
        if condition.state == state and condition.predicate not in seen:
            seen.add(condition.predicate)
            result.append(condition.predicate)
    return tuple(result)
