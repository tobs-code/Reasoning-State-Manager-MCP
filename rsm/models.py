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
    REQUIREMENT = "REQUIREMENT"
    VERIFICATION = "VERIFICATION"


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
    VERIFIES = "VERIFIES"


class CoverageStatus(StrEnum):
    COVERED = "COVERED"
    UNCOVERED = "UNCOVERED"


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


class GraphAnalysisResult(NamedTuple):
    """Read-only Ergebnis der Item-Graph-Analyse (Phase 10).

    Bündelt das unveränderte ``AnalysisResult`` mit dem Task-Watermark und
    den kanonischen Truncation-Gründen. ``evaluated_at_sequence`` und
    ``incomplete_reasons`` stammen aus demselben Read-Snapshot wie die
    analysierten Daten; ``incomplete_reasons`` ist genau dann leer, wenn
    ``result.complete`` wahr ist.
    """
    result: AnalysisResult
    evaluated_at_sequence: int
    incomplete_reasons: tuple[str, ...]


@dataclass(frozen=True)
class CoverageLink:
    """Aktive direkte Relationship zwischen ausgewählter Requirement und Verification."""
    relationship_id: str
    verification_item_id: str
    source_item_id: str
    target_item_id: str


@dataclass(frozen=True)
class RequirementCoverage:
    """Struktureller Coverage-Status einer explizit ausgewählten Requirement."""
    requirement_item_id: str
    status: CoverageStatus
    links: tuple[CoverageLink, ...]


class CoverageReport(NamedTuple):
    """Read-only Ergebnis der strukturellen Coverage-Analyse.

    Die Aussage ist auf die explizit übergebenen Requirement-/Verification-IDs
    und den gewählten Relationship-Typ beschränkt. ``evaluated_at_sequence``
    stammt aus demselben Read-Snapshot wie die ausgewerteten Daten.
    """
    task_id: str
    relation_type: str
    verification_item_ids: tuple[str, ...]
    evaluated_at_sequence: int
    requirements: tuple[RequirementCoverage, ...]


class DecisionDependencyState(StrEnum):
    NO_ACTIVE_PREREQUISITES = "NO_ACTIVE_PREREQUISITES"
    ALL_PREREQUISITES_ACTIVE = "ALL_PREREQUISITES_ACTIVE"
    HAS_NON_ACTIVE_PREREQUISITE = "HAS_NON_ACTIVE_PREREQUISITE"


@dataclass(frozen=True)
class PrerequisiteAssessment:
    """Strukturelle Auswertung einer aktiven direkten REQUIRES-Voraussetzung."""
    relationship_id: str
    prerequisite_item_id: str
    prerequisite_status: ItemStatus
    finding: Literal["DECISION_HAS_NON_ACTIVE_PREREQUISITE"] | None


@dataclass(frozen=True)
class DecisionDependencyValidity:
    """Read-only Statusauswertung einer Entscheidung und ihrer Voraussetzungen."""
    decision_item_id: str
    decision_status: ItemStatus
    state: DecisionDependencyState
    prerequisites: tuple[PrerequisiteAssessment, ...]


class DependencyValidityReport(NamedTuple):
    """Read-only Ergebnis der Dependency Validity Analysis.

    Die Aussage beschränkt sich auf aktive direkte REQUIRES-Relationships von
    DECISION-Items zu ihren Voraussetzungen. ``evaluated_at_sequence`` stammt
    aus demselben Read-Snapshot wie die ausgewerteten Daten.
    """
    task_id: str
    relation_type: RelationshipType
    evaluated_at_sequence: int
    decisions: tuple[DecisionDependencyValidity, ...]


# ---------------------------------------------------------------------------
# Coverage Completeness Analysis
# ---------------------------------------------------------------------------


class RequirementCoverageState(StrEnum):
    """Struktureller Coverage-Zustand eines REQUIREMENT-Items."""
    COVERED = "COVERED"
    UNCOVERED = "UNCOVERED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class NonconformingVerifiesReason(StrEnum):
    """Grund, warum eine aktive VERIFIES-Edge nicht konform ist."""
    NOT_VERIFICATION_TO_REQUIREMENT = "NOT_VERIFICATION_TO_REQUIREMENT"


