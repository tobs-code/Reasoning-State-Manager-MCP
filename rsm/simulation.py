"""Phase 7.3 — Simulation / Dry-Run (Master Rev 1.22, §11).

Read-only Simulationsschicht: prüft hypothetische Zustandsänderungen gegen
einen vom Aufrufer übergebenen kanonischen Zustand, ohne jede Mutation,
Events, Persistenz oder Freigabe-/Ausführungssemantik. ``simulate_changes``
arbeitet auf ``SimulatedChange``-Ebene; ``simulate_proposals`` ist eine
Facade, die ``SimulatedProposal`` deterministisch auf ``SimulatedChange``
abbildet und dieselbe Maschinerie sowie denselben ``SimulationReport``-Typ
verwendet — es gibt keine parallele Ergebnissemantik.
"""

from __future__ import annotations

import copy
from typing import Any, Iterable

from .canonical import canonical_json, request_hash
from .conflicts import (
    _CanonicalSnapshot,
    prepare_rules,
    run_conflict_analysis,
    validate_conflict_snapshot,
)
from .errors import (
    IntegrityViolation,
    InvalidTransition,
    RSMError,
    SimulationError,
    ValidationError,
)
from .models import (
    ActionProposal,
    ContextObject,
    DecisionReport,
    HistoricalContextObject,
    HypotheticalAnalysisReport,
    ItemStatus,
    NotVerifiedRecord,
    Policy,
    ProposalSimulationRecord,
    SimulatedChange,
    SimulatedChangeResult,
    SimulatedProposal,
    SimulationReport,
    Snapshot,
    SupportingRule,
)
from .policy import _load_snapshot, _proposal_content, evaluate_policy
from .transitions import FINAL_REQUIRING_SUPPORT, validate_transition

SIMULATION_CHECKS_VERSION = 1

SIMULATION_CHECKS_KATALOG = frozenset(
    {"version_freshness", "idempotency_collision", "concurrent_transaction"}
)

_SIMULATION_ID_DOMAIN = "rsm.phase7.simulation_id.v1"
_SIMULATION_ID_DOMAIN_V2 = "rsm.phase7.simulation_id.v2"
_PROPOSAL_ID_DOMAIN = "rsm.phase7.proposal_id.v1"
_ANALYSIS_ID_DOMAIN = "rsm.phase7.hypothetical_analysis.v1"
_ANALYSIS_KIND_CONFLICT = "conflict_detection"
_HYPOTHETICAL_STATE_FINGERPRINT_DOMAIN = "rsm.phase7.hypothetical_state.v1"

_LIMITATION_ANALYSES = "downstream analyses not recomputed"
_LIMITATION_ANALYSES_RECOMPUTED = "hypothetical conflict analysis recomputed"
_LIMITATION_NO_GUARANTEE = "keine ausführbarkeits- oder freigabegarantie"
_LIMITATION_PROPOSAL_BASIS = "vorschlagsbasis ist keine freigabe"


# ---------------------------------------------------------------------------
# Öffentliche Funktionen
# ---------------------------------------------------------------------------


def simulate_changes(
    *,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    changes: Iterable[SimulatedChange],
    policies: Iterable[Policy] = (),
    conflict_rules: Iterable[Any] | None = None,
) -> SimulationReport:
    """Simuliert ``SimulatedChange``-Objekte gegen den übergebenen Zustand.

    Rein lesend: kein Storage-Zugriff, keine Events, keine Mutation.
    ``conflict_rules`` aktiviert optional die hypothetische
    Conflict-Recalculation auf dem finalen Zustand (Master §11.8).
    """
    raw_changes = _materialize(changes, "changes")
    raw_policies = _materialize(policies, "policies")
    registered_rules = (
        prepare_rules(conflict_rules) if conflict_rules is not None else None
    )
    canonical, source, sequence = _load_snapshot(snapshot)
    _validate_changes(raw_changes, canonical)
    return _run_simulation(
        canonical, source, sequence, raw_changes, raw_policies, {},
        registered_rules,
    )


