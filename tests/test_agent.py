"""Phase 8 Schritt 2 — AgentGateway (docs/rsm-phase-8-draft.md Rev. 1.5).

Deckt Parsing-Pfade A/B/C, get_context, submit_change_request,
Check-Matrix, Freshness, Handoff und Read-only-Nachweise ab.
"""

from __future__ import annotations

import json
import unittest
from dataclasses import fields
from datetime import datetime, timezone
from unittest.mock import patch

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import (
    AgentGateway,
    ContextLimits,
    ContextTooLarge,
    RequestTooLarge,
)
from rsm.approval import _approval_id
from rsm.canonical import canonical_json, request_hash
from rsm.errors import ValidationError
from rsm.models import (
    ActionProposal,
    ActionTemplate,
    Approval,
    Policy,
    PolicyCondition,
    PolicyRule,
    SupportingRule,
)
from rsm.policy import _finalize_proposal, evaluate_policy


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class AgentGatewayBase(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="GW")
        self.task_id = self.task["task_id"]
        self.gw = AgentGateway(self.rsm)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, task_id: str | None = None, **kwargs) -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=task_id or self.task_id,
            item_type=kwargs.pop("item_type", "FACT"),
            content=kwargs.pop("content", "content"),
            **kwargs,
        )

    def _evidence(self, key: str, task_id: str | None = None) -> dict:
        return self.rsm.add_evidence(
            idempotency_key=key,
            task_id=task_id or self.task_id,
            kind="doc",
            content="evidence content",
        )

    def _context_request(self, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "kind": "CURRENT",
            "task_id": self.task_id,
        }
        doc.update(overrides)
        return doc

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

    def _check(self, result: dict, name: str) -> dict:
        return next(c for c in result["checks"] if c["check"] == name)

    def _proposal_approval(self, item: dict):
        """Echte Proposal/Approval-Paar via evaluate_policy."""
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
        self.assertEqual(len(report.proposals), 1)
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


# ===========================================================================
# Slice 2.1 — Grundstruktur und ContextLimits
# ===========================================================================


class GatewayConstructionTests(AgentGatewayBase):
    def test_default_limits_match_spec(self):
        limits = ContextLimits()
        self.assertEqual(limits.max_items, 5000)
        self.assertEqual(limits.max_evidence, 5000)
        self.assertEqual(limits.max_item_evidence_links, 20000)
        self.assertEqual(limits.max_relationships, 5000)
        self.assertEqual(limits.max_history_events, 1000)
        self.assertEqual(limits.max_context_document_bytes, 8_388_608)
        self.assertEqual(limits.max_request_bytes, 1_048_576)
        self.assertEqual(limits.max_reason_chars, 2000)
        self.assertEqual(limits.max_content_chars, 262_144)
        self.assertEqual(limits.max_metadata_bytes, 65_536)
        self.assertEqual(limits.max_evidence_refs, 100)

    def test_limits_are_frozen(self):
        limits = ContextLimits()
        with self.assertRaises(Exception):
            limits.max_items = 1  # type: ignore[misc]

    def test_custom_limits_accepted(self):
        gw = AgentGateway(self.rsm, limits=ContextLimits(max_items=3))
        self.assertIsNotNone(gw)

    def test_rejects_non_manager(self):
        with self.assertRaises(ValidationError):
            AgentGateway(object())  # type: ignore[arg-type]

    def test_public_api_has_no_write_methods(self):
        # ``create_task`` ist seit der Gateway-Erweiterung eine
        # first-class Gateway-Operation (CreateTaskRequest-Vertrag,
        # eigene Idempotenzklammer) — kein rohe Core-Passthrough-Methode
        # wie die übrigen Schreiboperationen.
        forbidden = {
            "add_item", "add_evidence", "link_evidence",
            "create_relationship", "change_relationship", "revoke_relationship",
            "apply_transition",
        }
        public = {
            name
            for name in dir(AgentGateway)
            if not name.startswith("_") and callable(getattr(AgentGateway, name))
        }
        self.assertTrue(forbidden.isdisjoint(public))


# ===========================================================================
# Slice 2.2 — Request Parsing (Pfade A/B/C)
# ===========================================================================


class ParsingPathATests(AgentGatewayBase):
    def test_valid_str_json_current_context(self):
        result = self.gw.get_context(json.dumps(self._context_request()))
        self.assertNotEqual(result.get("ok"), False)
        self.assertEqual(result["kind"], "CURRENT")
        self.assertEqual(result["task_id"], self.task_id)

    def test_valid_bytes_input(self):
        raw = json.dumps(self._context_request()).encode("utf-8")
        result = self.gw.get_context(raw)
        self.assertEqual(result["kind"], "CURRENT")

    def test_duplicate_json_keys_rejected(self):
        """Syntaktisch gültiges JSON mit doppelten Schlüsseln muss am
        ``object_pairs_hook``-Pfad abgewiesen werden — nicht nur am
        generischen JSONDecodeError."""
        cases = {
            "top_level": (
                '{"schema_version":1,"kind":"CURRENT","kind":"HISTORICAL",'
                f'"task_id":"{self.task_id}"}}'
            ),
            "nested": (
                '{"schema_version":1,"kind":"CURRENT",'
                f'"task_id":"{self.task_id}","fields":{{"a":1,"a":2}}}}'
            ),
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                # Sicherheitsnetz: der Text muss für sich valide JSON-Syntax
                # sein (json.loads ohne hook akzeptiert Duplikate).
                json.loads(text)
                for payload in (text, text.encode("utf-8")):
                    with self.subTest(kind=type(payload).__name__):
                        result = self.gw.get_context(payload)
                        self.assertEqual(result["ok"], False)
                        self.assertEqual(
                            result["error"]["code"], "VALIDATION_ERROR"
                        )
                        self.assertIn(
                            "duplicate", result["error"]["message"]
                        )

    def test_nan_literal_rejected(self):
        text = (
            '{"schema_version":1,"kind":"CURRENT","task_id":"x",'
            '"include_events":NaN}'
        )
        result = self.gw.get_context(text)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_infinity_literal_rejected(self):
        text = (
            '{"schema_version":1,"kind":"CURRENT","task_id":"x",'
            '"event_after_sequence":Infinity}'
        )
        result = self.gw.get_context(text)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_negative_infinity_rejected(self):
        text = (
            '{"schema_version":1,"kind":"CURRENT","task_id":"x",'
            '"event_after_sequence":-Infinity}'
        )
        result = self.gw.get_context(text)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_1e400_rejected_as_nonfinite(self):
        text = (
            '{"schema_version":1,"kind":"CURRENT","task_id":"x",'
            '"metadata_probe":1e400}'
        )
        # metadata_probe ist unbekanntes Feld — Non-Finite-Scan läuft vor
        # der Schema-Prüfung und muss VALIDATION_ERROR liefern.
        result = self.gw.get_context(text)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_invalid_utf8_bytes_rejected(self):
        result = self.gw.get_context(b'{"task_id": "\xff\xfe"}')
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_bom_rejected(self):
        result = self.gw.get_context('{"schema_version":1,"kind":"CURRENT","task_id":"x"}'.encode("utf-8-sig"))
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_non_object_root_rejected(self):
        for text in ("[1,2]", '"text"', "42", "null", "true"):
            result = self.gw.get_context(text)
            self.assertEqual(result["ok"], False, text)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR", text)

    def test_invalid_json_rejected(self):
        result = self.gw.get_context("{not json")
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_raw_byte_limit_before_parse(self):
        gw = AgentGateway(self.rsm, limits=ContextLimits(max_request_bytes=64))
        big = json.dumps(self._context_request())
        result = gw.get_context(big)
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")
        # bytes-Pfad: Limit auf Rohbytes
        result = gw.get_context(big.encode("utf-8"))
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    def test_multibyte_utf8_counts_bytes(self):
        # Ein Request knapp unter dem Limit in Zeichen, aber über in Bytes.
        limits = ContextLimits(max_request_bytes=100)
        gw = AgentGateway(self.rsm, limits=limits)
        doc = self._context_request()
        doc["task_id"] = "x" * 60  # kanonisches JSON > 100 Bytes
        result = gw.get_context(json.dumps(doc, ensure_ascii=False))
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    def test_multibyte_characters_count_utf8_bytes(self):
        # Mehrbyte-UTF-8: kanonisches JSON in Bytes > Limit, in Zeichen < Limit.
        limits = ContextLimits(max_request_bytes=110)
        gw = AgentGateway(self.rsm, limits=limits)
        doc = self._context_request()
        doc["task_id"] = "ä" * 40  # 80 UTF-8-Bytes, kanonisch > 110 Bytes
        raw = json.dumps(doc, ensure_ascii=False)
        self.assertLess(len(raw), 200)  # Zeichen unter einer groben Schranke
        result = gw.get_context(raw)
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")


class ParsingPathBCETests(AgentGatewayBase):
    def test_mapping_input_accepted(self):
        result = self.gw.get_context(self._context_request())
        self.assertEqual(result["kind"], "CURRENT")

    def test_mapping_with_nan_rejected(self):
        doc = self._context_request()
        doc["include_events"] = float("nan")
        result = self.gw.get_context(doc)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_mapping_with_inf_in_free_object_rejected(self):
        # Non-Finite auch in freien Objekten → VALIDATION_ERROR (Gateway strenger)
        req = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(metadata={"x": float("inf")}),
        )
        result = self.gw.submit_change_request(req)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_mapping_with_finite_float_in_metadata_accepted(self):
        req = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(metadata={"score": 0.5}),
        )
        result = self.gw.submit_change_request(req)
        self.assertTrue(result["valid"], result)

    def test_mapping_with_nonserializable_rejected(self):
        req = self._change_request(
            "ADD_ITEM",
            self._add_item_fields(metadata={"bad": {1, 2}}),
        )
        result = self.gw.submit_change_request(req)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_bool_not_accepted_as_int(self):
        doc = self._context_request(include_events=True, event_after_sequence=True)
        result = self.gw.get_context(doc)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_canonical_metric_applies_to_mapping(self):
        gw = AgentGateway(self.rsm, limits=ContextLimits(max_request_bytes=80))
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    def test_mapping_duplicate_keys_impossible_by_construction(self):
        # Ein dict kann keine doppelten Keys tragen — Pfad B/C-Claim.
        doc = {"schema_version": 1, "kind": "CURRENT", "task_id": self.task_id}
        result = self.gw.get_context(doc)
        self.assertEqual(result["kind"], "CURRENT")


# ===========================================================================
# Slice 2.3 — get_context
# ===========================================================================


class GetContextTests(AgentGatewayBase):
    def test_current_document_structure(self):
        item = self._item("i1")
        result = self.gw.get_context(self._context_request())
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "CURRENT")
        self.assertEqual(result["contract_versions"], {"context_document": 1, "snapshot_schema": 1})
        self.assertEqual(result["trust"]["state_origin"], "RSM_PROJECTION")
        self.assertEqual(result["trust"]["content_trust"], "UNVERIFIED_AGENT_INPUT")
        self.assertEqual(result["trust"]["untrusted_scope"], "content_fields")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["item_id"], item["item_id"])
        self.assertIn("_provenance", result["items"][0])
        self.assertEqual(result["items"][0]["_provenance"]["source"], "projection")
        self.assertNotIn("_provenance", result["task"])
        # history ist bei CURRENT immer vorhanden
        self.assertIn("history", result)
        self.assertFalse(result["history"]["included"])
        self.assertEqual(result["history"]["events"], [])
        self.assertTrue(result["context_id"].startswith("ctx:"))
        self.assertEqual(
            result["issued_at_sequence"], result["snapshot_sequence"]
        )

    def test_context_id_deterministic(self):
        first = self.gw.get_context(self._context_request())
        second = self.gw.get_context(self._context_request())
        self.assertEqual(first, second)
        self.assertEqual(first["context_id"], second["context_id"])

    def test_context_id_changes_with_state(self):
        first = self.gw.get_context(self._context_request())
        self._item("i2")
        second = self.gw.get_context(self._context_request())
        self.assertNotEqual(first["context_id"], second["context_id"])

    def test_include_events(self):
        self._item("i1")
        result = self.gw.get_context(
            self._context_request(include_events=True)
        )
        history = result["history"]
        self.assertTrue(history["included"])
        self.assertTrue(history["complete"])
        self.assertGreaterEqual(len(history["events"]), 2)  # TASK_CREATED + ITEM_ADDED
        for event in history["events"]:
            self.assertIn("_provenance", event)
            # History-Events stammen aus dem Event Log (Core-Provenance).
            self.assertEqual(event["_provenance"]["source"], "event_log")
            self.assertIsNotNone(event["_provenance"]["event_seq"])
            self.assertIn("payload", event)

    def test_event_limit_and_pagination(self):
        self._item("i1")
        self._item("i2")
        result = self.gw.get_context(
            self._context_request(include_events=True, event_limit=1)
        )
        history = result["history"]
        self.assertEqual(len(history["events"]), 1)
        self.assertFalse(history["complete"])
        # zweite Seite
        result2 = self.gw.get_context(
            self._context_request(
                include_events=True,
                event_after_sequence=history["last_event_seq"],
            )
        )
        self.assertGreater(len(result2["history"]["events"]), 0)

    def test_historical_context(self):
        self._item("i1")
        watermark = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        result = self.gw.get_context(
            {
                "schema_version": 1,
                "kind": "HISTORICAL",
                "task_id": self.task_id,
                "as_of_sequence": watermark,
            }
        )
        self.assertEqual(result["kind"], "HISTORICAL")
        self.assertEqual(result["snapshot_sequence"], watermark)
        self.assertEqual(result["issued_at_sequence"], watermark)
        self.assertEqual(result["trust"]["state_origin"], "RSM_EVENT_LOG")
        self.assertNotIn("history", result)
        self.assertEqual(result["items"][0]["_provenance"]["source"], "event_log")
        self.assertIsNotNone(result["items"][0]["_provenance"]["event_seq"])

    def test_unknown_task_not_found(self):
        result = self.gw.get_context(
            {"schema_version": 1, "kind": "CURRENT", "task_id": "nope"}
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_as_of_sequence_validation(self):
        for bad in (0, -1, "x", True):
            result = self.gw.get_context(
                {
                    "schema_version": 1,
                    "kind": "HISTORICAL",
                    "task_id": self.task_id,
                    "as_of_sequence": bad,
                }
            )
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR", bad)
        # > watermark → VALIDATION_ERROR aus reconstruct_historical_context
        result = self.gw.get_context(
            {
                "schema_version": 1,
                "kind": "HISTORICAL",
                "task_id": self.task_id,
                "as_of_sequence": 999,
            }
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_as_of_sequence_forbidden_for_current(self):
        result = self.gw.get_context(
            self._context_request(as_of_sequence=1)
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_history_fields_require_include_events(self):
        for extra in (
            {"event_after_sequence": 0},
            {"event_after_sequence": 3},
            {"event_limit": 5},
            {"include_events": False, "event_limit": 5},
        ):
            result = self.gw.get_context(self._context_request(**extra))
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR", extra)
        # null ≡ fehlend: explizites null ist zulässig
        result = self.gw.get_context(
            self._context_request(event_after_sequence=None, event_limit=None)
        )
        self.assertNotEqual(result.get("ok"), False)

    def test_history_fields_forbidden_for_historical(self):
        result = self.gw.get_context(
            {
                "schema_version": 1,
                "kind": "HISTORICAL",
                "task_id": self.task_id,
                "as_of_sequence": 1,
                "include_events": True,
            }
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_count_limits(self):
        gw = AgentGateway(self.rsm, limits=ContextLimits(max_items=0))
        self._item("i1")
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    def test_history_count_limit_rejects(self):
        self._item("i1")
        gw = AgentGateway(self.rsm, limits=ContextLimits(max_history_events=1))
        result = gw.get_context(
            self._context_request(include_events=True, event_limit=50)
        )
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    def test_history_count_limit_allows_small_result(self):
        self._item("i1")
        gw = AgentGateway(self.rsm, limits=ContextLimits(max_history_events=1))
        # event_limit=1 → nur ein Event im Dokument → innerhalb des Limits
        result = gw.get_context(
            self._context_request(include_events=True, event_limit=1)
        )
        self.assertNotEqual(result.get("ok"), False)
        self.assertEqual(len(result["history"]["events"]), 1)

    def test_document_byte_limit(self):
        self._item("i1", content="x" * 500)
        gw = AgentGateway(
            self.rsm, limits=ContextLimits(max_context_document_bytes=400)
        )
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    def test_unknown_field_rejected(self):
        result = self.gw.get_context(
            self._context_request(bogus=1)
        )
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_schema_version_unsupported(self):
        result = self.gw.get_context(
            {"schema_version": 2, "kind": "CURRENT", "task_id": self.task_id}
        )
        self.assertEqual(result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION")

    def test_missing_required_field(self):
        result = self.gw.get_context({"schema_version": 1, "kind": "CURRENT"})
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_determinism_json_roundtrip(self):
        # Serialisiertes Dokument muss JSON-kompatibel bleiben.
        result = self.gw.get_context(json.dumps(self._context_request()))
        json.dumps(result)  # darf nicht werfen


# ===========================================================================
# Slice 2.4+2.5 — ChangeRequest-Schema und submit_change_request
# ===========================================================================


class SubmitSchemaTests(AgentGatewayBase):
    def test_add_item_valid(self):
        result = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        self.assertTrue(result["valid"], result)
        self.assertIsNotNone(result["execution_envelope"])
        self.assertEqual(result["execution_envelope"]["core_method"], "add_item")
        self.assertEqual(
            result["execution_envelope"]["params"]["task_id"], self.task_id
        )
        self.assertTrue(
            result["execution_envelope"]["suggested_idempotency_key"].startswith(
                "agent:"
            )
        )
        self.assertTrue(result["execution_envelope"]["requires_caller_idempotency_key"])

    def test_result_document_fields(self):
        result = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        for key in (
            "schema_version", "contract_versions", "validation_id",
            "request_hash", "operation", "task_id", "evaluated_at_sequence",
            "based_on_sequence", "based_on_kind", "context_freshness",
            "checks", "valid", "limitations", "execution_envelope",
            "handoff_result",
        ):
            self.assertIn(key, result)
        self.assertEqual(
            result["contract_versions"],
            {
                "context_document": 1,
                "change_request": 1,
                "validation": 1,
                "error_codes": 1,
            },
        )
        self.assertTrue(result["validation_id"].startswith("validation:"))
        self.assertEqual(len(result["request_hash"]), 64)
        self.assertIsNone(result["handoff_result"])
        self.assertEqual(result["based_on_kind"], None)
        self.assertEqual(result["context_freshness"], "UNSPECIFIED")

    def test_checks_matrix_complete_and_ordered(self):
        result = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        names = [c["check"] for c in result["checks"]]
        self.assertEqual(
            names,
            [
                "TASK_ISOLATION", "ITEM_EXISTS", "EVIDENCE_EXISTS",
                "RELATIONSHIP_EXISTS", "VERSION", "TRANSITION_MATRIX",
                "EVIDENCE_INTEGRITY", "RELATIONSHIP_INTEGRITY", "CORE_RULES",
                "HANDOFF", "SNAPSHOT_FRESHNESS", "CONTEXT_REFERENCE",
            ],
        )
        self.assertEqual(self._check(result, "TASK_ISOLATION")["result"], "NOT_APPLICABLE")
        self.assertEqual(self._check(result, "CORE_RULES")["result"], "PASS")
        self.assertEqual(self._check(result, "ITEM_EXISTS")["result"], "NOT_APPLICABLE")
        self.assertEqual(self._check(result, "TRANSITION_MATRIX")["result"], "NOT_APPLICABLE")
        self.assertEqual(self._check(result, "HANDOFF")["result"], "NOT_APPLICABLE")
        self.assertEqual(self._check(result, "SNAPSHOT_FRESHNESS")["result"], "NOT_VERIFIABLE")
        self.assertEqual(self._check(result, "CONTEXT_REFERENCE")["result"], "NOT_APPLICABLE")

    def test_unknown_top_level_field(self):
        result = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields(), bogus=1)
        )
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_idempotency_key_accepted_at_top_level(self):
        """idempotency_key ist nun vertragsgemäßes Feld (Schritt 4, OQ-7).

        Der Key wird akzeptiert, aber fachlich ignoriert: request_hash und
        validation_id bleiben identisch zum Request ohne Key.
        """
        with_key = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key="key-1"
            )
        )
        without_key = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        self.assertIn("checks", with_key)
        self.assertNotIn("error", with_key)
        self.assertEqual(with_key["request_hash"], without_key["request_hash"])
        self.assertEqual(with_key["validation_id"], without_key["validation_id"])

    def test_idempotency_key_null_accepted(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key=None
            )
        )
        self.assertIn("checks", result)
        self.assertNotIn("error", result)

    def test_idempotency_key_invalid_values_rejected(self):
        for bad in ("", "   ", 123, True, {}, [], 1.5):
            result = self.gw.submit_change_request(
                self._change_request(
                    "ADD_ITEM", self._add_item_fields(), idempotency_key=bad
                )
            )
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_idempotency_key_does_not_mutate_or_probe(self):
        """submit_change_request bleibt reine Validierung: keine Events,
        keine Projektionsänderung, keine Idempotenz-Records."""
        def counts():
            return (
                self.store.connection.execute("SELECT COUNT(*) c FROM events").fetchone()["c"],
                self.store.connection.execute("SELECT COUNT(*) c FROM items").fetchone()["c"],
                self.store.connection.execute("SELECT COUNT(*) c FROM idempotency_records").fetchone()["c"],
            )
        before = counts()
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key="key-x"
            )
        )
        self.assertIn("checks", result)
        self.assertEqual(before, counts())

    def test_resolve_idempotency_key_explicit_passthrough(self):
        from rsm.agent import _resolve_idempotency_key
        req = self.gw._validate_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key="explicit-1"
            )
        )
        self.assertEqual(_resolve_idempotency_key(req), "explicit-1")

    def test_resolve_idempotency_key_default_deterministic(self):
        """Fehlender Key -> agent:-Default, identisch zum Envelope-Mechanismus."""
        from rsm.agent import _resolve_idempotency_key
        doc = self._change_request("ADD_ITEM", self._add_item_fields())
        req = self.gw._validate_change_request(doc)
        resolved = _resolve_idempotency_key(req)
        self.assertTrue(resolved.startswith("agent:"))
        # Deterministisch: erneute Validierung + Auflösung liefert gleichen Key.
        req2 = self.gw._validate_change_request(doc)
        self.assertEqual(resolved, _resolve_idempotency_key(req2))
        # Default entspricht dem suggested_idempotency_key des Envelopes.
        result = self.gw.submit_change_request(doc)
        self.assertEqual(
            resolved, result["execution_envelope"]["suggested_idempotency_key"]
        )

    def test_resolve_idempotency_key_null_uses_default(self):
        from rsm.agent import _resolve_idempotency_key
        req = self.gw._validate_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(), idempotency_key=None
            )
        )
        resolved = _resolve_idempotency_key(req)
        self.assertTrue(resolved.startswith("agent:"))

    def test_create_task_not_supported(self):
        result = self.gw.submit_change_request(
            self._change_request("CREATE_TASK", {})
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_missing_actor(self):
        doc = self._change_request("ADD_ITEM", self._add_item_fields())
        del doc["actor"]
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_actor_empty_and_too_long(self):
        for actor in ("", "   ", "x" * 129):
            result = self.gw.submit_change_request(
                self._change_request("ADD_ITEM", self._add_item_fields(), actor=actor)
            )
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR", actor)

    def test_fields_task_id_mismatch(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(task_id="other-task")
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_missing_required_field(self):
        fields = self._add_item_fields()
        del fields["content"]
        result = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", fields)
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_unknown_field_in_fields(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(status="CONFIRMED")
            )
        )
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_bool_as_expected_version_rejected(self):
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, expected_version=True),
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_invalid_enum_rejected_at_schema(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(item_type="NOT_A_TYPE")
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_fields_must_be_object(self):
        result = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", "not-a-dict")  # type: ignore[arg-type]
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_based_on_invalid_kind(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(),
                based_on={"kind": "BOGUS", "sequence": 1},
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_based_on_sequence_must_be_positive_int(self):
        for seq in (0, -1, "1", True, 1.5):
            result = self.gw.submit_change_request(
                self._change_request(
                    "ADD_ITEM",
                    self._add_item_fields(),
                    based_on={"kind": "SNAPSHOT", "sequence": seq},
                )
            )
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR", seq)

    def test_based_on_context_id_prefix_required(self):
        for cid in ("abc", "", "ctx:", 42):
            result = self.gw.submit_change_request(
                self._change_request(
                    "ADD_ITEM",
                    self._add_item_fields(),
                    based_on={"kind": "SNAPSHOT", "sequence": 1, "context_id": cid},
                )
            )
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR", cid)

    def test_based_on_context_id_null_is_absent(self):
        # §5.1: optionale Felder dürfen null sein (≡ fehlend).
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(),
                based_on={"kind": "SNAPSHOT", "sequence": 1, "context_id": None},
            )
        )
        self.assertTrue(result["valid"], result)

    def test_field_limits(self):
        # reason > max_reason_chars
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, reason="x" * 2001),
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # content > max_content_chars
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(content="x" * 262_145),
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # metadata > max_metadata_bytes
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(metadata={"blob": "x" * 70_000}),
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # evidence_refs > max_evidence_refs
        item = self._item("i2")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(
                    item, evidence_refs=[f"e{i}" for i in range(101)]
                ),
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")


