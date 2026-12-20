"""Paket A Teil 2 — execute_change_request (Idempotenzklammer §4.5).

Deckt den kontrollierten Execute-Pfad ab: Probe 1, Gate-Region,
Probe 2 auf jedem Abbruchpfad, Core-Aufruf mit Probe 2' (§4.1.5),
Post-Commit-Read-Back (§4.1.3/§4.1.4) und den §3.2-Response-Vertrag.
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway
from rsm.approval import _approval_id
from rsm.errors import (
    IdempotencyConflict,
    IntegrityViolation,
    StorageBusy,
    StorageError,
    VersionConflict,
)
from rsm.models import (
    ActionProposal,
    ActionTemplate,
    Approval,
    Policy,
    PolicyCondition,
    PolicyRule,
)
from rsm.policy import evaluate_policy


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class ExecuteGatewayBase(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="GW")
        self.task_id = self.task["task_id"]
        self.gw = AgentGateway(self.rsm)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, **kwargs) -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type=kwargs.pop("item_type", "FACT"),
            content=kwargs.pop("content", "content"),
            **kwargs,
        )

    def _evidence(self, key: str) -> dict:
        return self.rsm.add_evidence(
            idempotency_key=key,
            task_id=self.task_id,
            kind="doc",
            content="evidence content",
        )

    def _change_request(self, operation: str, fields: dict, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "operation": operation,
            "task_id": self.task_id,
            "actor": "agent-1",
            "fields": fields,
        }
        doc.update(overrides)
        return doc

    def _add_item_fields(self, **overrides) -> dict:
        fields = {
            "task_id": self.task_id,
            "item_type": "FACT",
            "content": "new item",
        }
        fields.update(overrides)
        return fields

    def _transition_fields(self, item: dict, **overrides) -> dict:
        fields = {
            "item_id": item["item_id"],
            "expected_version": item["version"],
            "target_status": "UNDER_REVIEW",
            "reason": "review needed",
        }
        fields.update(overrides)
        return fields

    def _counts(self) -> dict:
        out = {}
        for table in (
            "tasks", "items", "evidence", "item_evidence",
            "relationships", "events", "idempotency_records",
        ):
            out[table] = self.store.connection.execute(
                f"SELECT COUNT(*) c FROM {table}"
            ).fetchone()["c"]
        return out

    def _watermark(self) -> int:
        return self.rsm.get_snapshot(self.task_id).task["last_event_seq"]

    def _proposal_approval(self, item: dict):
        snapshot = self.rsm.get_snapshot(self.task_id)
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
                    action_template=ActionTemplate(
                        operation="TRANSITION_ITEM",
                        item_id=item["item_id"],
                        requires_evidence=False,
                        requires_reason=True,
                    ),
                ),
            ),
        )
        report = evaluate_policy(
            task_id=self.task_id, snapshot=snapshot, policies=[policy]
        )
        proposal = report.proposals[0]
        approval = Approval(
            approval_id=_approval_id(proposal.proposal_fingerprint, "reviewer-1"),
            proposal_id=proposal.proposal_id,
            proposal_fingerprint=proposal.proposal_fingerprint,
            task_id=proposal.task_id,
            snapshot_sequence=proposal.snapshot_sequence,
            approved_by="reviewer-1",
            approved_at="2026-12-20T10:00:00+00:00",
            scope="SINGLE_PROPOSAL",
        )
        return proposal, approval

    @staticmethod
    def _proposal_doc(proposal: ActionProposal) -> dict:
        return {
            "proposal_id": proposal.proposal_id,
            "proposal_fingerprint": proposal.proposal_fingerprint,
            "task_id": proposal.task_id,
            "snapshot_source": proposal.snapshot_source,
            "snapshot_sequence": proposal.snapshot_sequence,
            "supporting_rules": [
                {
                    "policy_id": r.policy_id,
                    "policy_version": r.policy_version,
                    "rule_id": r.rule_id,
                    "rule_version": r.rule_version,
                    "outcome": r.outcome,
                    "priority": r.priority,
                }
                for r in proposal.supporting_rules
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
            "approval_status": proposal.approval_status,
        }

    @staticmethod
    def _approval_doc(approval: Approval) -> dict:
        return {
            "approval_id": approval.approval_id,
            "proposal_id": approval.proposal_id,
            "proposal_fingerprint": approval.proposal_fingerprint,
            "task_id": approval.task_id,
            "snapshot_sequence": approval.snapshot_sequence,
            "approved_by": approval.approved_by,
            "approved_at": approval.approved_at,
            "scope": approval.scope,
        }

    def _handoff_request(self, item: dict, **overrides):
        proposal, approval = self._proposal_approval(item)
        fields = self._transition_fields(
            item,
            expected_version=proposal.expected_version,
            target_status=proposal.target_status,
        )
        doc = self._change_request(
            "TRANSITION_ITEM",
            fields,
            handoff={
                "proposal": self._proposal_doc(proposal),
                "approval": self._approval_doc(approval),
            },
        )
        doc.update(overrides)
        return doc


class ExecuteSuccessTests(ExecuteGatewayBase):
    def test_execute_add_item_success(self):
        before_events = self._counts()["events"]
        wm_before = self._watermark()
        result = self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key="k1"
            )
        )
        self.assertIsNone(result["error"])
        self.assertTrue(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["idempotency_key"], "k1")
        self.assertEqual(result["operation"], "ADD_ITEM")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["evaluated_at_sequence"], wm_before)
        self.assertIsNotNone(result["executed_at_sequence"])
        self.assertIsNotNone(result["validation_id"])
        self.assertTrue(result["validation"]["valid"])
        self.assertIsInstance(result["result"], dict)
        self.assertEqual(result["result"]["item_type"], "FACT")
        # Mutation + Event + Record atomar
        self.assertEqual(self._counts()["events"], before_events + 1)
        self.assertEqual(self._counts()["idempotency_records"], 2)  # task + 1

    def test_execute_all_seven_operations(self):
        item = self._item("i1")
        item2 = self._item("i2")
        item3 = self._item("i3")
        ev = self._evidence("e1")
        rel = self.rsm.create_relationship(
            idempotency_key="rel",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="REQUIRES",
            reason="r",
            actor="a",
        )

        def fields_for(op):
            if op == "ADD_ITEM":
                return self._add_item_fields(content="op-" + op)
            if op == "ADD_EVIDENCE":
                return {"task_id": self.task_id, "kind": "doc", "content": "ev"}
            if op == "LINK_EVIDENCE":
                return {
                    "item_id": item["item_id"],
                    "evidence_id": ev["evidence_id"],
                    "relation": "SUPPORTS",
                }
            if op == "CREATE_RELATIONSHIP":
                return {
                    "source_item_id": item["item_id"],
                    "target_item_id": item3["item_id"],
                    "relation_type": "DEPENDS_ON",
                    "reason": "r",
                }
            if op == "CHANGE_RELATIONSHIP":
                v = self.rsm.get_relationship(rel["relationship_id"])[
                    "relationship_version"
                ]
                return {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": v,
                    "relation_type": "DEPENDS_ON",
                    "reason": "r",
                }
            if op == "REVOKE_RELATIONSHIP":
                v = self.rsm.get_relationship(rel["relationship_id"])[
                    "relationship_version"
                ]
                return {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": v,
                    "reason": "r",
                }
            if op == "TRANSITION_ITEM":
                it = self.rsm.get_item(item["item_id"])
                return {
                    "item_id": it["item_id"],
                    "expected_version": it["version"],
                    "target_status": "UNDER_REVIEW",
                    "reason": "review",
                }
            raise AssertionError(op)

        for op in (
            "ADD_ITEM",
            "ADD_EVIDENCE",
            "LINK_EVIDENCE",
            "CREATE_RELATIONSHIP",
            "CHANGE_RELATIONSHIP",
            "REVOKE_RELATIONSHIP",
            "TRANSITION_ITEM",
        ):
            with self.subTest(operation=op):
                result = self.gw.execute_change_request(
                    self._change_request(op, fields_for(op))
                )
                self.assertIsNone(result["error"], result)
                self.assertTrue(result["executed"], result)
                self.assertFalse(result["replayed"], result)
                self.assertTrue(result["validation"]["valid"], result)
                self.assertIsInstance(result["result"], dict)

    def test_execute_default_key_agent_prefix(self):
        result = self.gw.execute_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        self.assertTrue(result["executed"])
        self.assertTrue(result["idempotency_key"].startswith("agent:"))
        self.assertEqual(len(result["idempotency_key"]), 6 + 64)

    def test_execute_null_key_uses_default(self):
        result = self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key=None
            )
        )
        self.assertTrue(result["executed"])
        self.assertTrue(result["idempotency_key"].startswith("agent:"))

    def test_execute_result_is_stored_entity(self):
        result = self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key="k-ent"
            )
        )
        item = self.rsm.get_item(result["result"]["item_id"])
        self.assertEqual(result["result"]["item_id"], item["item_id"])
        self.assertEqual(result["result"]["content"], item["content"])
        self.assertEqual(result["result"]["version"], item["version"])


class ExecuteReplayTests(ExecuteGatewayBase):
    def test_replay_probe1_second_call(self):
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-rep"
        )
        first = self.gw.execute_change_request(doc)
        events_after_first = self._counts()["events"]
        second = self.gw.execute_change_request(doc)
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        self.assertIsNone(second["error"])
        self.assertEqual(second["result"], first["result"])
        self.assertEqual(
            second["executed_at_sequence"], first["executed_at_sequence"]
        )
        self.assertIsNone(second["evaluated_at_sequence"])
        self.assertIsNone(second["validation"])
        self.assertIsNone(second["validation_id"])
        self.assertEqual(self._counts()["events"], events_after_first)
        self.assertEqual(self._counts()["items"], 1)

    def test_replay_result_byte_identical_to_core_entity(self):
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(content="byte"),
            idempotency_key="k-byte",
        )
        first = self.gw.execute_change_request(doc)
        second = self.gw.execute_change_request(doc)
        self.assertEqual(
            json.dumps(first["result"], sort_keys=True),
            json.dumps(second["result"], sort_keys=True),
        )

    def test_same_request_different_key_executes_again(self):
        doc_a = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-a"
        )
        doc_b = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-b"
        )
        ra = self.gw.execute_change_request(doc_a)
        rb = self.gw.execute_change_request(doc_b)
        self.assertTrue(ra["executed"] and rb["executed"])
        self.assertNotEqual(ra["result"]["item_id"], rb["result"]["item_id"])
        self.assertEqual(self._counts()["items"], 2)

    def test_same_key_different_request_conflict(self):
        first = self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(content="one"),
                idempotency_key="k-conf",
            )
        )
        self.assertTrue(first["executed"])
        second = self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(content="two"),
                idempotency_key="k-conf",
            )
        )
        self.assertFalse(second["executed"])
        self.assertFalse(second["replayed"])
        self.assertIsNone(second["result"])
        self.assertEqual(second["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertIsNone(second["evaluated_at_sequence"])
        self.assertIsNone(second["validation"])
        self.assertEqual(self._counts()["items"], 1)

    def test_default_key_replay_without_explicit_key(self):
        doc = self._change_request("ADD_ITEM", self._add_item_fields())
        first = self.gw.execute_change_request(doc)
        second = self.gw.execute_change_request(doc)
        self.assertTrue(first["executed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["result"], first["result"])

    def test_based_on_difference_still_replays_same_core_request(self):
        """based_on ist keine Core-Request-Identität (§7/§8)."""
        wm = self._watermark()
        doc1 = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content="meta"),
            idempotency_key="k-meta",
            based_on={"kind": "SNAPSHOT", "sequence": wm},
        )
        first = self.gw.execute_change_request(doc1)
        self.assertTrue(first["executed"])
        doc2 = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content="meta"),
            idempotency_key="k-meta",
            based_on={"kind": "CONTEXT", "sequence": wm},
        )
        second = self.gw.execute_change_request(doc2)
        self.assertTrue(second["replayed"])
        self.assertEqual(second["result"], first["result"])

    def test_executed_at_sequence_is_original_commit(self):
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-seq"
        )
        first = self.gw.execute_change_request(doc)
        seq = first["executed_at_sequence"]
        # Weitere Mutation schiebt den Watermark.
        self._item("i-later")
        second = self.gw.execute_change_request(doc)
        self.assertTrue(second["replayed"])
        self.assertEqual(second["executed_at_sequence"], seq)
        self.assertNotEqual(seq, self._watermark())

    def test_legacy_record_replay_null_sequence(self):
        """Legacy-Record ohne v2-Wrapper: Entity zurückgegeben,
        ``executed_at_sequence`` bleibt ``null`` (Plan §3.1)."""
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-legacy"
        )
        first = self.gw.execute_change_request(doc)
        self.assertTrue(first["executed"])
        row = self.store.connection.execute(
            "SELECT response_json FROM idempotency_records"
        ).fetchone()
        entity = json.loads(row["response_json"])["response"]
        # Wrapper entfernen → LEGACY_RESPONSE-Pfad.
        self.store.connection.execute(
            "UPDATE idempotency_records SET response_json=?",
            (json.dumps(entity),),
        )
        self.store.connection.commit()
        second = self.gw.execute_change_request(doc)
        self.assertTrue(second["replayed"])
        self.assertFalse(second["executed"])
        self.assertIsNone(second["executed_at_sequence"])
        self.assertEqual(second["result"], entity)
        self.assertIsNone(second["error"])


class ExecuteGateTests(ExecuteGatewayBase):
    def test_stale_based_on_rejected(self):
        self._item("i-advance")
        wm = self._watermark()
        doc = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(),
            idempotency_key="k-stale",
            based_on={"kind": "SNAPSHOT", "sequence": wm - 1},
        )
        before = self._counts()
        result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["result"])
        self.assertEqual(result["error"]["code"], "STALE_CONTEXT")
        self.assertEqual(
            result["error"]["details"]["current_sequence"], self._watermark()
        )
        self.assertEqual(result["evaluated_at_sequence"], self._watermark())
        self.assertTrue(result["validation"] is not None)
        self.assertEqual(self._counts(), before)

    def test_based_on_future_sequence_rejected(self):
        wm = self._watermark()
        doc = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(),
            based_on={"kind": "SNAPSHOT", "sequence": wm + 5},
        )
        result = self.gw.execute_change_request(doc)
        self.assertEqual(result["error"]["code"], "STALE_CONTEXT")

    def test_based_on_current_snapshot_and_historical_ok(self):
        for kind in ("SNAPSHOT", "CONTEXT", "HISTORICAL"):
            with self.subTest(kind=kind):
                wm = self._watermark()
                doc = self._change_request(
                    "ADD_ITEM",
                    self._add_item_fields(content="bm-" + kind),
                    idempotency_key="k-bm-" + kind,
                    based_on={"kind": kind, "sequence": wm},
                )
                result = self.gw.execute_change_request(doc)
                self.assertIsNone(result["error"], result)
                self.assertTrue(result["executed"], result)

    def test_historical_based_on_stale_rejected(self):
        self._item("i-adv")
        wm = self._watermark()
        doc = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(),
            based_on={"kind": "HISTORICAL", "sequence": wm - 1},
        )
        result = self.gw.execute_change_request(doc)
        self.assertEqual(result["error"]["code"], "STALE_CONTEXT")

    def test_check_matrix_fail_validation_failed(self):
        item = self._item("i1")
        fields = self._transition_fields(item, expected_version=item["version"] + 9)
        before = self._counts()
        result = self.gw.execute_change_request(
            self._change_request("TRANSITION_ITEM", fields)
        )
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_FAILED")
        self.assertFalse(result["validation"]["valid"])
        failing = [c for c in result["validation"]["checks"] if c["result"] == "FAIL"]
        self.assertTrue(failing)
        self.assertEqual(self._counts(), before)

    def test_handoff_rejected_maps_handoff_code(self):
        item = self._item("i1")
        doc = self._handoff_request(item)
        doc["handoff"]["approval"]["approval_id"] = "approval:" + "f" * 64
        result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertEqual(result["validation"]["handoff_result"], "REJECTED")
        self.assertIn(
            result["error"]["code"],
            {"STALE_APPROVAL", "VERSION_CONFLICT", "ITEM_NOT_FOUND", "VALIDATION_ERROR"},
        )

    def test_consistent_handoff_executes(self):
        item = self._item("i1")
        doc = self._handoff_request(item)
        result = self.gw.execute_change_request(doc)
        self.assertIsNone(result["error"], result)
        self.assertTrue(result["executed"], result)
        self.assertEqual(
            result["validation"]["handoff_result"], "APPROVED_CONSISTENT"
        )

    def test_get_snapshot_failure_probe2_no_replay(self):
        """OQ-6: Snapshot-Fehler → Probe 2 → NO_REPLAY → Originalfehler."""
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-snap"
        )
        with patch.object(
            self.rsm, "get_snapshot", side_effect=StorageBusy("locked")
        ):
            result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "STORAGE_BUSY")
        self.assertIsNone(result["evaluated_at_sequence"])
        self.assertIsNone(result["validation"])
        self.assertEqual(self._counts()["items"], 0)

    def test_unexpected_gate_exception_probe2_no_replay(self):
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-int"
        )
        with patch.object(
            self.rsm, "validate_change", side_effect=RuntimeError("boom")
        ):
            result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "INTERNAL_ERROR")
        self.assertEqual(self._counts()["items"], 0)

    def test_stale_based_on_and_handoff_error_priority(self):
        """Audit-W1: veralteter ``based_on`` + feldinkonsistentes Handoff
        → aktuell ``VALIDATION_ERROR`` (Handoff-Parse-``_Reject`` schlägt
        das Verdict). Pinnt das Ist-Verhalten; normative
        Mehrfachfehler-Priorität ist offen."""
        item = self._item("i1")
        self._item("i-advance")  # Watermark > 1 für stale based_on
        doc = self._handoff_request(item)
        doc["handoff"]["proposal"]["item_id"] = "fremdes-item"
        wm = self._watermark()
        doc["based_on"] = {"kind": "SNAPSHOT", "sequence": wm - 1}
        before = self._counts()
        result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts(), before)


class ExecuteProbe2Tests(ExecuteGatewayBase):
    """Probe 2 auf Abbruchpfaden: REPLAY_FOUND/NO_REPLAY/PROBE_FAILED/CONFLICT."""

    def _stale_doc(self, key="k-p2"):
        self._item("i-advance")
        wm = self._watermark()
        return self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content="p2"),
            idempotency_key=key,
            based_on={"kind": "SNAPSHOT", "sequence": wm - 1},
        )

    def test_probe2_replay_found_after_gate_fail(self):
        """Zwilling committed während der Gate-Phase → Replay statt STALE."""
        doc = self._stale_doc("k-twin")
        original_get_snapshot = self.rsm.get_snapshot

        def committing_snapshot(task_id):
            # Zwilling-Commit NACH Probe 1, VOR Gate-Auswertung.
            self.rsm.add_item(
                idempotency_key="k-twin",
                task_id=self.task_id,
                item_type="FACT",
                content="p2",
            )
            return original_get_snapshot(task_id)

        with patch.object(
            self.rsm, "get_snapshot", side_effect=committing_snapshot
        ):
            result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertTrue(result["replayed"])
        self.assertIsNone(result["error"])
        self.assertIsInstance(result["result"], dict)
        self.assertEqual(result["result"]["content"], "p2")
        self.assertIsNotNone(result["executed_at_sequence"])
        # Precisely one mutation despite the gate failure.
        self.assertEqual(self._counts()["items"], 2)  # i-advance + twin
        self.assertEqual(self._counts()["idempotency_records"], 3)

    def test_probe2_no_replay_returns_original_reject(self):
        doc = self._stale_doc("k-norep")
        result = self.gw.execute_change_request(doc)
        self.assertEqual(result["error"]["code"], "STALE_CONTEXT")
        self.assertFalse(result["replayed"])

    def test_probe2_probe_failed_beats_gate_error(self):
        """PROBE_FAILED darf den Gate-Fehler nicht verdecken."""
        doc = self._stale_doc("k-pf")
        with patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, StorageError("disk")],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")
        self.assertEqual(result["evaluated_at_sequence"], self._watermark())
        self.assertIsNotNone(result["validation"])

    def test_probe2_conflict_on_gate_abort(self):
        doc = self._stale_doc("k-pc")
        with patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[
                None,
                IdempotencyConflict("key belegt durch anderen Request"),
            ],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertEqual(result["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertIsNone(result["result"])
        self.assertIsNotNone(result["validation"])

    def test_probe1_replay_found_skips_gates(self):
        """Record vorhanden → keine state-abhängige Validierung."""
        # Direkter Core-Call als „Zwilling" mit identischem Request.
        self.rsm.add_item(
            idempotency_key="k-pre",
            task_id=self.task_id,
            item_type="FACT",
            content="pre",
        )
        doc = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content="pre"),
            idempotency_key="k-pre",
            # basierend auf veraltetem Watermark — würde an Gates scheitern
            based_on={"kind": "SNAPSHOT", "sequence": 1},
        )
        with patch.object(
            self.rsm, "get_snapshot", side_effect=AssertionError("gate reached")
        ) as mock_snapshot:
            result = self.gw.execute_change_request(doc)
        mock_snapshot.assert_not_called()
        self.assertTrue(result["replayed"])
        self.assertFalse(result["executed"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["result"]["content"], "pre")

    def test_probe1_probe_failed_no_gates_no_mutation(self):
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key="k-p1f"
        )
        with patch.object(
            self.rsm, "idempotent_replay", side_effect=StorageBusy("lock")
        ), patch.object(
            self.rsm, "get_snapshot", side_effect=AssertionError("gate reached")
        ) as mock_snapshot:
            result = self.gw.execute_change_request(doc)
        mock_snapshot.assert_not_called()
        self.assertEqual(result["error"]["code"], "STORAGE_BUSY")
        self.assertFalse(result["executed"])
        self.assertEqual(self._counts()["items"], 0)


class ExecuteCoreExceptionTests(ExecuteGatewayBase):
    """§4.1.5: Core-Call-Exception → Probe 2 → Outcome-Matrix."""

    def _doc(self, key="k-core", content="core"):
        return self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content=content),
            idempotency_key=key,
        )

    def test_core_exception_no_replay_maps_original_error(self):
        doc = self._doc()
        with patch.object(
            self.rsm, "add_item", side_effect=VersionConflict("stale")
        ):
            result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["error"]["code"], "VERSION_CONFLICT")
        self.assertIsNotNone(result["validation"])
        self.assertTrue(result["validation"]["valid"])
        self.assertEqual(self._counts()["items"], 0)

    def test_core_exception_replay_found_fall11(self):
        """Commit erfolgt, Core meldet danach Fehler → Replay-Antwort."""
        doc = self._doc(key="k-f11", content="fall11")
        real_add_item = self.rsm.add_item

        def commit_then_raise(**kwargs):
            real_add_item(**kwargs)
            raise StorageError("post-commit failure")

        with patch.object(
            self.rsm, "add_item", side_effect=commit_then_raise
        ):
            result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertTrue(result["replayed"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["result"]["content"], "fall11")
        self.assertIsNotNone(result["executed_at_sequence"])
        self.assertEqual(self._counts()["items"], 1)

    def test_core_exception_probe_failed_commit_outcome_unknown(self):
        """Fall 12: Probe 2 schlägt fehl → executed:null, COMMIT_OUTCOME_UNKNOWN."""
        doc = self._doc(key="k-f12")
        with patch.object(
            self.rsm, "add_item", side_effect=StorageError("commit?")
        ), patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, StorageBusy("probe busy")],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertIsNone(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["result"])
        self.assertEqual(result["error"]["code"], "COMMIT_OUTCOME_UNKNOWN")
        self.assertEqual(
            result["error"]["details"]["commit_state"], "unknown"
        )
        self.assertEqual(self._counts()["items"], 0)

    def test_core_exception_probe_conflict_fall13(self):
        doc = self._doc(key="k-f13")
        with patch.object(
            self.rsm, "add_item", side_effect=StorageError("x")
        ), patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[
                None,
                IdempotencyConflict("key durch anderen Request belegt"),
            ],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertIsNone(result["result"])

    def test_no_mutation_after_commit_outcome_unknown(self):
        doc = self._doc(key="k-f12b")
        with patch.object(
            self.rsm, "add_item", side_effect=StorageError("?")
        ), patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, IntegrityViolation("corrupt")],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertEqual(result["error"]["code"], "COMMIT_OUTCOME_UNKNOWN")
        self.assertEqual(self._counts()["items"], 0)
        self.assertEqual(self._counts()["idempotency_records"], 1)


class ExecutePostCommitTests(ExecuteGatewayBase):
    """§4.1.3/§4.1.4: Read-Back nach bestätigtem Core-Commit."""

    def _doc(self, key="k-pc", content="post"):
        return self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content=content),
            idempotency_key=key,
        )

    def test_readback_storage_error_post_commit_unavailable(self):
        doc = self._doc()
        with patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, StorageBusy("read-back locked")],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertTrue(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["result"])
        self.assertIsNone(result["executed_at_sequence"])
        self.assertEqual(
            result["error"]["code"], "POST_COMMIT_RESULT_UNAVAILABLE"
        )
        self.assertTrue(result["error"]["details"]["committed"])
        self.assertTrue(result["validation"]["valid"])
        # Mutation ist committet — genau ein Item, ein Record.
        self.assertEqual(self._counts()["items"], 1)
        self.assertEqual(self._counts()["idempotency_records"], 2)

    def test_retry_after_post_commit_unavailable_replays(self):
        doc = self._doc(key="k-pcr")
        with patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, StorageBusy("read-back locked")],
        ):
            first = self.gw.execute_change_request(doc)
        self.assertEqual(
            first["error"]["code"], "POST_COMMIT_RESULT_UNAVAILABLE"
        )
        second = self.gw.execute_change_request(doc)
        self.assertTrue(second["replayed"])
        self.assertFalse(second["executed"])
        self.assertIsNotNone(second["result"])
        self.assertIsNotNone(second["executed_at_sequence"])
        # Keine zweite Mutation.
        self.assertEqual(self._counts()["items"], 1)
        self.assertEqual(self._counts()["events"], 2)  # task + 1

    def test_readback_no_replay_integrity_violation(self):
        doc = self._doc(key="k-pi")
        with patch.object(
            self.rsm, "idempotent_replay", side_effect=[None, None]
        ):
            result = self.gw.execute_change_request(doc)
        self.assertTrue(result["executed"])
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")
        self.assertTrue(result["error"]["details"]["post_commit"])

    def test_readback_conflict_integrity_violation(self):
        doc = self._doc(key="k-pi2")
        with patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, IdempotencyConflict("hash mismatch")],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertTrue(result["executed"])
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")

    def test_readback_corrupt_record_integrity_violation(self):
        doc = self._doc(key="k-pi3")
        with patch.object(
            self.rsm,
            "idempotent_replay",
            side_effect=[None, IntegrityViolation("corrupt wrapper")],
        ):
            result = self.gw.execute_change_request(doc)
        self.assertTrue(result["executed"])
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")


class ExecuteSchemaTests(ExecuteGatewayBase):
    def test_schema_error_envelope_null_fields(self):
        result = self.gw.execute_change_request(
            {"schema_version": 1, "operation": "ADD_ITEM", "bogus": 1}
        )
        self.assertFalse(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")
        self.assertIsNone(result["validation_id"])
        self.assertIsNone(result["request_hash"])
        self.assertIsNone(result["operation"])
        self.assertIsNone(result["task_id"])
        self.assertIsNone(result["idempotency_key"])
        self.assertIsNone(result["evaluated_at_sequence"])
        self.assertIsNone(result["executed_at_sequence"])
        self.assertIsNone(result["result"])
        self.assertIsNone(result["validation"])
        self.assertEqual(
            result["contract_versions"],
            {"change_request": 1, "execution": 1, "error_codes": 1},
        )

    def test_invalid_idempotency_key_rejected_before_probe(self):
        doc = self._change_request(
            "ADD_ITEM", self._add_item_fields(), idempotency_key=""
        )
        with patch.object(
            self.rsm, "idempotent_replay", side_effect=AssertionError("probe")
        ) as mock_probe:
            result = self.gw.execute_change_request(doc)
        mock_probe.assert_not_called()
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertFalse(result["executed"])

    def test_oversized_request_rejected(self):
        result = self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(content="x" * 300_000),
            )
        )
        self.assertFalse(result["executed"])
        self.assertIn(
            result["error"]["code"], {"VALIDATION_ERROR", "REQUEST_TOO_LARGE"}
        )

    def test_no_mutation_on_gate_failures(self):
        item = self._item("i1")
        before = self._counts()
        # Check-FAIL
        self.gw.execute_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, expected_version=99),
            )
        )
        # STALE_CONTEXT
        wm = self._watermark()
        self.gw.execute_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(),
                based_on={"kind": "SNAPSHOT", "sequence": wm - 1},
            )
        )
        self.assertEqual(self._counts(), before)


if __name__ == "__main__":
    unittest.main()
