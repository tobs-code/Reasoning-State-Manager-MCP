from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal, NamedTuple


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