def simulate_proposals(
    *,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    proposals: Iterable[SimulatedProposal],
    policies: Iterable[Policy] = (),
    conflict_rules: Iterable[Any] | None = None,
) -> SimulationReport:
    """Simuliert ``SimulatedProposal``-Objekte über dieselbe Maschinerie wie
    ``simulate_changes`` (Facade, Master §11.7)."""
    raw_proposals = _materialize(proposals, "proposals")
    raw_policies = _materialize(policies, "policies")
    registered_rules = (
        prepare_rules(conflict_rules) if conflict_rules is not None else None
    )
    canonical, source, sequence = _load_snapshot(snapshot)
    task_id = canonical.task["task_id"]

    changes: list[SimulatedChange] = []
    proposal_meta: dict[int, tuple[SimulatedProposal, ActionProposal]] = {}
    for position, entry in enumerate(raw_proposals, start=1):
        _validate_simulated_proposal(entry, task_id)
        proposal = entry.proposal
        changes.append(
            SimulatedChange(
                sequence=position,
                operation="TRANSITION_ITEM",
                item_id=proposal.item_id,
                target_status=proposal.target_status,
                reason=entry.reason,
                evidence_refs=entry.evidence_refs,
            )
        )
        proposal_meta[position] = (entry, proposal)

    _validate_changes(tuple(changes), canonical)
    return _run_simulation(
        canonical, source, sequence, tuple(changes), raw_policies,
        proposal_meta, registered_rules,
    )


# ---------------------------------------------------------------------------
# Materialisierung und Eingangsvalidierung
# ---------------------------------------------------------------------------


def _materialize(iterable: Any, label: str) -> tuple:
    try:
        return tuple(iterable)
    except Exception as exc:
        raise ValidationError(f"{label} must be a finite iterable") from exc


def _validate_changes(changes: tuple, canonical: Any) -> None:
    """Eingangsvalidierung aller ``SimulatedChange`` vor Simulationsbeginn
    (Master §11.3). Jeder Verstoß → ``ValidationError``, kein Report."""
    for change in changes:
        if not isinstance(change, SimulatedChange):
            raise ValidationError("each change must be a SimulatedChange")

    # Sequenz-Typen vor der Mengenprüfung (Master §11.3, 1.17)
    for change in changes:
        if type(change.sequence) is not int:
            raise ValidationError("change sequence must be an int")

    n = len(changes)
    if sorted(change.sequence for change in changes) != list(range(1, n + 1)):
        raise ValidationError("change sequences must be exactly 1..n")

    item_ids = {item["item_id"] for item in canonical.items}
    evidence_ids = {ev["evidence_id"] for ev in canonical.evidence}

    for change in changes:
        if type(change.item_id) is not str or change.item_id not in item_ids:
            raise ValidationError("change item_id does not reference a snapshot item")
        if change.operation != "TRANSITION_ITEM":
            raise ValidationError("unsupported change operation")
        if type(change.target_status) is not str:
            raise ValidationError("change target_status must be a str")
        try:
            ItemStatus(change.target_status)
        except ValueError as exc:
            raise ValidationError("change target_status is not a valid status") from exc
        if type(change.reason) is not str:
            raise ValidationError("change reason must be a str")
        _validate_evidence_refs(change.evidence_refs, evidence_ids)


def _validate_evidence_refs(refs: Any, evidence_ids: set) -> None:
    if type(refs) is not tuple:
        raise ValidationError("evidence_refs must be a tuple")
    for ref in refs:
        if type(ref) is not str or not ref.strip():
            raise ValidationError("evidence_refs entries must be non-empty str")
    if len(set(refs)) != len(refs):
        raise ValidationError("duplicate evidence references")
    for ref in refs:
        if ref not in evidence_ids:
            raise ValidationError("evidence reference does not exist in snapshot")


_INT_GE_1_FIELDS = ("expected_version", "snapshot_sequence", "proposal_text_version")


