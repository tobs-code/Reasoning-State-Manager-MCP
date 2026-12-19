from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Iterable, Literal, NamedTuple, Protocol


class ItemType(StrEnum):
    FACT = "FACT"
    HYPOTHESIS = "HYPOTHESIS"
    DECISION = "DECISION"
    CONSTRAINT = "CONSTRAINT"
    OPEN = "OPEN"


class ItemStatus(StrEnum):
    ACTIVE = "ACTIVE"
    UNDER_REVIEW = "UNDER_REVIEW"
    CONFIRMED = "CONFIRMED"
    REJECTED = "REJECTED"
    INVALIDATED = "INVALIDATED"
    RESOLVED = "RESOLVED"


class EvidenceRelation(StrEnum):
    SUPPORTS = "SUPPORTS"
    CONTRADICTS = "CONTRADICTS"
    CONTEXT = "CONTEXT"


class RelationshipType(StrEnum):
    RELATES_TO = "RELATES_TO"
    DEPENDS_ON = "DEPENDS_ON"
    REQUIRES = "REQUIRES"
    CONTRADICTS = "CONTRADICTS"


@dataclass(frozen=True)
class Task:
    task_id: str
    title: str
    status: str
    created_at: str
    updated_at: str
    last_event_seq: int


@dataclass(frozen=True)
class Item:
    item_id: str
    task_id: str
    item_type: str
    status: str
    content: str
    content_revision: int
    metadata: dict[str, Any]
    created_at: str
    updated_at: str
    version: int


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    task_id: str
    kind: str
    locator: str | None
    content: str
    content_hash: str
    provenance: dict[str, Any]
    metadata: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class TransitionProposal:
    item_id: str
    expected_version: int
    current_status: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...]
    allowed: bool = True


@dataclass(frozen=True)
class Snapshot:
    task: dict[str, Any]
    items: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]
    item_evidence: tuple[dict[str, Any], ...]
    relationships: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ContextProvenance:
    source: Literal["projection", "event_log"]
    task_id: str
    event_seq: int | None = None
    event_id: str | None = None


@dataclass(frozen=True)
class ContextTask:
    data: dict[str, Any]
    provenance: ContextProvenance


@dataclass(frozen=True)
class ContextItem:
    data: dict[str, Any]
    provenance: ContextProvenance


@dataclass(frozen=True)
class ContextEvidence:
    data: dict[str, Any]
    provenance: ContextProvenance


@dataclass(frozen=True)
class ContextItemEvidence:
    data: dict[str, Any]
    provenance: ContextProvenance


@dataclass(frozen=True)
class ContextRelationship:
    data: dict[str, Any]
    provenance: ContextProvenance


@dataclass(frozen=True)
class ContextEvent:
    data: dict[str, Any]
    provenance: ContextProvenance


@dataclass(frozen=True)
class ContextSnapshot:
    last_event_seq: int
    items: tuple[ContextItem, ...]
    evidence: tuple[ContextEvidence, ...]
    item_evidence: tuple[ContextItemEvidence, ...]
    relationships: tuple[ContextRelationship, ...]


@dataclass(frozen=True)
class ContextHistory:
    included: bool
    complete: bool
    after_sequence: int
    first_event_seq: int | None
    last_event_seq: int | None
    events: tuple[ContextEvent, ...]


@dataclass(frozen=True)
class ContextObject:
    schema_version: int
    task: ContextTask
    snapshot: ContextSnapshot
    history: ContextHistory


@dataclass(frozen=True)
class HistoricalContextObject:
    schema_version: int
    as_of_sequence: int
    current_watermark: int
    task: ContextTask
    snapshot: ContextSnapshot


@dataclass(frozen=True)
class DependencyResult:
    item_id: str
    distance: int
    path_item_ids: tuple[str, ...]
    path_relationship_ids: tuple[str, ...]


@dataclass(frozen=True)
class ImpactResult:
    affected_item_id: str
    distance: int
    path_item_ids: tuple[str, ...]
    path_relationship_ids: tuple[str, ...]


class AnalysisResult(NamedTuple):
    """Unveränderliches Ergebnisobjekt für Dependency- und Impact-Graph-Analysen."""
    analysis_id: Literal["dependencies", "impact"]
    start_item_id: str
    results: tuple[DependencyResult | ImpactResult, ...]
    complete: bool


@dataclass(frozen=True)
class ReplayResult:
    task_id: str
    event_count: int
    consistent: bool


@dataclass(frozen=True)
class ConflictAnalysisInput:
    """Isolierte, flache Analyse-Eingabe für eine externe Konfliktregel.

    Die Enthaltenen Dicts sind Fachprojektionen ohne Audit-Felder; jede Regel
    erhält pro ``evaluate``-Aufruf eine eigene ``deepcopy`` dieser Struktur.
    """

    task_id: str
    items: tuple[dict[str, Any], ...]
    relationships: tuple[dict[str, Any], ...]
    item_evidence: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class RuleFinding:
    """Von einer externen Konfliktregel gelieferter Konflikthinweis."""

    conflict_kind: str
    item_ids: tuple[str, ...]
    explanation: str
    relationship_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()