@dataclass(frozen=True)
class CoverageVerificationLink:
    """Aktive, konforme VERIFIES-Edge (VERIFICATION -> REQUIREMENT).

    ``verification_status`` ist der exakte ItemStatus der Verification; die
    Coverage-Wirkung ist daraus abgeleitet (CONFIRMED = zählt,
    ACTIVE/UNDER_REVIEW = pending, übrige = nicht zählend).
    """
    relationship_id: str
    verification_item_id: str
    verification_status: ItemStatus
    source_item_id: str
    target_item_id: str


@dataclass(frozen=True)
class NonconformingVerifiesLink:
    """Aktive VERIFIES-Edge ohne VERIFICATION -> REQUIREMENT-Endpoint-Muster.

    ``source_item_type``/``target_item_type`` sind ItemType-Enums (nach
    Integritätsprüfung auf ``_ITEM_TYPE_VALUES``).
    """
    relationship_id: str
    source_item_id: str
    target_item_id: str
    source_item_type: ItemType
    target_item_type: ItemType
    reason: NonconformingVerifiesReason


@dataclass(frozen=True)
class RequirementCoverageEntry:
    """Inventar- und Coverage-Eintrag eines REQUIREMENT-Items."""
    requirement_item_id: str
    requirement_status: ItemStatus
    state: RequirementCoverageState
    links: tuple[CoverageVerificationLink, ...]


class CoverageCompletenessReport(NamedTuple):
    """Read-only Ergebnis der Coverage Completeness Analysis.

    Das Inventar umfasst ausschließlich registrierte REQUIREMENT-Items des
    Tasks; eine Aussage über nicht registrierte, externe Anforderungen ist
    nicht möglich. ``COVERED`` bedeutet „bestätigte Verifikations-Verknüpfung
    existiert" — keine Aussage über fachliche Erfüllung oder Wahrheit.
    ``evaluated_at_sequence`` stammt aus demselben Read-Snapshot wie die
    ausgewerteten Daten.
    """
    task_id: str
    relation_type: RelationshipType
    evaluated_at_sequence: int
    requirement_count: int
    assessed_count: int
    covered_count: int
    uncovered_count: int
    not_applicable_count: int
    requirements: tuple[RequirementCoverageEntry, ...]
    nonconforming_links: tuple[NonconformingVerifiesLink, ...]


@dataclass(frozen=True)
class ForkLinkMapping:
    """Persistierte Zuordnung eines Item-Evidence-Links."""

    source_item_id: str
    source_evidence_id: str
    relation: str
    fork_item_id: str
    fork_evidence_id: str


@dataclass(frozen=True)
class ForkProvenance:
    """Projektionssicht der Fork-Provenienz; kein Integritätsnachweis."""

    fork_task_id: str
    source_task_id: str
    source_sequence: int
    forked_at: str
    schema_version: int
    item_id_map: dict[str, str]
    evidence_id_map: dict[str, str]
    relationship_id_map: dict[str, str]
    link_map: tuple[ForkLinkMapping, ...]


@dataclass(frozen=True)
class ReplayResult:
    task_id: str
    event_count: int
    consistent: bool


class TaskListPage(NamedTuple):
    """Read-only Ergebnis eines ``list_tasks``-Keyset-Seitenabrufs.

    ``tasks`` enthält höchstens ``limit`` Einträge; ``has_more`` signalisiert,
    dass innerhalb desselben Read-Snapshots mindestens eine weitere Zeile
    existiert. Die ``limit + 1``-Sondenzeile ist bereits entfernt.
    """

    tasks: tuple[dict[str, Any], ...]
    has_more: bool


class ReplayRecord(NamedTuple):
    """Read-only Ergebnis der Core-Idempotenz-Replay-Probe (Schritt 2).

    ``response`` ist die unverändert gespeicherte Core-Response-Entity.
    ``executed_at_sequence`` ist ``None``, solange Records keinen
    versionierten Response-Wrapper tragen (Legacy-Format); die
    Wrapper-Auswertung ist Aufgabe eines späteren Implementierungsschritts.
    """

    operation: str
    key: str
    request_hash: str
    response: dict[str, Any]
    executed_at_sequence: int | None = None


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
class ActionTemplate:
    """Deklarative Aktionsbeschreibung an einer Policy-Regel (Phase 7.2)."""

    operation: Literal["TRANSITION_ITEM"]
    item_id: str
    requires_evidence: bool = False
    requires_reason: bool = True


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    rule_version: int
    description: str
    conditions: tuple[PolicyCondition, ...]
    outcome: str
    priority: int | None = None
    action_template: ActionTemplate | None = None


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
class SupportingRule:
    """Provenienz einer Regel, die ein Proposal mit trägt (Phase 7.2)."""

    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    outcome: str
    priority: int | None


