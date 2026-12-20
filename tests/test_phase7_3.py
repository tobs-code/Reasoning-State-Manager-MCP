"""Phase 7.3 — Simulation / Dry-Run (Master Rev 1.22, §11).

Testmatrix gemäß Phase-7.3-Entwurf und Master §11. TDD-Schnitt A:
``simulate_changes``. Schnitt B (``simulate_proposals``) folgt separat.
"""

from __future__ import annotations

import copy
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import (
    IntegrityViolation,
    SimulationError,
    ValidationError,
)
from rsm.models import (
    DecisionReport,
    NotVerifiedRecord,
    SimulatedChange,
    SimulatedChangeResult,
    SimulatedProposal,
    SimulationReport,
    Snapshot,
)
from rsm.simulation import (
    SIMULATION_CHECKS_KATALOG,
    SIMULATION_CHECKS_VERSION,
    simulate_changes,
    simulate_proposals,
)


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


def _change(
    item_id: str,
    *,
    sequence: int = 1,
    target_status: str = "UNDER_REVIEW",
    reason: str = "review needed",
    evidence_refs: tuple = (),
    operation: str = "TRANSITION_ITEM",
) -> SimulatedChange:
    return SimulatedChange(
        sequence=sequence,
        operation=operation,
        item_id=item_id,
        target_status=target_status,
        reason=reason,
        evidence_refs=evidence_refs,
    )


