from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import IntegrityViolation, ItemNotFound, TaskNotFound, ValidationError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


class AfterTaskReadConnection:
    def __init__(self, connection, callback):
        self.connection = connection
        self.callback = callback
        self.called = False

    def execute(self, sql, parameters=()):
        result = self.connection.execute(sql, parameters)
        if not self.called and sql == "SELECT * FROM tasks WHERE task_id = ?":
            self.called = True
            self.callback()
        return result

    def close(self):
        self.connection.close()


class Phase3Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Context")

    def tearDown(self):
        self.store.close()

    def _item(self, key, content):
        return self.rsm.add_item(idempotency_key=key, task_id=self.task["task_id"], item_type="FACT", content=content)

    def test_complete_current_context_is_structured_and_sorted(self):
        second = self._item("item-b", "b")
        first = self._item("item-a", "a")
        evidence = self.rsm.add_evidence(idempotency_key="evidence", task_id=self.task["task_id"], kind="source", content="full", provenance={"url": "x"})
        self.rsm.link_evidence(idempotency_key="link", item_id=first["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")
        relationship = self.rsm.create_relationship(idempotency_key="relationship", source_item_id=first["item_id"], target_item_id=second["item_id"], relation_type="DEPENDS_ON", reason="link", actor="tester")
        context = self.rsm.reconstruct_context(task_id=self.task["task_id"])
        self.assertEqual(context.schema_version, 1)
        self.assertEqual(context.task.data["task_id"], self.task["task_id"])
        self.assertEqual(context.snapshot.last_event_seq, context.task.data["last_event_seq"])
        self.assertEqual([x.data["item_id"] for x in context.snapshot.items], sorted((first["item_id"], second["item_id"])))
        self.assertEqual(context.snapshot.evidence[0].data["content"], "full")
        self.assertEqual(context.snapshot.relationships[0].data["relationship_id"], relationship["relationship_id"])
        self.assertEqual(context.task.provenance.source, "projection")
        self.assertEqual(context.history.events, ())

    def test_events_history_window_and_complete_semantics(self):
        self._item("item", "claim")
        full = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True)
        self.assertTrue(full.history.included)
        self.assertTrue(full.history.complete)
        self.assertEqual(len(full.history.events), full.snapshot.last_event_seq)
        limited = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_limit=1)
        self.assertFalse(limited.history.complete)
        self.assertEqual(len(limited.history.events), 1)
        self.assertEqual(limited.history.events[0].provenance.source, "event_log")
        after = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_after_sequence=1)
        self.assertEqual(after.history.events[0].data["event_seq"], 2)

    def test_event_history_boundary_cases(self):
        self._item("boundary-item", "claim")
        watermark = self.rsm.get_snapshot(self.task["task_id"]).task["last_event_seq"]
        behind = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_after_sequence=watermark + 1)
        self.assertEqual((behind.history.first_event_seq, behind.history.last_event_seq, behind.history.events), (None, None, ()))
        self.assertTrue(behind.history.complete)
        exact = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_limit=watermark)
        self.assertEqual(len(exact.history.events), watermark)
        self.assertEqual(exact.history.first_event_seq, 1)
        self.assertEqual(exact.history.last_event_seq, watermark)
        self.assertTrue(exact.history.complete)
        larger = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_limit=watermark + 1)
        self.assertEqual(larger.history.events, exact.history.events)
        self.assertTrue(larger.history.complete)
        empty = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_after_sequence=watermark, event_limit=1)
        self.assertEqual(empty.history.events, ( ))
        self.assertEqual((empty.history.first_event_seq, empty.history.last_event_seq), (None, None))
        self.assertTrue(empty.history.complete)

    def test_empty_history_and_read_only(self):
        before = self.rsm.get_events(task_id=self.task["task_id"])
        context = self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True, event_after_sequence=1)
        self.assertEqual(context.history.events, ())
        self.assertTrue(context.history.complete)
        self.assertEqual(before, self.rsm.get_events(task_id=self.task["task_id"]))
        self.assertEqual(self.store.connection.execute("SELECT count(*) FROM idempotency_records").fetchone()[0], 1)

    def test_invalid_options_and_unknown_task(self):
        for kwargs in ({"event_after_sequence": -1}, {"event_limit": 0}, {"include_events": "yes"}):
            with self.assertRaises(ValidationError):
                self.rsm.reconstruct_context(task_id=self.task["task_id"], **kwargs)
        with self.assertRaises(TaskNotFound):
            self.rsm.reconstruct_context(task_id="missing")

    def test_corrupt_event_payload_is_integrity_error(self):
        event = self.rsm.get_events(task_id=self.task["task_id"])[0]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        try:
            self.store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", ("{broken", event["event_id"]))
        finally:
            self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_context(task_id=self.task["task_id"], include_events=True)

    def test_corrupt_projection_json_is_integrity_error(self):
        item = self._item("projection-item", "claim")
        self.store.connection.execute("UPDATE items SET metadata_json = ? WHERE item_id = ?", ("{broken", item["item_id"]))
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_context(task_id=self.task["task_id"])

    def test_structural_projection_corruption_is_integrity_error(self):
        other = self.rsm.create_task(idempotency_key="other-task", title="Other")
        item = self._item("structural-item", "claim")
        evidence = self.rsm.add_evidence(idempotency_key="structural-evidence", task_id=self.task["task_id"], kind="source", content="evidence")
        self.rsm.link_evidence(idempotency_key="structural-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")
        target = self._item("structural-target", "target")
        relationship = self.rsm.create_relationship(idempotency_key="structural-relationship", source_item_id=item["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="link", actor="tester")
        cases = (
            ("UPDATE items SET task_id = ? WHERE item_id = ?", (other["task_id"], item["item_id"])),
            ("UPDATE evidence SET task_id = ? WHERE evidence_id = ?", (other["task_id"], evidence["evidence_id"])),
            ("UPDATE item_evidence SET item_task_id = ?, evidence_task_id = ? WHERE item_id = ?", (other["task_id"], other["task_id"], item["item_id"])),
            ("UPDATE relationships SET target_item_id = ? WHERE relationship_id = ?", ("missing", relationship["relationship_id"])),
            ("UPDATE tasks SET last_event_seq = last_event_seq + 1 WHERE task_id = ?", (self.task["task_id"],)),
        )
        for sql, params in cases:
            with self.subTest(sql=sql):
                self.store.connection.execute("PRAGMA foreign_keys = OFF")
                try:
                    self.store.connection.execute(sql, params)
                    with self.assertRaises(IntegrityViolation):
                        self.rsm.reconstruct_context(task_id=self.task["task_id"])
                finally:
                    self.store.connection.execute("PRAGMA foreign_keys = ON")

    def test_invalid_task_projection_fields_are_integrity_errors(self):
        cases = (
            ("task_id", ""),
            ("title", ""),
            ("status", "BROKEN"),
            ("created_at", ""),
            ("updated_at", ""),
            ("last_event_seq", -1),
        )
        for field, value in cases:
            with self.subTest(field=field):
                original = self.store.connection.execute(f"SELECT {field} FROM tasks WHERE task_id = ?", (self.task["task_id"],)).fetchone()[0]
                self.store.connection.execute("PRAGMA ignore_check_constraints = ON")
                self.store.connection.execute("PRAGMA foreign_keys = OFF")
                self.store.connection.execute(f"UPDATE tasks SET {field} = ? WHERE task_id = ?", (value, self.task["task_id"]))
                try:
                    with self.assertRaises(IntegrityViolation):
                        self.rsm.reconstruct_context(task_id=value if field == "task_id" else self.task["task_id"])
                finally:
                    self.store.connection.execute(f"UPDATE tasks SET {field} = ? WHERE task_id = ?", (original, value if field == "task_id" else self.task["task_id"]))
                    self.store.connection.execute("PRAGMA foreign_keys = ON")
                    self.store.connection.execute("PRAGMA ignore_check_constraints = OFF")

    def test_event_above_task_watermark_is_integrity_error(self):
        self._item("watermark-item-one", "one")
        self._item("watermark-item-two", "two")
        watermark = self.rsm.get_snapshot(self.task["task_id"]).task["last_event_seq"]
        event = self.rsm.get_events(task_id=self.task["task_id"])[-1]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        try:
            self.store.connection.execute("UPDATE events SET event_seq = ? WHERE event_id = ?", (watermark + 1, event["event_id"]))
        finally:
            self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_context(task_id=self.task["task_id"])

    def test_watermark_above_event_cursor_is_integrity_error(self):
        self.store.connection.execute("PRAGMA ignore_check_constraints = ON")
        self.store.connection.execute("UPDATE tasks SET last_event_seq = last_event_seq + 1 WHERE task_id = ?", (self.task["task_id"],))
        try:
            with self.assertRaises(IntegrityViolation):
                self.rsm.reconstruct_context(task_id=self.task["task_id"])
        finally:
            self.store.connection.execute("UPDATE tasks SET last_event_seq = last_event_seq - 1 WHERE task_id = ?", (self.task["task_id"],))
            self.store.connection.execute("PRAGMA ignore_check_constraints = OFF")

    def test_context_data_dicts_are_independent(self):
        item = self._item("copy-item", "claim")
        first = self.rsm.reconstruct_context(task_id=self.task["task_id"])
        first.snapshot.items[0].data["metadata"]["changed"] = True
        first.snapshot.items[0].data["content"] = "mutated"
        second = self.rsm.reconstruct_context(task_id=self.task["task_id"])
        self.assertEqual(second.snapshot.items[0].data["content"], item["content"])
        self.assertNotIn("changed", second.snapshot.items[0].data["metadata"])
        self.assertEqual(self.rsm.get_item(item["item_id"])["content"], item["content"])

    def test_reconstruction_uses_one_snapshot_under_concurrent_commit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/context.sqlite"
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            task = writer.create_task(idempotency_key="writer-task", title="Snapshot")
            item = writer.add_item(idempotency_key="writer-item", task_id=task["task_id"], item_type="FACT", content="before")
            target = writer.add_item(idempotency_key="writer-target", task_id=task["task_id"], item_type="FACT", content="target")
            evidence = writer.add_evidence(idempotency_key="writer-evidence", task_id=task["task_id"], kind="source", content="evidence")
            writer.link_evidence(idempotency_key="writer-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")
            relationship = writer.create_relationship(idempotency_key="writer-relationship", source_item_id=item["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="link", actor="tester")
            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            committed = threading.Event()
            writer_started = threading.Event()
            condition = threading.Condition()
            errors = []

            def commit_change():
                change_store = None
                try:
                    writer_started.set()
                    change_store = SQLiteStore(path)
                    change_manager = ReasoningStateManager(change_store, FixedClock())
                    change_manager.apply_transition(idempotency_key="writer-transition", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="changed")
                    with condition:
                        committed.set()
                        condition.notify_all()
                except Exception as exc:
                    with condition:
                        errors.append(exc)
                        condition.notify_all()
                finally:
                    if change_store is not None:
                        change_store.close()

            thread = threading.Thread(target=commit_change)
            def after_snapshot():
                thread.start()
                self.assertTrue(writer_started.wait())
                with condition:
                    while not committed.is_set() and not errors:
                        condition.wait()
                    self.assertTrue(committed.is_set())
                    self.assertEqual(errors, [])
            reader_store.connection = AfterTaskReadConnection(reader_store.connection, after_snapshot)
            context = reader.reconstruct_context(task_id=task["task_id"], include_events=True)
            thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(context.task.data["task_id"], task["task_id"])
            self.assertEqual(context.task.data["last_event_seq"], 6)
            self.assertEqual(context.snapshot.items[0].data["status"], "ACTIVE")
            self.assertEqual(context.snapshot.last_event_seq, 6)
            self.assertEqual(len(context.snapshot.items), 2)
            self.assertEqual(len(context.snapshot.evidence), 1)
            self.assertEqual(len(context.snapshot.item_evidence), 1)
            self.assertEqual(context.snapshot.relationships[0].data["relationship_id"], relationship["relationship_id"])
            self.assertEqual(context.snapshot.items[0].provenance.source, "projection")
            self.assertEqual(len(context.history.events), 6)
            self.assertEqual(context.history.last_event_seq, 6)
            self.assertTrue(all(event.provenance.source == "event_log" for event in context.history.events))
            reader_store.close()
            writer_store.close()


if __name__ == "__main__":
    unittest.main()
