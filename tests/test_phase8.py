"""Phase 8 — AgentGateway / validate_change (Master: docs/rsm-phase-8-draft.md Rev. 1.5).

Erster TDD-Schnitt (Schritt 1b): Core-Methode ``validate_change`` für
``TRANSITION_ITEM`` und ``ADD_ITEM``. Der Snapshot ist task-scoped;
Fremd-Task-Referenzen erscheinen als ``*_NOT_FOUND`` (F1/D8-16), niemals
als ``CROSS_TASK_REFERENCE``.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import (
    DuplicateRelationship,
    EvidenceNotFound,
    InvalidRelationshipChange,
    ItemNotFound,
    MissingEvidenceOrReason,
    InvalidTransition,
    RelationshipNotFound,
    TaskNotFound,
    ValidationError,
    VersionConflict,
)
from rsm.models import Snapshot


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class ValidateChangeBase(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="P8")
        self.task_id = self.task["task_id"]
        self.other_task = self.rsm.create_task(idempotency_key="task2", title="Other")
        self.other_task_id = self.other_task["task_id"]

    def tearDown(self):
        self.store.close()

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

    def _snapshot(self) -> Snapshot:
        return self.rsm.get_snapshot(self.task_id)

    def _transition_fields(self, item: dict, **overrides) -> dict:
        fields = {
            "item_id": item["item_id"],
            "expected_version": item["version"],
            "target_status": "UNDER_REVIEW",
            "reason": "review needed",
        }
        fields.update(overrides)
        return fields


class ValidateChangeTransitionItemTests(ValidateChangeBase):
    def test_valid_transition_returns_validated_fields(self):
        item = self._item("i1")
        result = self.rsm.validate_change(
            task_id=self.task_id,
            operation="TRANSITION_ITEM",
            fields=self._transition_fields(item),
            snapshot=self._snapshot(),
        )
        self.assertEqual(
            result,
            {
                "item_id": item["item_id"],
                "expected_version": 1,
                "target_status": "UNDER_REVIEW",
                "reason": "review needed",
                "evidence_refs": (),
            },
        )

    def test_valid_transition_with_evidence_refs(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        result = self.rsm.validate_change(
            task_id=self.task_id,
            operation="TRANSITION_ITEM",
            fields=self._transition_fields(item, evidence_refs=[ev["evidence_id"]]),
            snapshot=self._snapshot(),
        )
        self.assertEqual(result["evidence_refs"], (ev["evidence_id"],))

    def test_invalid_matrix_transition_raises_invalid_transition(self):
        item = self._item("i1")
        with self.assertRaises(InvalidTransition):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, target_status="CONFIRMED"),
                snapshot=self._snapshot(),
            )

    def test_invalid_target_status_raises_invalid_transition(self):
        item = self._item("i1")
        with self.assertRaises(InvalidTransition):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, target_status="NOPE"),
                snapshot=self._snapshot(),
            )

    def test_stale_expected_version_raises_version_conflict(self):
        item = self._item("i1")
        with self.assertRaises(VersionConflict):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, expected_version=99),
                snapshot=self._snapshot(),
            )

    def test_unknown_item_raises_item_not_found(self):
        with self.assertRaises(ItemNotFound):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields={
                    "item_id": "missing",
                    "expected_version": 1,
                    "target_status": "UNDER_REVIEW",
                    "reason": "r",
                },
                snapshot=self._snapshot(),
            )

    def test_item_of_other_task_is_not_found(self):
        foreign = self._item("i-foreign", task_id=self.other_task_id)
        with self.assertRaises(ItemNotFound):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(foreign),
                snapshot=self._snapshot(),
            )

    def test_empty_reason_raises_missing_evidence_or_reason(self):
        item = self._item("i1")
        with self.assertRaises(MissingEvidenceOrReason):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, reason="   "),
                snapshot=self._snapshot(),
            )

    def test_non_string_reason_raises_missing_evidence_or_reason(self):
        item = self._item("i1")
        with self.assertRaises(MissingEvidenceOrReason):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, reason=123),
                snapshot=self._snapshot(),
            )

    def test_duplicate_evidence_refs_rejected(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(
                    item, evidence_refs=[ev["evidence_id"], ev["evidence_id"]]
                ),
                snapshot=self._snapshot(),
            )

    def test_unknown_evidence_ref_raises_evidence_not_found(self):
        item = self._item("i1")
        with self.assertRaises(EvidenceNotFound):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, evidence_refs=["missing-ev"]),
                snapshot=self._snapshot(),
            )

    def test_foreign_task_evidence_ref_is_not_found(self):
        item = self._item("i1")
        foreign_ev = self._evidence("e-foreign", task_id=self.other_task_id)
        with self.assertRaises(EvidenceNotFound):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(
                    item, evidence_refs=[foreign_ev["evidence_id"]]
                ),
                snapshot=self._snapshot(),
            )

    def test_non_iterable_evidence_refs_rejected(self):
        item = self._item("i1")
        for bad in (None, 42, object()):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.rsm.validate_change(
                    task_id=self.task_id,
                    operation="TRANSITION_ITEM",
                    fields=self._transition_fields(item, evidence_refs=bad),
                    snapshot=self._snapshot(),
                )

    def test_missing_required_field_rejected(self):
        item = self._item("i1")
        fields = self._transition_fields(item)
        del fields["reason"]
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=fields,
                snapshot=self._snapshot(),
            )

    def test_unknown_field_rejected(self):
        item = self._item("i1")
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=self._transition_fields(item, admin=True),
                snapshot=self._snapshot(),
            )

    def test_expected_version_bool_mirrors_core_semantics(self):
        # O-3: validate_change bildet den Core-Vergleich ab (True == 1),
        # keine zusätzliche Typprüfung.
        item = self._item("i1")
        result = self.rsm.validate_change(
            task_id=self.task_id,
            operation="TRANSITION_ITEM",
            fields=self._transition_fields(item, expected_version=True),
            snapshot=self._snapshot(),
        )
        self.assertEqual(result["expected_version"], True)

    def test_validation_is_read_only(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        items_before = self.rsm.list_items(task_id=self.task_id)

        self.rsm.validate_change(
            task_id=self.task_id,
            operation="TRANSITION_ITEM",
            fields=self._transition_fields(item, evidence_refs=[ev["evidence_id"]]),
            snapshot=snapshot,
        )

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(self.rsm.list_items(task_id=self.task_id), items_before)
        self.assertEqual(snapshot, self._snapshot())
        replay = self.rsm.verify_replay(self.task_id)
        self.assertTrue(replay.consistent)

    def test_repeated_validation_is_deterministic(self):
        item = self._item("i1")
        fields = self._transition_fields(item)
        snapshot = self._snapshot()
        first = self.rsm.validate_change(
            task_id=self.task_id, operation="TRANSITION_ITEM",
            fields=fields, snapshot=snapshot,
        )
        second = self.rsm.validate_change(
            task_id=self.task_id, operation="TRANSITION_ITEM",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(first, second)

    def test_parity_with_apply_transition_errors(self):
        item = self._item("i1")
        cases = [
            ({"target_status": "CONFIRMED"}, InvalidTransition),
            ({"expected_version": 42}, VersionConflict),
        ]
        for overrides, exc in cases:
            with self.subTest(overrides=overrides):
                fields = self._transition_fields(item, **overrides)
                with self.assertRaises(exc):
                    self.rsm.validate_change(
                        task_id=self.task_id, operation="TRANSITION_ITEM",
                        fields=fields, snapshot=self._snapshot(),
                    )
                with self.assertRaises(exc):
                    self.rsm.apply_transition(
                        idempotency_key=f"k-{overrides}",
                        item_id=fields["item_id"],
                        expected_version=fields["expected_version"],
                        target_status=fields["target_status"],
                        reason=fields["reason"],
                        evidence_refs=fields.get("evidence_refs", ()),
                    )

    def test_success_parity_validate_then_apply(self):
        # Validierung und Ausführung bleiben getrennte Vorgänge:
        # validate_change liefert nur die normalisierten Felder und
        # mutiert nichts; apply_transition führt die Änderung atomar aus.
        item = self._item("i1")
        ev = self._evidence("e1")
        fields = self._transition_fields(item, evidence_refs=[ev["evidence_id"]])
        snapshot = self._snapshot()

        result = self.rsm.validate_change(
            task_id=self.task_id, operation="TRANSITION_ITEM",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(result["item_id"], item["item_id"])
        self.assertEqual(result["evidence_refs"], (ev["evidence_id"],))

        # validate_change hat nichts verändert: Item steht weiterhin auf Version 1.
        self.assertEqual(self.rsm.get_item(item["item_id"])["version"], 1)
        self.assertEqual(
            self.rsm.get_item(item["item_id"])["status"], "ACTIVE"
        )

        applied = self.rsm.apply_transition(
            idempotency_key="apply-1",
            item_id=result["item_id"],
            expected_version=result["expected_version"],
            target_status=result["target_status"],
            reason=result["reason"],
            evidence_refs=result["evidence_refs"],
        )
        self.assertEqual(applied["status"], "UNDER_REVIEW")
        self.assertEqual(applied["version"], 2)
        stored = self.rsm.get_item(item["item_id"])
        self.assertEqual(stored["status"], "UNDER_REVIEW")
        self.assertEqual(stored["version"], 2)


class ValidateChangeOrderingTests(ValidateChangeBase):
    """Fehlerreihenfolge-Parität TRANSITION_ITEM (Audit-Befund A).

    Die Duplikat-/Hashable-Prüfung von ``evidence_refs`` muss in
    ``validate_change`` an derselben Position stehen wie im
    Core-Schreibpfad ``apply_transition``: nach Item-Auflösung,
    Versions- und Transition-Prüfung, vor der Evidence-Existenzprüfung.
    """

    def _apply(self, fields: dict, key: str = "k") -> str:
        try:
            self.rsm.apply_transition(
                idempotency_key=key,
                item_id=fields["item_id"],
                expected_version=fields["expected_version"],
                target_status=fields["target_status"],
                reason=fields["reason"],
                evidence_refs=fields.get("evidence_refs", ()),
            )
            return "OK"
        except Exception as exc:  # noqa: BLE001 - Fehlerklasse ist Prüfinhalt
            return type(exc).__name__

    def _validate(self, fields: dict) -> str:
        try:
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="TRANSITION_ITEM",
                fields=fields,
                snapshot=self._snapshot(),
            )
            return "OK"
        except Exception as exc:  # noqa: BLE001 - Fehlerklasse ist Prüfinhalt
            return type(exc).__name__

    def _fields(self, item: dict, **overrides) -> dict:
        fields = {
            "item_id": item["item_id"],
            "expected_version": item["version"],
            "target_status": "UNDER_REVIEW",
            "reason": "review needed",
        }
        fields.update(overrides)
        return fields

    def test_missing_item_with_duplicate_refs_raises_item_not_found(self):
        fields = self._fields({"item_id": "missing", "version": 1},
                              evidence_refs=["a", "a"])
        for path in (self._validate, self._apply):
            with self.subTest(path=path.__name__):
                self.assertEqual(path(fields), "ItemNotFound")

    def test_stale_version_with_duplicate_refs_raises_version_conflict(self):
        item = self._item("i1")
        fields = self._fields(item, expected_version=99, evidence_refs=["a", "a"])
        for path in (self._validate, self._apply):
            with self.subTest(path=path.__name__):
                self.assertEqual(path(fields), "VersionConflict")

    def test_invalid_transition_with_duplicate_refs_raises_invalid_transition(self):
        item = self._item("i1")
        fields = self._fields(item, target_status="CONFIRMED",
                              evidence_refs=["a", "a"])
        for path in (self._validate, self._apply):
            with self.subTest(path=path.__name__):
                self.assertEqual(path(fields), "InvalidTransition")

    def test_invalid_transition_with_unhashable_refs_raises_invalid_transition(self):
        item = self._item("i1")
        fields = self._fields(item, target_status="CONFIRMED",
                              evidence_refs=[["x"]])
        for path in (self._validate, self._apply):
            with self.subTest(path=path.__name__):
                self.assertEqual(path(fields), "InvalidTransition")

    def test_valid_transition_with_duplicate_refs_raises_validation_error(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        fields = self._fields(item, evidence_refs=[ev["evidence_id"]] * 2)
        for path in (self._validate, self._apply):
            with self.subTest(path=path.__name__):
                self.assertEqual(path(fields), "ValidationError")

    def test_valid_transition_with_unhashable_refs_validate_only(self):
        # O-5: validate_change bildet strukturell ungültige refs als
        # ValidationError ab; der direkte Core-Aufruf wirft weiterhin
        # einen rohen TypeError (dokumentierte Pfad-Differenz).
        item = self._item("i1")
        fields = self._fields(item, evidence_refs=[["x"]])
        self.assertEqual(self._validate(fields), "ValidationError")
        self.assertEqual(self._apply(fields), "TypeError")

    def test_valid_transition_with_missing_evidence_raises_evidence_not_found(self):
        item = self._item("i1")
        fields = self._fields(item, evidence_refs=["missing-ev"])
        for path in (self._validate, self._apply):
            with self.subTest(path=path.__name__):
                self.assertEqual(path(fields), "EvidenceNotFound")


class ValidateChangeAddItemTests(ValidateChangeBase):
    def _fields(self, **overrides) -> dict:
        fields = {
            "task_id": self.task_id,
            "item_type": "FACT",
            "content": "new claim",
        }
        fields.update(overrides)
        return fields

    def test_valid_add_item_returns_normalized_fields(self):
        result = self.rsm.validate_change(
            task_id=self.task_id,
            operation="ADD_ITEM",
            fields=self._fields(),
            snapshot=self._snapshot(),
        )
        self.assertEqual(
            result,
            {
                "task_id": self.task_id,
                "item_type": "FACT",
                "content": "new claim",
                "metadata": {},
            },
        )

    def test_metadata_is_preserved(self):
        result = self.rsm.validate_change(
            task_id=self.task_id,
            operation="ADD_ITEM",
            fields=self._fields(metadata={"source": "agent"}),
            snapshot=self._snapshot(),
        )
        self.assertEqual(result["metadata"], {"source": "agent"})

    def test_invalid_item_type_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=self._fields(item_type="WISH"),
                snapshot=self._snapshot(),
            )

    def test_empty_content_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=self._fields(content="   "),
                snapshot=self._snapshot(),
            )

    def test_non_string_content_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=self._fields(content=42),
                snapshot=self._snapshot(),
            )

    def test_fields_task_id_must_match_parameter(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=self._fields(task_id=self.other_task_id),
                snapshot=self._snapshot(),
            )

    def test_non_dict_metadata_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=self._fields(metadata=["not", "a", "dict"]),
                snapshot=self._snapshot(),
            )

    def test_missing_required_field_rejected(self):
        fields = self._fields()
        del fields["item_type"]
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=fields,
                snapshot=self._snapshot(),
            )

    def test_unknown_field_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=self._fields(status="CONFIRMED"),
                snapshot=self._snapshot(),
            )

    def test_validation_is_read_only(self):
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        items_before = self.rsm.list_items(task_id=self.task_id)

        self.rsm.validate_change(
            task_id=self.task_id,
            operation="ADD_ITEM",
            fields=self._fields(),
            snapshot=snapshot,
        )

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(self.rsm.list_items(task_id=self.task_id), items_before)
        self.assertEqual(snapshot, self._snapshot())
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_parity_with_add_item_errors(self):
        cases = [
            ({"item_type": "WISH"}, ValidationError),
            ({"content": ""}, ValidationError),
            ({"metadata": "nope"}, ValidationError),
        ]
        for overrides, exc in cases:
            with self.subTest(overrides=overrides):
                fields = self._fields(**overrides)
                with self.assertRaises(exc):
                    self.rsm.validate_change(
                        task_id=self.task_id, operation="ADD_ITEM",
                        fields=fields, snapshot=self._snapshot(),
                    )
                with self.assertRaises(exc):
                    self.rsm.add_item(
                        idempotency_key=f"k-{overrides}",
                        task_id=fields["task_id"],
                        item_type=fields["item_type"],
                        content=fields["content"],
                        metadata=fields.get("metadata"),
                    )


class ValidateChangeContractTests(ValidateChangeBase):
    def test_unsupported_operations_rejected(self):
        item = self._item("i1")
        for operation in ("CREATE_TASK",):
            with self.subTest(operation=operation), self.assertRaises(ValidationError):
                self.rsm.validate_change(
                    task_id=self.task_id,
                    operation=operation,
                    fields=self._transition_fields(item),
                    snapshot=self._snapshot(),
                )

    def test_non_mapping_fields_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields="not-a-mapping",
                snapshot=self._snapshot(),
            )

    def test_non_snapshot_rejected(self):
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields={"task_id": self.task_id, "item_type": "FACT", "content": "x"},
                snapshot={"task": {}},
            )

    def test_snapshot_of_other_task_rejected(self):
        foreign_snapshot = self.rsm.get_snapshot(self.other_task_id)
        with self.assertRaises(TaskNotFound):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields={"task_id": self.task_id, "item_type": "FACT", "content": "x"},
                snapshot=foreign_snapshot,
            )

    def test_non_string_field_names_rejected(self):
        # Audit-Befund B: nicht-str Keys dürfen nicht in rohen TypeError
        # (sorted/join) entweichen, sondern als ValidationError abgelehnen werden.
        item = self._item("i1")
        for operation, fields in (
            ("ADD_ITEM", {"task_id": self.task_id, "item_type": "FACT",
                          "content": "x", 123: "y"}),
            ("TRANSITION_ITEM", {
                "item_id": item["item_id"], "expected_version": 1,
                "target_status": "UNDER_REVIEW", "reason": "r", 123: "y",
            }),
        ):
            with self.subTest(operation=operation), self.assertRaises(ValidationError):
                self.rsm.validate_change(
                    task_id=self.task_id,
                    operation=operation,
                    fields=fields,
                    snapshot=self._snapshot(),
                )

    def test_malformed_snapshot_task_rejected(self):
        # Audit-Befund C: Snapshot mit nicht-dict task wird typisiert
        # abgelehnt statt mit AttributeError zu scheitern.
        for bad_task in (None, "task", 42):
            with self.subTest(task=bad_task):
                snapshot = Snapshot(
                    task=bad_task, items=(), evidence=(),
                    item_evidence=(), relationships=(),
                )
                with self.assertRaises(ValidationError):
                    self.rsm.validate_change(
                        task_id=self.task_id,
                        operation="ADD_ITEM",
                        fields={"task_id": self.task_id, "item_type": "FACT",
                                "content": "x"},
                        snapshot=snapshot,
                    )


class ValidateChangeAddEvidenceTests(ValidateChangeBase):
    def _fields(self, **overrides) -> dict:
        fields = {
            "task_id": self.task_id,
            "kind": "doc",
            "content": "evidence content",
        }
        fields.update(overrides)
        return fields

    def _validate(self, fields: dict):
        return self.rsm.validate_change(
            task_id=self.task_id,
            operation="ADD_EVIDENCE",
            fields=fields,
            snapshot=self._snapshot(),
        )

    def _add(self, fields: dict, key: str = "k"):
        return self.rsm.add_evidence(
            idempotency_key=key,
            task_id=fields["task_id"],
            kind=fields["kind"],
            content=fields["content"],
            locator=fields.get("locator"),
            provenance=fields.get("provenance"),
            metadata=fields.get("metadata"),
        )

    def test_valid_minimal_fields_return_normalized_defaults(self):
        result = self._validate(self._fields())
        self.assertEqual(
            result,
            {
                "task_id": self.task_id,
                "kind": "doc",
                "content": "evidence content",
                "locator": None,
                "provenance": {},
                "metadata": {},
            },
        )

    def test_valid_full_fields_are_preserved(self):
        fields = self._fields(
            locator="https://example.invalid/evidence",
            provenance={"source": "agent"},
            metadata={"reviewed": True},
        )
        result = self._validate(fields)
        self.assertEqual(result["locator"], "https://example.invalid/evidence")
        self.assertEqual(result["provenance"], {"source": "agent"})
        self.assertEqual(result["metadata"], {"reviewed": True})

    def test_explicit_null_optionals_behave_like_absent(self):
        result = self._validate(
            self._fields(locator=None, provenance=None, metadata=None)
        )
        self.assertEqual(result["locator"], None)
        self.assertEqual(result["provenance"], {})
        self.assertEqual(result["metadata"], {})

    def test_repeated_validation_is_deterministic(self):
        fields = self._fields(locator="https://example.invalid/x")
        snapshot = self._snapshot()
        first = self.rsm.validate_change(
            task_id=self.task_id, operation="ADD_EVIDENCE",
            fields=fields, snapshot=snapshot,
        )
        second = self.rsm.validate_change(
            task_id=self.task_id, operation="ADD_EVIDENCE",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(first, second)

    def test_missing_required_field_rejected(self):
        for missing in ("task_id", "kind", "content"):
            fields = self._fields()
            del fields[missing]
            with self.subTest(missing=missing), self.assertRaises(ValidationError):
                self._validate(fields)

    def test_unknown_field_rejected(self):
        with self.assertRaises(ValidationError):
            self._validate(self._fields(idempotency_key="k"))
        with self.assertRaises(ValidationError):
            self._validate(self._fields(status="ACTIVE"))

    def test_non_string_field_names_rejected(self):
        fields = self._fields()
        fields[123] = "y"
        with self.assertRaises(ValidationError):
            self._validate(fields)

    def test_fields_task_id_must_match_parameter(self):
        with self.assertRaises(ValidationError):
            self._validate(self._fields(task_id=self.other_task_id))

    def test_invalid_kind_and_content_rejected(self):
        for overrides in ({"kind": ""}, {"kind": "   "}, {"kind": 42},
                          {"content": ""}, {"content": None}):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                self._validate(self._fields(**overrides))

    def test_invalid_locator_types_rejected(self):
        # O-1: locator ist str | None — bool ist kein str.
        for locator in (123, True, 1.5, [], {}):
            with self.subTest(locator=locator), self.assertRaises(ValidationError):
                self._validate(self._fields(locator=locator))

    def test_non_object_provenance_and_metadata_rejected(self):
        for field in ("provenance", "metadata"):
            for bad in ("x", 42, ["a"], True):
                with self.subTest(field=field, bad=bad), self.assertRaises(ValidationError):
                    self._validate(self._fields(**{field: bad}))

    def test_non_serializable_objects_rejected(self):
        for field in ("provenance", "metadata"):
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self._validate(self._fields(**{field: {"x": object()}}))

    def test_validation_is_read_only(self):
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        idem_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]

        self._validate(self._fields(locator="https://example.invalid/x"))

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(snapshot, self._snapshot())
        idem_after = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        self.assertEqual(idem_after, idem_before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_failed_validation_leaves_no_trace(self):
        snapshot = self._snapshot()
        events_before = len(self.rsm.get_events(task_id=self.task_id))
        with self.assertRaises(ValidationError):
            self._validate(self._fields(locator=123))
        self.assertEqual(len(self.rsm.get_events(task_id=self.task_id)), events_before)
        self.assertEqual(snapshot, self._snapshot())
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_parity_with_add_evidence_errors(self):
        cases = [
            ({"kind": ""}, ValidationError),
            ({"content": "  "}, ValidationError),
            ({"locator": 123}, ValidationError),
            ({"locator": True}, ValidationError),
            ({"provenance": "nope"}, ValidationError),
            ({"metadata": ["x"]}, ValidationError),
        ]
        for index, (overrides, exc) in enumerate(cases):
            with self.subTest(overrides=overrides):
                fields = self._fields(**overrides)
                with self.assertRaises(exc):
                    self._validate(fields)
                with self.assertRaises(exc):
                    self._add(fields, key=f"k-{index}")

    def test_success_parity_validate_then_add_evidence(self):
        fields = self._fields(
            locator="https://example.invalid/evidence",
            provenance={"source": "agent"},
            metadata={"k": 1},
        )
        snapshot = self._snapshot()
        result = self._validate(fields)
        self.assertEqual(snapshot, self._snapshot())

        evidence = self._add(result, key="apply-ev")
        stored = self.rsm.get_snapshot(self.task_id).evidence
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["evidence_id"], evidence["evidence_id"])
        self.assertEqual(stored[0]["locator"], "https://example.invalid/evidence")
        self.assertEqual(stored[0]["kind"], "doc")
        self.assertEqual(stored[0]["provenance"], {"source": "agent"})
        self.assertEqual(stored[0]["metadata"], {"k": 1})
        events = [
            e for e in self.rsm.get_events(task_id=self.task_id)
            if e["event_type"] == "EVIDENCE_CREATED"
        ]
        self.assertEqual(len(events), 1)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)


class ValidateChangeLinkEvidenceTests(ValidateChangeBase):
    def _fields(self, item: dict, evidence: dict, **overrides) -> dict:
        fields = {
            "item_id": item["item_id"],
            "evidence_id": evidence["evidence_id"],
            "relation": "SUPPORTS",
        }
        fields.update(overrides)
        return fields

    def _validate(self, fields: dict, task_id: str | None = None):
        return self.rsm.validate_change(
            task_id=task_id or self.task_id,
            operation="LINK_EVIDENCE",
            fields=fields,
            snapshot=self._snapshot(),
        )

    def _link(self, fields: dict, key: str = "k"):
        return self.rsm.link_evidence(
            idempotency_key=key,
            item_id=fields["item_id"],
            evidence_id=fields["evidence_id"],
            relation=fields["relation"],
            created_by=fields.get("created_by"),
        )

    def test_valid_link_returns_fields(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        result = self._validate(self._fields(item, ev))
        self.assertEqual(
            result,
            {
                "item_id": item["item_id"],
                "evidence_id": ev["evidence_id"],
                "relation": "SUPPORTS",
                "created_by": None,
            },
        )

    def test_all_relations_accepted(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        for relation in ("SUPPORTS", "CONTRADICTS", "CONTEXT"):
            with self.subTest(relation=relation):
                result = self._validate(
                    self._fields(item, ev, relation=relation)
                )
                self.assertEqual(result["relation"], relation)

    def test_relation_is_normalized_like_core(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        for raw, expected in (
            ("supports", "SUPPORTS"),
            ("Contradicts", "CONTRADICTS"),
            ("context", "CONTEXT"),
        ):
            with self.subTest(raw=raw):
                result = self._validate(self._fields(item, ev, relation=raw))
                self.assertEqual(result["relation"], expected)
        # Core-Parität: Whitespace wird nicht gestrippt.
        with self.assertRaises(ValidationError):
            self._validate(self._fields(item, ev, relation=" supports "))

    def test_created_by_is_passed_through(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        result = self._validate(
            self._fields(item, ev, created_by="agent-7")
        )
        self.assertEqual(result["created_by"], "agent-7")

    def test_repeated_validation_is_deterministic(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        fields = self._fields(item, ev, relation="supports")
        snapshot = self._snapshot()
        first = self.rsm.validate_change(
            task_id=self.task_id, operation="LINK_EVIDENCE",
            fields=fields, snapshot=snapshot,
        )
        second = self.rsm.validate_change(
            task_id=self.task_id, operation="LINK_EVIDENCE",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(first, second)

    def test_missing_required_field_rejected(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        for missing in ("item_id", "evidence_id", "relation"):
            fields = self._fields(item, ev)
            del fields[missing]
            with self.subTest(missing=missing), self.assertRaises(ValidationError):
                self._validate(fields)

    def test_unknown_field_rejected(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        # task_id ist bei LINK_EVIDENCE kein Core-Fachfeld.
        with self.assertRaises(ValidationError):
            self._validate(self._fields(item, ev, task_id=self.task_id))
        with self.assertRaises(ValidationError):
            self._validate(self._fields(item, ev, status="ACTIVE"))

    def test_non_string_field_names_rejected(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        fields = self._fields(item, ev)
        fields[123] = "y"
        with self.assertRaises(ValidationError):
            self._validate(fields)

    def test_invalid_relation_rejected(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        for relation in ("MAYBE", "", 123, True, None, ["SUPPORTS"]):
            with self.subTest(relation=relation), self.assertRaises(ValidationError):
                self._validate(self._fields(item, ev, relation=relation))

    def test_missing_item_raises_item_not_found(self):
        ev = self._evidence("e1")
        fields = {
            "item_id": "missing",
            "evidence_id": ev["evidence_id"],
            "relation": "SUPPORTS",
        }
        with self.assertRaises(ItemNotFound):
            self._validate(fields)

    def test_foreign_task_item_is_not_found(self):
        foreign_item = self._item("i-foreign", task_id=self.other_task_id)
        ev = self._evidence("e1")
        with self.assertRaises(ItemNotFound):
            self._validate(self._fields(foreign_item, ev))

    def test_missing_evidence_raises_evidence_not_found(self):
        item = self._item("i1")
        fields = {
            "item_id": item["item_id"],
            "evidence_id": "missing",
            "relation": "SUPPORTS",
        }
        with self.assertRaises(EvidenceNotFound):
            self._validate(fields)

    def test_foreign_task_evidence_is_not_found(self):
        item = self._item("i1")
        foreign_ev = self._evidence("e-foreign", task_id=self.other_task_id)
        with self.assertRaises(EvidenceNotFound):
            self._validate(self._fields(item, foreign_ev))

    def test_duplicate_link_raises_duplicate_relation(self):
        from rsm.errors import DuplicateRelation

        item = self._item("i1")
        ev = self._evidence("e1")
        self._link(self._fields(item, ev), key="link-1")
        with self.assertRaises(DuplicateRelation):
            self._validate(self._fields(item, ev))
        # Core-Parität: dieselbe Kombination ist auch dort ein Duplikat.
        with self.assertRaises(DuplicateRelation):
            self._link(self._fields(item, ev), key="link-2")

    def test_different_relation_is_not_a_duplicate(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        self._link(self._fields(item, ev, relation="SUPPORTS"), key="link-1")
        result = self._validate(self._fields(item, ev, relation="CONTEXT"))
        self.assertEqual(result["relation"], "CONTEXT")

    def test_validation_is_read_only(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        idem_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]

        self._validate(self._fields(item, ev))

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(snapshot, self._snapshot())
        idem_after = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        self.assertEqual(idem_after, idem_before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_failed_validation_leaves_no_trace(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        snapshot = self._snapshot()
        events_before = len(self.rsm.get_events(task_id=self.task_id))
        with self.assertRaises(EvidenceNotFound):
            self._validate({
                "item_id": item["item_id"],
                "evidence_id": "missing",
                "relation": "SUPPORTS",
            })
        self.assertEqual(len(self.rsm.get_events(task_id=self.task_id)), events_before)
        self.assertEqual(snapshot, self._snapshot())
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_error_ordering_matches_core(self):
        # Core-Reihenfolge: relation-Check → Item → Evidence → Duplikat.
        item = self._item("i1")
        ev = self._evidence("e1")
        self._link(self._fields(item, ev), key="link-1")

        def outcome(validate_fn, link_fn, fields, key="k-order"):
            try:
                validate_fn(fields)
                return "OK"
            except Exception as exc:  # noqa: BLE001 - Fehlerklasse ist Prüfinhalt
                return type(exc).__name__

        cases = [
            # Ungültige Relation schlägt fehlende Referenzen (Core: relation zuerst).
            ({"item_id": "missing", "evidence_id": "missing",
              "relation": "MAYBE"}, "ValidationError"),
            # Fehlendes Item schlägt fehlende Evidence.
            ({"item_id": "missing", "evidence_id": "missing",
              "relation": "SUPPORTS"}, "ItemNotFound"),
            # Fehlende Evidence nach gültigem Item.
            ({"item_id": item["item_id"], "evidence_id": "missing",
              "relation": "SUPPORTS"}, "EvidenceNotFound"),
            # Duplikat erst nach allen Existenzprüfungen.
            ({"item_id": item["item_id"], "evidence_id": ev["evidence_id"],
              "relation": "SUPPORTS"}, "DuplicateRelation"),
        ]
        for fields, expected in cases:
            with self.subTest(fields=fields):
                got = outcome(
                    lambda f: self._validate(f),
                    lambda f: self._link(f, key="k-order"),
                    fields,
                )
                self.assertEqual(got, expected)
                # Core-Pfad als Referenz (eigene Idempotenz-Keys).
                try:
                    self._link(fields, key=f"core-{expected}-{fields['relation']}")
                    core_got = "OK"
                except Exception as exc:  # noqa: BLE001
                    core_got = type(exc).__name__
                self.assertEqual(core_got, expected)

    def test_success_parity_validate_then_link_evidence(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        fields = self._fields(item, ev, relation="supports",
                              created_by="agent-3")
        snapshot = self._snapshot()
        result = self._validate(fields)
        self.assertEqual(snapshot, self._snapshot())

        link = self._link(result, key="apply-link")
        self.assertEqual(link["relation"], "SUPPORTS")
        self.assertEqual(link["created_by"], "agent-3")
        stored = self.rsm.get_snapshot(self.task_id).item_evidence
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["item_id"], item["item_id"])
        self.assertEqual(stored[0]["evidence_id"], ev["evidence_id"])
        self.assertEqual(stored[0]["relation"], "SUPPORTS")
        events = [
            e for e in self.rsm.get_events(task_id=self.task_id)
            if e["event_type"] == "ITEM_EVIDENCE_LINKED"
        ]
        self.assertEqual(len(events), 1)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

        # Zweit-Verknüpfung mit gleichem Schlüssel ist idempotent,
        # mit neuem Schlüssel ein Duplikat.
        again = self._link(result, key="apply-link")
        self.assertEqual(again, link)


class ValidateChangeCreateRelationshipTests(ValidateChangeBase):
    def _fields(self, source, target, **overrides) -> dict:
        fields = {
            "source_item_id": source["item_id"],
            "target_item_id": target["item_id"],
            "relation_type": "DEPENDS_ON",
            "reason": "dependency rationale",
            "actor": "agent-1",
        }
        fields.update(overrides)
        return fields

    def _validate(self, fields: dict):
        return self.rsm.validate_change(
            task_id=self.task_id,
            operation="CREATE_RELATIONSHIP",
            fields=fields,
            snapshot=self._snapshot(),
        )

    def _create(self, fields: dict, key: str = "k"):
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=fields["source_item_id"],
            target_item_id=fields["target_item_id"],
            relation_type=fields["relation_type"],
            reason=fields["reason"],
            actor=fields["actor"],
        )

    def _items(self):
        return self._item("src"), self._item("tgt")

    def test_valid_directed_returns_normalized_fields(self):
        source, target = self._items()
        result = self._validate(self._fields(source, target))
        self.assertEqual(
            result,
            {
                "source_item_id": source["item_id"],
                "target_item_id": target["item_id"],
                "relation_type": "DEPENDS_ON",
                "reason": "dependency rationale",
                "actor": "agent-1",
            },
        )

    def test_relation_type_and_texts_are_normalized(self):
        source, target = self._items()
        result = self._validate(
            self._fields(
                source, target,
                relation_type="depends_on",
                reason="  padded reason  ",
                actor="  agent-9  ",
            )
        )
        self.assertEqual(result["relation_type"], "DEPENDS_ON")
        self.assertEqual(result["reason"], "padded reason")
        self.assertEqual(result["actor"], "agent-9")

    def test_symmetric_endpoints_are_canonicalized(self):
        first, second = self._items()
        low, high = sorted((first["item_id"], second["item_id"]))
        source = first if first["item_id"] == high else second
        target = second if source is first else first
        result = self._validate(
            self._fields(source, target, relation_type="RELATES_TO")
        )
        self.assertEqual(result["source_item_id"], low)
        self.assertEqual(result["target_item_id"], high)

    def test_directed_endpoints_keep_order(self):
        source, target = self._items()
        result = self._validate(self._fields(source, target))
        self.assertEqual(result["source_item_id"], source["item_id"])
        self.assertEqual(result["target_item_id"], target["item_id"])

    def test_self_loop_rejected_after_item_resolution(self):
        item = self._item("only")
        with self.assertRaises(ValidationError):
            self._validate(
                self._fields(item, item, relation_type="DEPENDS_ON")
            )
        # Core-Reihenfolge: Item-Auflösung vor Self-Loop-Prüfung —
        # eine Self-Loop auf ein fehlendes Item ist ItemNotFound.
        with self.assertRaises(ItemNotFound):
            self._validate({
                "source_item_id": "missing", "target_item_id": "missing",
                "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a",
            })

    def test_missing_source_and_target_items(self):
        source, _ = self._items()
        for fields, exc_args in (
            ({"source_item_id": "missing", "target_item_id": source["item_id"]}, "missing"),
            ({"source_item_id": source["item_id"], "target_item_id": "missing"}, "missing"),
        ):
            payload = {
                "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a",
                **fields,
            }
            with self.subTest(fields=fields), self.assertRaises(ItemNotFound):
                self._validate(payload)

    def test_foreign_task_items_are_not_found(self):
        source, _ = self._items()
        foreign = self._item("foreign", task_id=self.other_task_id)
        for fields in (
            {"source_item_id": foreign["item_id"], "target_item_id": source["item_id"]},
            {"source_item_id": source["item_id"], "target_item_id": foreign["item_id"]},
        ):
            payload = {
                "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a",
                **fields,
            }
            with self.subTest(fields=fields), self.assertRaises(ItemNotFound):
                self._validate(payload)

    def test_invalid_relation_type_rejected(self):
        source, target = self._items()
        for bad in ("WISH", "", 123, None, ["DEPENDS_ON"]):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self._validate(self._fields(source, target, relation_type=bad))

    def test_reason_and_actor_validation(self):
        source, target = self._items()
        for field, bad_values in (
            ("reason", ("", "   ", 42, None, "x" * 2001)),
            ("actor", ("", "  ", 7, None, "a" * 129)),
        ):
            for bad in bad_values:
                with self.subTest(field=field, bad=str(bad)[:20]), self.assertRaises(ValidationError):
                    self._validate(self._fields(source, target, **{field: bad}))
        # Grenzwerte: 2000 Zeichen reason, 128 Zeichen actor sind zulässig.
        result = self._validate(
            self._fields(source, target, reason="r" * 2000, actor="a" * 128)
        )
        self.assertEqual(len(result["reason"]), 2000)
        self.assertEqual(len(result["actor"]), 128)

    def test_missing_required_field_rejected(self):
        source, target = self._items()
        for missing in (
            "source_item_id", "target_item_id", "relation_type", "reason", "actor",
        ):
            fields = self._fields(source, target)
            del fields[missing]
            with self.subTest(missing=missing), self.assertRaises(ValidationError):
                self._validate(fields)

    def test_unknown_field_and_non_string_names_rejected(self):
        source, target = self._items()
        with self.assertRaises(ValidationError):
            self._validate(self._fields(source, target, expected_version=1))
        fields = self._fields(source, target)
        fields[123] = "y"
        with self.assertRaises(ValidationError):
            self._validate(fields)

    def test_duplicate_active_relationship_rejected(self):
        source, target = self._items()
        self._create(self._fields(source, target), key="rel-1")
        with self.assertRaises(DuplicateRelationship):
            self._validate(self._fields(source, target))
        # Core-Parität: dieselbe Identität ist dort ebenfalls ein Duplikat.
        with self.assertRaises(DuplicateRelationship):
            self._create(self._fields(source, target), key="rel-2")

    def test_symmetric_duplicate_detected_across_endpoint_order(self):
        first, second = self._items()
        self._create(
            self._fields(first, second, relation_type="RELATES_TO"), key="rel-1"
        )
        # Vertauschte Endpunkte ergeben dieselbe kanonische Identität.
        with self.assertRaises(DuplicateRelationship):
            self._validate(
                self._fields(second, first, relation_type="RELATES_TO")
            )

    def test_same_endpoints_different_type_allowed(self):
        source, target = self._items()
        self._create(self._fields(source, target), key="rel-1")
        result = self._validate(
            self._fields(source, target, relation_type="REQUIRES")
        )
        self.assertEqual(result["relation_type"], "REQUIRES")

    def test_revoked_relationship_is_not_a_duplicate(self):
        source, target = self._items()
        rel = self._create(self._fields(source, target), key="rel-1")
        self.rsm.revoke_relationship(
            idempotency_key="rev-1",
            relationship_id=rel["relationship_id"],
            expected_version=rel["relationship_version"],
            reason="obsolete",
            actor="agent-1",
        )
        result = self._validate(self._fields(source, target))
        self.assertEqual(result["relation_type"], "DEPENDS_ON")

    def test_error_ordering_matches_core(self):
        source, _ = self._items()

        cases = [
            # Feldvalidierung vor Referenzauflösung (Core: reason/actor/type zuerst).
            ({"source_item_id": "missing", "target_item_id": "missing",
              "relation_type": "MAYBE", "reason": "", "actor": "a"}, "ValidationError"),
            ({"source_item_id": "missing", "target_item_id": "missing",
              "relation_type": "DEPENDS_ON", "reason": "r", "actor": ""}, "ValidationError"),
            # Gültige Felder: Source-Item vor Target-Item.
            ({"source_item_id": "missing", "target_item_id": "missing2",
              "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a"}, "ItemNotFound"),
            ({"source_item_id": source["item_id"], "target_item_id": "missing",
              "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a"}, "ItemNotFound"),
        ]
        for index, (fields, expected) in enumerate(cases):
            with self.subTest(fields=fields):
                try:
                    self._validate(fields)
                    got = "OK"
                except Exception as exc:  # noqa: BLE001
                    got = type(exc).__name__
                self.assertEqual(got, expected)
                try:
                    self._create(fields, key=f"ord-c-{index}")
                    core_got = "OK"
                except Exception as exc:  # noqa: BLE001
                    core_got = type(exc).__name__
                self.assertEqual(core_got, expected)

    def test_validation_is_read_only(self):
        source, target = self._items()
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        idem_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]

        self._validate(self._fields(source, target))

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(snapshot, self._snapshot())
        idem_after = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        self.assertEqual(idem_after, idem_before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_failed_validation_leaves_no_trace(self):
        source, target = self._items()
        snapshot = self._snapshot()
        events_before = len(self.rsm.get_events(task_id=self.task_id))
        rel = self._create(self._fields(source, target), key="rel-1")
        events_after_create = len(self.rsm.get_events(task_id=self.task_id))
        with self.assertRaises(DuplicateRelationship):
            self._validate(self._fields(source, target))
        self.assertEqual(len(self.rsm.get_events(task_id=self.task_id)), events_after_create)
        self.assertEqual(
            self.rsm.get_snapshot(self.task_id).relationships[0]["relationship_id"],
            rel["relationship_id"],
        )
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_repeated_validation_is_deterministic(self):
        source, target = self._items()
        fields = self._fields(source, target, reason="  x  ")
        snapshot = self._snapshot()
        first = self.rsm.validate_change(
            task_id=self.task_id, operation="CREATE_RELATIONSHIP",
            fields=fields, snapshot=snapshot,
        )
        second = self.rsm.validate_change(
            task_id=self.task_id, operation="CREATE_RELATIONSHIP",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(first, second)

    def test_success_parity_validate_then_create_relationship(self):
        source, target = self._items()
        fields = self._fields(
            source, target,
            relation_type="relates_to",
            reason="  see docs  ",
            actor="  agent-2  ",
        )
        snapshot = self._snapshot()
        result = self._validate(fields)
        self.assertEqual(snapshot, self._snapshot())

        rel = self._create(result, key="apply-rel")
        stored = self.rsm.get_snapshot(self.task_id).relationships
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["relationship_id"], rel["relationship_id"])
        self.assertEqual(stored[0]["relation_type"], "RELATES_TO")
        self.assertEqual(stored[0]["created_by"], "agent-2")
        self.assertEqual(
            stored[0]["source_item_id"], result["source_item_id"]
        )
        self.assertEqual(
            stored[0]["target_item_id"], result["target_item_id"]
        )
        events = [
            e for e in self.rsm.get_events(task_id=self.task_id)
            if e["event_type"] == "RELATIONSHIP_CREATED"
        ]
        self.assertEqual(len(events), 1)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)


class ValidateChangeChangeRelationshipTests(ValidateChangeBase):
    def _make_rel(self, key: str, source, target, relation_type: str = "DEPENDS_ON"):
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type=relation_type,
            reason="initial",
            actor="agent-1",
        )

    def _fields(self, rel: dict, **overrides) -> dict:
        fields = {
            "relationship_id": rel["relationship_id"],
            "expected_version": rel["relationship_version"],
            "relation_type": "REQUIRES",
            "reason": "reclassified",
            "actor": "agent-2",
        }
        fields.update(overrides)
        return fields

    def _validate(self, fields: dict):
        return self.rsm.validate_change(
            task_id=self.task_id,
            operation="CHANGE_RELATIONSHIP",
            fields=fields,
            snapshot=self._snapshot(),
        )

    def _change(self, fields: dict, key: str = "k"):
        return self.rsm.change_relationship(
            idempotency_key=key,
            relationship_id=fields["relationship_id"],
            expected_version=fields["expected_version"],
            relation_type=fields["relation_type"],
            reason=fields["reason"],
            actor=fields["actor"],
        )

    def _revoke(self, rel: dict, key: str = "rev"):
        return self.rsm.revoke_relationship(
            idempotency_key=key,
            relationship_id=rel["relationship_id"],
            expected_version=rel["relationship_version"],
            reason="obsolete",
            actor="agent-1",
        )

    def test_valid_change_returns_normalized_fields(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        result = self._validate(self._fields(rel, relation_type="requires"))
        self.assertEqual(
            result,
            {
                "relationship_id": rel["relationship_id"],
                "expected_version": 1,
                "relation_type": "REQUIRES",
                "reason": "reclassified",
                "actor": "agent-2",
            },
        )

    def test_symmetric_class_change_allowed(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target, "RELATES_TO")
        result = self._validate(self._fields(rel, relation_type="CONTRADICTS"))
        self.assertEqual(result["relation_type"], "CONTRADICTS")

    def test_direction_class_change_rejected(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target, "DEPENDS_ON")
        with self.assertRaises(InvalidRelationshipChange):
            self._validate(self._fields(rel, relation_type="RELATES_TO"))

    def test_missing_relationship_raises_not_found(self):
        with self.assertRaises(RelationshipNotFound):
            self._validate({
                "relationship_id": "missing",
                "expected_version": 1,
                "relation_type": "REQUIRES",
                "reason": "r",
                "actor": "a",
            })

    def test_foreign_task_relationship_is_not_found(self):
        fs = self._item("fs", task_id=self.other_task_id)
        ft = self._item("ft", task_id=self.other_task_id)
        foreign = self.rsm.create_relationship(
            idempotency_key="rel-f",
            source_item_id=fs["item_id"],
            target_item_id=ft["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        with self.assertRaises(RelationshipNotFound):
            self._validate(self._fields(foreign))

    def test_stale_version_raises_version_conflict(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        with self.assertRaises(VersionConflict):
            self._validate(self._fields(rel, expected_version=99))

    def test_revoked_relationship_status_checked_before_version(self):
        # CHANGE-Reihenfolge: Status ACTIVE vor expected_version.
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        self._revoke(rel)
        revoked = self.rsm.get_relationship(rel["relationship_id"])
        # Korrekte Version: Status-Fehler.
        with self.assertRaises(ValidationError):
            self._validate(self._fields(revoked))
        # Veraltete Version: Status hat trotzdem Vorrang → ValidationError,
        # nicht VersionConflict.
        with self.assertRaises(ValidationError):
            self._validate(self._fields(revoked, expected_version=99))

    def test_active_relationship_version_checked(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        with self.assertRaises(VersionConflict):
            self._validate(self._fields(rel, expected_version=rel["relationship_version"] + 1))

    def test_duplicate_target_identity_rejected(self):
        source, target = self._item("s"), self._item("t")
        self._make_rel("rel-1", source, target, "DEPENDS_ON")
        other = self._make_rel("rel-2", source, target, "REQUIRES")
        # DEPENDS_ON → REQUIRES würde die Identität von rel-2 duplizieren.
        with self.assertRaises(DuplicateRelationship):
            self._validate(
                self._fields(other, relation_type="DEPENDS_ON")
            )

    def test_change_to_same_type_is_not_duplicate(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target, "DEPENDS_ON")
        result = self._validate(self._fields(rel, relation_type="DEPENDS_ON"))
        self.assertEqual(result["relation_type"], "DEPENDS_ON")

    def test_missing_required_field_rejected(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        for missing in (
            "relationship_id", "expected_version", "relation_type", "reason", "actor",
        ):
            fields = self._fields(rel)
            del fields[missing]
            with self.subTest(missing=missing), self.assertRaises(ValidationError):
                self._validate(fields)

    def test_unknown_field_and_non_string_names_rejected(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        with self.assertRaises(ValidationError):
            self._validate(self._fields(rel, status="REVOKED"))
        fields = self._fields(rel)
        fields[123] = "y"
        with self.assertRaises(ValidationError):
            self._validate(fields)

    def test_invalid_relation_type_reason_actor_rejected(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        for overrides in (
            {"relation_type": "WISH"},
            {"relation_type": 42},
            {"reason": ""},
            {"reason": "x" * 2001},
            {"actor": ""},
            {"actor": "a" * 129},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                self._validate(self._fields(rel, **overrides))

    def test_error_ordering_matches_core(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        self._revoke(rel, key="rev-ord")
        revoked = self.rsm.get_relationship(rel["relationship_id"])

        cases = [
            # Feldfehler vor Auflösung.
            ({"relationship_id": "missing", "expected_version": 1,
              "relation_type": "MAYBE", "reason": "", "actor": "a"}, "ValidationError"),
            # Auflösung vor Status/Version.
            ({"relationship_id": "missing", "expected_version": 1,
              "relation_type": "REQUIRES", "reason": "r", "actor": "a"}, "RelationshipNotFound"),
            # Revoked + stale Version → Status-Fehler hat Vorrang.
            ({"relationship_id": revoked["relationship_id"],
              "expected_version": 99, "relation_type": "REQUIRES",
              "reason": "r", "actor": "a"}, "ValidationError"),
        ]
        for index, (fields, expected) in enumerate(cases):
            with self.subTest(fields=fields):
                try:
                    self._validate(fields)
                    got = "OK"
                except Exception as exc:  # noqa: BLE001
                    got = type(exc).__name__
                self.assertEqual(got, expected)
                try:
                    self._change(fields, key=f"ord-c-{index}")
                    core_got = "OK"
                except Exception as exc:  # noqa: BLE001
                    core_got = type(exc).__name__
                self.assertEqual(core_got, expected)

    def test_validation_is_read_only(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        idem_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]

        self._validate(self._fields(rel))

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(snapshot, self._snapshot())
        idem_after = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        self.assertEqual(idem_after, idem_before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_failed_validation_leaves_no_trace(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        events_before = len(self.rsm.get_events(task_id=self.task_id))
        with self.assertRaises(VersionConflict):
            self._validate(self._fields(rel, expected_version=99))
        self.assertEqual(len(self.rsm.get_events(task_id=self.task_id)), events_before)
        self.assertEqual(
            self.rsm.get_relationship(rel["relationship_id"])["relation_type"],
            "DEPENDS_ON",
        )
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_repeated_validation_is_deterministic(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        fields = self._fields(rel, reason="  x  ")
        snapshot = self._snapshot()
        first = self.rsm.validate_change(
            task_id=self.task_id, operation="CHANGE_RELATIONSHIP",
            fields=fields, snapshot=snapshot,
        )
        second = self.rsm.validate_change(
            task_id=self.task_id, operation="CHANGE_RELATIONSHIP",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(first, second)

    def test_success_parity_validate_then_change_relationship(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        fields = self._fields(rel, relation_type="requires", reason="  why  ")
        snapshot = self._snapshot()
        result = self._validate(fields)
        self.assertEqual(snapshot, self._snapshot())

        changed = self._change(result, key="apply-chg")
        self.assertEqual(changed["relation_type"], "REQUIRES")
        self.assertEqual(changed["relationship_version"], 2)
        stored = self.rsm.get_relationship(rel["relationship_id"])
        self.assertEqual(stored["relation_type"], "REQUIRES")
        self.assertEqual(stored["relationship_version"], 2)
        events = [
            e for e in self.rsm.get_events(task_id=self.task_id)
            if e["event_type"] == "RELATIONSHIP_CHANGED"
        ]
        self.assertEqual(len(events), 1)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)


class ValidateChangeRevokeRelationshipTests(ValidateChangeBase):
    def _make_rel(self, key: str, source, target, relation_type: str = "DEPENDS_ON"):
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type=relation_type,
            reason="initial",
            actor="agent-1",
        )

    def _fields(self, rel: dict, **overrides) -> dict:
        fields = {
            "relationship_id": rel["relationship_id"],
            "expected_version": rel["relationship_version"],
            "reason": "no longer valid",
            "actor": "agent-2",
        }
        fields.update(overrides)
        return fields

    def _validate(self, fields: dict):
        return self.rsm.validate_change(
            task_id=self.task_id,
            operation="REVOKE_RELATIONSHIP",
            fields=fields,
            snapshot=self._snapshot(),
        )

    def _revoke(self, fields: dict, key: str = "k"):
        return self.rsm.revoke_relationship(
            idempotency_key=key,
            relationship_id=fields["relationship_id"],
            expected_version=fields["expected_version"],
            reason=fields["reason"],
            actor=fields["actor"],
        )

    def test_valid_revoke_returns_normalized_fields(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        result = self._validate(self._fields(rel, reason="  padded  "))
        self.assertEqual(
            result,
            {
                "relationship_id": rel["relationship_id"],
                "expected_version": 1,
                "reason": "padded",
                "actor": "agent-2",
            },
        )

    def test_missing_relationship_raises_not_found(self):
        with self.assertRaises(RelationshipNotFound):
            self._validate({
                "relationship_id": "missing",
                "expected_version": 1,
                "reason": "r",
                "actor": "a",
            })

    def test_foreign_task_relationship_is_not_found(self):
        fs = self._item("fs", task_id=self.other_task_id)
        ft = self._item("ft", task_id=self.other_task_id)
        foreign = self.rsm.create_relationship(
            idempotency_key="rel-f",
            source_item_id=fs["item_id"],
            target_item_id=ft["item_id"],
            relation_type="DEPENDS_ON",
            reason="r",
            actor="a",
        )
        with self.assertRaises(RelationshipNotFound):
            self._validate(self._fields(foreign))

    def test_revoked_relationship_version_checked_before_status(self):
        # REVOKE-Reihenfolge: expected_version vor Status ACTIVE.
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        self._revoke(self._fields(rel), key="rev-1")
        revoked = self.rsm.get_relationship(rel["relationship_id"])
        # Korrekte Version (2): Status-Fehler → ValidationError.
        with self.assertRaises(ValidationError):
            self._validate(self._fields(revoked))
        # Veraltete Version (1): VersionConflict hat Vorrang vor Status.
        with self.assertRaises(VersionConflict):
            self._validate(self._fields(revoked, expected_version=1))

    def test_active_relationship_stale_version(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        with self.assertRaises(VersionConflict):
            self._validate(self._fields(rel, expected_version=99))

    def test_missing_required_field_rejected(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        for missing in ("relationship_id", "expected_version", "reason", "actor"):
            fields = self._fields(rel)
            del fields[missing]
            with self.subTest(missing=missing), self.assertRaises(ValidationError):
                self._validate(fields)

    def test_unknown_field_and_non_string_names_rejected(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        with self.assertRaises(ValidationError):
            self._validate(self._fields(rel, relation_type="REQUIRES"))
        fields = self._fields(rel)
        fields[123] = "y"
        with self.assertRaises(ValidationError):
            self._validate(fields)

    def test_reason_and_actor_validation(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        for overrides in (
            {"reason": ""},
            {"reason": "x" * 2001},
            {"reason": 42},
            {"actor": ""},
            {"actor": "a" * 129},
            {"actor": None},
        ):
            with self.subTest(overrides=overrides), self.assertRaises(ValidationError):
                self._validate(self._fields(rel, **overrides))

    def test_error_ordering_matches_core(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        self._revoke(self._fields(rel), key="rev-ord")
        revoked = self.rsm.get_relationship(rel["relationship_id"])

        cases = [
            # Feldfehler vor Auflösung.
            ({"relationship_id": "missing", "expected_version": 1,
              "reason": "", "actor": "a"}, "ValidationError"),
            ({"relationship_id": "missing", "expected_version": 1,
              "reason": "r", "actor": ""}, "ValidationError"),
            # Auflösung vor Version/Status.
            ({"relationship_id": "missing", "expected_version": 1,
              "reason": "r", "actor": "a"}, "RelationshipNotFound"),
            # Revoked + stale Version → VersionConflict hat Vorrang.
            ({"relationship_id": revoked["relationship_id"],
              "expected_version": 1, "reason": "r", "actor": "a"}, "VersionConflict"),
            # Revoked + korrekte Version → Status-Fehler.
            ({"relationship_id": revoked["relationship_id"],
              "expected_version": revoked["relationship_version"],
              "reason": "r", "actor": "a"}, "ValidationError"),
        ]
        for index, (fields, expected) in enumerate(cases):
            with self.subTest(fields=fields):
                try:
                    self._validate(fields)
                    got = "OK"
                except Exception as exc:  # noqa: BLE001
                    got = type(exc).__name__
                self.assertEqual(got, expected)
                try:
                    self._revoke(fields, key=f"ord-r-{index}")
                    core_got = "OK"
                except Exception as exc:  # noqa: BLE001
                    core_got = type(exc).__name__
                self.assertEqual(core_got, expected)

    def test_validation_is_read_only(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        snapshot = self._snapshot()
        events_before = self.rsm.get_events(task_id=self.task_id)
        idem_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]

        self._validate(self._fields(rel))

        self.assertEqual(self.rsm.get_events(task_id=self.task_id), events_before)
        self.assertEqual(snapshot, self._snapshot())
        idem_after = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        self.assertEqual(idem_after, idem_before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_failed_validation_leaves_no_trace(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        events_before = len(self.rsm.get_events(task_id=self.task_id))
        with self.assertRaises(VersionConflict):
            self._validate(self._fields(rel, expected_version=99))
        self.assertEqual(len(self.rsm.get_events(task_id=self.task_id)), events_before)
        self.assertEqual(
            self.rsm.get_relationship(rel["relationship_id"])["status"], "ACTIVE"
        )
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_repeated_validation_is_deterministic(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        fields = self._fields(rel, reason="  x  ")
        snapshot = self._snapshot()
        first = self.rsm.validate_change(
            task_id=self.task_id, operation="REVOKE_RELATIONSHIP",
            fields=fields, snapshot=snapshot,
        )
        second = self.rsm.validate_change(
            task_id=self.task_id, operation="REVOKE_RELATIONSHIP",
            fields=fields, snapshot=snapshot,
        )
        self.assertEqual(first, second)

    def test_success_parity_validate_then_revoke_relationship(self):
        source, target = self._item("s"), self._item("t")
        rel = self._make_rel("rel-1", source, target)
        fields = self._fields(rel, reason="  obsolete now  ")
        snapshot = self._snapshot()
        result = self._validate(fields)
        self.assertEqual(snapshot, self._snapshot())

        revoked = self._revoke(result, key="apply-rev")
        self.assertEqual(revoked["status"], "REVOKED")
        self.assertEqual(revoked["relationship_version"], 2)
        stored = self.rsm.get_relationship(rel["relationship_id"])
        self.assertEqual(stored["status"], "REVOKED")
        self.assertEqual(stored["revoked_reason"], "obsolete now")
        events = [
            e for e in self.rsm.get_events(task_id=self.task_id)
            if e["event_type"] == "RELATIONSHIP_REVOKED"
        ]
        self.assertEqual(len(events), 1)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)


class SharedValidationHelperTests(ValidateChangeBase):
    """A-1: zustandsunabhängige Regeln laufen in Schreib- und
    Validierungspfad über denselben Helper (§3.3)."""

    # -- direkter Helper-Vertrag -----------------------------------------

    def test_item_type_helper_normalizes_and_rejects(self):
        self.assertEqual(ReasoningStateManager._item_type("FACT"), "FACT")
        self.assertEqual(ReasoningStateManager._item_type("hypothesis".upper()), "HYPOTHESIS")
        for bad in ("NOPE", "", 1, None, 1.5):
            with self.assertRaises(ValidationError) as ctx:
                ReasoningStateManager._item_type(bad)
            self.assertIn("invalid item_type", str(ctx.exception))

    def test_evidence_relation_helper_normalizes_and_rejects(self):
        self.assertEqual(ReasoningStateManager._evidence_relation("supports"), "SUPPORTS")
        self.assertEqual(ReasoningStateManager._evidence_relation("CONTEXT"), "CONTEXT")
        for bad in ("bogus", "", 1, None):
            with self.assertRaises(ValidationError) as ctx:
                ReasoningStateManager._evidence_relation(bad)
            self.assertIn("invalid relation", str(ctx.exception))
        # Unhashable Werte werfen TypeError — Schreibpfad-Semantik bleibt.
        with self.assertRaises(TypeError):
            ReasoningStateManager._evidence_relation(["SUPPORTS"])

    def test_evidence_locator_helper_type_rule(self):
        self.assertIsNone(ReasoningStateManager._evidence_locator(None))
        self.assertEqual(ReasoningStateManager._evidence_locator("urn:x"), "urn:x")
        for bad in (1, 1.5, True, [], {}):
            with self.assertRaises(ValidationError) as ctx:
                ReasoningStateManager._evidence_locator(bad)
            self.assertEqual(
                str(ctx.exception), "locator must be a string or None"
            )

    # -- beide Pfade nutzen denselben Helper ------------------------------

    def test_both_paths_share_item_type_rule(self):
        fields = {
            "task_id": self.task_id,
            "item_type": "HYPOTHESIS",
            "content": "shared rule",
        }
        with patch.object(
            ReasoningStateManager,
            "_item_type",
            wraps=ReasoningStateManager._item_type,
        ) as spy:
            self.rsm.add_item(
                idempotency_key="w-item",
                task_id=self.task_id,
                item_type="DECISION",
                content="write path",
            )
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields=fields,
                snapshot=self._snapshot(),
            )
        self.assertEqual(spy.call_count, 2)

    def test_both_paths_share_locator_rule(self):
        fields = {
            "task_id": self.task_id,
            "kind": "doc",
            "content": "shared locator",
            "locator": "urn:shared",
        }
        with patch.object(
            ReasoningStateManager,
            "_evidence_locator",
            wraps=ReasoningStateManager._evidence_locator,
        ) as spy:
            self.rsm.add_evidence(
                idempotency_key="w-ev",
                task_id=self.task_id,
                kind="doc",
                content="write path",
                locator="urn:write",
            )
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_EVIDENCE",
                fields=fields,
                snapshot=self._snapshot(),
            )
        self.assertEqual(spy.call_count, 2)

    def test_both_paths_share_relation_rule(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        fields = {
            "item_id": item["item_id"],
            "evidence_id": ev["evidence_id"],
            "relation": "supports",
        }
        with patch.object(
            ReasoningStateManager,
            "_evidence_relation",
            wraps=ReasoningStateManager._evidence_relation,
        ) as spy:
            self.rsm.link_evidence(
                idempotency_key="w-link",
                item_id=item["item_id"],
                evidence_id=ev["evidence_id"],
                relation="contradicts",
            )
            result = self.rsm.validate_change(
                task_id=self.task_id,
                operation="LINK_EVIDENCE",
                fields=fields,
                snapshot=self._snapshot(),
            )
        self.assertEqual(spy.call_count, 2)
        self.assertEqual(result["relation"], "SUPPORTS")

    # -- Verhaltensparität und Fehlerreihenfolge ---------------------------

    def test_relation_normalization_parity(self):
        item = self._item("i1")
        ev = self._evidence("e1")
        link = self.rsm.link_evidence(
            idempotency_key="w-norm",
            item_id=item["item_id"],
            evidence_id=ev["evidence_id"],
            relation="supports",
        )
        self.assertEqual(link["relation"], "SUPPORTS")
        ev2 = self._evidence("e2")
        result = self.rsm.validate_change(
            task_id=self.task_id,
            operation="LINK_EVIDENCE",
            fields={
                "item_id": item["item_id"],
                "evidence_id": ev2["evidence_id"],
                "relation": "supports",
            },
            snapshot=self._snapshot(),
        )
        self.assertEqual(result["relation"], "SUPPORTS")

    def test_invalid_relation_error_parity_and_ordering(self):
        # Relation-Fehler schlägt in beiden Pfaden vor jeder Existenzprüfung.
        with self.assertRaises(ValidationError) as write_ctx:
            self.rsm.link_evidence(
                idempotency_key="w-bad",
                item_id="missing-item",
                evidence_id="missing-ev",
                relation="bogus",
            )
        with self.assertRaises(ValidationError) as validate_ctx:
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="LINK_EVIDENCE",
                fields={
                    "item_id": "missing-item",
                    "evidence_id": "missing-ev",
                    "relation": "bogus",
                },
                snapshot=self._snapshot(),
            )
        self.assertEqual(
            str(write_ctx.exception), str(validate_ctx.exception)
        )

    def test_locator_error_parity(self):
        with self.assertRaises(ValidationError) as write_ctx:
            self.rsm.add_evidence(
                idempotency_key="w-loc",
                task_id=self.task_id,
                kind="doc",
                content="c",
                locator=123,
            )
        with self.assertRaises(ValidationError) as validate_ctx:
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_EVIDENCE",
                fields={
                    "task_id": self.task_id,
                    "kind": "doc",
                    "content": "c",
                    "locator": 123,
                },
                snapshot=self._snapshot(),
            )
        self.assertEqual(
            str(write_ctx.exception), str(validate_ctx.exception)
        )

    def test_item_type_error_parity(self):
        with self.assertRaises(ValidationError) as write_ctx:
            self.rsm.add_item(
                idempotency_key="w-type",
                task_id=self.task_id,
                item_type="NOPE",
                content="c",
            )
        with self.assertRaises(ValidationError) as validate_ctx:
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="ADD_ITEM",
                fields={
                    "task_id": self.task_id,
                    "item_type": "NOPE",
                    "content": "c",
                },
                snapshot=self._snapshot(),
            )
        self.assertEqual(
            str(write_ctx.exception), str(validate_ctx.exception)
        )

    def test_unhashable_relation_semantics_unchanged(self):
        # Schreibpfad: roher TypeError (unverändert).
        with self.assertRaises(TypeError):
            self.rsm.link_evidence(
                idempotency_key="w-unhash",
                item_id="x",
                evidence_id="y",
                relation=["SUPPORTS"],
            )
        # Validierungspfad: dokumentierte O-5-Ablidung als ValidationError.
        with self.assertRaises(ValidationError):
            self.rsm.validate_change(
                task_id=self.task_id,
                operation="LINK_EVIDENCE",
                fields={
                    "item_id": "x",
                    "evidence_id": "y",
                    "relation": ["SUPPORTS"],
                },
                snapshot=self._snapshot(),
            )

    def test_shared_helpers_have_no_side_effects(self):
        snapshot_before = self._snapshot()
        events_before = len(self.rsm.get_events(task_id=self.task_id))
        ReasoningStateManager._item_type("FACT")
        ReasoningStateManager._evidence_relation("SUPPORTS")
        ReasoningStateManager._evidence_locator("urn:x")
        self.assertEqual(self._snapshot(), snapshot_before)
        self.assertEqual(
            len(self.rsm.get_events(task_id=self.task_id)), events_before
        )


if __name__ == "__main__":
    unittest.main()