class Phase73SimulationTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Simulation")
        self.task_id = self.task["task_id"]
        self.snapshot = self.rsm.get_snapshot(self.task_id)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, item_type: str = "FACT") -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type=item_type,
            content="content",
        )

    def _refresh(self) -> Snapshot:
        self.snapshot = self.rsm.get_snapshot(self.task_id)
        return self.snapshot

    def _evidence(self, key: str = "ev") -> dict:
        return self.rsm.add_evidence(
            idempotency_key=key,
            task_id=self.task_id,
            kind="document",
            content="evidence content",
        )

    def _sim(self, changes, snapshot=None, policies=()):
        return simulate_changes(
            snapshot=snapshot if snapshot is not None else self.snapshot,
            changes=changes,
            policies=policies,
        )

    def _snapshot_state(self) -> dict:
        """Tiefe Kopie aller snapshot-relevanten Zustandsfelder."""
        return {
            "task": copy.deepcopy(dict(self.snapshot.task)),
            "items": copy.deepcopy([dict(i) for i in self.snapshot.items]),
            "evidence": copy.deepcopy([dict(e) for e in self.snapshot.evidence]),
            "item_evidence": copy.deepcopy(
                [dict(l) for l in self.snapshot.item_evidence]
            ),
            "relationships": copy.deepcopy(
                [dict(r) for r in self.snapshot.relationships]
            ),
        }

    # ================================================================
    # Eingabevalidierung — Materialisierung
    # ================================================================

    def test_changes_not_iterable_rejected(self):
        self._item("i1")
        self._refresh()
        for bad in (None, 123, object()):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim(bad)

    def test_changes_iterator_raises_rejected(self):
        self._item("i1")
        self._refresh()

        def _boom():
            raise RuntimeError("iterator failure")
            yield  # pragma: no cover

        with self.assertRaises(ValidationError):
            self._sim(_boom())

    def test_policies_iterator_raises_rejected(self):
        self._item("i1")
        self._refresh()

        def _boom():
            raise RuntimeError("iterator failure")
            yield  # pragma: no cover

        with self.assertRaises(ValidationError):
            self._sim([_change("x")], policies=_boom())

    # ================================================================
    # Eingabevalidierung — Sequenzmengen und -typen (Master §11.3)
    # ================================================================

    def test_sequence_type_rejected(self):
        item = self._item("i1")
        self._refresh()
        for bad in (True, 1.0, "1", None, b"1"):
            change = SimulatedChange(
                sequence=bad,  # type: ignore[arg-type]
                operation="TRANSITION_ITEM",
                item_id=item["item_id"],
                target_status="UNDER_REVIEW",
                reason="r",
            )
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim([change])

    def test_sequence_set_must_be_exact_range(self):
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        cases = [
            [1, 3],          # Lücke (2 fehlt), 3 > n
            [0, 1],          # 0 außerhalb
            [1, 1],          # Duplikat
            [2, 3],          # beginnt nicht bei 1
            [1, 2, 2],       # Duplikat bei n=3
            [-1, 0, 1],      # negative Sequenzen
        ]
        for seqs in cases:
            changes = [
                SimulatedChange(
                    sequence=s,
                    operation="TRANSITION_ITEM",
                    item_id=iid,
                    target_status="UNDER_REVIEW",
                    reason="r",
                )
                for s in seqs
            ]
            with self.assertRaises(ValidationError, msg=f"seqs={seqs}"):
                self._sim(changes)

    def test_sequence_type_checked_before_set_membership(self):
        """Ein Typverstoß bei Sequenz 2 muss Validierungsfehler sein, auch
        wenn die Sequenzmenge ohnehin ungültig wäre."""
        item = self._item("i1")
        self._refresh()
        changes = [
            SimulatedChange(
                sequence=1,
                operation="TRANSITION_ITEM",
                item_id=item["item_id"],
                target_status="UNDER_REVIEW",
                reason="r",
            ),
            SimulatedChange(
                sequence="2",  # type: ignore[arg-type]
                operation="TRANSITION_ITEM",
                item_id=item["item_id"],
                target_status="UNDER_REVIEW",
                reason="r",
            ),
        ]
        with self.assertRaises(ValidationError):
            self._sim(changes)

    # ================================================================
    # Eingabevalidierung — Change-Felder (Master §11.3)
    # ================================================================

    def test_item_id_must_exist_in_snapshot(self):
        self._item("i1")
        self._refresh()
        with self.assertRaises(ValidationError):
            self._sim([_change("nonexistent-item")])
        for bad in (123, None, ["x"]):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim([_change(bad)])  # type: ignore[arg-type]

    def test_operation_must_be_transition_item(self):
        item = self._item("i1")
        self._refresh()
        for bad in ("DELETE_ITEM", "transition_item", "", 123, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim(
                    [
                        _change(
                            item["item_id"], operation=bad  # type: ignore[arg-type]
                        )
                    ]
                )

    def test_target_status_must_be_in_vocab(self):
        item = self._item("i1")
        self._refresh()
        for bad in ("FOO", "active", "", 123, None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim(
                    [
                        _change(
                            item["item_id"],
                            target_status=bad,  # type: ignore[arg-type]
                        )
                    ]
                )

    def test_reason_type_contract(self):
        item = self._item("i1")
        self._refresh()
        for bad in (None, 123, b"bytes", ["x"]):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim(
                    [
                        _change(
                            item["item_id"], reason=bad  # type: ignore[arg-type]
                        )
                    ]
                )

    def test_reason_empty_is_precondition_violation_not_error(self):
        item = self._item("i1")
        self._refresh()
        for empty in ("", "   ", "\t\n "):
            report = self._sim([_change(item["item_id"], reason=empty)])
            result = report.results[0]
            self.assertEqual(result.precondition_result, "PRECONDITION_VIOLATION")
            self.assertEqual(result.precondition_detail, "REASON_EMPTY")
            self.assertFalse(result.state_advanced)

    def test_evidence_refs_contract(self):
        item = self._item("i1")
        ev = self._evidence("ev1")
        self._refresh()
        iid = item["item_id"]
        evid = ev["evidence_id"]
        # Nicht-tuple
        with self.assertRaises(ValidationError):
            self._sim([_change(iid, evidence_refs=[evid])])  # type: ignore[arg-type]
        # Eintrag nicht str
        with self.assertRaises(ValidationError):
            self._sim([_change(iid, evidence_refs=(123,))])  # type: ignore[arg-type]
        # Eintrag nur Whitespace
        with self.assertRaises(ValidationError):
            self._sim([_change(iid, evidence_refs=("   ",))])
        # Duplikat
        with self.assertRaises(ValidationError):
            self._sim([_change(iid, evidence_refs=(evid, evid))])
        # Unbekannte ID
        with self.assertRaises(ValidationError):
            self._sim([_change(iid, evidence_refs=("ev-does-not-exist",))])
        # Gültig
        report = self._sim([_change(iid, evidence_refs=(evid,))])
        self.assertEqual(report.results[0].precondition_result, "PRECONDITIONS_MET")

    def test_non_simulated_change_type_rejected(self):
        self._item("i1")
        self._refresh()
        with self.assertRaises(ValidationError):
            self._sim([{"sequence": 1}])  # type: ignore[list-item]

    def test_empty_changes_valid(self):
        self._item("i1")
        self._refresh()
        report = self._sim([])
        self.assertIsInstance(report, SimulationReport)
        self.assertEqual(report.results, ())
        self.assertIsNone(report.post_evaluation)
        self.assertEqual(
            set(report.limitations),
            {"downstream analyses not recomputed", "keine ausführbarkeits- oder freigabegarantie"},
        )

    # ================================================================
    # Snapshot-Validierung
    # ================================================================

    def test_snapshot_wrong_type_rejected(self):
        self._item("i1")
        self._refresh()
        for bad in (None, {}, "snapshot", 42):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                simulate_changes(
                    snapshot=bad,  # type: ignore[arg-type]
                    changes=[_change("x")],
                )

    def test_structurally_broken_snapshot_integrity_violation(self):
        self._item("i1")
        self._refresh()
        broken = Snapshot(
            task="not-a-dict",  # type: ignore[arg-type]
            items=(),
            evidence=(),
            item_evidence=(),
            relationships=(),
        )
        with self.assertRaises(IntegrityViolation):
            self._sim([_change("x")], snapshot=broken)

    # ================================================================
    # Matrix- und Vorbedingungsprüfung (Master §11.2)
    # ================================================================

    def test_valid_transition_advances_state(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim([_change(item["item_id"], reason="review it")])
        result = report.results[0]
        self.assertEqual(result.matrix_result, "MATRIX_VALID")
        self.assertEqual(result.matrix_detail, "")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertEqual(result.precondition_detail, "")
        self.assertTrue(result.state_advanced)
        self.assertIsNone(result.proposal)

    def test_invalid_transition_matrix_invalid(self):
        item = self._item("i1")  # FACT, ACTIVE
        self._refresh()
        # FACT: ACTIVE -> CONFIRMED ist nicht in der Matrix
        report = self._sim(
            [_change(item["item_id"], target_status="CONFIRMED", reason="r")]
        )
        result = report.results[0]
        self.assertEqual(result.matrix_result, "MATRIX_INVALID")
        self.assertEqual(result.matrix_detail, "TRANSITION_NOT_ALLOWED")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertFalse(result.state_advanced)

    def test_matrix_is_item_type_specific(self):
        fact = self._item("f1", item_type="FACT")
        dec = self._item("d1", item_type="DECISION")
        self._refresh()
        # DECISION ACTIVE -> RESOLVED ist erlaubt, FACT ACTIVE -> RESOLVED nicht
        report = self._sim(
            [
                _change(dec["item_id"], sequence=1, target_status="RESOLVED", reason="r"),
                _change(fact["item_id"], sequence=2, target_status="RESOLVED", reason="r"),
            ]
        )
        self.assertEqual(report.results[0].matrix_result, "MATRIX_VALID")
        self.assertEqual(report.results[1].matrix_result, "MATRIX_INVALID")

    def test_final_transition_with_reason_met(self):
        """FINAL-Ziel (CONFIRMED) mit nicht-leerem reason, keine refs →
        PRECONDITIONS_MET (Core-Regel durch reason erfüllt)."""
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [
                _change(item["item_id"], sequence=1, reason="send to review"),
                _change(
                    item["item_id"],
                    sequence=2,
                    target_status="CONFIRMED",
                    reason="confirmed by evidence",
                ),
            ]
        )
        self.assertEqual(report.results[1].precondition_result, "PRECONDITIONS_MET")
        self.assertEqual(report.results[1].precondition_detail, "")
        self.assertTrue(report.results[1].state_advanced)

    def test_final_transition_reason_empty_reason_wins(self):
        """FINAL-Ziel + leerer reason + keine refs → REASON_EMPTY hat Vorrang
        vor dem FINAL-Literal (Master §11.2, 1.21)."""
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [
                _change(item["item_id"], sequence=1, reason="send to review"),
                _change(
                    item["item_id"],
                    sequence=2,
                    target_status="CONFIRMED",
                    reason="",
                ),
            ]
        )
        result = report.results[1]
        self.assertEqual(result.precondition_result, "PRECONDITION_VIOLATION")
        self.assertEqual(result.precondition_detail, "REASON_EMPTY")
        self.assertNotEqual(
            result.precondition_detail, "FINAL_TRANSITION_REQUIRES_EVIDENCE_OR_REASON"
        )
        self.assertFalse(result.state_advanced)

    def test_final_transition_with_evidence_and_reason_met(self):
        item = self._item("i1")
        ev = self._evidence("ev-final")
        self._refresh()
        report = self._sim(
            [
                _change(item["item_id"], sequence=1, reason="send to review"),
                _change(
                    item["item_id"],
                    sequence=2,
                    target_status="CONFIRMED",
                    reason="r",
                    evidence_refs=(ev["evidence_id"],),
                ),
            ]
        )
        self.assertEqual(report.results[1].precondition_result, "PRECONDITIONS_MET")
        self.assertTrue(report.results[1].state_advanced)

    def test_not_verified_catalog_per_change(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [
                _change(item["item_id"], sequence=1, reason="r"),
                _change(item["item_id"], sequence=2, target_status="CONFIRMED", reason="r2"),
            ]
        )
        for result in report.results:
            checks = {r.check for r in result.not_verified}
            self.assertEqual(checks, set(SIMULATION_CHECKS_KATALOG))
            self.assertEqual(len(result.not_verified), 3)
            for record in result.not_verified:
                self.assertIsInstance(record, NotVerifiedRecord)
                self.assertIsInstance(record.detail, str)
        # NOT_VERIFIED blockiert die Fortschreibung nicht
        self.assertTrue(report.results[0].state_advanced)
        self.assertTrue(report.results[1].state_advanced)

    # ================================================================
    # Mehrfachsimulation / hypothetische Fortschreibung (Master §11.3/D19)
    # ================================================================

    def test_execution_order_by_sequence_not_iterable_order(self):
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        ordered = [
            _change(iid, sequence=1, reason="first"),
            _change(iid, sequence=2, target_status="CONFIRMED", reason="second"),
        ]
        reversed_input = list(reversed(ordered))
        report_a = self._sim(ordered)
        report_b = self._sim(reversed_input)
        self.assertEqual(report_a.simulation_id, report_b.simulation_id)
        self.assertEqual(
            [r.sequence for r in report_a.results], [1, 2]
        )
        self.assertEqual(report_a.results, report_b.results)

    def test_following_change_sees_advanced_state(self):
        """Zweiter Change auf dasselbe Item prüft gegen status/version nach
        der Fortschreibung des ersten."""
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        # ACTIVE -> UNDER_REVIEW -> CONFIRMED (beide gültig, version 1->2->3)
        report = self._sim(
            [
                _change(iid, sequence=1, reason="r1"),
                _change(iid, sequence=2, target_status="CONFIRMED", reason="r2"),
            ]
        )
        self.assertEqual(report.results[0].matrix_result, "MATRIX_VALID")
        self.assertEqual(report.results[1].matrix_result, "MATRIX_VALID")
        self.assertTrue(report.results[1].state_advanced)

    def test_following_change_against_rejected_leaves_original_state(self):
        """Nach abgelehnter Änderung prüft die Folgeänderung gegen den
        unveränderten Zustand — kein Geisterzustand."""
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        report = self._sim(
            [
                # Ungültig: FACT ACTIVE -> CONFIRMED
                _change(iid, sequence=1, target_status="CONFIRMED", reason="r"),
                # Gültig gegen Originalzustand ACTIVE -> UNDER_REVIEW
                _change(iid, sequence=2, reason="r2"),
            ]
        )
        self.assertEqual(report.results[0].matrix_result, "MATRIX_INVALID")
        self.assertFalse(report.results[0].state_advanced)
        self.assertEqual(report.results[1].matrix_result, "MATRIX_VALID")
        self.assertTrue(report.results[1].state_advanced)

    def test_following_change_blocked_by_advanced_status(self):
        """Nach ACTIVE->UNDER_REVIEW ist ACTIVE->UNDER_REVIEW erneut
        unzulässig (Status bereits UNDER_REVIEW)."""
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        report = self._sim(
            [
                _change(iid, sequence=1, reason="r1"),
                _change(iid, sequence=2, reason="r2"),  # UR -> UR: nicht in Matrix
            ]
        )
        self.assertTrue(report.results[0].state_advanced)
        self.assertEqual(report.results[1].matrix_result, "MATRIX_INVALID")
        self.assertFalse(report.results[1].state_advanced)

    def test_version_advances_only_on_success(self):
        """version+1 je erfolgreicher Änderung; updated_at und
        last_event_seq bleiben unverändert."""
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        before_item = next(i for i in self.snapshot.items if i["item_id"] == iid)
        before_seq = self.snapshot.task["last_event_seq"]
        before_updated = before_item["updated_at"]
        report = self._sim(
            [
                _change(iid, sequence=1, reason="r1"),
                _change(iid, sequence=2, target_status="CONFIRMED", reason="r2"),
            ]
        )
        self.assertTrue(all(r.state_advanced for r in report.results))
        # Persistierter Zustand unverändert (read-only)
        after = self.rsm.get_snapshot(self.task_id)
        after_item = next(i for i in after.items if i["item_id"] == iid)
        self.assertEqual(after_item["version"], before_item["version"])
        self.assertEqual(after_item["status"], before_item["status"])
        self.assertEqual(after_item["updated_at"], before_updated)
        self.assertEqual(after.task["last_event_seq"], before_seq)

    def test_different_items_independent(self):
        i1 = self._item("i1")
        i2 = self._item("i2")
        self._refresh()
        report = self._sim(
            [
                _change(i1["item_id"], sequence=1, reason="r1"),
                _change(i2["item_id"], sequence=2, reason="r2"),
            ]
        )
        self.assertTrue(report.results[0].state_advanced)
        self.assertTrue(report.results[1].state_advanced)
        self.assertEqual(
            report.results[0].item_id, i1["item_id"]
        )
        self.assertEqual(report.results[1].item_id, i2["item_id"])

    # ================================================================
    # Ergebnis-, Determinismus- und Identitätsmodell (Master §11.5/§11.6)
    # ================================================================

    def test_result_fields_complete(self):
        item = self._item("i1")
        ev = self._evidence("ev-r")
        self._refresh()
        report = self._sim(
            [
                _change(
                    item["item_id"],
                    reason="custom reason",
                    evidence_refs=(ev["evidence_id"],),
                )
            ]
        )
        result = report.results[0]
        self.assertIsInstance(result, SimulatedChangeResult)
        self.assertEqual(result.sequence, 1)
        self.assertEqual(result.operation, "TRANSITION_ITEM")
        self.assertEqual(result.item_id, item["item_id"])
        self.assertEqual(result.target_status, "UNDER_REVIEW")
        self.assertEqual(result.reason, "custom reason")
        self.assertEqual(result.evidence_refs, (ev["evidence_id"],))
        self.assertEqual(result.matrix_result, "MATRIX_VALID")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertEqual(result.matrix_detail, "")
        self.assertEqual(result.precondition_detail, "")
        self.assertTrue(result.state_advanced)
        self.assertEqual(len(result.not_verified), 3)

    def test_report_fields_complete(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim([_change(item["item_id"], reason="r")])
        self.assertIsInstance(report, SimulationReport)
        self.assertTrue(report.simulation_id.startswith("simulation:"))
        self.assertEqual(report.task_id, self.task_id)
        self.assertEqual(report.snapshot_source, "projection")
        self.assertEqual(
            report.snapshot_sequence, self.snapshot.task["last_event_seq"]
        )
        self.assertEqual(report.simulation_checks_version, SIMULATION_CHECKS_VERSION)
        self.assertEqual(len(report.results), 1)
        self.assertIsNone(report.post_evaluation)
        self.assertEqual(
            set(report.limitations),
            {"downstream analyses not recomputed", "keine ausführbarkeits- oder freigabegarantie"},
        )

    def test_simulation_id_deterministic(self):
        item = self._item("i1")
        self._refresh()
        changes = [_change(item["item_id"], reason="r")]
        r1 = self._sim(changes)
        r2 = self._sim(changes)
        self.assertEqual(r1.simulation_id, r2.simulation_id)
        self.assertEqual(r1.results, r2.results)

    def test_simulation_id_sensitive_to_results(self):
        item = self._item("i1")
        self._refresh()
        iid = item["item_id"]
        r1 = self._sim([_change(iid, reason="reason-a")])
        r2 = self._sim([_change(iid, reason="reason-b")])
        r3 = self._sim([_change(iid, target_status="CONFIRMED", reason="reason-a")])
        self.assertNotEqual(r1.simulation_id, r2.simulation_id)
        self.assertNotEqual(r1.simulation_id, r3.simulation_id)

    def test_simulation_id_sensitive_to_snapshot_provenance(self):
        item = self._item("i1")
        self._refresh()
        changes = [_change(item["item_id"], reason="r")]
        r1 = self._sim(changes)
        # Neuer Snapshot nach weiterer Mutation → andere snapshot_sequence
        self._item("i2")
        self._refresh()
        r2 = self._sim(changes, snapshot=self.snapshot)
        self.assertNotEqual(r1.snapshot_sequence, r2.snapshot_sequence)
        self.assertNotEqual(r1.simulation_id, r2.simulation_id)

    # ================================================================
    # post_evaluation (Master §11.3, optional)
    # ================================================================

    def _simple_policy(self):
        from rsm.models import Policy, PolicyCondition, PolicyRule

        return Policy(
            policy_id="p1",
            policy_version=1,
            status="ACTIVE",
            rules=(
                PolicyRule(
                    rule_id="r1",
                    rule_version=1,
                    description="d",
                    conditions=(
                        PolicyCondition(
                            predicate="task_status_is",
                            subject="task",
                            params={"status": "ACTIVE"},
                        ),
                    ),
                    outcome="NO_ACTION",
                ),
            ),
        )

    def test_post_evaluation_none_without_policies(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim([_change(item["item_id"], reason="r")], policies=())
        self.assertIsNone(report.post_evaluation)

    def test_post_evaluation_returns_decision_report(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [_change(item["item_id"], reason="r")],
            policies=[self._simple_policy()],
        )
        self.assertIsInstance(report.post_evaluation, DecisionReport)
        self.assertEqual(report.post_evaluation.task_id, self.task_id)
        self.assertTrue(report.post_evaluation.report_id)

    def test_post_evaluation_error_propagates(self):
        item = self._item("i1")
        self._refresh()
        with self.assertRaises(ValidationError):
            self._sim(
                [_change(item["item_id"], reason="r")],
                policies=[object()],  # type: ignore[list-item]
            )

    def test_post_evaluation_sees_hypothetical_state(self):
        """post_evaluation bewertet den fortgeschriebenen Zustand: nach
        ACTIVE->UNDER_REVIEW ist item_status_is UNDER_REVIEW erfüllbar."""
        from rsm.models import Policy, PolicyCondition, PolicyRule

        item = self._item("i1")
        self._refresh()
        policy = Policy(
            policy_id="p-ur",
            policy_version=1,
            status="ACTIVE",
            rules=(
                PolicyRule(
                    rule_id="r-ur",
                    rule_version=1,
                    description="d",
                    conditions=(
                        PolicyCondition(
                            predicate="item_status_is",
                            subject="item",
                            params={
                                "item_id": item["item_id"],
                                "status": "UNDER_REVIEW",
                            },
                        ),
                    ),
                    outcome="REVIEW_SUGGESTED",
                ),
            ),
        )
        report = self._sim(
            [_change(item["item_id"], reason="r")],
            policies=[policy],
        )
        pe = report.post_evaluation
        self.assertIsNotNone(pe)
        # Die Regel muss im hypothetischen Zustand SATISFIED sein
        states = {
            ev.rule_id: ev.condition_states[0].state
            for ev in pe.evaluations
        }
        self.assertEqual(states.get("r-ur"), "SATISFIED")

    # ================================================================
    # Read-only-Garantie (Master §11.3, §15)
    # ================================================================

    def test_caller_snapshot_not_mutated(self):
        item = self._item("i1")
        self._refresh()
        before = self._snapshot_state()
        self._sim(
            [
                _change(item["item_id"], sequence=1, reason="r1"),
                _change(item["item_id"], sequence=2, target_status="CONFIRMED", reason="r2"),
            ]
        )
        after = self._snapshot_state()
        self.assertEqual(before, after)

    def test_persistent_state_unchanged(self):
        item = self._item("i1")
        ev = self._evidence("ev-ro")
        self._refresh()
        before = self.rsm.get_snapshot(self.task_id)
        before_events = self.rsm.get_events(task_id=self.task_id)
        replay_before = self.rsm.verify_replay(self.task_id)
        self._sim(
            [
                _change(item["item_id"], sequence=1, reason="r1"),
                _change(
                    item["item_id"],
                    sequence=2,
                    target_status="CONFIRMED",
                    reason="r2",
                    evidence_refs=(ev["evidence_id"],),
                ),
            ],
            policies=[self._simple_policy()],
        )
        after = self.rsm.get_snapshot(self.task_id)
        after_events = self.rsm.get_events(task_id=self.task_id)
        replay_after = self.rsm.verify_replay(self.task_id)
        self.assertEqual(before, after)
        self.assertEqual(before_events, after_events)
        self.assertEqual(replay_before, replay_after)
        self.assertTrue(replay_after.consistent)

    def test_no_mutation_on_validation_error(self):
        item = self._item("i1")
        self._refresh()
        before = self._snapshot_state()
        with self.assertRaises(ValidationError):
            self._sim([_change("nonexistent")])
        self.assertEqual(before, self._snapshot_state())

    # ================================================================
    # Fehlergrenzen (Master §13.1)
    # ================================================================

    def test_unexpected_validate_transition_error_is_integrity_violation(self):
        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation.validate_transition",
            side_effect=RuntimeError("internal matrix bug"),
        ):
            with self.assertRaises(IntegrityViolation):
                self._sim([_change(item["item_id"], reason="r")])

    def test_invalid_transition_exception_maps_to_matrix_invalid(self):
        from rsm.errors import InvalidTransition

        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation.validate_transition",
            side_effect=InvalidTransition("not allowed"),
        ):
            report = self._sim([_change(item["item_id"], reason="r")])
        self.assertEqual(report.results[0].matrix_result, "MATRIX_INVALID")

    def test_simulation_error_contract(self):
        err = SimulationError(3, "item-x")
        self.assertEqual(err.sequence, 3)
        self.assertEqual(err.item_id, "item-x")
        self.assertIsInstance(err.__cause__, type(None))
        err2 = SimulationError(None, None)
        self.assertIsNone(err2.sequence)
        self.assertIsNone(err2.item_id)

    def test_internal_processing_error_wrapped_as_simulation_error(self):
        """Unerwartete interne Fehler der Sequenzverarbeitung →
        SimulationError mit Change-Kontext."""
        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation._process_change",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(SimulationError) as ctx:
                self._sim([_change(item["item_id"], reason="r")])
        self.assertEqual(ctx.exception.sequence, 1)
        self.assertEqual(ctx.exception.item_id, item["item_id"])
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)


