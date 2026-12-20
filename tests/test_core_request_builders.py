"""Golden characterization of the core request identity (Implementierungsschritt 1).

Alle Erwartungs-Dictionaries sindliteral vor dem Refactoring aus dem
tatsächlichen Verhalten der acht Mutationsmethoden abgeleitet und gegen die
daraufhin in ``idempotency_records.request_hash`` persistierten Hashes
verifiziert (siehe Plan §5.1). Für ``create_task`` sind zusätzlich die
rohen SHA-256-Hashliterale hart kodiert (ID-freies Dictionary).

Keine semantische Bereinigung: Die Builder müssen diese Identitäten
byte-identisch reproduzieren — einschließlich aller dokumentierten
Normalisierungsunterschiede (unstripped ``reason``/``target_status`` bei
``apply_transition``, nicht-kanonisierte Endpunkte bei
``create_relationship``, Strip-Semantik von ``_relationship_text`` vs.
``_text``, ``upper()``-Semantik der Enums, ``created_by``-Default ``None``,
``tuple(evidence_refs)``).
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.canonical import request_hash
from rsm.errors import ValidationError
from rsm.models import ItemType


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


def _stored_request_hash(store: SQLiteStore, operation: str, key: str) -> str:
    row = store.connection.execute(
        "SELECT request_hash FROM idempotency_records WHERE operation = ? AND idempotency_key = ?",
        (operation, key),
    ).fetchone()
    assert row is not None, f"no idempotency record for {operation}/{key}"
    return row["request_hash"]


class CoreRequestBuilderGoldenTests(unittest.TestCase):
    """Builder-Output == literales Ist-Dictionary; Hash == gespeicherter Hash."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.store = SQLiteStore(":memory:")
        cls.rsm = ReasoningStateManager(cls.store, FixedClock())
        cls.task = cls.rsm.create_task(idempotency_key="gold-task", title="Test task")
        cls.T = cls.task["task_id"]
        cls.ev1 = cls.rsm.add_evidence(
            idempotency_key="gold-ev1", task_id=cls.T, kind="TEST_RESULT",
            content="observed", provenance={"source": "test"}, metadata={"x": 1},
        )
        cls.E1 = cls.ev1["evidence_id"]
        cls.ev2 = cls.rsm.add_evidence(
            idempotency_key="gold-ev2", task_id=cls.T, kind="obs",
            content="café ✓", locator=" https://x ", metadata=None,
        )
        cls.E2 = cls.ev2["evidence_id"]
        cls.i1 = cls.rsm.add_item(
            idempotency_key="gold-i1", task_id=cls.T, item_type="HYPOTHESIS",
            content="claim", metadata={"b": 1, "a": [1, 2]},
        )
        cls.I1 = cls.i1["item_id"]
        cls.i2 = cls.rsm.add_item(
            idempotency_key="gold-i2", task_id=cls.T, item_type="FACT",
            content="  padded  ", metadata=None,
        )
        cls.I2 = cls.i2["item_id"]
        cls.i3 = cls.rsm.add_item(
            idempotency_key="gold-i3", task_id=cls.T, item_type="DECISION",
            content="d", metadata={},
        )
        cls.I3 = cls.i3["item_id"]
        cls.i4 = cls.rsm.add_item(
            idempotency_key="gold-i4", task_id=cls.T, item_type="OPEN",
            content="o", metadata=None,
        )
        cls.I4 = cls.i4["item_id"]
        # I1: v1 -> UNDER_REVIEW, v2 -> CONFIRMED (mit Evidence-Ref)
        cls.rsm.apply_transition(
            idempotency_key="gold-tr1", item_id=cls.I1, expected_version=1,
            target_status="UNDER_REVIEW", reason="inspect",
        )
        cls.rsm.apply_transition(
            idempotency_key="gold-tr2", item_id=cls.I1, expected_version=2,
            target_status="CONFIRMED", reason="  padded  ", evidence_refs=[cls.E1],
        )
        # I2: v1 -> UNDER_REVIEW (Unicode-Reason)
        cls.rsm.apply_transition(
            idempotency_key="gold-tr3", item_id=cls.I2, expected_version=1,
            target_status="UNDER_REVIEW", reason="grüße ✓",
        )
        # Links
        cls.rsm.link_evidence(
            idempotency_key="gold-l1", item_id=cls.I1, evidence_id=cls.E1,
            relation="supports",
        )
        cls.rsm.link_evidence(
            idempotency_key="gold-l2", item_id=cls.I2, evidence_id=cls.E2,
            relation="context", created_by="agent-1",
        )
        # Relationships: rel1 DEPENDS_ON I3->I4 (wird geaendert), rel2 RELATES_TO I4->I3 (wird revoked)
        cls.rel1 = cls.rsm.create_relationship(
            idempotency_key="gold-r1", source_item_id=cls.I3, target_item_id=cls.I4,
            relation_type="depends_on", reason="  why  ", actor="  ag  ",
        )
        cls.R1 = cls.rel1["relationship_id"]
        cls.rel2 = cls.rsm.create_relationship(
            idempotency_key="gold-r2", source_item_id=cls.I4, target_item_id=cls.I3,
            relation_type="RELATES_TO", reason="rel", actor="ag",
        )
        cls.R2 = cls.rel2["relationship_id"]
        cls.rsm.change_relationship(
            idempotency_key="gold-c1", relationship_id=cls.R1, expected_version=1,
            relation_type="requires", reason="  new  ", actor="  ag2  ",
        )
        cls.rsm.revoke_relationship(
            idempotency_key="gold-v1", relationship_id=cls.R2, expected_version=1,
            reason="done", actor="ag",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    # -- create_task ---------------------------------------------------------

    def test_create_task_basic(self):
        request = ReasoningStateManager._core_request_create_task(title="Test task")
        self.assertEqual(request, {"title": "Test task"})
        # Hartkodiertes Golden-Literal (ID-frei, aus Ist-Code verifiziert).
        self.assertEqual(
            request_hash(request),
            "b49e4fb597ba98315dff38848ca34bb4a2c1853afbc5dcecfbc03aa7f861bb95",
        )

    def test_create_task_unstripped_title(self):
        request = ReasoningStateManager._core_request_create_task(title="  spaced title  ")
        self.assertEqual(request, {"title": "  spaced title  "})
        self.assertEqual(
            request_hash(request),
            "7ad9eaebd262ccbaf1cd518198d7e491e624c87d1385f766bd181f667813b87a",
        )

    def test_create_task_unicode(self):
        request = ReasoningStateManager._core_request_create_task(title="Grüße ✓")
        self.assertEqual(request, {"title": "Grüße ✓"})
        self.assertEqual(
            request_hash(request),
            "cadfabb9853088c3999418a3494fabb56d1715825385e2c8c54efcdeee8d5b85",
        )

    # -- add_item ------------------------------------------------------------

    def test_add_item_full(self):
        request = ReasoningStateManager._core_request_add_item(
            task_id=self.T, item_type="HYPOTHESIS", content="claim",
            metadata={"b": 1, "a": [1, 2]},
        )
        self.assertEqual(request, {
            "task_id": self.T, "item_type": "HYPOTHESIS", "content": "claim",
            "metadata": {"b": 1, "a": [1, 2]},
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "add_item", "gold-i1"),
        )

    def test_add_item_defaults_and_unstripped_content(self):
        request = ReasoningStateManager._core_request_add_item(
            task_id=self.T, item_type="FACT", content="  padded  ", metadata=None,
        )
        self.assertEqual(request, {
            "task_id": self.T, "item_type": "FACT", "content": "  padded  ",
            "metadata": {},
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "add_item", "gold-i2"),
        )

    def test_add_item_explicit_empty_metadata_equals_none(self):
        explicit = ReasoningStateManager._core_request_add_item(
            task_id=self.T, item_type="DECISION", content="d", metadata={},
        )
        defaulted = ReasoningStateManager._core_request_add_item(
            task_id=self.T, item_type="DECISION", content="d", metadata=None,
        )
        self.assertEqual(explicit, defaulted)
        self.assertEqual(request_hash(explicit), request_hash(defaulted))

    def test_add_item_enum_member_accepted(self):
        request = ReasoningStateManager._core_request_add_item(
            task_id=self.T, item_type=ItemType.FACT, content="c", metadata=None,
        )
        self.assertEqual(request["item_type"], "FACT")

    # -- apply_transition ----------------------------------------------------

    def test_apply_transition_basic_refs_become_tuple(self):
        request = ReasoningStateManager._core_request_apply_transition(
            item_id=self.I2, expected_version=1, target_status="UNDER_REVIEW",
            reason="grüße ✓",
        )
        self.assertEqual(request, {
            "item_id": self.I2, "expected_version": 1,
            "target_status": "UNDER_REVIEW", "reason": "grüße ✓",
            "evidence_refs": (),
        })
        self.assertIsInstance(request["evidence_refs"], tuple)
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "apply_transition", "gold-tr3"),
        )

    def test_apply_transition_unstripped_reason_and_refs(self):
        """Hash-Falle: reason und target_status gehen UNGEstrippt in den Hash."""
        request = ReasoningStateManager._core_request_apply_transition(
            item_id=self.I1, expected_version=2, target_status="CONFIRMED",
            reason="  padded  ", evidence_refs=[self.E1],
        )
        self.assertEqual(request["reason"], "  padded  ")
        self.assertEqual(request["target_status"], "CONFIRMED")
        self.assertEqual(request["evidence_refs"], (self.E1,))
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "apply_transition", "gold-tr2"),
        )

    def test_apply_transition_refs_list_and_tuple_equal(self):
        as_list = ReasoningStateManager._core_request_apply_transition(
            item_id=self.I1, expected_version=1, target_status="UNDER_REVIEW",
            reason="r", evidence_refs=[self.E1],
        )
        as_tuple = ReasoningStateManager._core_request_apply_transition(
            item_id=self.I1, expected_version=1, target_status="UNDER_REVIEW",
            reason="r", evidence_refs=(self.E1,),
        )
        self.assertEqual(as_list, as_tuple)
        self.assertEqual(request_hash(as_list), request_hash(as_tuple))

    def test_apply_transition_string_refs_become_char_tuple(self):
        """Charakterisierung: tuple("ab") -> ('a','b') — Ist-Verhalten, kein Cleanup."""
        request = ReasoningStateManager._core_request_apply_transition(
            item_id=self.I1, expected_version=1, target_status="UNDER_REVIEW",
            reason="r", evidence_refs="ab",
        )
        self.assertEqual(request["evidence_refs"], ("a", "b"))

    # -- add_evidence --------------------------------------------------------

    def test_add_evidence_full(self):
        request = ReasoningStateManager._core_request_add_evidence(
            task_id=self.T, kind="TEST_RESULT", content="observed",
            locator=None, provenance={"source": "test"}, metadata={"x": 1},
        )
        self.assertEqual(request, {
            "task_id": self.T, "kind": "TEST_RESULT", "content": "observed",
            "locator": None, "provenance": {"source": "test"}, "metadata": {"x": 1},
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "add_evidence", "gold-ev1"),
        )

    def test_add_evidence_defaults_unstripped_locator(self):
        request = ReasoningStateManager._core_request_add_evidence(
            task_id=self.T, kind="obs", content="café ✓",
            locator=" https://x ", metadata=None,
        )
        self.assertEqual(request, {
            "task_id": self.T, "kind": "obs", "content": "café ✓",
            "locator": " https://x ", "provenance": {}, "metadata": {},
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "add_evidence", "gold-ev2"),
        )

    # -- link_evidence -------------------------------------------------------

    def test_link_evidence_lowercase_relation_and_default_created_by(self):
        request = ReasoningStateManager._core_request_link_evidence(
            item_id=self.I1, evidence_id=self.E1, relation="supports",
        )
        self.assertEqual(request, {
            "item_id": self.I1, "evidence_id": self.E1,
            "relation": "SUPPORTS", "created_by": None,
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "link_evidence", "gold-l1"),
        )

    def test_link_evidence_explicit_created_by(self):
        request = ReasoningStateManager._core_request_link_evidence(
            item_id=self.I2, evidence_id=self.E2, relation="context",
            created_by="agent-1",
        )
        self.assertEqual(request, {
            "item_id": self.I2, "evidence_id": self.E2,
            "relation": "CONTEXT", "created_by": "agent-1",
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "link_evidence", "gold-l2"),
        )

    # -- create_relationship -------------------------------------------------

    def test_create_relationship_stripped_fields_lower_type(self):
        request = ReasoningStateManager._core_request_create_relationship(
            source_item_id=self.I3, target_item_id=self.I4,
            relation_type="depends_on", reason="  why  ", actor="  ag  ",
        )
        self.assertEqual(request, {
            "source_item_id": self.I3, "target_item_id": self.I4,
            "relation_type": "DEPENDS_ON", "reason": "why", "actor": "ag",
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "create_relationship", "gold-r1"),
        )

    def test_create_relationship_endpoints_not_canonicalized_in_request(self):
        """Hash-Falle: Endpunkte gehen UNKanonisiert in den Request."""
        request = ReasoningStateManager._core_request_create_relationship(
            source_item_id=self.I4, target_item_id=self.I3,
            relation_type="RELATES_TO", reason="rel", actor="ag",
        )
        self.assertEqual(request["source_item_id"], self.I4)
        self.assertEqual(request["target_item_id"], self.I3)
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "create_relationship", "gold-r2"),
        )
        # Umgekehrte Reihenfolge -> anderer Hash (keine Kanonisierung im Request).
        reversed_request = ReasoningStateManager._core_request_create_relationship(
            source_item_id=self.I3, target_item_id=self.I4,
            relation_type="RELATES_TO", reason="rel", actor="ag",
        )
        self.assertNotEqual(request_hash(request), request_hash(reversed_request))

    # -- change_relationship -------------------------------------------------

    def test_change_relationship_stripped_fields(self):
        request = ReasoningStateManager._core_request_change_relationship(
            relationship_id=self.R1, expected_version=1,
            relation_type="requires", reason="  new  ", actor="  ag2  ",
        )
        self.assertEqual(request, {
            "relationship_id": self.R1, "expected_version": 1,
            "relation_type": "REQUIRES", "reason": "new", "actor": "ag2",
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "change_relationship", "gold-c1"),
        )

    # -- revoke_relationship -------------------------------------------------

    def test_revoke_relationship_basic(self):
        request = ReasoningStateManager._core_request_revoke_relationship(
            relationship_id=self.R2, expected_version=1, reason="done", actor="ag",
        )
        self.assertEqual(request, {
            "relationship_id": self.R2, "expected_version": 1,
            "reason": "done", "actor": "ag",
        })
        self.assertEqual(
            request_hash(request),
            _stored_request_hash(self.store, "revoke_relationship", "gold-v1"),
        )

    # -- dispatcher ----------------------------------------------------------

    def test_core_request_dispatcher_covers_all_operations(self):
        cases = {
            "create_task": ({"title": "t"}, {"title": "t"}),
            "add_item": (
                {"task_id": self.T, "item_type": "FACT", "content": "c"},
                {"task_id": self.T, "item_type": "FACT", "content": "c", "metadata": {}},
            ),
            "apply_transition": (
                {"item_id": self.I1, "expected_version": 1,
                 "target_status": "UNDER_REVIEW", "reason": "r"},
                {"item_id": self.I1, "expected_version": 1,
                 "target_status": "UNDER_REVIEW", "reason": "r", "evidence_refs": ()},
            ),
            "add_evidence": (
                {"task_id": self.T, "kind": "k", "content": "c"},
                {"task_id": self.T, "kind": "k", "content": "c", "locator": None,
                 "provenance": {}, "metadata": {}},
            ),
            "link_evidence": (
                {"item_id": self.I1, "evidence_id": self.E1, "relation": "SUPPORTS"},
                {"item_id": self.I1, "evidence_id": self.E1,
                 "relation": "SUPPORTS", "created_by": None},
            ),
            "create_relationship": (
                {"source_item_id": self.I3, "target_item_id": self.I4,
                 "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a"},
                {"source_item_id": self.I3, "target_item_id": self.I4,
                 "relation_type": "DEPENDS_ON", "reason": "r", "actor": "a"},
            ),
            "change_relationship": (
                {"relationship_id": self.R1, "expected_version": 1,
                 "relation_type": "REQUIRES", "reason": "r", "actor": "a"},
                {"relationship_id": self.R1, "expected_version": 1,
                 "relation_type": "REQUIRES", "reason": "r", "actor": "a"},
            ),
            "revoke_relationship": (
                {"relationship_id": self.R2, "expected_version": 1,
                 "reason": "r", "actor": "a"},
                {"relationship_id": self.R2, "expected_version": 1,
                 "reason": "r", "actor": "a"},
            ),
        }
        for operation, (params, expected) in cases.items():
            with self.subTest(operation=operation):
                request = ReasoningStateManager._core_request(operation, params)
                self.assertEqual(request, expected)