class SubmitSemanticTests(AgentGatewayBase):
    def test_all_seven_operations_valid(self):
        item = self._item("i1")
        ev = self._evidence("e1")

        cases = [
            ("ADD_ITEM", self._add_item_fields()),
            (
                "ADD_EVIDENCE",
                {
                    "task_id": self.task_id,
                    "kind": "doc",
                    "content": "ev",
                },
            ),
            (
                "LINK_EVIDENCE",
                {
                    "item_id": item["item_id"],
                    "evidence_id": ev["evidence_id"],
                    "relation": "SUPPORTS",
                },
            ),
            (
                "CREATE_RELATIONSHIP",
                {
                    "source_item_id": item["item_id"],
                    "target_item_id": item["item_id"],
                    "relation_type": "RELATES_TO",
                    "reason": "r",
                },
            ),
        ]
        # CREATE_RELATIONSHIP self-loop → semantischer FAIL, kein valider Fall;
        # zweite Item für echte Fälle anlegen.
        item2 = self._item("i2")
        cases[3] = (
            "CREATE_RELATIONSHIP",
            {
                "source_item_id": item["item_id"],
                "target_item_id": item2["item_id"],
                "relation_type": "DEPENDS_ON",
                "reason": "r",
            },
        )
        rel = self.rsm.create_relationship(
            idempotency_key="rel",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="REQUIRES",
            reason="r",
            actor="a",
        )
        cases += [
            (
                "CHANGE_RELATIONSHIP",
                {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": rel["relationship_version"],
                    "relation_type": "DEPENDS_ON",
                    "reason": "r",
                },
            ),
            (
                "REVOKE_RELATIONSHIP",
                {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": rel["relationship_version"],
                    "reason": "r",
                },
            ),
            ("TRANSITION_ITEM", self._transition_fields(item)),
        ]
        for operation, fields in cases:
            with self.subTest(operation=operation):
                # expected_version für CHANGE/REVOKE muss aktuell sein —
                # nach CHANGE erhöht sich die Version; Reihenfolge beachten.
                if operation == "REVOKE_RELATIONSHIP":
                    fields = dict(fields)
                    fields["expected_version"] = self.rsm.get_relationship(
                        rel["relationship_id"]
                    )["relationship_version"]
                result = self.gw.submit_change_request(
                    self._change_request(operation, fields)
                )
                self.assertTrue(result["valid"], (operation, result))
                self.assertIsNotNone(result["execution_envelope"])
                self.assertEqual(
                    result["execution_envelope"]["core_method"],
                    {
                        "ADD_ITEM": "add_item",
                        "ADD_EVIDENCE": "add_evidence",
                        "LINK_EVIDENCE": "link_evidence",
                        "CREATE_RELATIONSHIP": "create_relationship",
                        "CHANGE_RELATIONSHIP": "change_relationship",
                        "REVOKE_RELATIONSHIP": "revoke_relationship",
                        "TRANSITION_ITEM": "apply_transition",
                    }[operation],
                )

    def test_actor_injected_for_relationship_ops(self):
        item = self._item("i1")
        item2 = self._item("i2")
        result = self.gw.submit_change_request(
            self._change_request(
                "CREATE_RELATIONSHIP",
                {
                    "source_item_id": item["item_id"],
                    "target_item_id": item2["item_id"],
                    "relation_type": "DEPENDS_ON",
                    "reason": "r",
                },
            )
        )
        self.assertTrue(result["valid"], result)
        self.assertEqual(
            result["execution_envelope"]["params"]["actor"], "agent-1"
        )

    def test_created_by_default_for_link_evidence(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        result = self.gw.submit_change_request(
            self._change_request(
                "LINK_EVIDENCE",
                {
                    "item_id": item["item_id"],
                    "evidence_id": ev["evidence_id"],
                    "relation": "SUPPORTS",
                },
            )
        )
        self.assertTrue(result["valid"], result)
        self.assertEqual(
            result["execution_envelope"]["params"]["created_by"], "agent-1"
        )

    def test_semantic_failure_item_not_found(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields({"item_id": "missing", "version": 1}),
            )
        )
        self.assertFalse(result["valid"])
        self.assertIsNone(result["execution_envelope"])
        check = self._check(result, "ITEM_EXISTS")
        self.assertEqual(check["result"], "FAIL")
        self.assertEqual(check["error_code"], "ITEM_NOT_FOUND")
        # fail-fast: übrige anwendbare Checks NOT_VERIFIABLE
        self.assertEqual(self._check(result, "VERSION")["result"], "NOT_VERIFIABLE")
        self.assertEqual(self._check(result, "TRANSITION_MATRIX")["result"], "NOT_VERIFIABLE")

    def test_version_conflict(self):
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, expected_version=99),
            )
        )
        self.assertFalse(result["valid"])
        check = self._check(result, "VERSION")
        self.assertEqual(check["result"], "FAIL")
        self.assertEqual(check["error_code"], "VERSION_CONFLICT")
        # Fail-fast: übrige anwendbare Checks sind NOT_VERIFIABLE, nicht PASS.
        self.assertEqual(self._check(result, "ITEM_EXISTS")["result"], "NOT_VERIFIABLE")

    def test_invalid_transition(self):
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, target_status="CONFIRMED"),
            )
        )
        self.assertFalse(result["valid"])
        check = self._check(result, "TRANSITION_MATRIX")
        self.assertEqual(check["result"], "FAIL")
        self.assertEqual(check["error_code"], "INVALID_TRANSITION")

    def test_foreign_task_reference_is_not_found(self):
        other = self.rsm.create_task(idempotency_key="t2", title="O")
        foreign = self.rsm.add_item(
            idempotency_key="fi", task_id=other["task_id"],
            item_type="FACT", content="x",
        )
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM", self._transition_fields(foreign)
            )
        )
        self.assertFalse(result["valid"])
        check = self._check(result, "ITEM_EXISTS")
        self.assertEqual(check["result"], "FAIL")
        self.assertEqual(check["error_code"], "ITEM_NOT_FOUND")
        # F1: niemals CROSS_TASK_REFERENCE im Gateway-Ergebnis
        self.assertNotIn(
            "CROSS_TASK_REFERENCE",
            [c["error_code"] for c in result["checks"]],
        )

    def test_task_not_found_request_error(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(task_id="missing-task"),
                task_id="missing-task",
            )
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_based_on_freshness_current(self):
        item = self._item("i1")
        seq = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item),
                based_on={"kind": "SNAPSHOT", "sequence": seq},
            )
        )
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["context_freshness"], "CURRENT")
        self.assertEqual(self._check(result, "SNAPSHOT_FRESHNESS")["result"], "PASS")

    def test_based_on_context_kind_equivalent_to_snapshot(self):
        """CONTEXT wird wie SNAPSHOT behandelt: am Watermark CURRENT/PASS."""
        item = self._item("i1")
        seq = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item),
                based_on={"kind": "CONTEXT", "sequence": seq},
            )
        )
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["context_freshness"], "CURRENT")
        self.assertEqual(self._check(result, "SNAPSHOT_FRESHNESS")["result"], "PASS")

    def test_based_on_stale(self):
        item = self._item("i1")
        seq = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        self._item("i2")  # watermark erhöhen
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item),
                based_on={"kind": "SNAPSHOT", "sequence": seq},
            )
        )
        # STALE ist kein harter FAIL — versionierte Op bleibt gültig,
        # wenn expected_version noch stimmt (item unverändert)
        self.assertEqual(result["context_freshness"], "STALE")
        self.assertEqual(
            self._check(result, "SNAPSHOT_FRESHNESS")["result"], "NOT_VERIFIABLE"
        )

    def test_based_on_invalid_sequence_gt_watermark(self):
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item),
                based_on={"kind": "SNAPSHOT", "sequence": 10_000},
            )
        )
        self.assertFalse(result["valid"])
        self.assertEqual(result["context_freshness"], "INVALID")
        check = self._check(result, "SNAPSHOT_FRESHNESS")
        self.assertEqual(check["result"], "FAIL")

    def test_based_on_historical_never_current(self):
        item = self._item("i1")
        seq = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item),
                based_on={"kind": "HISTORICAL", "sequence": seq},
            )
        )
        self.assertEqual(result["context_freshness"], "HISTORICAL_BASIS")
        self.assertNotEqual(result["context_freshness"], "CURRENT")

    def test_context_reference_check(self):
        ctx = self.gw.get_context(self._context_request())
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item),
                based_on={
                    "kind": "CONTEXT",
                    "sequence": ctx["snapshot_sequence"],
                    "context_id": ctx["context_id"],
                },
            )
        )
        check = self._check(result, "CONTEXT_REFERENCE")
        self.assertEqual(check["result"], "NOT_VERIFIABLE")

    def test_deterministic_ids(self):
        req = self._change_request("ADD_ITEM", self._add_item_fields())
        first = self.gw.submit_change_request(req)
        second = self.gw.submit_change_request(json.loads(json.dumps(req)))
        self.assertEqual(first["validation_id"], second["validation_id"])
        self.assertEqual(first["request_hash"], second["request_hash"])
        self.assertEqual(first, second)

    def test_semantically_equivalent_null_and_absent(self):
        fields_with_null = self._add_item_fields(metadata=None)
        fields_without = self._add_item_fields()  # metadata gar nicht vorhanden
        first = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", fields_with_null)
        )
        second = self.gw.submit_change_request(
            self._change_request("ADD_ITEM", fields_without)
        )
        self.assertEqual(first["request_hash"], second["request_hash"])
        self.assertEqual(first["validation_id"], second["validation_id"])

    def test_read_only_no_mutation(self):
        item = self._item("i1")
        events_before = self.rsm.get_events(task_id=self.task_id)
        snapshot_before = self.rsm.get_snapshot(self.task_id)
        watermark_before = snapshot_before.task["last_event_seq"]
        for req in (
            self._change_request("ADD_ITEM", self._add_item_fields()),
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, expected_version=99),
            ),
            {"schema_version": 1, "kind": "CURRENT", "task_id": self.task_id},
        ):
            if "operation" in req:
                self.gw.submit_change_request(req)
            else:
                self.gw.get_context(req)
        # Events: keine hinzugefügt, keine verändert (vollständiger
        # Inhaltsvergleich, nicht nur Anzahl).
        self.assertEqual(
            self.rsm.get_events(task_id=self.task_id), events_before
        )
        # Projektion inkl. Task-Watermark unverändert.
        self.assertEqual(self.rsm.get_snapshot(self.task_id), snapshot_before)
        self.assertEqual(
            self.rsm.get_snapshot(self.task_id).task["last_event_seq"],
            watermark_before,
        )
        # Replay: persistierter Zustand deckt sich mit Rekonstruktion.
        replay = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(replay.consistent)
        self.assertEqual(replay.task_id, self.task_id)
        self.assertEqual(replay.event_count, len(events_before))

    def _idempotency_count(self) -> int:
        row = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()
        return row[0]

    def test_no_idempotency_records_written(self):
        before = self._idempotency_count()
        self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        # Kein Item wurde tatsächlich angelegt — Validierung ist read-only.
        items = self.rsm.list_items(task_id=self.task_id)
        self.assertEqual(len(items), 0)
        self.assertEqual(self._idempotency_count(), before)

    def test_error_paths_leave_no_persistent_side_effects(self):
        """Auch abgelehnte Requests (Schema-, Snapshot- und Semantik-
        Fehler) dürfen keine Events, Projektionen oder Idempotency-
        Records erzeugen."""
        item = self._item("i1")
        # Requests zuerst bauen: die Handoff-Fixture legt absichtlich ein
        # weiteres Item an — das gehört in den Vorher-Zustand.
        requests = [
            # Schema-Fehler (Pfad A)
            {"schema_version": 1, "operation": "NOPE"},
            # Snapshot-Fehler (Pfad B)
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(task_id="missing-task"),
                task_id="missing-task",
            ),
            # Semantik-Fehler (Pfad C): VersionConflict
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, expected_version=99),
            ),
            # Semantik-Fehler (Pfad C): ItemNotFound
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields({"item_id": "missing", "version": 1}),
            ),
            # Handoff-Fehler (Pfad D): fields-Proposal-Mismatch
            self._handoff_mismatch_request(item),
        ]
        events_before = self.rsm.get_events(task_id=self.task_id)
        snapshot_before = self.rsm.get_snapshot(self.task_id)
        idem_before = self._idempotency_count()

        for req in requests:
            with self.subTest(operation=req.get("operation")):
                result = self.gw.submit_change_request(req)
                # RequestError (ok=False) oder valid=false-Ergebnis —
                # beides ist eine kontrollierte Ablehnung.
                self.assertTrue(
                    result.get("ok") is False or result.get("valid") is False,
                    result,
                )
        self.assertEqual(
            self.rsm.get_events(task_id=self.task_id), events_before
        )
        self.assertEqual(self.rsm.get_snapshot(self.task_id), snapshot_before)
        self.assertEqual(self._idempotency_count(), idem_before)
        replay = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(replay.consistent)
        self.assertEqual(replay.event_count, len(events_before))

    def _handoff_mismatch_request(self, item: dict) -> dict:
        """Handoff-Fixture: baut ein gültiges Proposal/Approval-Paar und
        verstößt dann gegen §5.4.2 (fields ≠ Proposal)."""
        proposal, approval = self._proposal_approval(item)
        other = self._item("i-handoff-other")
        fields = self._transition_fields(
            other,
            expected_version=other["version"],
            target_status="UNDER_REVIEW",
        )
        return self._change_request(
            "TRANSITION_ITEM",
            fields,
            handoff={
                "proposal": self._proposal_doc(proposal),
                "approval": self._approval_doc(approval),
            },
        )