def _validate_simulated_proposal(entry: Any, task_id: str) -> None:
    """Proposal-Integritätsprüfung der Facade (Master §11.7): ausschließlich
    Struktur, Selbstkonsistenz und Provenienz — keine Evaluationswiederholung.
    Jeder Verstoß → ``ValidationError``."""
    if not isinstance(entry, SimulatedProposal):
        raise ValidationError("each proposal must be a SimulatedProposal")
    proposal = entry.proposal
    if not isinstance(proposal, ActionProposal):
        raise ValidationError("SimulatedProposal.proposal must be an ActionProposal")

    # Struktur- und Feldprüfungen zuerst: sie garantieren, dass der
    # Fingerprint-Recompute über einen wohlgeformten Inhalt läuft
    # (_proposal_content setzt gültige Feldtypen voraus).
    if proposal.task_id != task_id:
        raise ValidationError("proposal task_id does not match the snapshot task")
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

    # Fingerprint- und ID-Recompute über den vollständigen kanonischen Inhalt
    fingerprint = request_hash(_proposal_content(proposal))
    if fingerprint != proposal.proposal_fingerprint:
        raise ValidationError("proposal fingerprint does not match its content")
    proposal_id = "proposal:" + request_hash(
        {"domain": _PROPOSAL_ID_DOMAIN, "proposal_fingerprint": fingerprint}
    )
    if proposal_id != proposal.proposal_id:
        raise ValidationError("proposal_id does not match its fingerprint")


# ---------------------------------------------------------------------------
# Simulationsengine (gemeinsam für beide Funktionen)
# ---------------------------------------------------------------------------


