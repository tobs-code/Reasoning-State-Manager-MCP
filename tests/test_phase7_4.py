"""Phase 7.4 — Approval & Execution Handoff (Master Rev 1.24, §12).

TDD-Schnitte: A) Approval-Modell + StaleApprovalError, B) approval_id,
C) Checks 1–8, D) Checks 9–12, E) Fehlerpriorität + Handoff.
"""

from __future__ import annotations

import copy
import unittest
from dataclasses import FrozenInstanceError, fields, replace
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import (
    IntegrityViolation,
    InvalidTransition,
    ItemNotFound,
    RSMError,
    StaleApprovalError,
    ValidationError,
    VersionConflict,
)
from rsm.models import (
    ActionProposal,
    Approval,
    Policy,
    PolicyCondition,
    PolicyRule,
    Snapshot,
)


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


def _approval_id(fingerprint: str, approved_by: str) -> str:
    """Unabhängige Referenzimplementierung der Master-Formel (VR-3)."""
    from rsm.canonical import request_hash

    return "approval:" + request_hash(
        {
            "domain": "rsm.phase7.approval_id.v1",
            "proposal_fingerprint": fingerprint,
            "approved_by": approved_by,
        }
    )


class Phase74Base(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Approval")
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

    def _proposal(self, item: dict, **kwargs) -> ActionProposal:
        """Echtes ActionProposal aus evaluate_policy (ACTIVE → UNDER_REVIEW)."""
        from rsm.models import ActionTemplate
        from rsm.policy import evaluate_policy

        template_kwargs = kwargs.pop("template_kwargs", {})
        template = ActionTemplate(
            operation=kwargs.pop("operation", "TRANSITION_ITEM"),
            item_id=item["item_id"],
            requires_evidence=template_kwargs.pop("requires_evidence", False),
            requires_reason=template_kwargs.pop("requires_reason", True),
        )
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
                        PolicyCondition(
                            predicate="item_status_is",
                            subject="item",
                            params={
                                "item_id": item["item_id"],
                                "status": "ACTIVE",
                            },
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

    def _rebuild_proposal(self, proposal: ActionProposal, **overrides) -> ActionProposal:
        """ActionProposal mit veränderten Feldern, aber korrektem
        Fingerprint/ID (derselbe Mechanismus wie die Generierung)."""
        from rsm.policy import _finalize_proposal

        data = {
            f.name: getattr(proposal, f.name)
            for f in fields(proposal)
            if f.name not in ("proposal_id", "proposal_fingerprint", "approval_status")
        }
        data.update(overrides)
        return _finalize_proposal(data)

    def _make_approval(
        self,
        proposal: ActionProposal,
        *,
        approved_by: str = "reviewer-1",
        approved_at: str = "2026-12-19T10:00:00+00:00",
        scope: str = "SINGLE_PROPOSAL",
        approval_id: str | None = None,
        **overrides,
    ) -> Approval:
        data = {
            "approval_id": approval_id
            or _approval_id(proposal.proposal_fingerprint, approved_by),
            "proposal_id": proposal.proposal_id,
            "proposal_fingerprint": proposal.proposal_fingerprint,
            "task_id": proposal.task_id,
            "snapshot_sequence": proposal.snapshot_sequence,
            "approved_by": approved_by,
            "approved_at": approved_at,
            "scope": scope,
        }
        data.update(overrides)
        return Approval(**data)

    def _validate(self, approval, proposal, snapshot=None):
        from rsm.approval import validate_approved_proposal

        return validate_approved_proposal(
            approval=approval,
            proposal=proposal,
            snapshot=snapshot if snapshot is not None else self.snapshot,
        )

    def _fresh_proposal_approval(self):
        """Item + Proposal + Approval auf dem aktuellen Snapshot."""
        item = self._item("i1")
        self._refresh()
        proposal = self._proposal(item)
        approval = self._make_approval(proposal)
        return item, proposal, approval


# ===========================================================================
# Slice A — Approval-Modell und StaleApprovalError
# ===========================================================================


class Phase74ApprovalModelTests(Phase74Base):
    def test_approval_is_frozen_dataclass(self):
        _, proposal, approval = self._fresh_proposal_approval()
        with self.assertRaises(FrozenInstanceError):
            approval.approved_by = "other"  # type: ignore[misc]

    def test_approval_field_set_matches_master(self):
        expected = {
            "approval_id",
            "proposal_id",
            "proposal_fingerprint",
            "task_id",
            "snapshot_sequence",
            "approved_by",
            "approved_at",
            "scope",
        }
        self.assertEqual({f.name for f in fields(Approval)}, expected)

    def test_stale_approval_error_is_rsm_error(self):
        self.assertTrue(issubclass(StaleApprovalError, RSMError))
        err = StaleApprovalError("stale")
        self.assertIsInstance(err, RSMError)
        self.assertEqual(str(err), "stale")


class Phase74ApprovalIdTests(Phase74Base):
    """Slice B — deterministische approval_id (Master §12.1, VR-3)."""

    def test_approval_id_prefix_and_domain(self):
        from rsm.approval import _approval_id

        aid = _approval_id("fp", "alice")
        self.assertTrue(aid.startswith("approval:"))
        # Referenzformel: domain + proposal_fingerprint + approved_by roh.
        self.assertEqual(aid, _approval_id("fp", "alice"))
        self.assertEqual(len(aid), len("approval:") + 64)

    def test_approval_id_matches_reference_hash(self):
        from rsm.approval import _approval_id

        for fp, who in [("abc123", "alice"), ("x" * 64, "bob")]:
            self.assertEqual(_approval_id(fp, who), _approval_id(fp, who))
            self.assertEqual(
                _approval_id(fp, who),
                "approval:"
                + __import__("rsm.canonical", fromlist=["request_hash"]).request_hash(
                    {
                        "domain": "rsm.phase7.approval_id.v1",
                        "proposal_fingerprint": fp,
                        "approved_by": who,
                    }
                ),
            )

    def test_approval_id_deterministic(self):
        from rsm.approval import _approval_id

        self.assertEqual(_approval_id("fp", "a"), _approval_id("fp", "a"))

    def test_approval_id_differs_by_approved_by(self):
        from rsm.approval import _approval_id

        self.assertNotEqual(_approval_id("fp", "alice"), _approval_id("fp", "bob"))

    def test_approved_by_hashed_raw_no_strip(self):
        from rsm.approval import _approval_id

        # " alice" (führendes Leerzeichen) ergibt eine andere ID als "alice" —
        # der Hash-Inhalt wird NICHT normalisiert.
        self.assertNotEqual(_approval_id("fp", " alice"), _approval_id("fp", "alice"))
        self.assertNotEqual(_approval_id("fp", "alice "), _approval_id("fp", "alice"))

    def test_approved_at_not_part_of_id(self):
        # _approval_id hat keine approved_at-Schnittstelle: dieselbe Eingabe
        # liefert identische IDs unabhängig von einem Timestamp.
        from rsm.approval import _approval_id

        self.assertEqual(_approval_id("fp", "a"), _approval_id("fp", "a"))

    def test_non_id_fields_not_part_of_id(self):
        # proposal_id/task_id/snapshot_sequence/scope sind nicht in der
        # ID-Formel enthalten — der Helper akzeptiert nur fp + approved_by.
        from rsm.approval import _approval_id

        import inspect

        params = set(inspect.signature(_approval_id).parameters)
        self.assertEqual(params, {"proposal_fingerprint", "approved_by"})


# ===========================================================================
# Slice C — Prüfvertrag Checks 1–8 (Approval-Feldprüfungen)
# ===========================================================================


class Phase74Checks1to8Tests(Phase74Base):
    def test_check1_proposal_id_mismatch(self):
        _, proposal, approval = self._fresh_proposal_approval()
        bad = self._make_approval(proposal, proposal_id="proposal:bogus")
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal)

    def test_check2_fingerprint_mismatch(self):
        _, proposal, approval = self._fresh_proposal_approval()
        bad = self._make_approval(
            proposal, proposal_fingerprint="0" * 64, approval_id=None
        )
        # approval_id neu über die falsche Fingerprint berechnen, damit
        # Check 5 nicht maskiert — Check 2 muss zuerst schlagen.
        bad = replace(
            bad,
            approval_id=_approval_id("0" * 64, bad.approved_by),
        )
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal)

    def test_check3_task_id_mismatch(self):
        _, proposal, approval = self._fresh_proposal_approval()
        bad = self._make_approval(proposal, task_id="task:other")
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal)

    def test_check4_snapshot_sequence_mismatch(self):
        _, proposal, approval = self._fresh_proposal_approval()
        bad = self._make_approval(
            proposal, snapshot_sequence=proposal.snapshot_sequence + 5
        )
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal)

    def test_check5_approval_id_mismatch(self):
        _, proposal, approval = self._fresh_proposal_approval()
        bad = self._make_approval(proposal, approval_id="approval:bogus")
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal)

    def test_check6_approved_by_empty_or_non_str(self):
        for bad_by in ("", "   ", 123, None):
            with self.subTest(approved_by=bad_by):
                _, proposal, _ = self._fresh_proposal_approval()
                bad = self._make_approval(proposal, approved_by=bad_by)
                with self.assertRaises(ValidationError):
                    self._validate(bad, proposal)

    def test_check7_approved_at_invalid(self):
        for bad_at in (None, "", "not-a-date", 123, "2026-13-45T99:99:99"):
            with self.subTest(approved_at=bad_at):
                _, proposal, _ = self._fresh_proposal_approval()
                bad = self._make_approval(proposal, approved_at=bad_at)
                with self.assertRaises(ValidationError):
                    self._validate(bad, proposal)

    def test_check7_approved_at_parsable_variants_accepted_shape(self):
        # Datums-Only und Z-Suffix sind fromisoformat-parsbar (Py>=3.11)
        # und ohne Zeitzone zulässig — kein ValidationError aus Check 7.
        # Diese Varianten scheitern hier nur an späteren Checks nicht;
        # der Validierungsfehler muss NICHT Check 7 sein → wir prüfen den
        # Happy Path vollständig in Slice D/E. Hier: nur sicherseitbar,
        # dass fromisoformat sie akzeptiert (Vertragsvoraussetzung).
        from datetime import datetime

        for ok_at in ("2026-12-19", "2026-12-19T10:00:00Z", "2026-12-19T10:00:00"):
            with self.subTest(approved_at=ok_at):
                datetime.fromisoformat(ok_at)

    def test_check8_scope_mismatch(self):
        for bad_scope in ("ALL_TASKS", "single_proposal", "", 1):
            with self.subTest(scope=bad_scope):
                _, proposal, _ = self._fresh_proposal_approval()
                bad = self._make_approval(proposal, scope=bad_scope)
                with self.assertRaises(ValidationError):
                    self._validate(bad, proposal)

    def test_type_guards_non_approval_proposal_snapshot(self):
        _, proposal, approval = self._fresh_proposal_approval()
        with self.assertRaises(ValidationError):
            self._validate(object(), proposal)
        with self.assertRaises(ValidationError):
            self._validate(approval, object())
        with self.assertRaises(ValidationError):
            self._validate(approval, proposal, snapshot=object())

    def test_task_id_vs_snapshot_mismatch(self):
        item, proposal, approval = self._fresh_proposal_approval()
        # Approval auf task_id eines ANDEREN Tasks, Snapshot aber aktuell:
        # task_id-Konsistenz zum Snapshot schlägt vor den Feldprüfungen fehl.
        other = self.rsm.create_task(idempotency_key="task2", title="Other")
        bad = self._make_approval(proposal, task_id=other["task_id"])
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal)

    def test_structural_proposal_error_before_fingerprint_recompute(self):
        # Self-consistent fingerprint über malformed proposal.target_status:
        # Strukturprüfung muss ValidationError werfen, bevor _proposal_content
        # über ungültige Typen läuft.
        item = self._item("i-mal")
        self._refresh()
        proposal = self._proposal(item)
        malformed = self._rebuild_proposal(proposal, target_status=123)
        approval = self._make_approval(malformed)
        with self.assertRaises(ValidationError):
            self._validate(approval, malformed)

    def test_requires_fields_non_bool_rejected(self):
        # Master Rev 1.23/1.24: type is bool auch im Approval-Pfad.
        item = self._item("i-bool")
        self._refresh()
        proposal = self._proposal(item)
        malformed = self._rebuild_proposal(proposal, requires_evidence="yes")
        approval = self._make_approval(malformed)
        with self.assertRaises(ValidationError):
            self._validate(approval, malformed)