class ConflictRule(Protocol):
    """Minimaler Vertrag einer externen Konfliktregel (Phase 6)."""

    rule_id: str
    rule_version: int

    def evaluate(self, snapshot: ConflictAnalysisInput) -> Iterable[RuleFinding]: ...


@dataclass(frozen=True)
class ConflictFinding:
    """Normalisierter, validierter Konflikthinweis im Ergebnisbericht."""

    conflict_kind: str
    detection_basis: str
    item_ids: tuple[str, ...]
    relationship_ids: tuple[str, ...]
    evidence_ids: tuple[str, ...]
    context_evidence_ids: tuple[str, ...]
    rule_id: str | None
    rule_version: int | None
    explanation: str


class ConflictReport(NamedTuple):
    """Deterministischer Ergebnisbericht einer Konfliktanalyse."""

    task_id: str
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int
    findings: tuple[ConflictFinding, ...]


# ---------------------------------------------------------------------------
# Phase 7.1 — Explicit Policy & Decision Layer (Policy Evaluation)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyCondition:
    """Deklarative, evaluierbare Bedingung — festes Prädikaten-Vokabular."""

    predicate: str
    subject: str
    params: dict[str, Any]


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    rule_version: int
    description: str
    conditions: tuple[PolicyCondition, ...]
    outcome: str
    priority: int | None = None


@dataclass(frozen=True)
class Policy:
    policy_id: str
    policy_version: int
    rules: tuple[PolicyRule, ...]
    status: Literal["ACTIVE", "RETIRED"]


@dataclass(frozen=True)
class AnalysisBinding:
    """Caller-deklarierte Provenienz eines AnalysisResult."""

    analysis_ref: str
    analysis_id: Literal["dependencies", "impact"]
    start_item_id: str
    task_id: str
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int
    result: AnalysisResult


@dataclass(frozen=True)
class PolicyAnalysisInput:
    """Predicate-Sicht: nur die für Prädikate freigegebenen Felder."""

    task_id: str
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int
    task: dict[str, Any]
    items: tuple[dict[str, Any], ...]
    relationships: tuple[dict[str, Any], ...]
    item_evidence: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]
    conflict_report: ConflictReport | None
    analysis_bindings: tuple[AnalysisBinding, ...]


ConditionStateValue = Literal["SATISFIED", "NOT_SATISFIED", "NOT_EVALUABLE", "CONFLICTING"]
RuleResultValue = ConditionStateValue


@dataclass(frozen=True)
class ConditionStateRecord:
    predicate: str
    subject: str
    params: dict[str, Any]
    state: ConditionStateValue
    detail: str


@dataclass(frozen=True)
class RuleEvaluation:
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    condition_states: tuple[ConditionStateRecord, ...]
    rule_result: RuleResultValue
    outcome: str | None
    priority: int | None


@dataclass(frozen=True)
class OutcomeRecord:
    """Eine einzelne Outcome-Provenienz (matched_outcomes, AmbiguityRecord.candidates)."""

    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    outcome: str
    priority: int | None


@dataclass(frozen=True)
class AmbiguityRecord:
    scope: Literal["POLICY", "REPORT"]
    policy_id: str | None
    policy_version: int | None
    candidates: tuple[OutcomeRecord, ...]


@dataclass(frozen=True)
class MatchedRuleRef:
    """Einzelne satisfied-Regel-Provenienz innerhalb PolicyOutcomeRecord.matched_rule_refs."""

    rule_id: str
    rule_version: int
    outcome: str
    priority: int | None


@dataclass(frozen=True)
class PolicyOutcomeRecord:
    policy_id: str
    policy_version: int
    status: Literal["ACTIVE"]
    satisfied_rule_ids: tuple[tuple[str, int], ...]
    policy_outcome: str
    matched_rule_refs: tuple[MatchedRuleRef, ...]


@dataclass(frozen=True)
class UnevaluableRecord:
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    not_evaluable_predicates: tuple[str, ...]
    detail: str


@dataclass(frozen=True)
class ConflictingRecord:
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    conflicting_predicates: tuple[str, ...]
    detail: str


@dataclass(frozen=True)
class SkippedPolicy:
    policy_id: str
    policy_version: int
    status: Literal["RETIRED"]
    reason: str


@dataclass(frozen=True)
class DecisionReport:
    report_id: str
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    policy_set: tuple[tuple[str, int, str], ...]
    predicate_catalog_version: int
    evaluations: tuple[RuleEvaluation, ...]
    policy_outcomes: tuple[PolicyOutcomeRecord, ...]
    matched_outcomes: tuple[OutcomeRecord, ...]
    ambiguities: tuple[AmbiguityRecord, ...]
    unevaluable: tuple[UnevaluableRecord, ...]
    conflicting: tuple[ConflictingRecord, ...]
    skipped_policies: tuple[SkippedPolicy, ...]
    limitations: tuple[str, ...]

