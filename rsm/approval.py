"""Phase 7.4 — Approval & Execution Handoff (Master Rev 1.24, §12).

Reine, read-only Validierungslogik. Keine Storage-Imports, keine
Snapshot-Beschaffung, keine Mutation, keine Persistenz, keine
Ausführung — `apply_transition` bleibt die einzige Ausführungsfacade.
"""

from __future__ import annotations

from datetime import datetime

from rsm.canonical import request_hash
from rsm.errors import (
    ItemNotFound,
    StaleApprovalError,
    ValidationError,
    VersionConflict,
)
from rsm.models import (
    ActionProposal,
    Approval,
    ItemStatus,
    Snapshot,
    SupportingRule,
)
from rsm.policy import _load_snapshot, _proposal_content
from rsm.transitions import validate_transition

_INT_GE_1_FIELDS = ("expected_version", "snapshot_sequence", "proposal_text_version")


def _approval_id(proposal_fingerprint: str, approved_by: str) -> str:
    """Deterministische `approval_id` gemäß Master §12.1 / VR-3.

    Inhalt: ``{"domain": "rsm.phase7.approval_id.v1",
    "proposal_fingerprint": ..., "approved_by": ...}`` — `approved_by`
    wird roh (ohne `strip()`) gehasht; `approved_at` ist nicht Teil der
    ID.
    """
    return "approval:" + request_hash(
        {
            "domain": "rsm.phase7.approval_id.v1",
            "proposal_fingerprint": proposal_fingerprint,
            "approved_by": approved_by,
        }
    )


def _validate_proposal_structure(proposal: ActionProposal) -> None:
    """Struktur- und Feldprüfung des ActionProposal vor dem
    Fingerprint-Recompute (Master §12.2, Disziplin analog §11.7).

    Deduplication-Hinweis: Die Checkliste spiegelt `simulation.py` §11.7;
    eine gemeinsame Hilfsfunktion ist wegen der Scope-Grenze (keine
    Änderungen an Phase 7.3) nicht möglich — Änderungen an
    `simulation.py` sind für Phase 7.4 verboten. Jeder Verstoß →
    ``ValidationError``.
    """
    if proposal.operation != "TRANSITION_ITEM":
        raise ValidationError("unsupported proposal operation")
    if type(proposal.target_status) is not str:
        raise ValidationError("proposal target_status must be a str")
    try:
        ItemStatus(proposal.target_status)
    except ValueError as exc:
        raise ValidationError("proposal target_status is not a valid status") from exc
    for field_name in _INT_GE_1_FIELDS:
        value = getattr(proposal, field_name)
        if type(value) is not int or value < 1:
            raise ValidationError(f"proposal {field_name} must be an int >= 1")
    if proposal.snapshot_source not in ("projection", "event_log"):
        raise ValidationError("proposal snapshot_source is invalid")
    if proposal.proposal_basis not in ("CURRENT_SNAPSHOT", "HISTORICAL_CONTEXT"):
        raise ValidationError("proposal proposal_basis is invalid")
    if proposal.approval_status != "PENDING":
        raise ValidationError("proposal approval_status must be PENDING")
    for field_name in ("preconditions", "limitations"):
        value = getattr(proposal, field_name)
        if type(value) is not tuple or any(
            type(item) is not str for item in value
        ):
            raise ValidationError(f"proposal {field_name} must be a tuple of str")
    rules = proposal.supporting_rules
    if (
        type(rules) is not tuple
        or len(rules) < 1
        or any(not isinstance(rule, SupportingRule) for rule in rules)
    ):
        raise ValidationError("proposal supporting_rules is invalid")
    if type(proposal.explanation) is not str:
        raise ValidationError("proposal explanation must be a str")
    if (
        type(proposal.requires_evidence) is not bool
        or type(proposal.requires_reason) is not bool
    ):
        raise ValidationError("proposal requires_* fields must be bool")