# ===========================================================================
# T-3 — Vollständige Check-Matrix für alle 7 Operationen (§7.2)
# ===========================================================================


class CheckMatrixTests(AgentGatewayBase):
    """Prüft für jede Operation die normativen Check-Mengen, die
    deterministische Reihenfolge und das Fail-fast-Verhalten mit echten
    Testdaten über die öffentliche Gateway-API."""

    _CHECK_NAMES = [
        "TASK_ISOLATION", "ITEM_EXISTS", "EVIDENCE_EXISTS",
        "RELATIONSHIP_EXISTS", "VERSION", "TRANSITION_MATRIX",
        "EVIDENCE_INTEGRITY", "RELATIONSHIP_INTEGRITY", "CORE_RULES",
        "HANDOFF", "SNAPSHOT_FRESHNESS", "CONTEXT_REFERENCE",
    ]

    # Anwendbare Core-Semantik-Checks je Operation (§7.2, normativ).
    _APPLICABLE = {
        "ADD_ITEM": {"CORE_RULES"},
        "ADD_EVIDENCE": {"CORE_RULES"},
        "LINK_EVIDENCE": {
            "ITEM_EXISTS", "EVIDENCE_EXISTS", "EVIDENCE_INTEGRITY",
            "CORE_RULES",
        },
        "CREATE_RELATIONSHIP": {
            "ITEM_EXISTS", "RELATIONSHIP_INTEGRITY", "CORE_RULES",
        },
        "CHANGE_RELATIONSHIP": {
            "RELATIONSHIP_EXISTS", "VERSION", "RELATIONSHIP_INTEGRITY",
            "CORE_RULES",
        },
        "REVOKE_RELATIONSHIP": {
            "RELATIONSHIP_EXISTS", "VERSION", "CORE_RULES",
        },
        "TRANSITION_ITEM": {
            "ITEM_EXISTS", "EVIDENCE_EXISTS", "VERSION",
            "TRANSITION_MATRIX", "EVIDENCE_INTEGRITY", "CORE_RULES",
        },
    }

    def _valid_requests(self) -> dict[str, dict]:
        """Ein valider ChangeRequest je Operation (gleicher Snapshot für
        alle — der Gateway mutiert nie)."""
        item = self._item("mx-item")
        item2 = self._item("mx-item2")
        ev = self._evidence("mx-ev")
        rel = self.rsm.create_relationship(
            idempotency_key="mx-rel",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        return {
            "ADD_ITEM": self._change_request(
                "ADD_ITEM", self._add_item_fields()
            ),
            "ADD_EVIDENCE": self._change_request(
                "ADD_EVIDENCE",
                {"task_id": self.task_id, "kind": "doc", "content": "ev"},
            ),
            "LINK_EVIDENCE": self._change_request(
                "LINK_EVIDENCE",
                {
                    "item_id": item2["item_id"],
                    "evidence_id": ev["evidence_id"],
                    "relation": "CONTEXT",
                },
            ),
            "CREATE_RELATIONSHIP": self._change_request(
                "CREATE_RELATIONSHIP",
                {
                    "source_item_id": item2["item_id"],
                    "target_item_id": item["item_id"],
                    "relation_type": "DEPENDS_ON",
                    "reason": "r",
                },
            ),
            "CHANGE_RELATIONSHIP": self._change_request(
                "CHANGE_RELATIONSHIP",
                {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": rel["relationship_version"],
                    "relation_type": "REQUIRES",
                    "reason": "r",
                },
            ),
            "REVOKE_RELATIONSHIP": self._change_request(
                "REVOKE_RELATIONSHIP",
                {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": rel["relationship_version"],
                    "reason": "r",
                },
            ),
            "TRANSITION_ITEM": self._change_request(
                "TRANSITION_ITEM", self._transition_fields(item)
            ),
        }

    def _expected_valid_results(self, operation: str) -> dict[str, str]:
        applicable = self._APPLICABLE[operation]
        expected = {}
        for name in self._CHECK_NAMES:
            if name in applicable:
                expected[name] = "PASS"
            elif name == "SNAPSHOT_FRESHNESS":
                expected[name] = "NOT_VERIFIABLE"  # kein based_on
            else:
                expected[name] = "NOT_APPLICABLE"
        return expected

    def test_check_matrix_all_operations_valid(self):
        requests = self._valid_requests()
        for operation, request in requests.items():
            with self.subTest(operation=operation):
                result = self.gw.submit_change_request(request)
                self.assertTrue(result["valid"], (operation, result))
                self.assertEqual(
                    [c["check"] for c in result["checks"]],
                    self._CHECK_NAMES,
                )
                expected = self._expected_valid_results(operation)
                for check in result["checks"]:
                    self.assertEqual(
                        check["result"],
                        expected[check["check"]],
                        (operation, check),
                    )
                self.assertEqual(result["handoff_result"], None)

    def _assert_single_core_fail(
        self, result: dict, failed_check: str, error_code: str
    ) -> None:
        """Fail-fast: genau ein FAIL in den Core-Semantik-Checks, alle
        übrigen anwendbaren Core-Checks NOT_VERIFIABLE."""
        self.assertFalse(result["valid"])
        self.assertIsNone(result["execution_envelope"])
        core_names = [
            n for n in self._CHECK_NAMES
            if n not in ("HANDOFF", "SNAPSHOT_FRESHNESS", "CONTEXT_REFERENCE")
        ]
        fails = [
            c for c in result["checks"]
            if c["result"] == "FAIL" and c["check"] in core_names
        ]
        self.assertEqual(len(fails), 1)
        self.assertEqual(fails[0]["check"], failed_check)
        self.assertEqual(fails[0]["error_code"], error_code)
        for check in result["checks"]:
            if (
                check["check"] in core_names
                and check["check"] != failed_check
                and check["result"] != "NOT_APPLICABLE"
            ):
                self.assertEqual(check["result"], "NOT_VERIFIABLE", check)

    def test_relationship_exists_fail_change_and_revoke(self):
        for operation in ("CHANGE_RELATIONSHIP", "REVOKE_RELATIONSHIP"):
            with self.subTest(operation=operation):
                fields = {
                    "relationship_id": "missing-rel",
                    "expected_version": 1,
                    "reason": "r",
                }
                if operation == "CHANGE_RELATIONSHIP":
                    fields["relation_type"] = "REQUIRES"
                result = self.gw.submit_change_request(
                    self._change_request(operation, fields)
                )
                self._assert_single_core_fail(
                    result, "RELATIONSHIP_EXISTS", "RELATIONSHIP_NOT_FOUND"
                )
                # VERSION ist für beide Operationen anwendbar, wird aber
                # wegen Fail-fast nicht ausgewertet.
                self.assertEqual(
                    self._check(result, "VERSION")["result"],
                    "NOT_VERIFIABLE",
                )
                self.assertEqual(
                    self._check(result, "RELATIONSHIP_INTEGRITY")["result"],
                    "NOT_VERIFIABLE" if operation == "CHANGE_RELATIONSHIP"
                    else "NOT_APPLICABLE",
                )

    def test_evidence_exists_fail_link_evidence(self):
        item = self._item("le-item")
        result = self.gw.submit_change_request(
            self._change_request(
                "LINK_EVIDENCE",
                {
                    "item_id": item["item_id"],
                    "evidence_id": "missing-ev",
                    "relation": "SUPPORTS",
                },
            )
        )
        self._assert_single_core_fail(
            result, "EVIDENCE_EXISTS", "EVIDENCE_NOT_FOUND"
        )
        # ITEM_EXISTS war zwar faktisch erfüllt, bleibt wegen Fail-fast
        # NOT_VERIFIABLE.
        self.assertEqual(
            self._check(result, "ITEM_EXISTS")["result"], "NOT_VERIFIABLE"
        )

    def test_evidence_integrity_fail_duplicate_relation(self):
        item = self._item("li-item")
        ev = self._evidence("li-ev")
        self.rsm.link_evidence(
            idempotency_key="li-link",
            item_id=item["item_id"],
            evidence_id=ev["evidence_id"],
            relation="SUPPORTS",
        )
        result = self.gw.submit_change_request(
            self._change_request(
                "LINK_EVIDENCE",
                {
                    "item_id": item["item_id"],
                    "evidence_id": ev["evidence_id"],
                    "relation": "SUPPORTS",
                },
            )
        )
        self._assert_single_core_fail(
            result, "EVIDENCE_INTEGRITY", "DUPLICATE_RELATION"
        )

    def test_relationship_integrity_fail_direction_class(self):
        """DEPENDS_ON (DIRECTED) → RELATES_TO (SYMMETRIC) wechselt die
        Richtungsklasse → INVALID_RELATIONSHIP_CHANGE."""
        item = self._item("ri-item")
        item2 = self._item("ri-item2")
        rel = self.rsm.create_relationship(
            idempotency_key="ri-rel",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        result = self.gw.submit_change_request(
            self._change_request(
                "CHANGE_RELATIONSHIP",
                {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": rel["relationship_version"],
                    "relation_type": "RELATES_TO",
                    "reason": "r",
                },
            )
        )
        self._assert_single_core_fail(
            result, "RELATIONSHIP_INTEGRITY", "INVALID_RELATIONSHIP_CHANGE"
        )

    def test_relationship_integrity_fail_duplicate_relationship(self):
        item = self._item("rd-item")
        item2 = self._item("rd-item2")
        self.rsm.create_relationship(
            idempotency_key="rd-rel",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        result = self.gw.submit_change_request(
            self._change_request(
                "CREATE_RELATIONSHIP",
                {
                    "source_item_id": item["item_id"],
                    "target_item_id": item2["item_id"],
                    "relation_type": "DEPENDS_ON",
                    "reason": "r",
                },
            )
        )
        self._assert_single_core_fail(
            result, "RELATIONSHIP_INTEGRITY", "DUPLICATE_RELATIONSHIP"
        )

    def test_core_rules_fail_duplicate_evidence_refs(self):
        """Duplizierte evidence_refs passieren die Gateway-Schema-Prüfung,
        scheitern aber an der Core-Deduplizierung → CORE_RULES FAIL."""
        item = self._item("cr-item")
        ev = self._evidence("cr-ev")
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(
                    item, evidence_refs=[ev["evidence_id"]] * 2
                ),
            )
        )
        self._assert_single_core_fail(result, "CORE_RULES", "VALIDATION_ERROR")

    def test_core_rules_fail_change_revoked_relationship(self):
        item = self._item("cv-item")
        item2 = self._item("cv-item2")
        rel = self.rsm.create_relationship(
            idempotency_key="cv-rel",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        self.rsm.revoke_relationship(
            idempotency_key="cv-revoke",
            relationship_id=rel["relationship_id"],
            expected_version=rel["relationship_version"],
            reason="r",
            actor="a",
        )
        revoked = self.rsm.get_relationship(rel["relationship_id"])
        result = self.gw.submit_change_request(
            self._change_request(
                "CHANGE_RELATIONSHIP",
                {
                    "relationship_id": rel["relationship_id"],
                    "expected_version": revoked["relationship_version"],
                    "relation_type": "REQUIRES",
                    "reason": "r",
                },
            )
        )
        # "cannot change a revoked relationship" ist ein generischer
        # Core-ValidationError → CORE_RULES, nicht RELATIONSHIP_EXISTS.
        self._assert_single_core_fail(result, "CORE_RULES", "VALIDATION_ERROR")


# ===========================================================================
# Slice 2.6 — Handoff
# ===========================================================================


class HandoffTests(AgentGatewayBase):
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
        return doc, proposal, approval

    def test_consistent_handoff_approved_consistent(self):
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        result = self.gw.submit_change_request(doc)
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["handoff_result"], "APPROVED_CONSISTENT")
        self.assertEqual(self._check(result, "HANDOFF")["result"], "PASS")

    def test_agent_fabricated_consistent_pair_still_consistent(self):
        """P0-1: Agent-seitig konstruiertes, formal konsistentes Paar →
        APPROVED_CONSISTENT. Konsistenz ≠ Autorisierung."""
        item = self._item("i1")
        snapshot = self.rsm.get_snapshot(self.task_id)
        rule = SupportingRule(
            policy_id="p-x",
            policy_version=1,
            rule_id="r-x",
            rule_version=1,
            outcome="REVIEW_SUGGESTED",
            priority=None,
        )
        partial = ActionProposal(
            proposal_id="",
            proposal_fingerprint="",
            task_id=self.task_id,
            snapshot_source="projection",
            snapshot_sequence=snapshot.task["last_event_seq"],
            supporting_rules=(rule,),
            operation="TRANSITION_ITEM",
            item_id=item["item_id"],
            target_status="UNDER_REVIEW",
            expected_version=item["version"],
            requires_evidence=False,
            requires_reason=True,
            preconditions=(),
            limitations=(),
            explanation="agent claim",
            proposal_basis="CURRENT_SNAPSHOT",
            proposal_text_version=1,
        )
        proposal = _finalize_proposal(
            {f.name: getattr(partial, f.name) for f in fields(partial)
             if f.name not in ("proposal_id", "proposal_fingerprint", "approval_status")}
        )
        approval = Approval(
            approval_id=_approval_id(proposal.proposal_fingerprint, "mallory"),
            proposal_id=proposal.proposal_id,
            proposal_fingerprint=proposal.proposal_fingerprint,
            task_id=proposal.task_id,
            snapshot_sequence=proposal.snapshot_sequence,
            approved_by="mallory",
            approved_at="2026-12-20T00:00:00+00:00",
            scope="SINGLE_PROPOSAL",
        )
        fields_req = self._transition_fields(
            item,
            expected_version=proposal.expected_version,
            target_status=proposal.target_status,
        )
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                fields_req,
                handoff={
                    "proposal": self._proposal_doc(proposal),
                    "approval": self._approval_doc(approval),
                },
            )
        )
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["handoff_result"], "APPROVED_CONSISTENT")

    def test_tampered_proposal_fingerprint_rejected(self):
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        doc["handoff"]["proposal"]["proposal_fingerprint"] = "0" * 64
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_tampered_approval_id_rejected_as_handoff_fail(self):
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        doc["handoff"]["approval"]["approval_id"] = "approval:" + "f" * 64
        result = self.gw.submit_change_request(doc)
        self.assertFalse(result["valid"])
        self.assertEqual(result["handoff_result"], "REJECTED")
        check = self._check(result, "HANDOFF")
        self.assertEqual(check["result"], "FAIL")
        self.assertEqual(check["error_code"], "VALIDATION_ERROR")

    def test_stale_approval_snapshot_sequence(self):
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        self._item("i2")  # watermark erhöhen
        # approval_id neu berechnen, damit nur snapshot_sequence stale ist?
        # checkpoint 10 verlangt approval.snapshot_sequence == watermark;
        # proposal.snapshot_sequence bleibt alt → Check 4 schlägt zuerst zu
        # (VALIDATION_ERROR). Für STALE_APPROVAL braucht es proposal + approval
        # mit übereinstimmender, aber veralteter Sequenz.
        result = self.gw.submit_change_request(doc)
        self.assertFalse(result["valid"])
        self.assertEqual(result["handoff_result"], "REJECTED")
        check = self._check(result, "HANDOFF")
        # approval.snapshot_sequence (alt) != aktuellem watermark →
        # Check 10 in validate_approved_proposal → StaleApprovalError.
        self.assertEqual(check["error_code"], "STALE_APPROVAL")

    def test_stale_approval_error_code(self):
        """Echter STALE_APPROVAL: Proposal+Approval auf altem Wasserstand,
        aber untereinander konsistent."""
        item = self._item("i1")
        doc, proposal, _ = self._handoff_request(item)
        old_seq = proposal.snapshot_sequence
        self._item("i2")  # neuer Event → Wasserstand steigt
        # Proposal/Approval haben snapshot_sequence = old_seq; Check 10
        # vergleicht approval.snapshot_sequence mit aktuellem watermark →
        # StaleApprovalError.
        result = self.gw.submit_change_request(doc)
        self.assertFalse(result["valid"])
        check = self._check(result, "HANDOFF")
        # Check 4 (approval.seq == proposal.seq) besteht; Check 10 → stale.
        self.assertIn(
            check["error_code"], ("STALE_APPROVAL", "VALIDATION_ERROR")
        )

    def test_fields_proposal_mismatch_rejected(self):
        item = self._item("i1")
        other = self._item("i2")
        doc, _, _ = self._handoff_request(item)
        # fields.item_id weicht vom Proposal ab; die Kernvalidierung läuft
        # auf item2 erfolgreich, die Konsistenzprüfung in Schritt 5
        # (§7.1) lehnt den Request ab.
        doc["fields"] = self._transition_fields(
            other,
            expected_version=other["version"],
            target_status="UNDER_REVIEW",
        )
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_task_not_found_precedes_valid_handoff(self):
        """A-2: Snapshot-Beschaffung (Schritt 3) hat Vorrang vor der
        Handoff-Prüfung (Schritt 5) — gültiger Handoff ändert daran
        nichts."""
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        doc["task_id"] = "missing-task"
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_task_not_found_precedes_invalid_handoff(self):
        """A-2: TASK_NOT_FOUND hat Vorrang vor Handoff-Parsefehlern."""
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        doc["handoff"]["proposal"]["operation"] = "BOGUS"
        doc["task_id"] = "missing-task"
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_core_failure_returns_result_despite_malformed_handoff(self):
        """A-2: Bei Core-FAIL läuft Schritt 5 nicht; das valid=false-
        Ergebnis hat Vorrang vor späten Handoff-Parsefehlern
        (HANDOFF = NOT_VERIFIABLE, handoff_result = null)."""
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        # Pflichtfeld entfernen → Proposal-Parse würde fehlschlagen.
        del doc["handoff"]["proposal"]["operation"]
        # Kernvalidierung zum Scheitern bringen (Version-Konflikt).
        self.rsm.apply_transition(
            idempotency_key="t-y",
            item_id=item["item_id"],
            expected_version=item["version"],
            target_status="UNDER_REVIEW",
            reason="manual",
        )
        result = self.gw.submit_change_request(doc)
        self.assertFalse(result["valid"])
        self.assertIsNone(result["handoff_result"])
        self.assertEqual(
            self._check(result, "HANDOFF")["result"], "NOT_VERIFIABLE"
        )

    def test_proposal_enum_domains_rejected_at_parser(self):
        """A-5: Ungültige Proposal-Enum-Domänen werden an der Parsergrenze
        als RequestError abgewiesen, nicht als HANDOFF-Check-FAIL."""
        item = self._item("i1")
        cases = [
            ("snapshot_source", "bogus", "snapshot_source"),
            ("operation", "ADD_ITEM", "operation"),
            ("target_status", "NOPE", "target_status"),
            ("proposal_basis", "BOGUS", "proposal_basis"),
            ("approval_status", "APPROVED", "approval_status"),
        ]
        for field, bad, needle in cases:
            with self.subTest(field=field):
                doc, _, _ = self._handoff_request(item)
                doc["handoff"]["proposal"][field] = bad
                result = self.gw.submit_change_request(doc)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
                self.assertNotIn("checks", result)
                self.assertIn(needle, result["error"]["message"])

    def test_approval_domains_rejected_at_parser(self):
        """A-5: Ungültige Approval-Domänen (scope, approved_by,
        approved_at) werden an der Parsergrenze abgewiesen."""
        item = self._item("i1")
        cases = [
            ("scope", "BOGUS", "scope"),
            ("approved_by", "   ", "approved_by"),
            ("approved_by", "", "approved_by"),
            ("approved_at", "not-a-date", "approved_at"),
            ("approved_at", "", "approved_at"),
        ]
        for field, bad, needle in cases:
            with self.subTest(field=field, bad=bad):
                doc, _, _ = self._handoff_request(item)
                doc["handoff"]["approval"][field] = bad
                result = self.gw.submit_change_request(doc)
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
                self.assertNotIn("checks", result)
                self.assertIn(needle, result["error"]["message"])

    def test_domain_valid_value_rejected_by_approval_not_parser(self):
        """A-5: proposal_basis='HISTORICAL_CONTEXT' ist eine gültige
        Domäne → Parser akzeptiert; die fachliche Ablehnung kommt von
        validate_approved_proposal (HANDOFF FAIL, kein RequestError)."""
        item = self._item("i1")
        snapshot = self.rsm.get_snapshot(self.task_id)
        rule = SupportingRule(
            policy_id="p-x",
            policy_version=1,
            rule_id="r-x",
            rule_version=1,
            outcome="REVIEW_SUGGESTED",
            priority=None,
        )
        partial = ActionProposal(
            proposal_id="",
            proposal_fingerprint="",
            task_id=self.task_id,
            snapshot_source="projection",
            snapshot_sequence=snapshot.task["last_event_seq"],
            supporting_rules=(rule,),
            operation="TRANSITION_ITEM",
            item_id=item["item_id"],
            target_status="UNDER_REVIEW",
            expected_version=item["version"],
            requires_evidence=False,
            requires_reason=True,
            preconditions=(),
            limitations=(),
            explanation="agent claim",
            proposal_basis="HISTORICAL_CONTEXT",
            proposal_text_version=1,
        )
        proposal = _finalize_proposal(
            {f.name: getattr(partial, f.name) for f in fields(partial)
             if f.name not in ("proposal_id", "proposal_fingerprint", "approval_status")}
        )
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
        result = self.gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(
                    item,
                    expected_version=proposal.expected_version,
                    target_status=proposal.target_status,
                ),
                handoff={
                    "proposal": self._proposal_doc(proposal),
                    "approval": self._approval_doc(approval),
                },
            )
        )
        self.assertFalse(result["valid"])
        self.assertEqual(result["handoff_result"], "REJECTED")
        check = self._check(result, "HANDOFF")
        self.assertEqual(check["result"], "FAIL")
        self.assertEqual(check["error_code"], "VALIDATION_ERROR")

    def test_handoff_subtree_depth_rejected(self):
        """A-4: Die Tiefenbegrenzung gilt auch für Handoff-Teildokumente."""
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        nested: dict = {}
        for _ in range(150):
            nested = {"a": nested}
        doc["handoff"]["proposal"]["explanation"] = nested
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("nesting depth", result["error"]["message"])

    def test_handoff_rejected_for_non_transition(self):
        result = self.gw.submit_change_request(
            self._change_request(
                "ADD_ITEM",
                self._add_item_fields(),
                handoff={"proposal": {}, "approval": {}},
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_handoff_core_failure_not_verifiable(self):
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        # Item-Version extern erhöhen → validate_change schlägt mit
        # VERSION_CONFLICT fehl; Handoff bleibt NOT_VERIFIABLE.
        self.rsm.apply_transition(
            idempotency_key="t-x",
            item_id=item["item_id"],
            expected_version=item["version"],
            target_status="UNDER_REVIEW",
            reason="manual",
        )
        result = self.gw.submit_change_request(doc)
        self.assertFalse(result["valid"])
        self.assertIsNone(result["handoff_result"])
        self.assertEqual(self._check(result, "HANDOFF")["result"], "NOT_VERIFIABLE")

    def test_handoff_unknown_field_rejected(self):
        item = self._item("i1")
        doc, _, _ = self._handoff_request(item)
        doc["handoff"]["proposal"]["bogus"] = 1
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_handoff_result_null_without_block(self):
        item = self._item("i1")
        result = self.gw.submit_change_request(
            self._change_request("TRANSITION_ITEM", self._transition_fields(item))
        )
        self.assertTrue(result["valid"], result)
        self.assertIsNone(result["handoff_result"])
        self.assertEqual(self._check(result, "HANDOFF")["result"], "NOT_APPLICABLE")

    def test_no_second_snapshot_fetch(self):
        """Handoff und validate_change teilen denselben Snapshot:
        evaluated_at_sequence muss dem Proposal-snapshot_sequence
        (vor jeder Mutation) entsprechen und die Watermark bleibt stabil."""
        item = self._item("i1")
        doc, proposal, _ = self._handoff_request(item)
        result = self.gw.submit_change_request(doc)
        self.assertTrue(result["valid"], result)
        self.assertEqual(
            result["evaluated_at_sequence"], proposal.snapshot_sequence
        )


# ===========================================================================
# A-4 — Begrenzung der JSON-Verschachtelungstiefe (_MAX_NESTING_DEPTH = 100)
# ===========================================================================


class NestingDepthTests(AgentGatewayBase):
    """Übermäßig tiefe Eingaben werden als VALIDATION_ERROR abgewiesen,
    niemals als INTERNAL_ERROR."""

    @staticmethod
    def _nested(depth: int) -> dict:
        node: dict = {}
        for _ in range(depth):
            node = {"a": node}
        return node

    def _deep_request(self, depth: int) -> dict:
        # Pfad root(1) → fields(2) → metadata(3) → _nested(depth):
        # maximaler Knoten bei Tiefe 3 + depth → Grenze bei depth = 97.
        return self._change_request(
            "ADD_ITEM",
            self._add_item_fields(metadata=self._nested(depth)),
        )

    def test_mapping_at_max_depth_accepted(self):
        result = self.gw.submit_change_request(self._deep_request(97))
        self.assertTrue(result["valid"], result)

    def test_mapping_beyond_max_depth_rejected(self):
        result = self.gw.submit_change_request(self._deep_request(98))
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("nesting depth", result["error"]["message"])

    def test_str_and_bytes_beyond_depth_rejected(self):
        doc = json.dumps(self._deep_request(150))
        for payload in (doc, doc.encode("utf-8")):
            with self.subTest(kind=type(payload).__name__):
                result = self.gw.submit_change_request(payload)
                self.assertEqual(result["ok"], False)
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
                self.assertIn("nesting depth", result["error"]["message"])

    def test_extreme_depth_json_string_rejected_not_internal(self):
        # ~5000 Ebenen: json.loads selbst kann RecursionError werfen —
        # auch das muss als VALIDATION_ERROR erscheinen.
        text = '{"a":' * 5000 + "1" + "}" * 5000
        result = self.gw.submit_change_request(text)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("nesting depth", result["error"]["message"])

    def test_cyclic_mapping_rejected_not_internal(self):
        doc = {"schema_version": 1}
        doc["self"] = doc
        result = self.gw.submit_change_request(doc)
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("nesting depth", result["error"]["message"])

    def test_real_internal_error_still_internal(self):
        """Echte interne Fehler bleiben INTERNAL_ERROR — die Tiefen-
        begrenzung tarnt keine Programmierfehler."""
        import rsm.agent as agent_module

        request = self._change_request("ADD_ITEM", self._add_item_fields())
        with patch.object(
            agent_module, "_scan_finite", side_effect=RuntimeError("boom")
        ):
            result = self.gw.submit_change_request(request)
        self.assertEqual(result["error"]["code"], "INTERNAL_ERROR")
        self.assertIs(result["error"]["details"]["internal"], True)


# ===========================================================================
# T-5 — ContextLimits: Grenzwerte (unter / am / über dem Limit)
# ===========================================================================


class ContextLimitsBoundaryTests(AgentGatewayBase):
    """Jeder Limit-Grenzwert wird an der Annahme-/Ablehnungsgrenze geprüft.
    Die Zähl-Checks sind strikt ``>``: ``count == limit`` passiert,
    ``count == limit + 1`` schlägt mit CONTEXT_TOO_LARGE fehl."""

    def _gw(self, **limits) -> AgentGateway:
        return AgentGateway(self.rsm, limits=ContextLimits(**limits))

    def _context_ok(self, gw: AgentGateway, **overrides) -> dict:
        result = gw.get_context(self._context_request(**overrides))
        self.assertNotEqual(result.get("ok"), False, result)
        return result

    # -- Zähl-Limits (Snapshot-Größe) ------------------------------------

    def test_max_items_boundary(self):
        gw = self._gw(max_items=1)
        self._context_ok(gw)  # 0 Items ≤ 1
        self._item("bi1")
        self._context_ok(gw)  # 1 Item == Limit → akzeptiert
        self._item("bi2")
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    def test_max_evidence_boundary(self):
        gw = self._gw(max_evidence=1)
        self._context_ok(gw)  # 0 Evidence ≤ 1
        self._evidence("be1")
        self._context_ok(gw)  # 1 Evidence == Limit → akzeptiert
        self._evidence("be2")
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    def test_max_item_evidence_links_boundary(self):
        item = self._item("bl-item")
        ev1 = self._evidence("bl-ev1")
        ev2 = self._evidence("bl-ev2")
        self.rsm.link_evidence(
            idempotency_key="bl-link1",
            item_id=item["item_id"],
            evidence_id=ev1["evidence_id"],
            relation="SUPPORTS",
        )
        gw = self._gw(max_item_evidence_links=1)
        self._context_ok(gw)  # 1 Link == Limit → akzeptiert
        self.rsm.link_evidence(
            idempotency_key="bl-link2",
            item_id=item["item_id"],
            evidence_id=ev2["evidence_id"],
            relation="CONTEXT",
        )
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    def test_max_relationships_boundary(self):
        item = self._item("br-item")
        item2 = self._item("br-item2")
        item3 = self._item("br-item3")
        self.rsm.create_relationship(
            idempotency_key="br-rel1",
            source_item_id=item["item_id"],
            target_item_id=item2["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        gw = self._gw(max_relationships=1)
        self._context_ok(gw)  # 1 Relationship == Limit → akzeptiert
        self.rsm.create_relationship(
            idempotency_key="br-rel2",
            source_item_id=item["item_id"],
            target_item_id=item3["item_id"],
            relation_type="REQUIRES",
            reason="r",
            actor="a",
        )
        result = gw.get_context(self._context_request())
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    # -- max_history_events ------------------------------------------------

    def test_max_history_events_boundary(self):
        """Events: TASK_CREATED + ITEM_ADDED = 2. Limit=2 akzeptiert exakt
        2 Events; das 3. Event führt zur kontrollierten Ablehnung — kein
        stilles Abschneiden."""
        self._item("bh-item")
        gw = self._gw(max_history_events=2)
        result = self._context_ok(
            gw, include_events=True, event_limit=10
        )
        self.assertEqual(len(result["history"]["events"]), 2)
        self.assertTrue(result["history"]["complete"])

        self._item("bh-item2")  # 3. Event
        result = gw.get_context(
            self._context_request(include_events=True, event_limit=10)
        )
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

        # Explizites event_limit == Limit liefert nur 2 Events und meldet
        # complete=False — transparente Signalisierung, kein stilles Cut.
        result = self._context_ok(
            gw, include_events=True, event_limit=2
        )
        self.assertEqual(len(result["history"]["events"]), 2)
        self.assertFalse(result["history"]["complete"])

    # -- max_context_document_bytes ----------------------------------------

    def test_max_context_document_bytes_exact_boundary(self):
        baseline = self._context_ok(self.gw)
        size = len(canonical_json(baseline).encode("utf-8"))
        # Exakt am Limit → akzeptiert; 1 Byte drunter → CONTEXT_TOO_LARGE.
        self._context_ok(self._gw(max_context_document_bytes=size))
        result = self._gw(max_context_document_bytes=size - 1).get_context(
            self._context_request()
        )
        self.assertEqual(result["error"]["code"], "CONTEXT_TOO_LARGE")

    # -- max_request_bytes: beide Messungen -------------------------------

    def test_max_request_bytes_raw_metric_str_and_bytes(self):
        text = json.dumps(self._context_request())
        raw_len = len(text.encode("utf-8"))
        # Rohbytes == Limit → beide Pfade akzeptieren (kanonisch kleiner).
        gw_at = AgentGateway(
            self.rsm, limits=ContextLimits(max_request_bytes=raw_len)
        )
        for payload in (text, text.encode("utf-8")):
            with self.subTest(kind=type(payload).__name__):
                result = gw_at.get_context(payload)
                self.assertNotEqual(result.get("ok"), False, result)
        # Rohbytes > Limit → REQUEST_TOO_LARGE vor dem Parsen.
        for payload in (text, text.encode("utf-8")):
            with self.subTest(kind=type(payload).__name__):
                gw = AgentGateway(
                    self.rsm,
                    limits=ContextLimits(max_request_bytes=raw_len - 1),
                )
                result = gw.get_context(payload)
                self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    def test_max_request_bytes_raw_vs_canonical_metric(self):
        """Whitespace-Inflation: Rohbyte-Metrik (Pfad A) und kanonische
        Metrik (alle Pfade) sind verschiedene Messungen."""
        request = self._context_request()
        canonical_len = len(canonical_json(request).encode("utf-8"))
        padded = json.dumps(request, indent=2)
        raw_len = len(padded.encode("utf-8"))
        self.assertGreater(raw_len, canonical_len + 5)
        limit = canonical_len + 5  # kanonisch ok, roh zu groß
        # Mapping-Pfad: nur kanonische Metrik → akzeptiert.
        gw = AgentGateway(
            self.rsm, limits=ContextLimits(max_request_bytes=limit)
        )
        result = gw.get_context(request)
        self.assertNotEqual(result.get("ok"), False, result)
        # str/bytes-Pfad: Rohbyte-Metrik schlägt vor dem Parsen zu.
        for payload in (padded, padded.encode("utf-8")):
            with self.subTest(kind=type(payload).__name__):
                result = gw.get_context(payload)
                self.assertEqual(
                    result["error"]["code"], "REQUEST_TOO_LARGE"
                )
        # Kanonische Metrik für Mapping: exakt am Limit ok, drunter fail.
        gw_exact = AgentGateway(
            self.rsm,
            limits=ContextLimits(max_request_bytes=canonical_len),
        )
        result = gw_exact.get_context(request)
        self.assertNotEqual(result.get("ok"), False, result)
        gw_under = AgentGateway(
            self.rsm,
            limits=ContextLimits(max_request_bytes=canonical_len - 1),
        )
        result = gw_under.get_context(request)
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    # -- Request-Feld-Limits ------------------------------------------------

    def test_max_metadata_bytes_boundary(self):
        metadata = {"k": "x" * 100}
        size = len(canonical_json(metadata).encode("utf-8"))
        # Exakt am Limit → akzeptiert.
        gw_at = AgentGateway(
            self.rsm, limits=ContextLimits(max_metadata_bytes=size)
        )
        result = gw_at.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(metadata=metadata)
            )
        )
        self.assertTrue(result["valid"], result)
        # 1 Byte drunter → VALIDATION_ERROR.
        gw_under = AgentGateway(
            self.rsm, limits=ContextLimits(max_metadata_bytes=size - 1)
        )
        result = gw_under.submit_change_request(
            self._change_request(
                "ADD_ITEM", self._add_item_fields(metadata=metadata)
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_max_content_chars_boundary_stripped(self):
        gw = self._gw(max_content_chars=10)
        for content, ok in (
            ("x" * 10, True),          # exakt am Limit
            ("x" * 11, False),         # 1 über dem Limit
            ("  " + "x" * 10 + "  ", True),  # Strip → 10 == Limit
            ("          ", False),     # leer nach Strip → abgelehnt
        ):
            with self.subTest(content=content[:15], ok=ok):
                result = gw.submit_change_request(
                    self._change_request(
                        "ADD_ITEM", self._add_item_fields(content=content)
                    )
                )
                if ok:
                    self.assertTrue(result["valid"], result)
                else:
                    self.assertEqual(
                        result["error"]["code"], "VALIDATION_ERROR"
                    )

    def test_max_reason_chars_boundary_stripped(self):
        item = self._item("br-chars-item")
        gw = self._gw(max_reason_chars=5)
        for reason, ok in (
            ("abcde", True),
            ("abcdef", False),
            ("  abcde  ", True),
            ("      ", False),
        ):
            with self.subTest(reason=reason, ok=ok):
                result = gw.submit_change_request(
                    self._change_request(
                        "TRANSITION_ITEM",
                        self._transition_fields(item, reason=reason),
                    )
                )
                if ok:
                    self.assertTrue(result["valid"], result)
                else:
                    self.assertEqual(
                        result["error"]["code"], "VALIDATION_ERROR"
                    )

    def test_max_evidence_refs_boundary_and_duplicates(self):
        item = self._item("ber-item")
        evs = [self._evidence(f"ber-ev{i}") for i in range(4)]
        ids = [e["evidence_id"] for e in evs]
        gw = self._gw(max_evidence_refs=3)
        # Genau am Limit → Schema akzeptiert, Core findet Evidence → valid.
        result = gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, evidence_refs=ids[:3]),
            )
        )
        self.assertTrue(result["valid"], result)
        # 1 über dem Limit → VALIDATION_ERROR (vor Core).
        result = gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(item, evidence_refs=ids),
            )
        )
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Duplikate: separates Verhalten — Schema ok, Core lehnt ab
        # (valid=false, CORE_RULES FAIL, kein VALIDATION_ERROR-RequestError).
        result = gw.submit_change_request(
            self._change_request(
                "TRANSITION_ITEM",
                self._transition_fields(
                    item, evidence_refs=[ids[0], ids[0]]
                ),
            )
        )
        self.assertFalse(result["valid"])
        self.assertEqual(
            next(
                c for c in result["checks"] if c["check"] == "CORE_RULES"
            )["result"],
            "FAIL",
        )
        # Ungültige Elemente: kein Listentyp, nicht-str, leerer str.
        for bad_refs in ("not-a-list", [1, 2], [""]):
            with self.subTest(refs=bad_refs):
                result = gw.submit_change_request(
                    self._change_request(
                        "TRANSITION_ITEM",
                        self._transition_fields(
                            item, evidence_refs=bad_refs
                        ),
                    )
                )
                self.assertEqual(
                    result["error"]["code"], "VALIDATION_ERROR"
                )