# ===========================================================================
# Slice D — Prüfvertrag Checks 9–12
# ===========================================================================


class Phase74Checks9to12Tests(Phase74Base):
    def test_happy_path_returns_identical_proposal(self):
        _, proposal, approval = self._fresh_proposal_approval()
        result = self._validate(approval, proposal)
        self.assertIs(result, proposal)

    def test_check9_historical_proposal_basis_rejected(self):
        item = self._item("i-hist")
        self._refresh()
        proposal = self._proposal(item)
        historical = self._rebuild_proposal(
            proposal, proposal_basis="HISTORICAL_CONTEXT"
        )
        approval = self._make_approval(historical)
        with self.assertRaises(ValidationError):
            self._validate(approval, historical)

    def test_check10_stale_approval_watermark(self):
        item, proposal, approval = self._fresh_proposal_approval()
        # Zustand weiterentwickeln → Watermark steigt, Approval altert.
        self._item("i2")
        self._refresh()
        with self.assertRaises(StaleApprovalError):
            self._validate(approval, proposal, snapshot=self.snapshot)

    def test_check11_expected_version_conflict(self):
        item, proposal, _ = self._fresh_proposal_approval()
        stale_version = self._rebuild_proposal(
            proposal, expected_version=proposal.expected_version + 1
        )
        approval = self._make_approval(stale_version)
        with self.assertRaises(VersionConflict):
            self._validate(approval, stale_version)

    def test_vr2_missing_item_raises_item_not_found(self):
        item, proposal, _ = self._fresh_proposal_approval()
        ghost = self._rebuild_proposal(proposal, item_id="item:does-not-exist")
        approval = self._make_approval(ghost)
        with self.assertRaises(ItemNotFound):
            self._validate(approval, ghost)

    def test_check12_invalid_transition(self):
        # FACT: ACTIVE -> CONFIRMED ist nicht in der Matrix
        # (erlaubt ist nur ACTIVE -> UNDER_REVIEW).
        item, proposal, _ = self._fresh_proposal_approval()
        bad_target = self._rebuild_proposal(proposal, target_status="CONFIRMED")
        approval = self._make_approval(bad_target)
        with self.assertRaises(InvalidTransition):
            self._validate(approval, bad_target)

    def test_check12_valid_transition_passes_all_checks(self):
        # ACTIVE -> UNDER_REVIEW ist zulässig: gültiges Proposal liefert
        # das Proposal zurück (Handoff ohne Mutation).
        _, proposal, approval = self._fresh_proposal_approval()
        result = self._validate(approval, proposal)
        self.assertIs(result, proposal)