def _run_simulation(
    canonical: Any,
    source: str,
    sequence: int,
    changes: tuple,
    policies: tuple,
    proposal_meta: dict,
    registered_rules: Any,
) -> SimulationReport:
    task_id = canonical.task["task_id"]

    # Hypothetischer Zustand: tiefe Kopie des kanonischen Snapshots
    hyp_task = copy.deepcopy(canonical.task)
    hyp_items = {
        item["item_id"]: copy.deepcopy(item) for item in canonical.items
    }
    hyp_order = [item["item_id"] for item in canonical.items]
    hyp_relationships = copy.deepcopy(canonical.relationships)
    hyp_item_evidence = copy.deepcopy(canonical.item_evidence)
    hyp_evidence = copy.deepcopy(canonical.evidence)

    results: list[SimulatedChangeResult] = []
    for change in sorted(changes, key=lambda c: c.sequence):
        try:
            result = _process_change(
                change, hyp_items, proposal_meta.get(change.sequence)
            )
        except RSMError:
            raise
        except Exception as exc:
            raise SimulationError(change.sequence, change.item_id) from exc
        results.append(result)

    post_evaluation: DecisionReport | None = None
    if len(policies) > 0:
        hypothetical = Snapshot(
            task=hyp_task,
            items=tuple(hyp_items[item_id] for item_id in hyp_order),
            evidence=hyp_evidence,
            item_evidence=hyp_item_evidence,
            relationships=hyp_relationships,
        )
        # Fehler aus evaluate_policy propagieren unverändert (Master §13.1)
        post_evaluation = evaluate_policy(
            task_id=task_id, snapshot=hypothetical, policies=policies
        )

    # Hypothetische Conflict-Recalculation (Master §11.8, Phase 7.5-T2):
    # genau einmal auf dem finalen hypothetischen Zustand, read-only.
    hypothetical_analysis = None
    if registered_rules is not None:
        try:
            hyp_canonical = _CanonicalSnapshot(
                task=hyp_task,
                items=tuple(
                    hyp_items[iid] for iid in sorted(hyp_order)
                ),
                relationships=tuple(
                    sorted(
                        hyp_relationships,
                        key=lambda rel: (
                            rel["relationship_id"], canonical_json(rel)
                        ),
                    )
                ),
                item_evidence=tuple(
                    sorted(
                        hyp_item_evidence,
                        key=lambda link: (
                            link["item_id"],
                            link["evidence_id"],
                            link["relation"],
                        ),
                    )
                ),
                evidence=tuple(
                    sorted(hyp_evidence, key=lambda ev: ev["evidence_id"])
                ),
            )
            validate_conflict_snapshot(hyp_canonical)
            conflict_report = run_conflict_analysis(
                hyp_canonical, registered_rules, source, sequence
            )
            results_fingerprint = request_hash(
                {
                    "domain": _HYPOTHETICAL_STATE_FINGERPRINT_DOMAIN,
                    "task": hyp_canonical.task,
                    "items": list(hyp_canonical.items),
                    "relationships": list(hyp_canonical.relationships),
                    "item_evidence": list(hyp_canonical.item_evidence),
                    "evidence": list(hyp_canonical.evidence),
                    "results": [_result_doc(r) for r in results],
                }
            )
            analysis_id = "hypothetical_analysis:" + request_hash(
                {
                    "domain": _ANALYSIS_ID_DOMAIN,
                    "analysis_kind": _ANALYSIS_KIND_CONFLICT,
                    "task_id": task_id,
                    "snapshot_source": source,
                    "snapshot_sequence": sequence,
                    "results_fingerprint": results_fingerprint,
                    "conflict_rules_identity": [
                        {
                            "rule_id": rule.rule_id,
                            "rule_version": rule.rule_version,
                        }
                        for rule in registered_rules
                    ],
                    "conflict_report": {
                        "task_id": conflict_report.task_id,
                        "snapshot_source": conflict_report.snapshot_source,
                        "snapshot_sequence": conflict_report.snapshot_sequence,
                        "findings": [
                            {
                                "conflict_kind": f.conflict_kind,
                                "detection_basis": f.detection_basis,
                                "item_ids": list(f.item_ids),
                                "relationship_ids": list(f.relationship_ids),
                                "evidence_ids": list(f.evidence_ids),
                                "context_evidence_ids": list(
                                    f.context_evidence_ids
                                ),
                                "rule_id": f.rule_id,
                                "rule_version": f.rule_version,
                                "explanation": f.explanation,
                            }
                            for f in conflict_report.findings
                        ],
                    },
                }
            )
            hypothetical_analysis = HypotheticalAnalysisReport(
                analysis_kind=_ANALYSIS_KIND_CONFLICT,
                conflict_report=conflict_report,
                hypothetical=True,
                analysis_id=analysis_id,
            )
        except RSMError:
            raise
        except Exception as exc:
            raise SimulationError(None, None) from exc

    limitations = {_LIMITATION_NO_GUARANTEE}
    if hypothetical_analysis is None:
        limitations.add(_LIMITATION_ANALYSES)
    else:
        limitations.add(_LIMITATION_ANALYSES_RECOMPUTED)
    if any(result.proposal is not None for result in results):
        limitations.add(_LIMITATION_PROPOSAL_BASIS)
    limitation_tuple = tuple(sorted(limitations))

    try:
        id_doc = {
            "domain": (
                _SIMULATION_ID_DOMAIN
                if hypothetical_analysis is None
                else _SIMULATION_ID_DOMAIN_V2
            ),
            "task_id": task_id,
            "snapshot_source": source,
            "snapshot_sequence": sequence,
            "simulation_checks_version": SIMULATION_CHECKS_VERSION,
            "results": [_result_doc(result) for result in results],
            "post_evaluation_report_id": (
                post_evaluation.report_id if post_evaluation else None
            ),
            "limitations": list(limitation_tuple),
        }
        if hypothetical_analysis is not None:
            id_doc["hypothetical_analysis_id"] = (
                hypothetical_analysis.analysis_id
            )
        simulation_id = "simulation:" + request_hash(id_doc)
    except Exception as exc:
        raise SimulationError(None, None) from exc

    return SimulationReport(
        simulation_id=simulation_id,
        task_id=task_id,
        snapshot_source=source,
        snapshot_sequence=sequence,
        simulation_checks_version=SIMULATION_CHECKS_VERSION,
        results=tuple(results),
        post_evaluation=post_evaluation,
        limitations=limitation_tuple,
        hypothetical_analysis=hypothetical_analysis,
    )