class CoreRequestBuilderInvalidInputTests(unittest.TestCase):
    """Builder wirft dieselben ValidationErrors wie der Ist-Pfad."""

    def assert_validation_error(self, fn, *args, **kwargs):
        with self.assertRaises(ValidationError):
            fn(*args, **kwargs)

    def test_create_task_invalid_title(self):
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_task, title="")
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_task, title=5)

    def test_add_item_invalid_type_and_content(self):
        base = {"task_id": "t", "content": "c", "metadata": None}
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_item, item_type="hypothesis", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_item, item_type=" HYPOTHESIS", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_item, item_type="HYPOTHESIS",
            task_id="t", content="", metadata=None)
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_item, item_type="HYPOTHESIS",
            task_id="t", content=5, metadata=None)
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_item, item_type="HYPOTHESIS",
            task_id="t", content="c", metadata="x")
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_item, item_type="HYPOTHESIS",
            task_id="t", content="c", metadata=[1])

    def test_add_evidence_invalid_locator_and_text(self):
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_evidence,
            task_id="t", kind="k", content="c", locator=123)
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_evidence,
            task_id="t", kind="", content="c")
        self.assert_validation_error(
            ReasoningStateManager._core_request_add_evidence,
            task_id="t", kind="k", content="c", provenance="x")

    def test_link_evidence_invalid_relation(self):
        base = {"item_id": "i", "evidence_id": "e"}
        self.assert_validation_error(
            ReasoningStateManager._core_request_link_evidence,
            relation=" supports ", **base)  # kein Strip -> " SUPPORTS " invalid
        self.assert_validation_error(
            ReasoningStateManager._core_request_link_evidence,
            relation=123, **base)

    def test_link_evidence_created_by_is_unvalidated_passthrough(self):
        """Charakterisierung: created_by geht roh in den Request (kein Check)."""
        sentinel = object()
        request = ReasoningStateManager._core_request_link_evidence(
            item_id="i", evidence_id="e", relation="SUPPORTS", created_by=sentinel,
        )
        self.assertIs(request["created_by"], sentinel)

    def test_relationship_text_limits(self):
        base = {"source_item_id": "a", "target_item_id": "b",
                "relation_type": "DEPENDS_ON"}
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="", actor="a", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="   ", actor="a", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="x" * 2001, actor="a", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="r", actor="y" * 129, **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="r", actor=5, **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="r", actor="a", relation_type="bogus",
            source_item_id="a", target_item_id="b")
        self.assert_validation_error(
            ReasoningStateManager._core_request_create_relationship,
            reason="r", actor="a", relation_type=5,
            source_item_id="a", target_item_id="b")

    def test_change_and_revoke_relationship_text_limits(self):
        base = {"relationship_id": "r", "expected_version": 1}
        self.assert_validation_error(
            ReasoningStateManager._core_request_change_relationship,
            relation_type="REQUIRES", reason="", actor="a", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_revoke_relationship,
            reason="x" * 2001, actor="a", **base)
        self.assert_validation_error(
            ReasoningStateManager._core_request_revoke_relationship,
            reason="r", actor="y" * 129, **base)

    def test_apply_transition_invalid_refs_type(self):
        """evidence_refs=None -> tuple(None) -> TypeError (Ist-Verhalten)."""
        with self.assertRaises(TypeError):
            ReasoningStateManager._core_request_apply_transition(
                item_id="i", expected_version=1, target_status="UNDER_REVIEW",
                reason="r", evidence_refs=None)


if __name__ == "__main__":
    unittest.main()