@dataclass(frozen=True)
class ActionProposal:
    """Beschreibender Aktionsvorschlag aus der Policy-Evaluation (Phase 7.2)."""

    proposal_id: str
    proposal_fingerprint: str
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    supporting_rules: tuple[SupportingRule, ...]
    operation: str
    item_id: str
    target_status: str
    expected_version: int
    requires_evidence: bool
    requires_reason: bool
    preconditions: tuple[str, ...]
    limitations: tuple[str, ...]
    explanation: str
    proposal_basis: Literal["CURRENT_SNAPSHOT", "HISTORICAL_CONTEXT"]
    proposal_text_version: int
    approval_status: Literal["PENDING"] = "PENDING"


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
    proposals: tuple[ActionProposal, ...] = ()


# ---------------------------------------------------------------------------
# Phase 7.3 — Simulation / Dry-Run (Master Rev 1.22, §11)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SimulatedChange:
    """Eine hypothetische Zustandsänderung für die Simulation (Master §11.1)."""

    sequence: int
    operation: Literal["TRANSITION_ITEM"]
    item_id: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...] = ()


@dataclass(frozen=True)
class NotVerifiedRecord:
    """Einschränkungsbefund: eine reale Core-Voraussetzung kann durch die
    Simulation nicht garantiert werden (Master §11.3, SIMULATION_CHECKS_KATALOG)."""

    check: str
    detail: str


@dataclass(frozen=True)
class ProposalSimulationRecord:
    """Proposal-Provenienz und Zusatzbefunde eines simulierten Changes
    (Master §11.5/§11.7 — nur für ``simulate_proposals``)."""

    proposal_id: str
    proposal_fingerprint: str
    proposal_basis: str
    proposal_snapshot_sequence: int
    expected_version_check: Literal["MATCH", "MISMATCH"]
    requirements_check: Literal["MET", "VIOLATION"]


@dataclass(frozen=True)
class SimulatedChangeResult:
    """Ergebnis einer einzelnen simulierten Änderung (Master §11.5)."""

    sequence: int
    operation: str
    item_id: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...]
    matrix_result: Literal["MATRIX_VALID", "MATRIX_INVALID"]
    precondition_result: Literal["PRECONDITIONS_MET", "PRECONDITION_VIOLATION", "NOT_VERIFIABLE"]
    matrix_detail: str
    precondition_detail: str
    state_advanced: bool
    not_verified: tuple[NotVerifiedRecord, ...]
    proposal: ProposalSimulationRecord | None = None


@dataclass(frozen=True)
class HypotheticalAnalysisReport:
    """Wrapper für eine hypothetische Analyse im SimulationReport
    (Master Rev 1.25 §11.8, Phase 7.5-T2)."""

    analysis_kind: Literal["conflict_detection"]
    conflict_report: ConflictReport
    hypothetical: Literal[True]
    analysis_id: str


@dataclass(frozen=True)
class SimulationReport:
    """Einziger Report-Typ für ``simulate_changes`` und ``simulate_proposals``
    (Master §11.5)."""

    simulation_id: str
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    simulation_checks_version: int
    results: tuple[SimulatedChangeResult, ...]
    post_evaluation: DecisionReport | None
    limitations: tuple[str, ...]
    hypothetical_analysis: HypotheticalAnalysisReport | None = None


@dataclass(frozen=True)
class SimulatedProposal:
    """Proposal plus konkrete Ausführungsparameter für die Proposal-Facade
    (Master §11.7)."""

    proposal: ActionProposal
    reason: str
    evidence_refs: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Phase 7.4 — Approval & Execution Handoff (Master Rev 1.24, §12)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Approval:
    """Explizite Freigabe eines ActionProposal durch den Aufrufer
    (Master §12.1). Caller-held Datenobjekt — keine Persistenz, kein
    Lifecycle, kein Autorisierungstoken."""

    approval_id: str
    proposal_id: str
    proposal_fingerprint: str
    task_id: str
    snapshot_sequence: int
    approved_by: str
    approved_at: str
    scope: Literal["SINGLE_PROPOSAL"]