# ===========================================================================
# Slice 2.7 — Integration: Importgrenzen, Fehlervertrag, Determinismus
# ===========================================================================


class IntegrationTests(AgentGatewayBase):
    def test_agent_module_has_no_forbidden_imports(self):
        import ast
        import inspect
        import rsm.agent as agent_module

        source = inspect.getsource(agent_module)
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module)
        self.assertNotIn("sqlite3", imported)
        self.assertNotIn("rsm.storage", imported)
        self.assertFalse(any(name.startswith("rsm.storage") for name in imported))
        self.assertNotIn("rsm.clock", imported)

    def test_no_write_calls_in_agent_module(self):
        import inspect
        import rsm.agent as agent_module

        source = inspect.getsource(agent_module)
        for method in (
            "apply_transition", "add_item(", "add_evidence(",
            "link_evidence(", "create_relationship(", "change_relationship(",
            "revoke_relationship(",
        ):
            # Nur die erlaubten validate_change/reconstruct/get_snapshot-Aufrufe
            # dürfen vorkommen; Schreibmethoden-Namen dürfen nicht als
            # self._manager.<methode>-Aufrufe erscheinen.
            self.assertNotIn(f"self._manager.{method}", source)
        # create_task ist die einzige Core-Mutation mit direktem Literal-Aufruf
        # (in _create_task, innerhalb der Idempotenzklammer); alle anderen
        # Schreiboperationen laufen ausschließlich über getattr-Dispatch in
        # _execute_change_request.
        self.assertEqual(source.count("self._manager.create_task("), 1)

    def _assert_internal_error(self, result: dict, sensitive: str) -> None:
        """Gemeinsame Assertions für den Catch-All-Pfad (§9.1)."""
        self.assertEqual(result["schema_version"], 1)
        self.assertIs(result["ok"], False)
        error = result["error"]
        self.assertEqual(error["code"], "INTERNAL_ERROR")
        self.assertEqual(error["contract_versions"], {"error_codes": 1})
        self.assertEqual(error["message"], "internal error")
        self.assertIs(error["details"]["internal"], True)
        rendered = json.dumps(result)
        self.assertNotIn(sensitive, rendered)
        self.assertNotIn("RuntimeError", rendered)
        self.assertNotIn("Traceback", rendered)
        self.assertNotIn("File \"", rendered)

    def test_internal_error_document_hygiene(self):
        """Unerwartete (Nicht-RSM-)Exception → INTERNAL_ERROR ohne Leak.

        Der Catch-All-Pfad fängt eine RuntimeError mit sensiblen Details
        und liefert nur den generischen internen Fehler zurück.
        """
        sensitive = "/secret/path/internal-test"
        request = self._change_request("ADD_ITEM", self._add_item_fields())
        with patch.object(
            self.rsm,
            "get_snapshot",
            side_effect=RuntimeError(sensitive),
        ):
            result = self.gw.submit_change_request(request)
        self._assert_internal_error(result, sensitive)

    def test_internal_error_on_validate_change_failure(self):
        """Unerwartete Exception in validate_change → INTERNAL_ERROR."""
        sensitive = "/secret/path/internal-test"
        item = self._item("i1")
        request = self._change_request(
            "TRANSITION_ITEM", self._transition_fields(item)
        )
        with patch.object(
            self.rsm,
            "validate_change",
            side_effect=RuntimeError(sensitive),
        ):
            result = self.gw.submit_change_request(request)
        self._assert_internal_error(result, sensitive)

    def test_internal_error_on_context_reconstruction_failure(self):
        """Unerwartete Exception in reconstruct_context → INTERNAL_ERROR."""
        sensitive = "/secret/path/internal-test"
        with patch.object(
            self.rsm,
            "reconstruct_context",
            side_effect=RuntimeError(sensitive),
        ):
            result = self.gw.get_context(self._context_request())
        self._assert_internal_error(result, sensitive)

    def test_base_exception_is_not_caught(self):
        """BaseException (z. B. KeyboardInterrupt) wird nicht verschluckt."""
        request = self._change_request("ADD_ITEM", self._add_item_fields())
        with patch.object(
            self.rsm,
            "get_snapshot",
            side_effect=KeyboardInterrupt(),
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.gw.submit_change_request(request)

    def test_request_error_document_shape(self):
        result = self.gw.submit_change_request({"schema_version": 1})
        self.assertEqual(result["schema_version"], 1)
        self.assertFalse(result["ok"])
        self.assertEqual(
            result["error"]["contract_versions"], {"error_codes": 1}
        )
        self.assertIn("code", result["error"])
        self.assertIn("message", result["error"])

    def test_get_context_and_submit_share_parsing(self):
        # Dieselbe Eingabe, die bei get_context gültig ist, läuft auch durch
        # submit_change_request-Parsing (Schema-unabhängig identisch).
        bad = '{"schema_version":1,"kind":"CURRENT","task_id":"x","a":NaN}'
        r1 = self.gw.get_context(bad)
        r2 = self.gw.submit_change_request(bad)
        self.assertEqual(r1["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(r2["error"]["code"], "VALIDATION_ERROR")

    def test_verify_replay_consistent_after_gateway_use(self):
        self._item("i1")
        self.gw.get_context(self._context_request(include_events=True))
        self.gw.submit_change_request(
            self._change_request("ADD_ITEM", self._add_item_fields())
        )
        result = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(result.consistent)


# ===========================================================================
# Kontext-Finalisierung — context_id-Hash und Größenberechnung
# (Phase 9 Kandidat D: einzelne Body-Serialisierung)
# ===========================================================================


class ContextFinalizeTests(AgentGatewayBase):
    """Byte-Identität der context_id-Hash-Eingabe und exakte
    Dokumentgrößenberechnung nach der Serialisierungs-Eliminierung."""

    _DOMAIN = "rsm.phase8.context_id.v1"

    def _expected_context_id(self, body: dict) -> str:
        return "ctx:" + request_hash(
            {"domain": self._DOMAIN, "document": body}
        )

    def _bodies(self):
        return [
            {"a": 1},
            {"nested": {"list": [1, "zwei", None, True, 2.5], "deep": {"x": []}}},
            {"unicode": "hällö — ünïcödé 🎉", "esc": "zeile\nmit\tTabs"},
            {"items": [{"id": i, "v": "w" * (i % 7)} for i in range(50)]},
            {"empty_list": [], "empty_dict": {}},
            {},
        ]

    def test_wrapper_bytes_concatenation_identical(self):
        # Direkter Byte-Vergleich: kanonischer Wrapper-Dump vs. Konkatenation
        # aus body- und domain-Serialisierung (Sortierung document < domain).
        for body in self._bodies():
            expected = canonical_json(
                {"domain": self._DOMAIN, "document": body}
            ).encode("utf-8")
            actual = (
                '{"document":'
                + canonical_json(body)
                + ',"domain":'
                + canonical_json(self._DOMAIN)
                + '}'
            ).encode("utf-8")
            self.assertEqual(expected, actual)

    def test_finalize_context_id_matches_request_hash(self):
        for body in self._bodies():
            document = dict(body)
            result = self.gw._finalize_context_document(document)
            self.assertEqual(
                result["context_id"], self._expected_context_id(body)
            )

    def test_finalize_document_byte_identical_to_reference(self):
        # Referenz: alter Algorithmus (Wrapper-Dump + vollständiger
        # End-Dump) muss dasselbe Dokument und dieselbe context_id liefern.
        for body in self._bodies():
            reference = dict(body)
            reference_body = {
                k: v for k, v in reference.items() if k != "context_id"
            }
            reference["context_id"] = self._expected_context_id(reference_body)
            candidate = self.gw._finalize_context_document(dict(body))
            self.assertEqual(canonical_json(candidate), canonical_json(reference))
            self.assertEqual(candidate, reference)

    def test_finalize_size_formula_matches_full_dump(self):
        for body in self._bodies():
            if not body:
                continue  # leerer Body → Fallback-Pfad
            result = self.gw._finalize_context_document(dict(body))
            actual = len(canonical_json(result).encode("utf-8"))
            body_size = len(canonical_json(body).encode("utf-8"))
            self.assertEqual(actual, body_size + 84)

    def test_finalize_empty_body_uses_fallback_size(self):
        result = self.gw._finalize_context_document({})
        self.assertEqual(set(result), {"context_id"})
        self.assertEqual(result["context_id"], self._expected_context_id({}))
        actual = len(canonical_json(result).encode("utf-8"))
        self.assertEqual(actual, len('{"context_id":"ctx:' + "0" * 64 + '"}'))

    def test_finalize_existing_context_id_is_replaced(self):
        document = {"a": 1, "context_id": "ctx:" + "f" * 64}
        result = self.gw._finalize_context_document(document)
        self.assertEqual(result["context_id"], self._expected_context_id({"a": 1}))
        self.assertEqual(len(result), 2)

    def test_finalize_size_boundary_exact(self):
        baseline = self.gw._finalize_context_document({"payload": "x" * 100})
        size = len(canonical_json(baseline).encode("utf-8"))
        gw_at = AgentGateway(
            self.rsm, limits=ContextLimits(max_context_document_bytes=size)
        )
        gw_at._finalize_context_document({"payload": "x" * 100})
        gw_under = AgentGateway(
            self.rsm, limits=ContextLimits(max_context_document_bytes=size - 1)
        )
        with self.assertRaises(ContextTooLarge):
            gw_under._finalize_context_document({"payload": "x" * 100})

    def test_finalize_unicode_size_boundary(self):
        # Multibyte-Inhalte: Größe wird in UTF-8-Bytes gemessen.
        body = {"text": "ü" * 200}
        baseline = self.gw._finalize_context_document(dict(body))
        size = len(canonical_json(baseline).encode("utf-8"))
        gw_at = AgentGateway(
            self.rsm, limits=ContextLimits(max_context_document_bytes=size)
        )
        gw_at._finalize_context_document(dict(body))
        gw_under = AgentGateway(
            self.rsm, limits=ContextLimits(max_context_document_bytes=size - 1)
        )
        with self.assertRaises(ContextTooLarge):
            gw_under._finalize_context_document(dict(body))

    def test_finalize_non_serializable_raises_type_error(self):
        document = {"bad": object()}
        with self.assertRaises(TypeError):
            self.gw._finalize_context_document(document)

    def test_get_context_context_id_deterministic(self):
        first = self.gw.get_context(self._context_request())
        second = self.gw.get_context(self._context_request())
        self.assertEqual(first["context_id"], second["context_id"])
        body = {k: v for k, v in first.items() if k != "context_id"}
        self.assertEqual(
            first["context_id"], self._expected_context_id(body)
        )

    # -- dynamische Größenberechnung (_context_document_size) --------------

    def test_context_document_size_various_id_formats(self):
        import rsm.agent as agent_module

        bodies = [
            {"a": 1},
            {"unicode": "hällö 🎉", "n": [1, None, True, 2.5]},
            {"deep": {"x": [{"y": "z" * 30}]}},
        ]
        ids = [
            "ctx:" + "0" * 64,
            "x",
            "id-mit-andere-laenge-1234567890",
            "ctx:äöü€🎉",  # Unicode-ID: UTF-8-Bytes, nicht Zeichen
            'ctx:"escaped"\\\n' + "f" * 20,
            "",
        ]
        for body in bodies:
            body_json = canonical_json(body)
            for cid in ids:
                document = dict(body)
                document["context_id"] = cid
                expected = len(canonical_json(document).encode("utf-8"))
                actual = agent_module._context_document_size(body_json, cid)
                self.assertEqual(
                    actual, expected, f"body={body!r} id={cid!r}"
                )


# ===========================================================================
# Phase 10 — rsm_verify_replay (Gateway)
# ===========================================================================


class VerifyReplayGatewayTests(AgentGatewayBase):
    """Gateway-Pfad für den read-only Replay-Verification-Request
    (docs/rsm-phase-10-verify-replay-spec.md)."""

    def _verify_request(self, **overrides) -> dict:
        doc = {"schema_version": 1, "task_id": self.task_id}
        doc.update(overrides)
        return doc

    def _state_dump(self) -> dict:
        """Vollständiger persistenter Zustand aller Tabellen."""
        dump = {}
        for table in (
            "tasks", "items", "evidence", "item_evidence",
            "relationships", "events", "idempotency_records",
        ):
            rows = self.store.connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
            dump[table] = [tuple(row) for row in rows]
        return dump

    def _populated_task(self) -> None:
        item = self._item("i1")
        evidence = self._evidence("e1")
        self.rsm.link_evidence(
            idempotency_key="l1", item_id=item["item_id"],
            evidence_id=evidence["evidence_id"], relation="SUPPORTS",
        )
        other = self._item("i2")
        self.rsm.create_relationship(
            idempotency_key="r1",
            source_item_id=item["item_id"],
            target_item_id=other["item_id"],
            relation_type="DEPENDS_ON", reason="dep", actor="agent-1",
        )

    # -- Erfolgspfade -----------------------------------------------------

    def test_empty_task_verifies(self):
        result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "REPLAY_VERIFICATION")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertIs(result["consistent"], True)
        self.assertEqual(result["event_count"], 1)
        self.assertEqual(result["evaluated_at_sequence"], 1)
        self.assertEqual(
            result["scope"], "events_1_to_evaluated_at_sequence"
        )
        self.assertEqual(
            result["contract_versions"], {"replay_verification": 1}
        )
        self.assertTrue(result["limitations"])
        self.assertNotIn("ok", result)

    def test_populated_task_verifies_with_correct_counts(self):
        self._populated_task()
        events = self.rsm.get_events(task_id=self.task_id)
        watermark = self.rsm.get_snapshot(self.task_id).task[
            "last_event_seq"
        ]
        result = self.gw.verify_replay(self._verify_request())
        self.assertIs(result["consistent"], True)
        self.assertEqual(result["event_count"], len(events))
        self.assertEqual(result["evaluated_at_sequence"], watermark)
        self.assertEqual(result["evaluated_at_sequence"], len(events))

    def test_mapping_and_bytes_input_accepted(self):
        for payload in (
            self._verify_request(),
            json.dumps(self._verify_request()).encode("utf-8"),
        ):
            with self.subTest(kind=type(payload).__name__):
                result = self.gw.verify_replay(payload)
                self.assertIs(result["consistent"], True)

    def test_deterministic_response(self):
        self._item("i1")
        first = self.gw.verify_replay(self._verify_request())
        second = self.gw.verify_replay(self._verify_request())
        self.assertEqual(first, second)

    def test_watermark_advances_after_mutation(self):
        first = self.gw.verify_replay(self._verify_request())
        self._item("i1")
        second = self.gw.verify_replay(self._verify_request())
        self.assertEqual(
            second["evaluated_at_sequence"],
            first["evaluated_at_sequence"] + 1,
        )
        self.assertEqual(
            second["event_count"], first["event_count"] + 1
        )

    # -- Read-only ---------------------------------------------------------

    def test_verification_mutates_nothing(self):
        self._populated_task()
        before = self._state_dump()
        result = self.gw.verify_replay(self._verify_request())
        self.assertIs(result["consistent"], True)
        self.assertEqual(self._state_dump(), before)

    # -- Fehlerpfade --------------------------------------------------------

    def test_missing_task_rejected(self):
        result = self.gw.verify_replay(
            self._verify_request(task_id="nonexistent-task")
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_invalid_json_rejected(self):
        result = self.gw.verify_replay("{not json")
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_duplicate_keys_rejected(self):
        text = (
            '{"schema_version":1,"task_id":"a","task_id":"b"}'
        )
        json.loads(text)  # valide Syntax, Duplikat nur semantisch
        for payload in (text, text.encode("utf-8")):
            with self.subTest(kind=type(payload).__name__):
                result = self.gw.verify_replay(payload)
                self.assertEqual(result["ok"], False)
                self.assertEqual(
                    result["error"]["code"], "VALIDATION_ERROR"
                )
                self.assertIn("duplicate", result["error"]["message"])

    def test_nan_and_infinity_rejected(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            text = (
                '{"schema_version":1,"task_id":"x","probe":'
                + literal + "}"
            )
            result = self.gw.verify_replay(text)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", literal
            )

    def test_non_object_root_rejected(self):
        for text in ("[1,2]", '"text"', "42", "null", "true"):
            result = self.gw.verify_replay(text)
            self.assertEqual(result["ok"], False, text)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", text
            )

    def test_unknown_field_rejected(self):
        result = self.gw.verify_replay(
            self._verify_request(extra=1)
        )
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_unsupported_schema_version_rejected(self):
        for version in (0, 2, -1):
            result = self.gw.verify_replay(
                self._verify_request(schema_version=version)
            )
            self.assertEqual(
                result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION",
                repr(version),
            )
        for version in ("1", 1.0, True, None):
            result = self.gw.verify_replay(
                self._verify_request(schema_version=version)
            )
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR",
                repr(version),
            )

    def test_missing_task_id_rejected(self):
        doc = {"schema_version": 1}
        result = self.gw.verify_replay(doc)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_invalid_task_id_rejected(self):
        for bad in ("", 123, None, ["x"], {"id": "x"}):
            result = self.gw.verify_replay(
                self._verify_request(task_id=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_whitespace_task_id_is_task_not_found(self):
        # ``_require_id`` verlangt nur non-empty str; Whitespace passiert
        # die Validierung und schlägt erst im Core als TASK_NOT_FOUND fehl.
        result = self.gw.verify_replay(
            self._verify_request(task_id="   ")
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_oversized_request_rejected(self):
        gw = AgentGateway(
            self.rsm, limits=ContextLimits(max_request_bytes=64)
        )
        result = gw.verify_replay(json.dumps(self._verify_request()))
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    # -- Integrität ----------------------------------------------------------

    def test_projection_tampering_yields_integrity_violation(self):
        item = self._item("i1")
        self.store.connection.execute(
            "UPDATE items SET content = 'tampered' WHERE item_id = ?",
            (item["item_id"],),
        )
        result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["ok"], False)
        self.assertEqual(
            result["error"]["code"], "INTEGRITY_VIOLATION"
        )
        self.assertIn(
            "projection differs from replay", result["error"]["message"]
        )

    def test_event_payload_tampering_yields_integrity_violation(self):
        self._item("i1")
        event = self.store.connection.execute(
            "SELECT event_id, payload_json FROM events "
            "WHERE task_id = ? ORDER BY event_seq DESC LIMIT 1",
            (self.task_id,),
        ).fetchone()
        self.store.connection.execute(
            "DROP TRIGGER events_no_update"
        )
        try:
            payload = json.loads(event["payload_json"])
            payload["item"]["content"] = "forged"
            self.store.connection.execute(
                "UPDATE events SET payload_json = ? WHERE event_id = ?",
                (json.dumps(payload), event["event_id"]),
            )
        finally:
            self.store.connection.execute(
                "CREATE TRIGGER events_no_update BEFORE UPDATE ON events "
                "BEGIN SELECT RAISE(ABORT, 'events are append-only'); END"
            )
        result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["ok"], False)
        self.assertEqual(
            result["error"]["code"], "INTEGRITY_VIOLATION"
        )

    def test_event_sequence_gap_yields_integrity_violation(self):
        self._item("i1")
        event = self.store.connection.execute(
            "SELECT event_id FROM events WHERE task_id = ? "
            "ORDER BY event_seq DESC LIMIT 1",
            (self.task_id,),
        ).fetchone()
        self.store.connection.execute("DROP TRIGGER events_no_update")
        try:
            self.store.connection.execute(
                "UPDATE events SET event_seq = event_seq + 10 "
                "WHERE event_id = ?",
                (event["event_id"],),
            )
        finally:
            self.store.connection.execute(
                "CREATE TRIGGER events_no_update BEFORE UPDATE ON events "
                "BEGIN SELECT RAISE(ABORT, 'events are append-only'); END"
            )
        result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["ok"], False)
        self.assertEqual(
            result["error"]["code"], "INTEGRITY_VIOLATION"
        )

    # -- Fehler-Mapping ------------------------------------------------------

    def test_storage_busy_mapped(self):
        from rsm.errors import StorageBusy

        with patch.object(
            self.rsm, "verify_replay",
            side_effect=StorageBusy("locked"),
        ):
            result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["error"]["code"], "STORAGE_BUSY")

    def test_storage_error_mapped(self):
        from rsm.errors import StorageError

        with patch.object(
            self.rsm, "verify_replay",
            side_effect=StorageError("disk"),
        ):
            result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")

    def test_unexpected_error_is_internal(self):
        sensitive = "/secret/path/verify-test"
        with patch.object(
            self.rsm, "verify_replay",
            side_effect=RuntimeError(sensitive),
        ):
            result = self.gw.verify_replay(self._verify_request())
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "INTERNAL_ERROR")
        self.assertIs(result["error"]["details"]["internal"], True)
        self.assertNotIn(sensitive, json.dumps(result))