def _process_change(
    change: SimulatedChange,
    hyp_items: dict,
    proposal_info: tuple | None,
) -> SimulatedChangeResult:
    """Eine Änderung gegen den aktuellen hypothetischen Zustand prüfen und
    ggf. fortschreiben (Master §11.2/§11.3, D19)."""
    item = hyp_items.get(change.item_id)
    if item is None:
        raise SimulationError(change.sequence, change.item_id)

    # Ebene 1: Transition-Matrix (unveränderte Core-Funktion)
    try:
        validate_transition(item["item_type"], item["status"], change.target_status)
        matrix_result = "MATRIX_VALID"
        matrix_detail = ""
    except InvalidTransition:
        matrix_result = "MATRIX_INVALID"
        matrix_detail = "TRANSITION_NOT_ALLOWED"
    except Exception as exc:
        raise IntegrityViolation(
            "transition validation failed internally"
        ) from exc

    # Ebene 2: simulierte Vorbedingungen (Core-Regeln gegen Snapshot-Daten)
    if not change.reason.strip():
        precondition_result = "PRECONDITION_VIOLATION"
        precondition_detail = "REASON_EMPTY"
    elif (
        change.target_status in FINAL_REQUIRING_SUPPORT
        and not change.evidence_refs
        and not change.reason.strip()
    ):
        # In 7.3 faktisch nicht emittiert: die Bedingung setzt reason-Leere
        # voraus, die oben bereits als REASON_EMPTY behandelt wurde
        # (Master §11.2, Spiegelung der Core-Regel).
        precondition_result = "PRECONDITION_VIOLATION"
        precondition_detail = "FINAL_TRANSITION_REQUIRES_EVIDENCE_OR_REASON"
    else:
        precondition_result = "PRECONDITIONS_MET"
        precondition_detail = ""

    # Ebene 3: NOT_VERIFIED-Befunde (immer, blockieren nicht)
    not_verified = tuple(
        NotVerifiedRecord(check=check, detail="")
        for check in sorted(SIMULATION_CHECKS_KATALOG)
    )

    state_advanced = (
        matrix_result == "MATRIX_VALID" and precondition_result == "PRECONDITIONS_MET"
    )

    # Proposal-Zusatzbefunde (Facade): expected_version gegen den Zustand
    # VOR dieser Änderung (nach Fortschreibungen vorheriger Änderungen).
    proposal_record = None
    if proposal_info is not None:
        _entry, proposal = proposal_info
        version_before = item["version"]
        requirements_met = True
        if proposal.requires_reason and not change.reason.strip():
            requirements_met = False
        if proposal.requires_evidence and len(change.evidence_refs) == 0:
            requirements_met = False
        proposal_record = ProposalSimulationRecord(
            proposal_id=proposal.proposal_id,
            proposal_fingerprint=proposal.proposal_fingerprint,
            proposal_basis=proposal.proposal_basis,
            proposal_snapshot_sequence=proposal.snapshot_sequence,
            expected_version_check=(
                "MATCH" if proposal.expected_version == version_before else "MISMATCH"
            ),
            requirements_check="MET" if requirements_met else "VIOLATION",
        )

    if state_advanced:
        item["status"] = change.target_status
        item["version"] = item["version"] + 1

    return SimulatedChangeResult(
        sequence=change.sequence,
        operation=change.operation,
        item_id=change.item_id,
        target_status=change.target_status,
        reason=change.reason,
        evidence_refs=change.evidence_refs,
        matrix_result=matrix_result,
        precondition_result=precondition_result,
        matrix_detail=matrix_detail,
        precondition_detail=precondition_detail,
        state_advanced=state_advanced,
        not_verified=not_verified,
        proposal=proposal_record,
    )


def _result_doc(result: SimulatedChangeResult) -> dict:
    """Kanonische Ergebnisrepräsentation für ``simulation_id`` (Master §11.6)."""
    proposal = result.proposal
    return {
        "sequence": result.sequence,
        "operation": result.operation,
        "item_id": result.item_id,
        "target_status": result.target_status,
        "reason": result.reason,
        "evidence_refs": list(result.evidence_refs),
        "matrix_result": result.matrix_result,
        "precondition_result": result.precondition_result,
        "matrix_detail": result.matrix_detail,
        "precondition_detail": result.precondition_detail,
        "state_advanced": result.state_advanced,
        "not_verified": [
            {"check": record.check, "detail": record.detail}
            for record in result.not_verified
        ],
        "proposal": (
            None
            if proposal is None
            else {
                "proposal_id": proposal.proposal_id,
                "proposal_fingerprint": proposal.proposal_fingerprint,
                "proposal_basis": proposal.proposal_basis,
                "proposal_snapshot_sequence": proposal.proposal_snapshot_sequence,
                "expected_version_check": proposal.expected_version_check,
                "requirements_check": proposal.requirements_check,
            }
        ),
    }