# ===========================================================================
# Slice E — Fehlerpriorität und Handoff
# ===========================================================================


class Phase74PriorityAndHandoffTests(Phase74Base):
    def test_priority_check1_8_before_stale(self):
        # proposal_id-Mismatch (Check 1) + veralteter Watermark (Check 10):
        # ValidationError muss StaleApprovalError schlägen.
        _, proposal, approval = self._fresh_proposal_approval()
        self._item("later")
        self._refresh()
        bad = replace(approval, proposal_id="proposal:bogus")
        with self.assertRaises(ValidationError):
            self._validate(bad, proposal, snapshot=self.snapshot)

    def test_priority_stale_before_version_conflict(self):
        # Alter Approval-Stand (Check 10) + falsche expected_version
        # (Check 11): StaleApprovalError muss VersionConflict schlagen.
        item, proposal, _ = self._fresh_proposal_approval()
        stale_proposal = self._rebuild_proposal(
            proposal, expected_version=proposal.expected_version + 99
        )
        stale_approval = self._make_approval(stale_proposal)
        self._item("later")
        self._refresh()
        with self.assertRaises(StaleApprovalError):
            self._validate(stale_approval, stale_proposal, snapshot=self.snapshot)

    def test_priority_version_conflict_before_invalid_transition(self):
        # expected_version falsch (Check 11) + ungültiger Zielstatus
        # (Check 12): VersionConflict muss InvalidTransition schlagen.
        _, proposal, _ = self._fresh_proposal_approval()
        bad = self._rebuild_proposal(
            proposal,
            expected_version=proposal.expected_version + 99,
            target_status="CONFIRMED",
        )
        approval = self._make_approval(bad)
        with self.assertRaises(VersionConflict):
            self._validate(approval, bad)

    def test_priority_item_not_found_before_version_conflict(self):
        # Fehlendes Item (VR-2, Check-11-Position) kann keinen
        # Versionsvergleich haben — ItemNotFound ist der Fehler.
        _, proposal, _ = self._fresh_proposal_approval()
        ghost = self._rebuild_proposal(
            proposal,
            item_id="item:missing",
            expected_version=999,
        )
        approval = self._make_approval(ghost)
        with self.assertRaises(ItemNotFound):
            self._validate(approval, ghost)

    def test_handoff_returns_same_object_no_mutation(self):
        item, proposal, approval = self._fresh_proposal_approval()
        events_before = self.rsm.get_events(task_id=self.task_id)
        snapshot_before = self.rsm.get_snapshot(self.task_id)

        result = self._validate(approval, proposal)
        self.assertIs(result, proposal)

        # Read-only: weder Events noch Projektion verändert.
        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(self.rsm.get_snapshot(self.task_id), snapshot_before)
        item_after = self.rsm.get_item(item["item_id"])
        self.assertEqual(item_after["status"], "ACTIVE")
        self.assertEqual(item_after["version"], 1)

    def test_repeated_validation_is_deterministic(self):
        _, proposal, approval = self._fresh_proposal_approval()
        first = self._validate(approval, proposal)
        second = self._validate(approval, proposal)
        self.assertIs(first, proposal)
        self.assertIs(second, proposal)

    def test_validate_does_not_execute_transition(self):
        # Selbst nach erfolgreicher Validierung bleibt der Item-Status
        # unverändert — Ausführung ist ausschließlich apply_transition.
        item, proposal, approval = self._fresh_proposal_approval()
        self._validate(approval, proposal)
        current = self.rsm.get_item(item["item_id"])
        self.assertEqual(current["status"], "ACTIVE")
        self.assertEqual(current["version"], 1)