class ListTasksGatewayTests(AgentGatewayBase):
    """Gateway-Pfad für das read-only Discovery-Listing
    (docs/rsm-phase-10-list-tasks-spec.md)."""

    def _list_request(self, **overrides) -> dict:
        doc = {"schema_version": 1}
        doc.update(overrides)
        return doc

    def _cursor_for(self, task_index: int = 0) -> dict:
        tasks = self._all_task_ids()
        row = self.store.connection.execute(
            "SELECT created_at FROM tasks WHERE task_id = ?",
            (tasks[task_index],),
        ).fetchone()
        return {"created_at": row[0], "task_id": tasks[task_index]}

    def _all_task_ids(self) -> list[str]:
        rows = self.store.connection.execute(
            "SELECT task_id FROM tasks ORDER BY created_at, task_id"
        ).fetchall()
        return [row[0] for row in rows]

    def _state_dump(self) -> dict:
        dump = {}
        for table in (
            "tasks", "items", "evidence", "item_evidence",
            "relationships", "events", "idempotency_records",
        ):
            rows = self.store.connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
            dump[table] = [tuple(row) for row in rows]
        return dump

    def _new_task(self, key: str, title: str | None = None) -> dict:
        return self.rsm.create_task(
            idempotency_key=key, title=title or f"task-{key}"
        )

    # -- Erfolgspfade -----------------------------------------------------

    def test_single_task_returns_discovery_fields(self):
        result = self.gw.list_tasks(self._list_request())
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "TASK_LIST")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["limit"], 100)
        self.assertIs(result["has_more"], False)
        self.assertIsNone(result["next_cursor"])
        self.assertEqual(
            result["consistency"], "single_read_snapshot"
        )
        self.assertEqual(
            result["contract_versions"], {"task_list": 1}
        )
        self.assertNotIn("ok", result)
        task = result["tasks"][0]
        self.assertEqual(
            set(task),
            {
                "task_id", "title", "status", "created_at",
                "updated_at", "last_event_seq",
            },
        )
        self.assertEqual(task["task_id"], self.task_id)
        self.assertEqual(task["title"], "GW")
        self.assertEqual(task["status"], "ACTIVE")
        self.assertEqual(task["last_event_seq"], 1)
        self.assertIn("trust", result)
        self.assertTrue(result["limitations"])

    def test_empty_database_returns_empty_page(self):
        store = SQLiteStore(":memory:")
        try:
            gw = AgentGateway(
                ReasoningStateManager(store, FixedClock())
            )
            result = gw.list_tasks(self._list_request())
            self.assertEqual(result["kind"], "TASK_LIST")
            self.assertEqual(result["tasks"], [])
            self.assertEqual(result["count"], 0)
            self.assertIs(result["has_more"], False)
            self.assertIsNone(result["next_cursor"])
        finally:
            store.close()

    def test_multiple_tasks_sorted_by_created_at_then_task_id(self):
        # FixedClock erzeugt identische created_at-Werte → sekundäre
        # Sortierung nach task_id muss greifen.
        self._new_task("t2", "second")
        self._new_task("t3", "third")
        result = self.gw.list_tasks(self._list_request())
        ids = [t["task_id"] for t in result["tasks"]]
        self.assertEqual(ids, sorted(ids))
        self.assertEqual(result["count"], 3)

    def test_limit_one_is_valid(self):
        self._new_task("t2")
        result = self.gw.list_tasks(self._list_request(limit=1))
        self.assertEqual(result["limit"], 1)
        self.assertEqual(result["count"], 1)
        self.assertIs(result["has_more"], True)
        self.assertIsNotNone(result["next_cursor"])

    def test_limit_max_is_valid(self):
        result = self.gw.list_tasks(self._list_request(limit=1000))
        self.assertEqual(result["limit"], 1000)
        self.assertEqual(result["count"], 1)
        self.assertIs(result["has_more"], False)

    def test_null_limit_uses_default(self):
        result = self.gw.list_tasks(self._list_request(limit=None))
        self.assertEqual(result["limit"], 100)

    def test_pagination_covers_all_tasks_without_duplicates(self):
        for i in range(5):
            self._new_task(f"t{i}")
        seen: list[str] = []
        cursor = None
        pages = 0
        while True:
            request = self._list_request(limit=2)
            if cursor is not None:
                request["cursor"] = cursor
            result = self.gw.list_tasks(request)
            self.assertEqual(result["ok"], True) if "ok" in result else None
            pages += 1
            self.assertLessEqual(len(result["tasks"]), 2)
            self.assertEqual(result["count"], len(result["tasks"]))
            for task in result["tasks"]:
                self.assertNotIn(task["task_id"], seen)
                seen.append(task["task_id"])
            if not result["has_more"]:
                break
            self.assertIsNotNone(result["next_cursor"])
            # next_cursor muss exakt der letzten zurückgegebenen Zeile
            # entsprechen — niemals der (limit+1)-Sondenzeile.
            last = result["tasks"][-1]
            self.assertEqual(
                result["next_cursor"],
                {
                    "created_at": last["created_at"],
                    "task_id": last["task_id"],
                },
            )
            cursor = result["next_cursor"]
            self.assertLess(pages, 10)
        self.assertEqual(pages, 3)
        self.assertEqual(sorted(seen), sorted(self._all_task_ids()))

    def test_probe_row_never_returned_or_used_for_cursor(self):
        # 3 Tasks, limit=2: die dritte Zeile ist nur die Sonde.
        for i in range(2):
            self._new_task(f"extra{i}")
        first = self.gw.list_tasks(self._list_request(limit=2))
        self.assertEqual(first["count"], 2)
        self.assertIs(first["has_more"], True)
        probe_id = self._all_task_ids()[2]
        returned_ids = {t["task_id"] for t in first["tasks"]}
        self.assertNotIn(probe_id, returned_ids)
        self.assertNotEqual(first["next_cursor"]["task_id"], probe_id)
        second = self.gw.list_tasks(
            self._list_request(limit=2, cursor=first["next_cursor"])
        )
        self.assertEqual(second["count"], 1)
        self.assertEqual(second["tasks"][0]["task_id"], probe_id)
        self.assertIs(second["has_more"], False)
        self.assertIsNone(second["next_cursor"])

    def test_cursor_excludes_rows_at_or_before_key(self):
        for i in range(2):
            self._new_task(f"extra{i}")
        ids = self._all_task_ids()
        cursor = {"created_at": "x", "task_id": "y"}
        row = self.store.connection.execute(
            "SELECT created_at FROM tasks WHERE task_id = ?", (ids[1],)
        ).fetchone()
        cursor = {"created_at": row[0], "task_id": ids[1]}
        result = self.gw.list_tasks(
            self._list_request(cursor=cursor)
        )
        self.assertEqual([t["task_id"] for t in result["tasks"]], ids[2:])

    def test_mapping_and_bytes_input_accepted(self):
        payload = self._list_request()
        for request in (
            payload,
            json.dumps(payload).encode("utf-8"),
        ):
            with self.subTest(kind=type(request).__name__):
                result = self.gw.list_tasks(request)
                self.assertEqual(result["kind"], "TASK_LIST")

    def test_deterministic_response(self):
        first = self.gw.list_tasks(self._list_request())
        second = self.gw.list_tasks(self._list_request())
        self.assertEqual(first, second)

    # -- Read-only ---------------------------------------------------------

    def test_listing_mutates_nothing(self):
        self._new_task("t2")
        before = self._state_dump()
        result = self.gw.list_tasks(self._list_request())
        self.assertEqual(result["count"], 2)
        self.assertEqual(self._state_dump(), before)

    # -- Validierung: limit -----------------------------------------------

    def test_limit_bounds(self):
        for bad in (0, -1, 1001, 10**9):
            result = self.gw.list_tasks(
                self._list_request(limit=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_limit_type_rejected(self):
        # bool ist Subtyp von int — darf nicht als 1 akzeptiert werden.
        for bad in (True, False, "50", 1.5, 2.0, [1], {"n": 1}):
            result = self.gw.list_tasks(
                self._list_request(limit=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    # -- Validierung: cursor -----------------------------------------------

    def test_cursor_must_be_object(self):
        for bad in ("cursor", 42, ["x"], True):
            result = self.gw.list_tasks(
                self._list_request(cursor=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_cursor_missing_fields_rejected(self):
        for bad in ({}, {"created_at": "x"}, {"task_id": "y"}):
            result = self.gw.list_tasks(
                self._list_request(cursor=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_cursor_unknown_field_rejected(self):
        cursor = self._cursor_for()
        cursor["extra"] = 1
        result = self.gw.list_tasks(self._list_request(cursor=cursor))
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_cursor_created_at_is_opaque_position_marker(self):
        # Spec §3 (revised): created_at ist ein opaker Positionsmarker —
        # jede nicht-leere Zeichenkette ist eine gültige Position. Es gibt
        # bewusst keine Formatprüfung mehr; der Stringvergleich in SQL
        # arbeitet auf dem gespeicherten Wert.
        valid = self._cursor_for()
        for value in (
            "garbage",
            "not-a-date",
            valid["created_at"].replace("+00:00", "Z"),
            valid["created_at"].replace("+00:00", "+02:00"),
            valid["created_at"].replace("+00:00", ""),
            "2026-12-20T00:00:00+00:00",  # keine Mikrosekunden
            "2026-12-20 00:00:00.000000+00:00",
            "0",  # sortiert vor allen ISO-Werten → deterministische Position
        ):
            cursor = {"created_at": value, "task_id": valid["task_id"]}
            result = self.gw.list_tasks(self._list_request(cursor=cursor))
            self.assertEqual(result.get("kind"), "TASK_LIST", repr(value))
            self.assertNotIn("error", result)

    def test_cursor_created_at_still_requires_nonempty_string(self):
        created_at = self._cursor_for()["created_at"]
        for bad in ("", 123, None, ["x"], {"id": "x"}, True):
            cursor = {"created_at": bad, "task_id": "sometask"}
            result = self.gw.list_tasks(self._list_request(cursor=cursor))
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_legacy_cursor_roundtrip_regression(self):
        """Regressionstest für den entferntem Kanonizitäts-Check:
        Eine Legacy-Row mit nicht-kanonischem created_at steht als
        letzter Eintrag einer Seite mit has_more=true; der emittierte
        next_cursor muss 1:1 akzeptiert werden und die Folgeseite liefern.
        """
        # Legacy-Format ohne Mikrosekunden (test_rsm.py:737 Fixture-Stil).
        # "2026-12-20T00:00:00+00:00" sortiert VOR dem kanonischen
        # "2026-12-20T00:00:00.000000+00:00" ('+' < '.'), d.h. die
        # Legacy-Row ist bei limit=1 die erste (und einzige) Zeile der
        # Seite — der kritische Page-Boundary-Fall.
        self.store.connection.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
            (
                "legacy-task", "legacy", "ACTIVE",
                "2026-12-20T00:00:00+00:00",
                "2026-12-20T00:00:00+00:00", 1,
            ),
        )
        self.store.connection.commit()

        first = self.gw.list_tasks(self._list_request(limit=1))
        self.assertEqual(first["count"], 1)
        self.assertIs(first["has_more"], True)
        self.assertEqual(first["tasks"][0]["task_id"], "legacy-task")
        # next_cursor trägt den rohen Speicherwert — nicht canonical.
        self.assertEqual(
            first["next_cursor"]["created_at"],
            "2026-12-20T00:00:00+00:00",
        )

        second = self.gw.list_tasks(
            self._list_request(limit=1, cursor=first["next_cursor"])
        )
        # Kein VALIDATION_ERROR, kein Dead-End: die kanonischen Tasks
        # sind über den Legacy-Cursor erreichbar.
        self.assertEqual(second.get("kind"), "TASK_LIST")
        self.assertEqual(second["tasks"][0]["task_id"], self.task_id)

        # Vollständiger Walk einsammelt alle Tasks genau einmal.
        seen = [first["tasks"][0]["task_id"]]
        cursor = first["next_cursor"]
        while True:
            page = self.gw.list_tasks(
                self._list_request(limit=1, cursor=cursor)
            )
            seen.extend(t["task_id"] for t in page["tasks"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(sorted(seen), sorted(self._all_task_ids()))

    def test_cursor_task_id_must_be_nonempty_string(self):
        created_at = self._cursor_for()["created_at"]
        for bad in ("", 123, None, ["x"], {"id": "x"}):
            cursor = {"created_at": created_at, "task_id": bad}
            result = self.gw.list_tasks(self._list_request(cursor=cursor))
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_structurally_invalid_cursor_never_falls_back_to_first_page(self):
        # Strukturverletzungen (keine Objekte, fehlende Member) dürfen
        # nicht stillschweigend Seite 1 liefern — es muss ein
        # Fehlerdokument zurückkommen. Inhaltlich beliebige
        # created_at-Strings sind dagegen gültige Positionen (§3).
        for bad_cursor in (
            "garbage",
            42,
            ["x"],
            {"created_at": "x"},  # task_id fehlt
        ):
            result = self.gw.list_tasks(
                self._list_request(cursor=bad_cursor)
            )
            self.assertEqual(result["ok"], False, repr(bad_cursor))
            self.assertNotEqual(result.get("kind"), "TASK_LIST")

    # -- Validierung: Request-Ebene ----------------------------------------

    def test_unknown_request_field_rejected(self):
        result = self.gw.list_tasks(self._list_request(extra=1))
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

    def test_unsupported_schema_version_rejected(self):
        for version in (0, 2, -1):
            result = self.gw.list_tasks(
                self._list_request(schema_version=version)
            )
            self.assertEqual(
                result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION",
                repr(version),
            )
        for version in ("1", 1.0, True, None):
            result = self.gw.list_tasks(
                self._list_request(schema_version=version)
            )
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR",
                repr(version),
            )

    def test_invalid_json_rejected(self):
        result = self.gw.list_tasks("{not json")
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

    def test_duplicate_keys_rejected(self):
        text = '{"schema_version":1,"limit":5,"limit":2}'
        json.loads(text)
        for payload in (text, text.encode("utf-8")):
            with self.subTest(kind=type(payload).__name__):
                result = self.gw.list_tasks(payload)
                self.assertEqual(result["ok"], False)
                self.assertEqual(
                    result["error"]["code"], "VALIDATION_ERROR"
                )
                self.assertIn("duplicate", result["error"]["message"])

    def test_non_object_root_rejected(self):
        for text in ("[1,2]", '"text"', "42", "null", "true"):
            result = self.gw.list_tasks(text)
            self.assertEqual(result["ok"], False, text)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", text
            )

    def test_nan_and_infinity_rejected(self):
        for literal in ("NaN", "Infinity", "-Infinity"):
            text = '{"schema_version":1,"probe":' + literal + "}"
            result = self.gw.list_tasks(text)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", literal
            )

    def test_oversized_request_rejected(self):
        gw = AgentGateway(
            self.rsm, limits=ContextLimits(max_request_bytes=64)
        )
        payload = " " * 64 + json.dumps(self._list_request())
        result = gw.list_tasks(payload)
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    # -- Fehlerabbildung ----------------------------------------------------

    def test_storage_error_mapped(self):
        from rsm.errors import StorageError

        with patch.object(
            self.rsm, "list_tasks",
            side_effect=StorageError("disk"),
        ):
            result = self.gw.list_tasks(self._list_request())
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")

    def test_unexpected_error_is_internal(self):
        sensitive = "/secret/path/list-tasks"
        with patch.object(
            self.rsm, "list_tasks",
            side_effect=RuntimeError(sensitive),
        ):
            result = self.gw.list_tasks(self._list_request())
        self.assertEqual(result["error"]["code"], "INTERNAL_ERROR")
        self.assertNotIn(sensitive, json.dumps(result))


class AnalyzeItemGraphGatewayTests(AgentGatewayBase):
    """Gateway-Pfad für das read-only Item-Graph-Analyse-Tool
    (docs/rsm-phase-10-graph-analysis-spec.md)."""

    def _graph_request(self, item_id: str, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "task_id": self.task_id,
            "item_id": item_id,
            "analysis": "DEPENDENCIES",
        }
        doc.update(overrides)
        return doc

    def _chain(self, *keys: str) -> dict:
        """Erzeugt Items ``key`` und Ketten-Edges key[i] DEPENDS_ON key[i+1]."""
        items = {k: self._item(k) for k in keys}
        rels = {}
        ordered = [items[k] for k in keys]
        for i, key in enumerate(keys[:-1]):
            rels[key] = self.rsm.create_relationship(
                idempotency_key=f"rel-{key}",
                source_item_id=ordered[i]["item_id"],
                target_item_id=ordered[i + 1]["item_id"],
                relation_type="DEPENDS_ON",
                reason="dep",
                actor="agent-1",
            )
        return {"items": items, "rels": rels}

    def _state_dump(self) -> dict:
        dump = {}
        for table in (
            "tasks", "items", "evidence", "item_evidence",
            "relationships", "events", "idempotency_records",
        ):
            rows = self.store.connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
            dump[table] = [tuple(row) for row in rows]
        return dump

    def _watermark(self) -> int:
        return self.rsm.get_snapshot(self.task_id).task["last_event_seq"]

    # -- G1: Erfolgspfade beider Modi --------------------------------------

    def test_dependencies_happy_path_response_contract(self):
        fx = self._chain("a", "b")
        a, b = fx["items"]["a"], fx["items"]["b"]
        rel = fx["rels"]["a"]

        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"])
        )

        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "ITEM_GRAPH_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["item_id"], a["item_id"])
        self.assertEqual(result["analysis"], "DEPENDENCIES")
        self.assertEqual(result["evaluated_at_sequence"], self._watermark())
        self.assertEqual(result["result_count"], 1)
        self.assertEqual(len(result["results"]), 1)
        entry = result["results"][0]
        self.assertEqual(
            set(entry),
            {"item_id", "distance", "path_item_ids", "path_relationship_ids"},
        )
        self.assertEqual(entry["item_id"], b["item_id"])
        self.assertEqual(entry["distance"], 1)
        self.assertEqual(
            entry["path_item_ids"], [a["item_id"], b["item_id"]]
        )
        self.assertEqual(
            entry["path_relationship_ids"], [rel["relationship_id"]]
        )
        self.assertIs(result["complete"], True)
        self.assertEqual(result["incomplete_reasons"], [])
        self.assertEqual(
            result["limits"], {"max_depth": 64, "max_nodes": 500}
        )
        self.assertEqual(
            result["consistency"], "single_read_snapshot"
        )
        self.assertEqual(
            result["contract_versions"], {"item_graph_analysis": 1}
        )
        self.assertEqual(result["trust"]["state_origin"], "RSM_PROJECTION")
        self.assertEqual(result["trust"]["content_trust"], "NO_AGENT_CONTENT")
        self.assertNotIn("untrusted_scope", result["trust"])
        self.assertTrue(result["limitations"])
        self.assertNotIn("ok", result)
        self.assertNotIn("error", result)

    def test_impact_mode_uses_affected_item_id_field(self):
        fx = self._chain("a", "b")
        a, b = fx["items"]["a"], fx["items"]["b"]

        # b wird von a depended on → IMPACT von b erreicht a (umgekehrt).
        result = self.gw.analyze_item_graph(
            self._graph_request(b["item_id"], analysis="IMPACT")
        )

        self.assertEqual(result["analysis"], "IMPACT")
        self.assertEqual(result["result_count"], 1)
        entry = result["results"][0]
        self.assertEqual(
            set(entry),
            {"affected_item_id", "distance", "path_item_ids",
             "path_relationship_ids"},
        )
        self.assertEqual(entry["affected_item_id"], a["item_id"])
        self.assertNotIn("item_id", entry)

    # -- G2: max_depth -------------------------------------------------------

    def test_max_depth_defaults_and_boundaries(self):
        fx = self._chain("a", "b", "c")
        a, b, c = (fx["items"][k] for k in "abc")

        # Default: 64 — ganze Kette sichtbar.
        result = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertEqual(result["limits"]["max_depth"], 64)
        self.assertEqual(
            [(e["item_id"], e["distance"]) for e in result["results"]],
            [(b["item_id"], 1), (c["item_id"], 2)],
        )
        self.assertIs(result["complete"], True)

        # max_depth=1: nur direkter Nachbar, Tiefe begrenzt → unvollständig.
        depth1 = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_depth=1)
        )
        self.assertEqual([e["item_id"] for e in depth1["results"]], [b["item_id"]])
        self.assertIs(depth1["complete"], False)
        self.assertEqual(depth1["incomplete_reasons"], ["max_depth"])

        # max_depth=1000: zulässige Obergrenze.
        ok = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_depth=1000)
        )
        self.assertEqual(ok["limits"]["max_depth"], 1000)
        self.assertIs(ok["complete"], True)

    def test_max_depth_zero_returns_empty_incomplete(self):
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_depth=0)
        )
        self.assertEqual(result["results"], [])
        self.assertEqual(result["result_count"], 0)
        self.assertIs(result["complete"], False)
        self.assertEqual(result["incomplete_reasons"], ["max_depth"])

    def test_max_depth_null_uses_default(self):
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_depth=None)
        )
        self.assertEqual(result["limits"]["max_depth"], 64)

    def test_max_depth_invalid_values_rejected(self):
        a = self._item("a")
        for bad in (-1, 1001, True, False, 1.5, "3", [1]):
            result = self.gw.analyze_item_graph(
                self._graph_request(a["item_id"], max_depth=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    # -- G3: max_nodes --------------------------------------------------------

    def test_max_nodes_defaults_and_boundaries(self):
        a = self._item("a")
        # Default 500 — volles Ergebnis.
        result = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertEqual(result["limits"]["max_nodes"], 500)

        ok = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_nodes=1000)
        )
        self.assertEqual(ok["limits"]["max_nodes"], 1000)

    def test_max_nodes_one_reports_max_nodes_reason(self):
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_nodes=1)
        )
        self.assertEqual(result["results"], [])
        self.assertIs(result["complete"], False)
        self.assertEqual(result["incomplete_reasons"], ["max_nodes"])

    def test_max_nodes_null_uses_default(self):
        a = self._item("a")
        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_nodes=None)
        )
        self.assertEqual(result["limits"]["max_nodes"], 500)

    def test_max_nodes_invalid_values_rejected(self):
        a = self._item("a")
        for bad in (0, -1, 1001, True, False, 2.0, "5", [1]):
            result = self.gw.analyze_item_graph(
                self._graph_request(a["item_id"], max_nodes=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    # -- G4: Truncation-Determinismus ------------------------------------------

    def test_truncation_is_deterministic_and_canonical(self):
        a, b, c, d = (self._item(k) for k in "abcd")
        for key, s, t in (("ab", a, b), ("ac", a, c), ("ad", a, d)):
            self.rsm.create_relationship(
                idempotency_key=f"rel-{key}",
                source_item_id=s["item_id"], target_item_id=t["item_id"],
                relation_type="DEPENDS_ON", reason="dep", actor="agent-1",
            )
        first = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_nodes=2)
        )
        second = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_nodes=2)
        )
        self.assertEqual(first, second)
        # Kanonisches Prefix: genau ein Level-1-Kind (kleinste ID gewinnt).
        self.assertEqual(first["result_count"], 1)
        expected = min(b["item_id"], c["item_id"], d["item_id"])
        self.assertEqual(first["results"][0]["item_id"], expected)
        self.assertIs(first["complete"], False)
        self.assertEqual(first["incomplete_reasons"], ["max_nodes"])

    # -- G5: complete / incomplete_reasons --------------------------------------

    def test_complete_and_reasons_semantics(self):
        # Vollständig explorierbar → complete, keine Gründe.
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        full = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertIs(full["complete"], True)
        self.assertEqual(full["incomplete_reasons"], [])

        # Tiefen-Schnitt.
        fx2 = self._chain("x", "y", "z")
        depth = self.gw.analyze_item_graph(
            self._graph_request(fx2["items"]["x"]["item_id"], max_depth=1)
        )
        self.assertIs(depth["complete"], False)
        self.assertEqual(depth["incomplete_reasons"], ["max_depth"])

        # Knoten-Schnitt.
        nodes = self.gw.analyze_item_graph(
            self._graph_request(fx2["items"]["x"]["item_id"], max_nodes=2)
        )
        self.assertIs(nodes["complete"], False)
        self.assertEqual(nodes["incomplete_reasons"], ["max_nodes"])

        # Beide Grenzen gleichzeitig.
        p, q, r, s, t = (self._item(k) for k in "pqrst")
        for key, src, dst in (
            ("pq", p, q), ("pr", p, r), ("qs", q, s), ("rt", r, t),
        ):
            self.rsm.create_relationship(
                idempotency_key=f"rel-{key}",
                source_item_id=src["item_id"], target_item_id=dst["item_id"],
                relation_type="DEPENDS_ON", reason="dep", actor="agent-1",
            )
        both = self.gw.analyze_item_graph(
            self._graph_request(p["item_id"], max_depth=1, max_nodes=2)
        )
        self.assertIs(both["complete"], False)
        self.assertEqual(
            both["incomplete_reasons"], ["max_depth", "max_nodes"]
        )

        # Isoliertes Item: erfolgreiches Leerergebnis.
        lonely = self._item("lonely")
        empty = self.gw.analyze_item_graph(
            self._graph_request(lonely["item_id"])
        )
        self.assertEqual(empty["results"], [])
        self.assertEqual(empty["result_count"], 0)
        self.assertIs(empty["complete"], True)
        self.assertEqual(empty["incomplete_reasons"], [])

    # -- G6: Fehlerpfade --------------------------------------------------------

    def test_missing_task_rejected(self):
        a = self._item("a")
        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], task_id="no-such-task")
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_missing_and_cross_task_item_rejected_as_item_not_found(self):
        a = self._item("a")
        missing = self.gw.analyze_item_graph(
            self._graph_request("no-such-item")
        )
        self.assertEqual(missing["ok"], False)
        self.assertEqual(missing["error"]["code"], "ITEM_NOT_FOUND")

        other = self.rsm.create_task(idempotency_key="other", title="O")
        foreign = self.rsm.add_item(
            idempotency_key="foreign", task_id=other["task_id"],
            item_type="FACT", content="f",
        )
        cross = self.gw.analyze_item_graph(
            self._graph_request(foreign["item_id"])
        )
        self.assertEqual(cross["ok"], False)
        self.assertEqual(cross["error"]["code"], "ITEM_NOT_FOUND")

    def test_invalid_analysis_rejected(self):
        a = self._item("a")
        for bad in ("dependencies", "Dependencies", "IMPACT ", "nonsense", "", 1, None):
            result = self.gw.analyze_item_graph(
                self._graph_request(a["item_id"], analysis=bad)
            )
            self.assertEqual(result["ok"], False, repr(bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(bad)
            )

    def test_request_level_validation(self):
        a = self._item("a")
        # Unbekanntes Feld.
        result = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], extra=1)
        )
        self.assertEqual(result["error"]["code"], "UNKNOWN_FIELD")

        # schema_version-Varianten.
        for version in (0, 2, -1):
            result = self.gw.analyze_item_graph(
                self._graph_request(a["item_id"], schema_version=version)
            )
            self.assertEqual(
                result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION",
                repr(version),
            )
        for version in ("1", 1.0, True, None):
            result = self.gw.analyze_item_graph(
                self._graph_request(a["item_id"], schema_version=version)
            )
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", repr(version)
            )

        # Fehlende Pflichtfelder.
        for field in ("task_id", "item_id", "analysis"):
            doc = self._graph_request(a["item_id"])
            del doc[field]
            result = self.gw.analyze_item_graph(doc)
            self.assertEqual(result["ok"], False, field)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", field
            )

        # Ungültige IDs.
        for field, bad in (("task_id", ""), ("item_id", ""), ("item_id", 5)):
            doc = self._graph_request(a["item_id"])
            doc[field] = bad
            result = self.gw.analyze_item_graph(doc)
            self.assertEqual(result["ok"], False, (field, bad))
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", (field, bad)
            )

    def test_transport_validation(self):
        for raw in ("{not json", "[1,2]", '"text"', "42", "null"):
            result = self.gw.analyze_item_graph(raw)
            self.assertEqual(result["ok"], False, raw)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", raw
            )
        # Duplikat-Schlüssel.
        text = '{"schema_version":1,"task_id":"a","task_id":"b"}'
        json.loads(text)
        for payload in (text, text.encode("utf-8")):
            result = self.gw.analyze_item_graph(payload)
            self.assertEqual(result["ok"], False)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR"
            )
            self.assertIn("duplicate", result["error"]["message"])
        # NaN/Infinity.
        for literal in ("NaN", "Infinity", "-Infinity"):
            text = '{"schema_version":1,"probe":' + literal + "}"
            result = self.gw.analyze_item_graph(text)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", literal
            )

    def test_oversized_request_rejected(self):
        a = self._item("a")
        gw = AgentGateway(
            self.rsm, limits=ContextLimits(max_request_bytes=64)
        )
        result = gw.analyze_item_graph(
            json.dumps(self._graph_request(a["item_id"]))
        )
        self.assertEqual(result["error"]["code"], "REQUEST_TOO_LARGE")

    # -- G7: Read-only ----------------------------------------------------------

    def test_analysis_mutates_nothing_including_error_paths(self):
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        before = self._state_dump()
        replay_before = self.rsm.verify_replay(task_id=self.task_id)

        ok = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertEqual(ok["kind"], "ITEM_GRAPH_ANALYSIS")
        truncated = self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], max_depth=0)
        )
        self.assertIs(truncated["complete"], False)
        # Fehlerpfade.
        self.gw.analyze_item_graph(self._graph_request("missing-item"))
        self.gw.analyze_item_graph(
            self._graph_request(a["item_id"], task_id="missing-task")
        )
        self.gw.analyze_item_graph("{broken")

        self.assertEqual(self._state_dump(), before)
        replay_after = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(replay_after.consistent)
        self.assertEqual(
            replay_after.event_count, replay_before.event_count
        )

    # -- G8: Snapshot-Semantik ----------------------------------------------------

    def test_evaluated_at_sequence_tracks_task_watermark(self):
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        first = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertEqual(
            first["evaluated_at_sequence"], self._watermark()
        )
        self._item("later")
        second = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertEqual(
            second["evaluated_at_sequence"], self._watermark()
        )
        self.assertEqual(
            second["evaluated_at_sequence"],
            first["evaluated_at_sequence"] + 1,
        )

    # -- G9: Determinismus ---------------------------------------------------------

    def test_deterministic_response(self):
        fx = self._chain("a", "b", "c")
        a = fx["items"]["a"]
        first = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        second = self.gw.analyze_item_graph(self._graph_request(a["item_id"]))
        self.assertEqual(first, second)
        self.assertEqual(
            json.dumps(first, sort_keys=True),
            json.dumps(second, sort_keys=True),
        )

    # -- G10: Mapping/bytes-Eingabe -------------------------------------------------

    def test_mapping_and_bytes_input_accepted(self):
        fx = self._chain("a", "b")
        a = fx["items"]["a"]
        payload = self._graph_request(a["item_id"])
        for request in (payload, json.dumps(payload).encode("utf-8")):
            with self.subTest(kind=type(request).__name__):
                result = self.gw.analyze_item_graph(request)
                self.assertEqual(result["kind"], "ITEM_GRAPH_ANALYSIS")
                self.assertEqual(result["item_id"], a["item_id"])


