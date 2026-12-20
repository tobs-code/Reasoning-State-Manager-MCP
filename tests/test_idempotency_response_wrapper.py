"""Tests for the versioned idempotency response wrapper (Schritt 3).

Neue Idempotenz-Records speichern ``response_json`` als
``{"format": "rsm-idem-response", "version": 2,
"executed_at_sequence": N, "response": <entity>}``. Der Parser
unterscheidet LEGACY_RESPONSE, VERSION_2_RESPONSE,
UNSUPPORTED_RESPONSE_VERSION und CORRUPT_RESPONSE_RECORD — die latteren
beiden als ``IntegrityViolation``. ``ReplayRecord.executed_at_sequence``
trägt die echte Sequenz der Mutation.
"""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, ReplayRecord, SQLiteStore
from rsm.canonical import canonical_json, request_hash
from rsm.errors import IdempotencyConflict, IntegrityViolation, ValidationError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


def _insert_record(store: SQLiteStore, operation: str, key: str,
                   request: dict, response_json: str) -> None:
    store.connection.execute(
        "INSERT INTO idempotency_records VALUES (?, ?, ?, ?, ?)",
        (operation, key, request_hash(request), response_json,
         "2026-01-01T00:00:00+00:00"))


def _wrapper(entity: dict, seq: int) -> str:
    return canonical_json({
        "format": "rsm-idem-response", "version": 2,
        "executed_at_sequence": seq, "response": entity,
    })