# ===========================================================================
# F-7.4-AU-1 — Check 5 darf nicht von proposal.proposal_fingerprint
# (unverifiziertes Feld) abhängen; Check 2 verifiziert den Fingerprint
# gegen den Proposal-Inhalt.
# ===========================================================================


class Phase74FingerprintBindingTests(Phase74Base):
    def test_valid_proposal_and_approval_accepted(self):
        _, proposal, approval = self._fresh_proposal_approval()
        self.assertIs(self._validate(approval, proposal), proposal)

    def test_forged_proposal_fingerprint_with_matching_id_rejected(self):
        # proposal.proposal_fingerprint verfälscht; approval_id über den
        # FALSCHEN Wert gebaut; approval.proposal_fingerprint bleibt der
        # echte Recompute-Wert (Check 2 bestanden). Muss abgelehnt werden.
        _, proposal, _ = self._fresh_proposal_approval()
        forged = replace(proposal, proposal_fingerprint="0" * 64)
        evil = self._make_approval(
            forged,
            proposal_fingerprint=proposal.proposal_fingerprint,
            approval_id=_approval_id("0" * 64, "reviewer-1"),
        )
        with self.assertRaises(ValidationError):
            self._validate(evil, forged)

    def test_forged_proposal_fingerprint_with_true_id_rejected(self):
        # proposal.proposal_fingerprint verfälscht; approval_id über den
        # ECHTEN Fingerprint gebaut ("ursprünglich korrekte" ID).
        # Muss ebenfalls abgelehnt werden — das Feld ist nicht trusted.
        _, proposal, _ = self._fresh_proposal_approval()
        forged = replace(proposal, proposal_fingerprint="0" * 64)
        good = self._make_approval(
            forged,
            proposal_fingerprint=proposal.proposal_fingerprint,
            approval_id=_approval_id(proposal.proposal_fingerprint, "reviewer-1"),
        )
        with self.assertRaises(ValidationError):
            self._validate(good, forged)

    def test_forged_fingerprint_rejected_at_check_position(self):
        # Der Fehler bleibt ein ValidationError (Checks 1–9-Klasse).
        _, proposal, _ = self._fresh_proposal_approval()
        forged = replace(proposal, proposal_fingerprint="f" * 64)
        evil = self._make_approval(
            forged,
            proposal_fingerprint=proposal.proposal_fingerprint,
            approval_id=_approval_id("f" * 64, "reviewer-1"),
        )
        with self.assertRaises(ValidationError):
            self._validate(evil, forged)

    def test_approval_id_formula_unchanged_for_valid_input(self):
        # Unveränderte gültige Eingaben → identische approval_id.
        _, proposal, approval = self._fresh_proposal_approval()
        self.assertEqual(
            approval.approval_id,
            _approval_id(proposal.proposal_fingerprint, approval.approved_by),
        )
        # Und die Neuberechnung in Check 5 muss denselben Wert ergeben —
        # der verifizierte Fingerprint ist der echte Recompute-Wert.
        from rsm.canonical import request_hash
        from rsm.policy import _proposal_content

        verified = request_hash(_proposal_content(proposal))
        self.assertEqual(verified, proposal.proposal_fingerprint)
        self.assertEqual(
            _approval_id(verified, approval.approved_by), approval.approval_id
        )


class Phase74ApprovedAtPositiveTests(Phase74Base):
    """F-7.4-AU-4 — positive Integrationstests für approved_at-Varianten."""

    def test_approved_at_z_suffix_full_validation(self):
        _, proposal, _ = self._fresh_proposal_approval()
        approval = self._make_approval(
            proposal, approved_at="2026-01-15T12:30:00Z"
        )
        self.assertIs(self._validate(approval, proposal), proposal)

    def test_approved_at_without_timezone_full_validation(self):
        _, proposal, _ = self._fresh_proposal_approval()
        approval = self._make_approval(
            proposal, approved_at="2026-01-15T12:30:00"
        )
        self.assertIs(self._validate(approval, proposal), proposal)


if __name__ == "__main__":
    unittest.main()