class AnalyzeCoverageGatewayTests(AgentGatewayBase):
    """Gateway-Pfad für die read-only strukturelle Coverage-Analyse
    (docs/rsm-coverage-analysis-spec.md)."""

    def _coverage_request(
        self,
        requirement_ids: list,
        verification_ids: list,
        relation_type="DEPENDS_ON",
        **overrides,
    ) -> dict:
        doc = {
            "schema_version": 1,
            "task_id": self.task_id,
            "requirement_item_ids": requirement_ids,
            "verification_item_ids": verification_ids,
            "relation_type": relation_type,
        }
        doc.update(overrides)
        return doc

    def _relationship(
        self,
        source: dict,
        target: dict,
        key: str,
        relation_type: str = "DEPENDS_ON",
    ) -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type=relation_type,
            reason="rel",
            actor="agent-1",
        )

    def _state_dump(self) -> dict:
        dump = {}
        for table in (
            "tasks", "items", "evidence", "item_evidence",
            "relationships", "events", "idempotency_records",
        ):
            rows = self.store.connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
            dump[table] = [tuple(row) for row in rows]
        return dump

    def _watermark(self) -> int:
        return self.rsm.get_snapshot(self.task_id).task["last_event_seq"]

    # -- success paths ----------------------------------------------------

    def test_happy_path_response_contract(self):
        req = self._item("req")
        ver = self._item("ver")
        # Reversed directed orientation must still be reported verbatim.
        rel = self._relationship(ver, req, "rel")
        result = self.gw.analyze_coverage(
            self._coverage_request([req["item_id"]], [ver["item_id"]])
        )

        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "COVERAGE_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["relation_type"], "DEPENDS_ON")
        self.assertEqual(result["verification_item_ids"], [ver["item_id"]])
        self.assertEqual(
            result["evaluated_at_sequence"], self._watermark()
        )
        self.assertEqual(result["covered_count"], 1)
        self.assertEqual(result["uncovered_count"], 0)
        self.assertEqual(len(result["requirements"]), 1)
        row = result["requirements"][0]
        self.assertEqual(
            set(row), {"requirement_item_id", "status", "links"}
        )
        self.assertEqual(row["requirement_item_id"], req["item_id"])
        self.assertEqual(row["status"], "COVERED")
        self.assertEqual(len(row["links"]), 1)
        link = row["links"][0]
        self.assertEqual(
            set(link),
            {
                "relationship_id", "verification_item_id",
                "source_item_id", "target_item_id",
            },
        )
        self.assertEqual(link["relationship_id"], rel["relationship_id"])
        self.assertEqual(link["verification_item_id"], ver["item_id"])
        self.assertEqual(link["source_item_id"], ver["item_id"])
        self.assertEqual(link["target_item_id"], req["item_id"])
        self.assertEqual(result["consistency"], "single_read_snapshot")
        self.assertEqual(
            result["contract_versions"], {"coverage_analysis": 1}
        )
        self.assertEqual(result["trust"]["state_origin"], "RSM_PROJECTION")
        self.assertEqual(
            result["trust"]["content_trust"], "NO_AGENT_CONTENT"
        )
        self.assertNotIn("untrusted_scope", result["trust"])
        self.assertTrue(result["limitations"])
        self.assertNotIn("ok", result)
        self.assertNotIn("error", result)

    def test_uncovered_and_multiple_requirements_sorted_with_counts(self):
        req_a = self._item("req-a")
        req_b = self._item("req-b")
        ver = self._item("ver")
        self._relationship(req_b, ver, "rel")

        result = self.gw.analyze_coverage(
            self._coverage_request(
                [req_a["item_id"], req_b["item_id"]],
                [ver["item_id"]],
            )
        )

        self.assertEqual(result["covered_count"], 1)
        self.assertEqual(result["uncovered_count"], 1)
        rows = result["requirements"]
        self.assertEqual(
            [row["requirement_item_id"] for row in rows],
            sorted((req_a["item_id"], req_b["item_id"])),
        )
        by_id = {row["requirement_item_id"]: row for row in rows}
        self.assertEqual(by_id[req_a["item_id"]]["status"], "UNCOVERED")
        self.assertEqual(by_id[req_a["item_id"]]["links"], [])
        self.assertEqual(by_id[req_b["item_id"]]["status"], "COVERED")
        self.assertEqual(len(by_id[req_b["item_id"]]["links"]), 1)

    def test_revoked_link_and_other_type_are_not_coverage(self):
        req = self._item("req")
        ver = self._item("ver")
        revoked = self._relationship(req, ver, "rel-revoked")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=revoked["relationship_id"],
            expected_version=1,
            reason="revoked",
            actor="agent-1",
        )
        result = self.gw.analyze_coverage(
            self._coverage_request([req["item_id"]], [ver["item_id"]])
        )
        self.assertEqual(result["covered_count"], 0)
        self.assertEqual(result["requirements"][0]["status"], "UNCOVERED")

        self._relationship(req, ver, "rel-required", "REQUIRES")
        still = self.gw.analyze_coverage(
            self._coverage_request(
                [req["item_id"]], [ver["item_id"]], "DEPENDS_ON"
            )
        )
        self.assertEqual(still["covered_count"], 0)
        selected = self.gw.analyze_coverage(
            self._coverage_request(
                [req["item_id"]], [ver["item_id"]], "REQUIRES"
            )
        )
        self.assertEqual(selected["covered_count"], 1)

    # -- validation and error mapping ------------------------------------

    def test_request_validation(self):
        req = self._item("req")
        ver = self._item("ver")
        req_id, ver_id = req["item_id"], ver["item_id"]

        unknown = self.gw.analyze_coverage(
            self._coverage_request([req_id], [ver_id], extra=1)
        )
        self.assertEqual(unknown["error"]["code"], "UNKNOWN_FIELD")

        for version in (0, 2, -1):
            result = self.gw.analyze_coverage(
                self._coverage_request(
                    [req_id], [ver_id], schema_version=version
                )
            )
            self.assertEqual(
                result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION"
            )
        for version in ("1", 1.0, True, None):
            result = self.gw.analyze_coverage(
                self._coverage_request(
                    [req_id], [ver_id], schema_version=version
                )
            )
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

        for field in (
            "task_id", "requirement_item_ids",
            "verification_item_ids", "relation_type",
        ):
            doc = self._coverage_request([req_id], [ver_id])
            del doc[field]
            result = self.gw.analyze_coverage(doc)
            self.assertEqual(
                result["error"]["code"], "VALIDATION_ERROR", field
            )

        for task_id in ("", 5, None):
            result = self.gw.analyze_coverage(
                self._coverage_request(
                    [req_id], [ver_id], task_id=task_id
                )
            )
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")

        bad_lists = (
            ([], [ver_id]),
            ([req_id], []),
            ([req_id, req_id], [ver_id]),
            ([req_id], [ver_id, ver_id]),
            ([req_id], [req_id]),
            ([req_id], [ver_id, req_id]),
            (req_id, [ver_id]),
            ([req_id], ver_id),
            ([req_id], None),
            ([req_id], ["",]),
            ([req_id], [None]),
            ([req_id], [1]),
            ([], []),
        )
        for requirement_ids, verification_ids in bad_lists:
            with self.subTest(
                requirement_ids=requirement_ids,
                verification_ids=verification_ids,
            ):
                result = self.gw.analyze_coverage(
                    self._coverage_request(
                        requirement_ids, verification_ids
                    )
                )
                self.assertEqual(
                    result["ok"], False, (requirement_ids, verification_ids)
                )
                self.assertEqual(
                    result["error"]["code"],
                    "VALIDATION_ERROR",
                    (requirement_ids, verification_ids),
                )

        for relation_type in ("VERIFIESX", "depends_on", "", "DEPENDS_ON ", None, 1):
            with self.subTest(relation_type=relation_type):
                result = self.gw.analyze_coverage(
                    self._coverage_request(
                        [req_id], [ver_id], relation_type=relation_type
                    )
                )
                self.assertEqual(result["ok"], False)
                self.assertEqual(
                    result["error"]["code"], "VALIDATION_ERROR"
                )

    def test_missing_task_and_missing_or_cross_task_items(self):
        req = self._item("req")
        ver = self._item("ver")
        missing_task = self.gw.analyze_coverage(
            self._coverage_request(
                [req["item_id"]], [ver["item_id"]],
                task_id="no-such-task",
            )
        )
        self.assertEqual(missing_task["error"]["code"], "TASK_NOT_FOUND")

        missing_req = self.gw.analyze_coverage(
            self._coverage_request(["missing-req"], [ver["item_id"]])
        )
        self.assertEqual(missing_req["error"]["code"], "ITEM_NOT_FOUND")
        missing_ver = self.gw.analyze_coverage(
            self._coverage_request([req["item_id"]], ["missing-ver"])
        )
        self.assertEqual(missing_ver["error"]["code"], "ITEM_NOT_FOUND")

        other = self.rsm.create_task(idempotency_key="other", title="O")
        foreign = self.rsm.add_item(
            idempotency_key="foreign", task_id=other["task_id"],
            item_type="FACT", content="f",
        )
        cross_req = self.gw.analyze_coverage(
            self._coverage_request(
                [foreign["item_id"]], [ver["item_id"]]
            )
        )
        self.assertEqual(cross_req["error"]["code"], "ITEM_NOT_FOUND")
        cross_ver = self.gw.analyze_coverage(
            self._coverage_request(
                [req["item_id"]], [foreign["item_id"]]
            )
        )
        self.assertEqual(cross_ver["error"]["code"], "ITEM_NOT_FOUND")

    def test_corrupted_projection_returns_integrity_violation(self):
        req = self._item("req")
        ver = self._item("ver")
        self._relationship(req, ver, "rel")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET source_item_id = ? WHERE task_id = ?",
            ("missing-endpoint", self.task_id),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")

        result = self.gw.analyze_coverage(
            self._coverage_request([req["item_id"]], [ver["item_id"]])
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")

    def test_corrupted_unselected_relationship_returns_integrity_violation(self):
        req = self._item("req")
        ver = self._item("ver")
        other = self._item("other")
        self._relationship(req, ver, "rel-selected")
        unselected = self._relationship(other, req, "rel-unselected")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET target_item_id = ? WHERE relationship_id = ?",
            ("missing-endpoint", unselected["relationship_id"]),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")

        result = self.gw.analyze_coverage(
            self._coverage_request([req["item_id"]], [ver["item_id"]])
        )
        self.assertEqual(result["ok"], False)
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")

    def test_mapping_string_bytes_produce_identical_results_and_errors(self):
        req = self._item("req")
        ver = self._item("ver")
        self._relationship(req, ver, "rel")
        payload = self._coverage_request([req["item_id"]], [ver["item_id"]])

        def variants(doc):
            return (
                doc,
                json.dumps(doc),
                json.dumps(doc).encode("utf-8"),
            )

        results = [
            self.gw.analyze_coverage(request)
            for request in variants(payload)
        ]
        self.assertEqual(results[0]["kind"], "COVERAGE_ANALYSIS")
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[2])

        tuple_payload = dict(payload)
        tuple_payload["requirement_item_ids"] = tuple(
            payload["requirement_item_ids"]
        )
        tuple_payload["verification_item_ids"] = tuple(
            payload["verification_item_ids"]
        )
        self.assertEqual(
            self.gw.analyze_coverage(tuple_payload), results[0]
        )

        invalid_cases = (
            (self._coverage_request(payload["requirement_item_ids"],
                                    payload["verification_item_ids"], extra=1),
             "UNKNOWN_FIELD"),
            (self._coverage_request(payload["requirement_item_ids"],
                                    payload["verification_item_ids"],
                                    schema_version=2),
             "UNSUPPORTED_SCHEMA_VERSION"),
            (self._coverage_request(payload["requirement_item_ids"],
                                    payload["verification_item_ids"],
                                    relation_type="depends_on"),
             "VALIDATION_ERROR"),
            (self._coverage_request([req["item_id"]],
                                    [req["item_id"]]),
             "VALIDATION_ERROR"),
            (self._coverage_request([req["item_id"], req["item_id"]],
                                    [ver["item_id"]]),
             "VALIDATION_ERROR"),
            (self._coverage_request(["missing"], [ver["item_id"]]),
             "ITEM_NOT_FOUND"),
            (self._coverage_request(payload["requirement_item_ids"],
                                    payload["verification_item_ids"],
                                    task_id="missing-task"),
             "TASK_NOT_FOUND"),
        )
        for doc, expected_code in invalid_cases:
            with self.subTest(expected_code=expected_code, doc=doc):
                error_results = [
                    self.gw.analyze_coverage(request)
                    for request in variants(doc)
                ]
                for result in error_results:
                    self.assertEqual(result["ok"], False)
                    self.assertEqual(
                        result["error"]["code"], expected_code
                    )
                self.assertEqual(error_results[0], error_results[1])
                self.assertEqual(error_results[0], error_results[2])

    def test_transport_validation_and_oversized_request(self):
        req = self._item("req")
        ver = self._item("ver")
        payload = self._coverage_request([req["item_id"]], [ver["item_id"]])
        for request in (payload, json.dumps(payload).encode("utf-8")):
            with self.subTest(kind=type(request).__name__):
                result = self.gw.analyze_coverage(request)
                self.assertEqual(result["kind"], "COVERAGE_ANALYSIS")
        for raw in ("{broken", "[1,2]", '"text"', "42", "null"):
            result = self.gw.analyze_coverage(raw)
            self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        duplicate = (
            '{"schema_version":1,"task_id":"a","task_id":"b",'
            '"requirement_item_ids":[],"verification_item_ids":[],'
            '"relation_type":"DEPENDS_ON"}'
        )
        self.assertEqual(
            self.gw.analyze_coverage(duplicate)["error"]["code"],
            "VALIDATION_ERROR",
        )
        gw = AgentGateway(
            self.rsm, limits=ContextLimits(max_request_bytes=64)
        )
        oversized = gw.analyze_coverage(json.dumps(payload))
        self.assertEqual(
            oversized["error"]["code"], "REQUEST_TOO_LARGE"
        )

    # -- read-only, snapshot, determinism --------------------------------

    def test_analysis_mutates_nothing_including_error_paths(self):
        req = self._item("req")
        ver = self._item("ver")
        self._relationship(req, ver, "rel")
        before = self._state_dump()
        replay_before = self.rsm.verify_replay(task_id=self.task_id)

        ok = self.gw.analyze_coverage(
            self._coverage_request([req["item_id"]], [ver["item_id"]])
        )
        self.assertEqual(ok["kind"], "COVERAGE_ANALYSIS")
        self.gw.analyze_coverage(
            self._coverage_request(["missing"], [ver["item_id"]])
        )
        self.gw.analyze_coverage(
            self._coverage_request(
                [req["item_id"]], [ver["item_id"]], "VERIFIES"
            )
        )
        self.gw.analyze_coverage("{broken")

        self.assertEqual(self._state_dump(), before)
        replay_after = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(replay_after.consistent)
        self.assertEqual(
            replay_after.event_count, replay_before.event_count
        )

    def test_watermark_tracks_task_and_response_is_deterministic(self):
        req_a = self._item("req-a")
        req_b = self._item("req-b")
        ver = self._item("ver")
        self._relationship(req_b, ver, "rel")
        first = self.gw.analyze_coverage(
            self._coverage_request(
                [req_a["item_id"], req_b["item_id"]],
                [ver["item_id"]],
            )
        )
        self.assertEqual(first["evaluated_at_sequence"], self._watermark())
        second = self.gw.analyze_coverage(
            self._coverage_request(
                [req_b["item_id"], req_a["item_id"]],
                [ver["item_id"]],
            )
        )
        self.assertEqual(first, second)

        self._item("later")
        third = self.gw.analyze_coverage(
            self._coverage_request(
                [req_a["item_id"], req_b["item_id"]],
                [ver["item_id"]],
            )
        )
        self.assertEqual(
            third["evaluated_at_sequence"],
            first["evaluated_at_sequence"] + 1,
        )


if __name__ == "__main__":
    unittest.main()