class WrapperStorageTests(unittest.TestCase):
    """Alle acht Mutationen schreiben den v2-Wrapper mit echter Sequenz."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.store = SQLiteStore(":memory:")
        cls.rsm = ReasoningStateManager(cls.store, FixedClock())

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def _stored_wrapper(self, operation: str, key: str) -> dict:
        row = self.store.connection.execute(
            "SELECT response_json FROM idempotency_records "
            "WHERE operation = ? AND idempotency_key = ?",
            (operation, key)).fetchone()
        assert row is not None, f"no record for {operation}/{key}"
        return json.loads(row["response_json"])

    def _task_seq(self, task_id: str) -> int:
        return self.store.connection.execute(
            "SELECT last_event_seq FROM tasks WHERE task_id = ?",
            (task_id,)).fetchone()["last_event_seq"]

    def test_all_operations_store_v2_wrapper_with_real_sequence(self):
        rsm, store = self.rsm, self.store
        task = rsm.create_task(idempotency_key="w-task", title="wrap")
        T = task["task_id"]

        def check(operation: str, key: str, entity: dict, task_id: str):
            wrapper = self._stored_wrapper(operation, key)
            self.assertEqual(wrapper["format"], "rsm-idem-response")
            self.assertEqual(wrapper["version"], 2)
            self.assertIsInstance(wrapper["executed_at_sequence"], int)
            self.assertNotIsInstance(wrapper["executed_at_sequence"], bool)
            self.assertEqual(wrapper["response"], entity)
            # Sequenz = echtes Event der Mutation = Task-Watermark.
            self.assertEqual(wrapper["executed_at_sequence"], self._task_seq(task_id))
            latest = store.connection.execute(
                "SELECT MAX(event_seq) AS s FROM events WHERE task_id = ?",
                (task_id,)).fetchone()["s"]
            self.assertEqual(wrapper["executed_at_sequence"], latest)

        check("create_task", "w-task", task, T)          # seq 1

        item = rsm.add_item(idempotency_key="w-i1", task_id=T,
                            item_type="HYPOTHESIS", content="c", metadata=None)
        check("add_item", "w-i1", item, T)

        ev = rsm.add_evidence(idempotency_key="w-ev", task_id=T,
                              kind="K", content="e")
        check("add_evidence", "w-ev", ev, T)

        tr = rsm.apply_transition(idempotency_key="w-tr", item_id=item["item_id"],
                                  expected_version=1, target_status="UNDER_REVIEW",
                                  reason="r", evidence_refs=[ev["evidence_id"]])
        check("apply_transition", "w-tr", tr, T)

        item2 = rsm.add_item(idempotency_key="w-i2", task_id=T,
                             item_type="FACT", content="f", metadata=None)
        link = rsm.link_evidence(idempotency_key="w-link",
                                 item_id=item2["item_id"],
                                 evidence_id=ev["evidence_id"],
                                 relation="SUPPORTS", created_by="ag")
        check("link_evidence", "w-link", link, T)

        rel = rsm.create_relationship(idempotency_key="w-rel",
                                      source_item_id=item["item_id"],
                                      target_item_id=item2["item_id"],
                                      relation_type="DEPENDS_ON",
                                      reason="why", actor="ag")
        check("create_relationship", "w-rel", rel, T)

        chg = rsm.change_relationship(idempotency_key="w-chg",
                                      relationship_id=rel["relationship_id"],
                                      expected_version=1,
                                      relation_type="REQUIRES", reason="n", actor="ag2")
        check("change_relationship", "w-chg", chg, T)

        rel2 = rsm.create_relationship(idempotency_key="w-rel2",
                                       source_item_id=item2["item_id"],
                                       target_item_id=item["item_id"],
                                       relation_type="RELATES_TO",
                                       reason="r", actor="ag")
        rev = rsm.revoke_relationship(idempotency_key="w-rev",
                                      relationship_id=rel2["relationship_id"],
                                      expected_version=1, reason="done", actor="ag")
        check("revoke_relationship", "w-rev", rev, T)

    def test_failed_mutation_leaves_no_record_and_no_event(self):
        store, rsm = self.store, self.rsm
        T = rsm.create_task(idempotency_key="f-task", title="f")["task_id"]
        events_before = store.connection.execute(
            "SELECT COUNT(*) AS c FROM events WHERE task_id = ?", (T,)).fetchone()["c"]
        with self.assertRaises(Exception):
            rsm.add_item(idempotency_key="f-bad", task_id="no-such-task",
                         item_type="FACT", content="x", metadata=None)
        row = store.connection.execute(
            "SELECT 1 FROM idempotency_records WHERE idempotency_key = 'f-bad'"
        ).fetchone()
        self.assertIsNone(row)
        events_after = store.connection.execute(
            "SELECT COUNT(*) AS c FROM events WHERE task_id = ?", (T,)).fetchone()["c"]
        self.assertEqual(events_before, events_after)


class WrapperParserTests(unittest.TestCase):
    """Parser-Kategorien über synthetische Records."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.store = SQLiteStore(":memory:")
        cls.rsm = ReasoningStateManager(cls.store, FixedClock())
        cls.task = cls.rsm.create_task(idempotency_key="p-task", title="p")
        cls.T = cls.task["task_id"]
        cls.entity = {"item_id": "x", "status": "ACTIVE"}
        cls.request = {"synthetic": True}

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def _probe(self, key: str, request: dict | None = None):
        return self.rsm.idempotent_replay(
            operation="synthetic_op", idempotency_key=key,
            request=self.request if request is None else request)

    def test_legacy_response_returns_entity_and_none_sequence(self):
        _insert_record(self.store, "synthetic_op", "leg",
                       self.request, canonical_json(self.entity))
        record = self._probe("leg")
        self.assertIsInstance(record, ReplayRecord)
        self.assertEqual(record.response, self.entity)
        self.assertIsNone(record.executed_at_sequence)

    def test_v2_wrapper_returns_entity_and_sequence(self):
        _insert_record(self.store, "synthetic_op", "v2",
                       self.request, _wrapper(self.entity, 7))
        record = self._probe("v2")
        self.assertEqual(record.response, self.entity)
        self.assertEqual(record.executed_at_sequence, 7)
        self.assertNotIn("format", record.response)

    def test_wrapper_sequence_zero_is_valid(self):
        _insert_record(self.store, "synthetic_op", "v2z",
                       self.request, _wrapper(self.entity, 0))
        record = self._probe("v2z")
        self.assertEqual(record.executed_at_sequence, 0)

    def test_dict_without_format_is_legacy_even_with_wrapper_like_keys(self):
        odd = {"version": 2, "response": self.entity, "executed_at_sequence": 3}
        _insert_record(self.store, "synthetic_op", "odd",
                       self.request, canonical_json(odd))
        record = self._probe("odd")
        self.assertEqual(record.response, odd)  # LEGACY: dict ohne format-Marker
        self.assertIsNone(record.executed_at_sequence)

    def test_foreign_format_marker_is_not_legacy(self):
        bad = {"format": "other-format", "version": 2,
               "executed_at_sequence": 1, "response": self.entity}
        _insert_record(self.store, "synthetic_op", "fmt",
                       self.request, canonical_json(bad))
        with self.assertRaises(IntegrityViolation):
            self._probe("fmt")

    def test_unsupported_versions_raise_integrity_violation(self):
        for i, version in enumerate((1, 3, "2", None, True)):
            with self.subTest(version=version):
                doc = {"format": "rsm-idem-response",
                       "executed_at_sequence": 1, "response": self.entity}
                if version is not None:
                    doc["version"] = version
                _insert_record(self.store, "synthetic_op", f"ver-{i}",
                               self.request, canonical_json(doc))
                with self.assertRaises(IntegrityViolation):
                    self._probe(f"ver-{i}")

    def test_missing_version_raises_integrity_violation(self):
        doc = {"format": "rsm-idem-response", "executed_at_sequence": 1,
               "response": self.entity}
        _insert_record(self.store, "synthetic_op", "noversion",
                       self.request, canonical_json(doc))
        with self.assertRaises(IntegrityViolation):
            self._probe("noversion")

    def test_invalid_sequence_values_raise_integrity_violation(self):
        for i, seq in enumerate((-1, "3", 1.5, True, None)):
            with self.subTest(seq=seq):
                doc = {"format": "rsm-idem-response", "version": 2,
                       "executed_at_sequence": seq, "response": self.entity}
                _insert_record(self.store, "synthetic_op", f"seq-{i}",
                               self.request, canonical_json(doc))
                with self.assertRaises(IntegrityViolation):
                    self._probe(f"seq-{i}")

    def test_missing_or_non_dict_response_raises_integrity_violation(self):
        docs = [
            {"format": "rsm-idem-response", "version": 2, "executed_at_sequence": 1},
            {"format": "rsm-idem-response", "version": 2,
             "executed_at_sequence": 1, "response": [1, 2]},
            {"format": "rsm-idem-response", "version": 2,
             "executed_at_sequence": 1, "response": "x"},
        ]
        for i, doc in enumerate(docs):
            with self.subTest(doc=doc):
                _insert_record(self.store, "synthetic_op", f"resp-{i}",
                               self.request, canonical_json(doc))
                with self.assertRaises(IntegrityViolation):
                    self._probe(f"resp-{i}")

    def test_invalid_json_raises_integrity_violation(self):
        _insert_record(self.store, "synthetic_op", "badjson",
                       self.request, "{not json")
        with self.assertRaises(IntegrityViolation):
            self._probe("badjson")

    def test_non_dict_legacy_payload_raises_integrity_violation(self):
        _insert_record(self.store, "synthetic_op", "list",
                       self.request, canonical_json([1, 2, 3]))
        with self.assertRaises(IntegrityViolation):
            self._probe("list")