def validate_approved_proposal(
    *,
    approval: Approval,
    proposal: ActionProposal,
    snapshot: Snapshot,
) -> ActionProposal:
    """Reine Validierungs- und Handoff-Funktion (Master §12.2).

    Prüft das vorgelegte ``Approval`` gegen ``proposal`` und den
    caller-beschaffenen ``snapshot`` gemäß dem zwölfstufigen
    Prüfvertrag. Bei Erfolg wird dasselbe ``proposal``-Objekt
    zurückgegeben — kein Token, keine Berechtigung, keine Mutation.
    """
    if not isinstance(approval, Approval):
        raise ValidationError("approval must be an Approval")
    if not isinstance(proposal, ActionProposal):
        raise ValidationError("proposal must be an ActionProposal")

    # Snapshot-Aufbereitung (caller-beschafft, §12.2/D30): kanonische
    # isolierte Kopie; keine eigene Beschaffung, kein Storage-Zugriff.
    canonical, _source, watermark = _load_snapshot(snapshot)
    snapshot_task_id = canonical.task["task_id"]
    if approval.task_id != snapshot_task_id or proposal.task_id != snapshot_task_id:
        raise ValidationError("task_id does not match the snapshot task")

    # Struktur vor Fingerprint-Recompute: _proposal_content setzt
    # gültige Feldtypen voraus.
    _validate_proposal_structure(proposal)

    # Check 1: approval.proposal_id == proposal.proposal_id
    if approval.proposal_id != proposal.proposal_id:
        raise ValidationError("approval proposal_id does not match the proposal")

    # Check 2: approval.proposal_fingerprint == neu berechneter Fingerprint
    # des Proposal-Inhalts (kanonisch, §10.4). Der verifizierte Wert wird
    # für Check 5 weiterverwendet — proposal.proposal_fingerprint ist selbst
    # kein Inhaltsfeld und wird hier gegen den Recompute geprüft.
    fingerprint = request_hash(_proposal_content(proposal))
    if proposal.proposal_fingerprint != fingerprint:
        raise ValidationError("proposal fingerprint does not match its content")
    if approval.proposal_fingerprint != fingerprint:
        raise ValidationError("approval fingerprint does not match the proposal content")

    # Check 3: approval.task_id == proposal.task_id
    if approval.task_id != proposal.task_id:
        raise ValidationError("approval task_id does not match the proposal")

    # Check 4: approval.snapshot_sequence == proposal.snapshot_sequence
    if approval.snapshot_sequence != proposal.snapshot_sequence:
        raise ValidationError("approval snapshot_sequence does not match the proposal")

    # Check 5: approval.approval_id == deterministische ID (VR-3) über den
    # in Check 2 verifizierten Fingerprint — nicht über das unverifizierte
    # proposal.proposal_fingerprint-Feld. approved_by geht roh in den Hash —
    # die Leerheitsprüfung ist Check 6 und verändert den Hash-Inhalt nicht.
    try:
        expected_id = _approval_id(fingerprint, approval.approved_by)
    except (TypeError, ValueError) as exc:
        raise ValidationError("approval_id cannot be recomputed") from exc
    if approval.approval_id != expected_id:
        raise ValidationError("approval_id does not match its deterministic content")

    # Check 6: approved_by — type is str, strip() nicht leer
    if (
        type(approval.approved_by) is not str
        or not approval.approved_by.strip()
    ):
        raise ValidationError("approved_by must be a non-empty str")

    # Check 7: approved_at — type is str, nicht leer, fromisoformat-parsbar
    # (VR-4: Metadatenprüfung, kein Frische-Nachweis, keine
    # UTC-Normalisierung, keine Zeitzonenpflicht, keine RFC-3339-Teilmenge)
    if type(approval.approved_at) is not str or not approval.approved_at.strip():
        raise ValidationError("approved_at must be a non-empty str")
    try:
        datetime.fromisoformat(approval.approved_at)
    except ValueError as exc:
        raise ValidationError("approved_at is not ISO-8601 parsable") from exc

    # Check 8: scope == "SINGLE_PROPOSAL"
    if approval.scope != "SINGLE_PROPOSAL":
        raise ValidationError('approval scope must be "SINGLE_PROPOSAL"')

    # Check 9: proposal.proposal_basis == "CURRENT_SNAPSHOT"
    # (historische Proposals sind nicht ausführbar, §10.5)
    if proposal.proposal_basis != "CURRENT_SNAPSHOT":
        raise ValidationError("proposal basis is not CURRENT_SNAPSHOT")

    # Check 10: approval.snapshot_sequence == Task-Watermark des
    # übergebenen Snapshots (Reinheitsaussage, keine Ausführungsgarantie)
    if approval.snapshot_sequence != watermark:
        raise StaleApprovalError(
            "approval snapshot_sequence does not match the snapshot watermark"
        )

    # Checks 11–12: technisches Re-Validieren gegen den Item-Zustand
    # desselben Snapshots. Fehlendes Ziel-Item → ItemNotFound (VR-2).
    item = next(
        (entry for entry in canonical.items if entry["item_id"] == proposal.item_id),
        None,
    )
    if item is None:
        raise ItemNotFound(f"item not found in snapshot: {proposal.item_id}")

    # Check 11: proposal.expected_version == item.version
    if proposal.expected_version != item["version"]:
        raise VersionConflict(
            f"expected_version {proposal.expected_version} != item version {item['version']}"
        )

    # Check 12: validate_transition gegen den Validierungs-Snapshot
    validate_transition(item["item_type"], item["status"], proposal.target_status)

    return proposal
