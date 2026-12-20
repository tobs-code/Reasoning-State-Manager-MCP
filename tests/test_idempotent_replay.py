"""Tests for the read-only core idempotency replay probe (Schritt 2).

``ReasoningStateManager.idempotent_replay`` prüft, ob für
``(operation, idempotency_key, request_hash)`` bereits ein Idempotenz-
Record existiert, ohne zu mutieren. Der Request wird vom Caller als
fertiges Builder-Output-Dict übergeben — identische Hash-Domäne wie
``_idempotent``/``_save``.
"""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, ReplayRecord, SQLiteStore
from rsm.canonical import canonical_json, request_hash
from rsm.errors import IdempotencyConflict, IntegrityViolation, StorageError, ValidationError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


def _state_snapshot(store: SQLiteStore) -> dict[str, list[tuple]]:
    """Vollständiger lesbarer Zustand für den Read-only-Nachweis."""
    out = {}
    for table in ("tasks", "items", "evidence", "item_evidence",
                  "relationships", "events", "idempotency_records"):
        rows = store.connection.execute(
            f"SELECT * FROM {table} ORDER BY 1, 2, 3"
        ).fetchall()
        out[table] = [tuple(row) for row in rows]
    return out


class IdempotentReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = SQLiteStore(":memory:")
        cls.rsm = ReasoningStateManager(cls.store, FixedClock())
        cls.task = cls.rsm.create_task(idempotency_key="t-task", title="Replay task")
        cls.T = cls.task["task_id"]
        cls.item = cls.rsm.add_item(
            idempotency_key="t-item", task_id=cls.T, item_type="HYPOTHESIS",
            content="claim", metadata=None,
        )
        cls.I1 = cls.item["item_id"]
        cls.item2 = cls.rsm.add_item(
            idempotency_key="t-item2", task_id=cls.T, item_type="FACT",
            content="fact", metadata=None,
        )
        cls.I2 = cls.item2["item_id"]
        cls.ev = cls.rsm.add_evidence(
            idempotency_key="t-ev", task_id=cls.T, kind="K", content="c",
        )
        cls.E1 = cls.ev["evidence_id"]
        cls.tr = cls.rsm.apply_transition(
            idempotency_key="t-tr", item_id=cls.I1, expected_version=1,
            target_status="UNDER_REVIEW", reason="r", evidence_refs=[cls.E1],
        )
        cls.link = cls.rsm.link_evidence(
            idempotency_key="t-link", item_id=cls.I2, evidence_id=cls.E1,
            relation="supports", created_by="agent",
        )
        cls.rel = cls.rsm.create_relationship(
            idempotency_key="t-rel", source_item_id=cls.I1, target_item_id=cls.I2,
            relation_type="DEPENDS_ON", reason="why", actor="ag",
        )
        cls.R1 = cls.rel["relationship_id"]
        cls.rel2 = cls.rsm.create_relationship(
            idempotency_key="t-rel2", source_item_id=cls.I2, target_item_id=cls.I1,
            relation_type="RELATES_TO", reason="rel", actor="ag",
        )
        cls.R2 = cls.rel2["relationship_id"]
        cls.chg = cls.rsm.change_relationship(
            idempotency_key="t-chg", relationship_id=cls.R1, expected_version=1,
            relation_type="REQUIRES", reason="new", actor="ag2",
        )
        cls.rev = cls.rsm.revoke_relationship(
            idempotency_key="t-rev", relationship_id=cls.R2, expected_version=1,
            reason="done", actor="ag",
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def _params(self, operation: str) -> dict:
        """Builder-Params passend zur jeweils committeten Mutation."""
        return {
            "create_task": {"title": "Replay task"},
            "add_item": {"task_id": self.T, "item_type": "HYPOTHESIS",
                         "content": "claim", "metadata": None},
            "apply_transition": {"item_id": self.I1, "expected_version": 1,
                                 "target_status": "UNDER_REVIEW", "reason": "r",
                                 "evidence_refs": [self.E1]},
            "add_evidence": {"task_id": self.T, "kind": "K", "content": "c"},
            "link_evidence": {"item_id": self.I2, "evidence_id": self.E1,
                              "relation": "supports", "created_by": "agent"},
            "create_relationship": {"source_item_id": self.I1,
                                    "target_item_id": self.I2,
                                    "relation_type": "DEPENDS_ON",
                                    "reason": "why", "actor": "ag"},
            "change_relationship": {"relationship_id": self.R1,
                                    "expected_version": 1,
                                    "relation_type": "REQUIRES",
                                    "reason": "new", "actor": "ag2"},
            "revoke_relationship": {"relationship_id": self.R2,
                                    "expected_version": 1,
                                    "reason": "done", "actor": "ag"},
        }[operation]

    def _key(self, operation: str) -> str:
        return {
            "create_task": "t-task", "add_item": "t-item",
            "apply_transition": "t-tr", "add_evidence": "t-ev",
            "link_evidence": "t-link", "create_relationship": "t-rel",
            "change_relationship": "t-chg", "revoke_relationship": "t-rev",
        }[operation]

    def _response(self, operation: str):
        return {
            "create_task": self.task, "add_item": self.item,
            "apply_transition": self.tr, "add_evidence": self.ev,
            "link_evidence": self.link, "create_relationship": self.rel,
            "change_relationship": self.chg, "revoke_relationship": self.rev,
        }[operation]

    # -- positive cases ------------------------------------------------------

    def test_unknown_key_returns_none(self):
        request = ReasoningStateManager._core_request(
            "add_item", self._params("add_item"))
        self.assertIsNone(self.rsm.idempotent_replay(
            operation="add_item", idempotency_key="no-such-key", request=request))

    def test_unknown_operation_returns_none(self):
        self.assertIsNone(self.rsm.idempotent_replay(
            operation="no_such_op", idempotency_key="t-task", request={}))

    def test_replay_returns_record_with_identical_response(self):
        request = ReasoningStateManager._core_request(
            "add_item", self._params("add_item"))
        record = self.rsm.idempotent_replay(
            operation="add_item", idempotency_key="t-item", request=request)
        self.assertIsInstance(record, ReplayRecord)
        self.assertEqual(record.operation, "add_item")
        self.assertEqual(record.key, "t-item")
        self.assertEqual(record.request_hash, request_hash(request))
        self.assertEqual(record.response, self.item)
        # v2-Wrapper (Schritt 3): Sequenz der Mutation, kein None.
        self.assertIsInstance(record.executed_at_sequence, int)

    def test_all_eight_operations_replay(self):
        ops = ["create_task", "add_item", "apply_transition", "add_evidence",
               "link_evidence", "create_relationship", "change_relationship",
               "revoke_relationship"]
        for op in ops:
            with self.subTest(operation=op):
                request = ReasoningStateManager._core_request(op, self._params(op))
                record = self.rsm.idempotent_replay(
                    operation=op, idempotency_key=self._key(op), request=request)
                self.assertIsNotNone(record)
                self.assertEqual(record.response, self._response(op))
                row = self.store.connection.execute(
                    "SELECT request_hash FROM idempotency_records "
                    "WHERE operation = ? AND idempotency_key = ?",
                    (op, self._key(op))).fetchone()
                # Probe-Hash == Hash, den _save für die Mutation persistiert hat.
                self.assertEqual(record.request_hash, row["request_hash"])

    def test_same_key_different_operation_is_separate_identity(self):
        store2 = SQLiteStore(":memory:")
        try:
            rsm2 = ReasoningStateManager(store2, FixedClock())
            rsm2.create_task(idempotency_key="shared", title="A")
            t = rsm2.create_task(idempotency_key="shared-2", title="B")
            rsm2.add_item(idempotency_key="shared", task_id=t["task_id"],
                          item_type="FACT", content="c", metadata=None)
            # gleicher Key, verschiedene Operation -> beide Records existieren
            req_task = ReasoningStateManager._core_request(
                "create_task", {"title": "A"})
            rec_task = rsm2.idempotent_replay(
                operation="create_task", idempotency_key="shared", request=req_task)
            self.assertIsNotNone(rec_task)
            req_item = ReasoningStateManager._core_request(
                "add_item", {"task_id": t["task_id"], "item_type": "FACT",
                             "content": "c", "metadata": None})
            rec_item = rsm2.idempotent_replay(
                operation="add_item", idempotency_key="shared", request=req_item)
            self.assertIsNotNone(rec_item)
        finally:
            store2.close()

    def test_probe_hash_matches_mutation_hash_for_builder_output(self):
        """Hash-Identität: Builder-Output -> _request_hash == gespeicherter Hash."""
        for op in ("create_task", "add_item", "apply_transition", "add_evidence",
                   "link_evidence", "create_relationship", "change_relationship",
                   "revoke_relationship"):
            with self.subTest(operation=op):
                request = ReasoningStateManager._core_request(op, self._params(op))
                stored = self.store.connection.execute(
                    "SELECT request_hash FROM idempotency_records "
                    "WHERE operation = ? AND idempotency_key = ?",
                    (op, self._key(op))).fetchone()["request_hash"]
                self.assertEqual(request_hash(request), stored)

    def test_empty_and_nested_request_dicts(self):
        for i, request in enumerate(({}, {"a": {"b": [1, {"c": None}]}}, {"x": []})):
            with self.subTest(request=request):
                key = f"synthetic-{i}"
                self.store.connection.execute(
                    "INSERT INTO idempotency_records VALUES (?, ?, ?, ?, ?)",
                    ("synthetic_op", key, request_hash(request),
                     canonical_json({"ok": True}), "2026-01-01T00:00:00+00:00"))
                record = self.rsm.idempotent_replay(
                    operation="synthetic_op", idempotency_key=key, request=request)
                self.assertIsNotNone(record)
                self.assertEqual(record.response, {"ok": True})
                self.assertEqual(record.request_hash, request_hash(request))

    # -- conflict cases ------------------------------------------------------

    def test_same_key_different_request_raises_conflict(self):
        request = ReasoningStateManager._core_request(
            "add_item", {"task_id": self.T, "item_type": "FACT",
                         "content": "different", "metadata": None})
        with self.assertRaises(IdempotencyConflict):
            self.rsm.idempotent_replay(
                operation="add_item", idempotency_key="t-item", request=request)

    def test_same_request_hash_via_list_vs_tuple_replays(self):
        """canonical_json listet Tuples wie Listen: gleicher Hash -> Replay."""
        request_list = dict(self._params("apply_transition"))
        request_tuple = dict(self._params("apply_transition"))
        request_tuple["evidence_refs"] = tuple(request_tuple["evidence_refs"])
        rec_list = self.rsm.idempotent_replay(
            operation="apply_transition", idempotency_key="t-tr",
            request=request_list)
        rec_tuple = self.rsm.idempotent_replay(
            operation="apply_transition", idempotency_key="t-tr",
            request=request_tuple)
        self.assertEqual(rec_list.request_hash, rec_tuple.request_hash)
        self.assertEqual(rec_list.response, self.tr)

    def test_same_request_different_key_returns_none(self):
        request = ReasoningStateManager._core_request(
            "add_item", self._params("add_item"))
        self.assertIsNone(self.rsm.idempotent_replay(
            operation="add_item", idempotency_key="unused-key", request=request))

    # -- integrity / error cases ----------------------------------------------

    def test_corrupt_response_json_raises_integrity_violation(self):
        request = {"synthetic": True}
        self.store.connection.execute(
            "INSERT INTO idempotency_records VALUES (?, ?, ?, ?, ?)",
            ("corrupt_op", "corrupt-key", request_hash(request),
             "{broken json", "2026-01-01T00:00:00+00:00"))
        with self.assertRaises(IntegrityViolation):
            self.rsm.idempotent_replay(
                operation="corrupt_op", idempotency_key="corrupt-key",
                request=request)

    def test_storage_error_is_not_swallowed_as_none(self):
        store = SQLiteStore(":memory:")
        rsm = ReasoningStateManager(store, FixedClock())
        rsm.create_task(idempotency_key="k", title="t")
        store.close()
        with self.assertRaises(StorageError):
            rsm.idempotent_replay(
                operation="create_task", idempotency_key="k", request={"title": "t"})

    def test_invalid_arguments_follow_core_validation(self):
        request = {"title": "t"}
        for bad_key in ("", "   ", None, 5):
            with self.subTest(key=bad_key):
                with self.assertRaises(ValidationError):
                    self.rsm.idempotent_replay(
                        operation="create_task", idempotency_key=bad_key,
                        request=request)

    # -- read-only proof ------------------------------------------------------

    def test_probe_is_read_only(self):
        request = ReasoningStateManager._core_request(
            "add_item", self._params("add_item"))
        before = _state_snapshot(self.store)
        for _ in range(3):
            self.rsm.idempotent_replay(
                operation="add_item", idempotency_key="t-item", request=request)
        self.rsm.idempotent_replay(
            operation="add_item", idempotency_key="missing", request=request)
        after = _state_snapshot(self.store)
        self.assertEqual(before, after)

    def test_probe_does_not_change_task_watermark_or_event_count(self):
        before = self.store.connection.execute(
            "SELECT last_event_seq FROM tasks WHERE task_id = ?", (self.T,)
        ).fetchone()["last_event_seq"]
        events_before = self.store.connection.execute(
            "SELECT COUNT(*) AS c FROM events WHERE task_id = ?", (self.T,)
        ).fetchone()["c"]
        request = ReasoningStateManager._core_request(
            "apply_transition", self._params("apply_transition"))
        self.rsm.idempotent_replay(
            operation="apply_transition", idempotency_key="t-tr", request=request)
        after = self.store.connection.execute(
            "SELECT last_event_seq FROM tasks WHERE task_id = ?", (self.T,)
        ).fetchone()["last_event_seq"]
        events_after = self.store.connection.execute(
            "SELECT COUNT(*) AS c FROM events WHERE task_id = ?", (self.T,)
        ).fetchone()["c"]
        self.assertEqual(before, after)
        self.assertEqual(events_before, events_after)


if __name__ == "__main__":
    unittest.main()