class WrapperIdempotentPathTests(unittest.TestCase):
    """``_idempotent``/Mutation-Replay unwrappt den v2-Wrapper korrekt."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.store = SQLiteStore(":memory:")
        cls.rsm = ReasoningStateManager(cls.store, FixedClock())
        cls.task = cls.rsm.create_task(idempotency_key="i-task", title="i")
        cls.T = cls.task["task_id"]
        cls.item = cls.rsm.add_item(
            idempotency_key="i-item", task_id=cls.T, item_type="FACT",
            content="c", metadata=None)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def test_mutation_replay_returns_entity_not_wrapper(self):
        events_before = self.store.connection.execute(
            "SELECT COUNT(*) AS c FROM events").fetchone()["c"]
        again = self.rsm.add_item(
            idempotency_key="i-item", task_id=self.T, item_type="FACT",
            content="c", metadata=None)
        self.assertEqual(again, self.item)
        self.assertNotIn("format", again)
        events_after = self.store.connection.execute(
            "SELECT COUNT(*) AS c FROM events").fetchone()["c"]
        self.assertEqual(events_before, events_after)

    def test_probe_and_mutation_agree_on_v2_record(self):
        request = ReasoningStateManager._core_request(
            "add_item", {"task_id": self.T, "item_type": "FACT",
                         "content": "c", "metadata": None})
        record = self.rsm.idempotent_replay(
            operation="add_item", idempotency_key="i-item", request=request)
        self.assertEqual(record.response, self.item)
        self.assertIsInstance(record.executed_at_sequence, int)

    def test_conflict_still_raised_for_v2_record(self):
        request = ReasoningStateManager._core_request(
            "add_item", {"task_id": self.T, "item_type": "FACT",
                         "content": "other", "metadata": None})
        with self.assertRaises(IdempotencyConflict):
            self.rsm.idempotent_replay(
                operation="add_item", idempotency_key="i-item", request=request)

    def test_legacy_record_survives_untouched(self):
        """Legacy-Record: Mutation-Replay liefert Entity, Record bleibt roh."""
        request = {"task_id": self.T, "item_type": "OPEN",
                   "content": "legacy", "metadata": {}}
        entity = {"item_id": "legacy-item", "status": "ACTIVE"}
        _insert_record(self.store, "add_item", "legacy-key",
                       request, canonical_json(entity))
        raw_before = self.store.connection.execute(
            "SELECT response_json FROM idempotency_records "
            "WHERE operation = 'add_item' AND idempotency_key = 'legacy-key'"
        ).fetchone()["response_json"]

        # Mutation-Pfad (_idempotent) liefert die Entity, nicht den Wrapper.
        replayed = self.rsm.add_item(
            idempotency_key="legacy-key", task_id=self.T, item_type="OPEN",
            content="legacy", metadata={})
        self.assertEqual(replayed, entity)

        # Probe-Pfad: Legacy -> seq None.
        record = self.rsm.idempotent_replay(
            operation="add_item", idempotency_key="legacy-key", request=request)
        self.assertEqual(record.response, entity)
        self.assertIsNone(record.executed_at_sequence)

        # Record wurde nicht migriert/umgeschrieben.
        raw_after = self.store.connection.execute(
            "SELECT response_json FROM idempotency_records "
            "WHERE operation = 'add_item' AND idempotency_key = 'legacy-key'"
        ).fetchone()["response_json"]
        self.assertEqual(raw_before, raw_after)
        self.assertEqual(json.loads(raw_after), entity)


class ReservedKeyInvariantTests(unittest.TestCase):
    """Entity-Responses dürfen den reservierten ``format``-Marker nicht nutzen.

    Nur ``format`` ist entscheidend: Der Parser erkennt Wrapper ausschließlich
    am ``format``-Schlüssel; ``version``/``response``/``executed_at_sequence``
    in einer Entity ohne ``format`` bleiben LEGACY_RESPONSE (``item`` enthält
    beispielsweise regulär ``version`` — kein Konflikt).
    """

    def test_no_entity_response_uses_reserved_keys(self):
        store = SQLiteStore(":memory:")
        try:
            rsm = ReasoningStateManager(store, FixedClock())
            task = rsm.create_task(idempotency_key="r-task", title="r")
            T = task["task_id"]
            item = rsm.add_item(idempotency_key="r-i", task_id=T,
                                item_type="FACT", content="c", metadata=None)
            ev = rsm.add_evidence(idempotency_key="r-e", task_id=T,
                                  kind="K", content="e")
            tr = rsm.apply_transition(idempotency_key="r-t", item_id=item["item_id"],
                                      expected_version=1,
                                      target_status="UNDER_REVIEW", reason="r")
            item2 = rsm.add_item(idempotency_key="r-i2", task_id=T,
                                 item_type="OPEN", content="o", metadata=None)
            link = rsm.link_evidence(idempotency_key="r-l", item_id=item["item_id"],
                                     evidence_id=ev["evidence_id"],
                                     relation="CONTEXT")
            rel = rsm.create_relationship(idempotency_key="r-rel",
                                          source_item_id=item["item_id"],
                                          target_item_id=item2["item_id"],
                                          relation_type="DEPENDS_ON",
                                          reason="r", actor="a")
            chg = rsm.change_relationship(idempotency_key="r-c",
                                          relationship_id=rel["relationship_id"],
                                          expected_version=1,
                                          relation_type="REQUIRES",
                                          reason="r", actor="a")
            rel2 = rsm.create_relationship(idempotency_key="r-rel2",
                                           source_item_id=item2["item_id"],
                                           target_item_id=item["item_id"],
                                           relation_type="CONTRADICTS",
                                           reason="r", actor="a")
            rev = rsm.revoke_relationship(idempotency_key="r-v",
                                          relationship_id=rel2["relationship_id"],
                                          expected_version=1,
                                          reason="r", actor="a")
            for entity in (task, item, ev, tr, link, rel, chg, rev):
                self.assertNotIn("format", entity,
                                 "reserved marker 'format' in entity response")
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