# ---------------------------------------------------------------------------
# Schnitt B — simulate_proposals (Facade, Master §11.7)
# ---------------------------------------------------------------------------


class Phase73ProposalTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="ProposalSim")
        self.task_id = self.task["task_id"]
        self.snapshot = self.rsm.get_snapshot(self.task_id)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, item_type: str = "FACT") -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type=item_type,
            content="content",
        )

    def _refresh(self) -> Snapshot:
        self.snapshot = self.rsm.get_snapshot(self.task_id)
        return self.snapshot

    def _cond(self, predicate: str, subject: str, **params):
        from rsm.models import PolicyCondition

        return PolicyCondition(predicate=predicate, subject=subject, params=params)

    def _template(self, item_id: str, **kwargs):
        from rsm.models import ActionTemplate

        return ActionTemplate(
            operation=kwargs.pop("operation", "TRANSITION_ITEM"),
            item_id=item_id,
            requires_evidence=kwargs.pop("requires_evidence", False),
            requires_reason=kwargs.pop("requires_reason", True),
        )

    def _proposal(self, item: dict, **kwargs) -> "object":
        """Echtes ActionProposal aus evaluate_policy (REVIEW_SUGGESTED →
        target UNDER_REVIEW)."""
        from rsm.models import Policy, PolicyRule
        from rsm.policy import evaluate_policy

        template_kwargs = kwargs.pop("template_kwargs", {})
        template = self._template(item["item_id"], **template_kwargs)
        policy = Policy(
            policy_id="p1",
            policy_version=1,
            status="ACTIVE",
            rules=(
                PolicyRule(
                    rule_id="r1",
                    rule_version=1,
                    description="d",
                    conditions=(
                        self._cond(
                            "item_status_is",
                            "item",
                            item_id=item["item_id"],
                            status="ACTIVE",
                        ),
                    ),
                    outcome="REVIEW_SUGGESTED",
                    action_template=template,
                ),
            ),
        )
        report = evaluate_policy(
            task_id=self.task_id, snapshot=self.snapshot, policies=[policy]
        )
        assert len(report.proposals) == 1, report.proposals
        return report.proposals[0]

    def _rebuild_proposal(self, proposal, **overrides):
        """ActionProposal mit veränderten Feldern, aber korrektem
        Fingerprint/ID (über denselben Mechanismus wie die Generierung)."""
        from dataclasses import fields as dc_fields

        from rsm.policy import _finalize_proposal

        data = {
            f.name: getattr(proposal, f.name)
            for f in dc_fields(proposal)
            if f.name not in ("proposal_id", "proposal_fingerprint", "approval_status")
        }
        data.update(overrides)
        return _finalize_proposal(data)

    def _sp(self, proposal, *, reason: str = "sim reason", evidence_refs: tuple = ()):
        return SimulatedProposal(
            proposal=proposal, reason=reason, evidence_refs=evidence_refs
        )

    def _sim_p(self, entries, snapshot=None, policies=()):
        return simulate_proposals(
            snapshot=snapshot if snapshot is not None else self.snapshot,
            proposals=entries,
            policies=policies,
        )

    # ================================================================
    # Eingabe- und Proposal-Struktur
    # ================================================================

    def test_proposals_not_iterable_rejected(self):
        self._item("i1")
        self._refresh()
        for bad in (None, 123, object()):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim_p(bad)

    def test_proposals_iterator_raises_rejected(self):
        self._item("i1")
        self._refresh()

        def _boom():
            raise RuntimeError("iterator failure")
            yield  # pragma: no cover

        with self.assertRaises(ValidationError):
            self._sim_p(_boom())

    def test_entry_must_be_simulated_proposal(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        for bad in (proposal, object(), "x", _change(item["item_id"])):
            with self.assertRaises(ValidationError, msg=repr(type(bad))):
                self._sim_p([bad])

    def test_proposal_field_must_be_action_proposal(self):
        self._item("i1")
        self._refresh()
        with self.assertRaises(ValidationError):
            self._sim_p([SimulatedProposal(proposal="not-a-proposal", reason="r")])  # type: ignore[arg-type]

    def test_fingerprint_mismatch_rejected(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        tampered = replace(proposal, explanation="manipulated explanation")
        with self.assertRaises(ValidationError):
            self._sim_p([self._sp(tampered)])

    def test_proposal_id_mismatch_rejected(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        tampered = replace(proposal, proposal_id="proposal:deadbeef")
        with self.assertRaises(ValidationError):
            self._sim_p([self._sp(tampered)])

    def test_fingerprint_covered_field_change_rejected(self):
        """Änderung eines fingerprintrelevanten Feldes (item_id) →
        ValidationError."""
        item = self._item("i1")
        other = self._item("i2")
        self._refresh()
        proposal = self._proposal(item)
        tampered = replace(proposal, item_id=other["item_id"])
        with self.assertRaises(ValidationError):
            self._sim_p([self._sp(tampered)])

    def test_dedicated_field_checks_with_valid_fingerprint(self):
        """Mit korrekt neu berechnetem Fingerprint greifen die dedizierten
        Feldprüfungen (Master §11.7)."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        cases = [
            {"task_id": "other-task"},
            {"operation": "DELETE_ITEM"},
            {"target_status": "NOT_A_STATUS"},
            {"expected_version": 0},
            {"expected_version": "1"},
            {"snapshot_sequence": 0},
            {"proposal_text_version": -1},
            {"snapshot_source": "bogus"},
            {"proposal_basis": "BOGUS"},
            {"preconditions": "not-a-tuple"},
            {"limitations": (123,)},
            {"supporting_rules": ()},
            {"explanation": 123},
        ]
        for overrides in cases:
            rebuilt = self._rebuild_proposal(proposal, **overrides)
            with self.assertRaises(ValidationError, msg=f"overrides={overrides}"):
                self._sim_p([self._sp(rebuilt)])

    def test_supporting_rules_entry_type_rejected(self):
        """:rohe Einträge in supporting_rules → ValidationError (dedizierter
        Check, kein AttributeError aus dem Fingerprint-Recompute)."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        tampered = replace(proposal, supporting_rules=("not-a-rule",))
        with self.assertRaises(ValidationError):
            self._sim_p([self._sp(tampered)])

    def test_approval_status_must_be_pending(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        # approval_status ist nicht fingerprint-relevant → dedizierter Check
        not_pending = replace(proposal, approval_status="APPROVED")  # type: ignore[arg-type]
        with self.assertRaises(ValidationError):
            self._sim_p([self._sp(not_pending)])

    def test_requires_fields_exact_bool_contract(self):
        """F-7.3-A-1: ``requires_evidence``/``requires_reason`` sind
        verbindliche Bool-Felder — ``type(value) is bool`` (Master §11.7).
        ``0``/``1`` und Strings sind keine Bools."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        for field in ("requires_evidence", "requires_reason"):
            for bad in ("true", "false", 1, 0, None):
                rebuilt = self._rebuild_proposal(proposal, **{field: bad})
                with self.assertRaises(ValidationError, msg=f"{field}={bad!r}"):
                    self._sim_p([self._sp(rebuilt)])
            for good in (True, False):
                rebuilt = self._rebuild_proposal(proposal, **{field: good})
                report = self._sim_p([self._sp(rebuilt)])
                self.assertIsNotNone(report.results[0].proposal)

    def test_non_bool_requires_rejected_despite_valid_fingerprint(self):
        """F-7.3-A-1: Ein Nicht-Bool-Wert wird abgelehnt, obwohl
        ``proposal_fingerprint``/``proposal_id`` korrekt und
        selbstkonsistent neu berechnet wurden — die Typprüfung ist
        unabhängig von der Fingerprint-Prüfung."""
        from rsm.canonical import request_hash
        from rsm.policy import _proposal_content

        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        for field in ("requires_evidence", "requires_reason"):
            for bad in ("false", 1, None):
                rebuilt = self._rebuild_proposal(proposal, **{field: bad})
                self.assertEqual(
                    rebuilt.proposal_fingerprint,
                    request_hash(_proposal_content(rebuilt)),
                )
                with self.assertRaises(ValidationError, msg=f"{field}={bad!r}"):
                    self._sim_p([self._sp(rebuilt)])

    def test_requirements_check_semantics_unchanged_for_bool(self):
        """F-7.3-A-1 Regression: gültige Bool-Werte behalten die
        ``requirements_check``-Semantik (Master §11.7)."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)  # requires_reason=True, requires_evidence=False

        # requires_reason=False + leerer reason → MET (trotz REASON_EMPTY-Befund)
        p = self._rebuild_proposal(proposal, requires_reason=False)
        rep = self._sim_p([self._sp(p, reason="")])
        self.assertEqual(
            rep.results[0].proposal.requirements_check, "MET"
        )
        self.assertEqual(rep.results[0].precondition_detail, "REASON_EMPTY")

        # requires_reason=True + leerer reason → VIOLATION
        rep = self._sim_p([self._sp(proposal, reason="")])
        self.assertEqual(
            rep.results[0].proposal.requirements_check, "VIOLATION"
        )

        # requires_evidence=False + keine refs → MET
        p = self._rebuild_proposal(
            proposal, requires_reason=False, requires_evidence=False
        )
        rep = self._sim_p([self._sp(p, reason="")])
        self.assertEqual(
            rep.results[0].proposal.requirements_check, "MET"
        )

        # requires_evidence=True + keine refs → VIOLATION
        p = self._rebuild_proposal(
            proposal, requires_reason=False, requires_evidence=True
        )
        rep = self._sim_p([self._sp(p, reason="")])
        self.assertEqual(
            rep.results[0].proposal.requirements_check, "VIOLATION"
        )

    def test_reason_type_contract_via_change_path(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        for bad in (None, 123):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim_p([self._sp(proposal, reason=bad)])  # type: ignore[arg-type]

    def test_evidence_refs_contract_via_change_path(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        for bad in (["x"], (123,), ("  ",), ("unknown-id",)):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim_p([self._sp(proposal, evidence_refs=bad)])  # type: ignore[arg-type]

    def test_proposal_snapshot_sequence_not_bound_to_snapshot(self):
        """proposal.snapshot_sequence darf von snapshot_sequence abweichen —
        getrennte Provenanzfelder, kein Fehler (Master §11.7)."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        rebuilt = self._rebuild_proposal(proposal, snapshot_sequence=9999)
        report = self._sim_p([self._sp(rebuilt)])
        self.assertEqual(report.results[0].proposal.proposal_snapshot_sequence, 9999)
        self.assertNotEqual(report.snapshot_sequence, 9999)

    # ================================================================
    # Mapping und Ergebnisrecord (Master §11.5/§11.7)
    # ================================================================

    def test_happy_path_record_fields(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        report = self._sim_p([self._sp(proposal)])
        self.assertIsInstance(report, SimulationReport)
        result = report.results[0]
        self.assertIsInstance(result.proposal, object)
        record = result.proposal
        self.assertEqual(record.proposal_id, proposal.proposal_id)
        self.assertEqual(record.proposal_fingerprint, proposal.proposal_fingerprint)
        self.assertEqual(record.proposal_basis, "CURRENT_SNAPSHOT")
        self.assertEqual(
            record.proposal_snapshot_sequence, proposal.snapshot_sequence
        )
        self.assertEqual(record.expected_version_check, "MATCH")
        self.assertEqual(record.requirements_check, "MET")
        # Simulationssemantik wie simulate_changes
        self.assertEqual(result.matrix_result, "MATRIX_VALID")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertTrue(result.state_advanced)

    def test_sequence_is_input_position(self):
        i1 = self._item("i1")
        i2 = self._item("i2")
        self._refresh()
        p1 = self._proposal(i1)
        p2 = self._proposal(i2)
        report = self._sim_p([self._sp(p1), self._sp(p2)])
        self.assertEqual([r.sequence for r in report.results], [1, 2])
        self.assertEqual(report.results[0].proposal.proposal_id, p1.proposal_id)
        self.assertEqual(report.results[1].proposal.proposal_id, p2.proposal_id)
        # Umgekehrte Eingabereihenfolge → getauschte Sequenzzuordnung
        report_rev = self._sim_p([self._sp(p2), self._sp(p1)])
        self.assertEqual(report_rev.results[0].proposal.proposal_id, p2.proposal_id)
        self.assertEqual(report_rev.results[0].sequence, 1)

    def test_expected_version_match_then_mismatch_after_advancement(self):
        """Zwei identische Proposals auf dasselbe Item: das erste schreibt
        version+1, das zweite sieht expected_version=MISMATCH."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        report = self._sim_p([self._sp(proposal), self._sp(proposal)])
        self.assertEqual(report.results[0].proposal.expected_version_check, "MATCH")
        self.assertEqual(report.results[1].proposal.expected_version_check, "MISMATCH")

    def test_expected_version_mismatch_stale_proposal(self):
        """Proposal auf veraltetem Versionstand → MISMATCH, blockiert nicht."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        # Echte Transition erhöht die Version → Proposal veraltet
        self.rsm.apply_transition(
            idempotency_key="t1",
            item_id=item["item_id"],
            expected_version=1,
            target_status="UNDER_REVIEW",
            reason="real transition",
        )
        self._refresh()
        report = self._sim_p([self._sp(proposal)])
        record = report.results[0].proposal
        self.assertEqual(record.expected_version_check, "MISMATCH")
        # Simulation läuft trotzdem (kein Blocker)
        self.assertIn(report.results[0].matrix_result, ("MATRIX_VALID", "MATRIX_INVALID"))

    def test_requirements_check_reason_violation(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)  # requires_reason=True
        report = self._sim_p([self._sp(proposal, reason="")])
        result = report.results[0]
        self.assertEqual(result.proposal.requirements_check, "VIOLATION")
        self.assertEqual(result.precondition_result, "PRECONDITION_VIOLATION")
        self.assertEqual(result.precondition_detail, "REASON_EMPTY")

    def test_requirements_check_evidence_violation_not_blocking(self):
        """requires_evidence=True + leere refs → requirements VIOLATION, aber
        Core-Vorbedingungen bleiben MET (UNDER_REVIEW ist nicht FINAL)."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item, template_kwargs={"requires_evidence": True})
        self.assertTrue(proposal.requires_evidence)
        report = self._sim_p([self._sp(proposal, reason="r", evidence_refs=())])
        result = report.results[0]
        self.assertEqual(result.proposal.requirements_check, "VIOLATION")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertTrue(result.state_advanced)

    def test_requirements_met_with_evidence(self):
        item = self._item("i1")
        ev = self.rsm.add_evidence(
            idempotency_key="ev1",
            task_id=self.task_id,
            kind="document",
            content="e",
        )
        self._refresh()
        proposal = self._proposal(item, template_kwargs={"requires_evidence": True})
        report = self._sim_p(
            [self._sp(proposal, reason="r", evidence_refs=(ev["evidence_id"],))]
        )
        self.assertEqual(report.results[0].proposal.requirements_check, "MET")

    def test_no_declared_requirements_reason_empty_still_core_violation(self):
        """requires_*=False → requirements MET, aber Core reason-Pflicht gilt
        weiter → PRECONDITION_VIOLATION."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(
            item, template_kwargs={"requires_reason": False}
        )
        self.assertFalse(proposal.requires_reason)
        report = self._sim_p([self._sp(proposal, reason="")])
        result = report.results[0]
        self.assertEqual(result.proposal.requirements_check, "MET")
        self.assertEqual(result.precondition_result, "PRECONDITION_VIOLATION")

    def test_historical_proposal_basis_passthrough(self):
        item = self._item("i1")
        self._refresh()
        seq = self.snapshot.task["last_event_seq"]
        hist = self.rsm.reconstruct_historical_context(
            task_id=self.task_id, as_of_sequence=seq
        )
        from rsm.policy import evaluate_policy
        from rsm.models import Policy, PolicyRule

        template = self._template(item["item_id"])
        policy = Policy(
            policy_id="p1",
            policy_version=1,
            status="ACTIVE",
            rules=(
                PolicyRule(
                    rule_id="r1",
                    rule_version=1,
                    description="d",
                    conditions=(
                        self._cond(
                            "item_status_is",
                            "item",
                            item_id=item["item_id"],
                            status="ACTIVE",
                        ),
                    ),
                    outcome="REVIEW_SUGGESTED",
                    action_template=template,
                ),
            ),
        )
        hist_report = evaluate_policy(
            task_id=self.task_id, snapshot=hist, policies=[policy]
        )
        proposal = hist_report.proposals[0]
        self.assertEqual(proposal.proposal_basis, "HISTORICAL_CONTEXT")
        report = self._sim_p([self._sp(proposal)])
        record = report.results[0].proposal
        self.assertEqual(record.proposal_basis, "HISTORICAL_CONTEXT")
        self.assertIn("vorschlagsbasis ist keine freigabe", report.limitations)

    # ================================================================
    # Gemeinsamer Report, Identität, Grenzen
    # ================================================================

    def test_empty_proposals_matches_empty_changes(self):
        """simulate_proposals(()) und simulate_changes(()) auf demselben
        Snapshot sind inhaltlich nicht unterscheidbar (Master §11.5)."""
        self._item("i1")
        self._refresh()
        r_changes = simulate_changes(snapshot=self.snapshot, changes=[])
        r_proposals = self._sim_p([])
        self.assertEqual(r_changes.simulation_id, r_proposals.simulation_id)
        self.assertEqual(r_changes.results, r_proposals.results)

    def test_proposal_records_enter_simulation_id(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        r_prop = self._sim_p([self._sp(proposal)])
        r_change = simulate_changes(
            snapshot=self.snapshot,
            changes=[
                _change(
                    item["item_id"],
                    reason="sim reason",
                )
            ],
        )
        # Proposal-Record ist Teil des Ergebnisinhalts → andere ID
        self.assertNotEqual(r_prop.simulation_id, r_change.simulation_id)
        # Gleiche Proposal-Eingabe → gleiche ID
        r_prop2 = self._sim_p([self._sp(proposal)])
        self.assertEqual(r_prop.simulation_id, r_prop2.simulation_id)

    def test_limitations_for_proposal_simulation(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        report = self._sim_p([self._sp(proposal)])
        self.assertEqual(
            set(report.limitations),
            {
                "downstream analyses not recomputed",
                "keine ausführbarkeits- oder freigabegarantie",
                "vorschlagsbasis ist keine freigabe",
            },
        )

    def test_no_policy_evaluation_without_policies(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        with mock.patch("rsm.simulation.evaluate_policy") as eval_mock:
            self._sim_p([self._sp(proposal)], policies=())
            eval_mock.assert_not_called()

    def test_post_evaluation_called_once_with_policies(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        sentinel = mock.Mock()
        sentinel.report_id = "post-eval-id"
        with mock.patch(
            "rsm.simulation.evaluate_policy", return_value=sentinel
        ) as eval_mock:
            report = self._sim_p([self._sp(proposal)], policies=[object()])
            eval_mock.assert_called_once()
            kwargs = eval_mock.call_args.kwargs
            self.assertEqual(kwargs["task_id"], self.task_id)
            self.assertIsInstance(kwargs["snapshot"], Snapshot)
            self.assertEqual(report.post_evaluation, sentinel)

    def test_proposal_simulation_is_read_only(self):
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        before = self.rsm.get_snapshot(self.task_id)
        replay_before = self.rsm.verify_replay(self.task_id)
        self._sim_p([self._sp(proposal), self._sp(proposal)])
        after = self.rsm.get_snapshot(self.task_id)
        replay_after = self.rsm.verify_replay(self.task_id)
        self.assertEqual(before, after)
        self.assertEqual(replay_before, replay_after)

    def test_proposal_errors_do_not_create_partial_state(self):
        """Ein Proposal-Validierungsfehler verhindert den gesamten Lauf —
        kein Teilreport, kein hypothetischer Zustand."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        tampered = replace(proposal, explanation="tampered")
        with self.assertRaises(ValidationError):
            self._sim_p([self._sp(proposal), self._sp(tampered)])


if __name__ == "__main__":
    unittest.main()
