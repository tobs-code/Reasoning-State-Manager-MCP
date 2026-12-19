from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone

from rsm import HistoricalContextObject, ReasoningStateManager, SQLiteStore
from rsm.errors import IntegrityViolation, TaskNotFound, ValidationError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


class AfterTaskSelectConnection:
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


class Phase4Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Historical")

    def tearDown(self):
        self.store.close()

    def _item(self, key: str, content: str) -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task["task_id"],
            item_type="FACT",
            content=content,
        )

    def test_reconstructs_historical_context_from_event_prefix(self):
        item = self._item("item", "claim")
        evidence = self.rsm.add_evidence(
            idempotency_key="evidence",
            task_id=self.task["task_id"],
            kind="source",
            content="citation",
        )
        self.rsm.link_evidence(
            idempotency_key="link",
            item_id=item["item_id"],
            evidence_id=evidence["evidence_id"],
            relation="SUPPORTS",
        )
        target = self._item("target", "target")
        relationship = self.rsm.create_relationship(
            idempotency_key="relationship",
            source_item_id=item["item_id"],
            target_item_id=target["item_id"],
            relation_type="DEPENDS_ON",
            reason="dependency",
            actor="tester",
        )
        result = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"],
            as_of_sequence=6,
        )

        self.assertIsInstance(result, HistoricalContextObject)
        self.assertEqual(result.schema_version, 1)
        self.assertEqual(result.as_of_sequence, 6)
        self.assertEqual(result.current_watermark, 6)
        self.assertEqual(result.task.data["title"], "Historical")
        self.assertEqual(result.task.data["last_event_seq"], 6)
        self.assertEqual([entry.data["item_id"] for entry in result.snapshot.items], sorted((item["item_id"], target["item_id"])))
        self.assertEqual(result.snapshot.evidence[0].data["evidence_id"], evidence["evidence_id"])
        self.assertEqual(result.snapshot.item_evidence[0].data["item_id"], item["item_id"])
        self.assertEqual(result.snapshot.relationships[0].data["relationship_id"], relationship["relationship_id"])
        self.assertEqual(result.task.provenance.source, "event_log")
        self.assertEqual(result.task.provenance.event_seq, 6)
        self.assertEqual(result.snapshot.items[0].provenance.source, "event_log")

    def test_historical_state_is_not_taken_from_current_projection(self):
        item = self._item("item", "original")
        self.store.connection.execute(
            "UPDATE items SET content = ? WHERE item_id = ?",
            ("corrupted-current", item["item_id"]),
        )
        result = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"], as_of_sequence=1
        )
        self.assertEqual(result.snapshot.items, ())
        result = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"], as_of_sequence=2
        )
        self.assertEqual(result.snapshot.items[0].data["content"], "original")

    def test_sequence_type_and_range_validation(self):
        for value in (True, False, 0, -1, 2):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                self.rsm.reconstruct_historical_context(
                    task_id=self.task["task_id"], as_of_sequence=value
                )
        with self.assertRaises(TaskNotFound):
            self.rsm.reconstruct_historical_context(task_id="missing", as_of_sequence=1)

    def test_cursor_corruption_is_checked_before_sequence_validation(self):
        self.store.connection.execute(
            "UPDATE tasks SET last_event_seq = 2 WHERE task_id = ?",
            (self.task["task_id"],),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(
                task_id=self.task["task_id"], as_of_sequence=0
            )

    def test_events_after_target_do_not_change_historical_state(self):
        self._item("item", "later")
        result = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"], as_of_sequence=1
        )
        self.assertEqual(result.snapshot.items, ())
        self.assertEqual(result.snapshot.last_event_seq, 1)

    def test_missing_prefix_event_is_integrity_error(self):
        self._item("item", "claim")
        self.store.connection.execute("DROP TRIGGER events_no_delete")
        self.store.connection.execute(
            "DELETE FROM events WHERE task_id = ? AND event_seq = 2",
            (self.task["task_id"],),
        )
        self.store.connection.execute(
            "CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END"
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(
                task_id=self.task["task_id"], as_of_sequence=2
            )

    def test_historical_provenance_points_to_last_state_event(self):
        item = self._item("item", "claim")
        result = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"], as_of_sequence=2
        )
        self.assertEqual(result.task.provenance.event_seq, 2)
        self.assertEqual(result.snapshot.items[0].provenance.event_seq, 2)
        self.assertEqual(result.snapshot.items[0].provenance.event_id, self.rsm.get_events(task_id=self.task["task_id"])[1]["event_id"])
        self.assertEqual(result.task.data["last_event_seq"], 2)
        self.assertEqual(result.task.provenance.event_seq, 2)
        self.assertEqual(item["item_id"], result.snapshot.items[0].data["item_id"])

    def test_read_only_and_verify_replay_contract_remain_available(self):
        before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        result = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"], as_of_sequence=1
        )
        after = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]
        self.assertEqual(before, after)
        self.assertEqual(result.current_watermark, 1)
        self.assertTrue(self.rsm.verify_replay(self.task["task_id"]).consistent)

    def test_returned_nested_data_dicts_are_independent(self):
        item = self.rsm.add_item(
            idempotency_key="nested-item", task_id=self.task["task_id"],
            item_type="FACT", content="claim", metadata={"nested": {"value": 1}},
        )
        first = self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)
        first.snapshot.items[0].data["metadata"]["nested"]["value"] = 99
        second = self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)
        self.assertEqual(second.snapshot.items[0].data["metadata"]["nested"]["value"], 1)
        self.assertEqual(self.rsm.get_item(item["item_id"])["metadata"]["nested"]["value"], 1)

    def test_relationship_history_reconstructs_change_and_revoke(self):
        source = self._item("source", "source")
        target = self._item("target", "target")
        relationship = self.rsm.create_relationship(
            idempotency_key="create-relation",
            source_item_id=source["item_id"], target_item_id=target["item_id"],
            relation_type="DEPENDS_ON", reason="create", actor="tester",
        )
        self.rsm.change_relationship(
            idempotency_key="change-relation", relationship_id=relationship["relationship_id"],
            expected_version=1, relation_type="REQUIRES", reason="change", actor="tester",
        )
        revoked = self.rsm.revoke_relationship(
            idempotency_key="revoke-relation", relationship_id=relationship["relationship_id"],
            expected_version=2, reason="revoke", actor="tester",
        )
        changed = self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=5)
        self.assertEqual(changed.snapshot.relationships[0].data["relation_type"], "REQUIRES")
        self.assertEqual(changed.snapshot.relationships[0].data["status"], "ACTIVE")
        self.assertEqual(changed.snapshot.relationships[0].provenance.event_seq, 5)
        historical = self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=6)
        self.assertEqual(historical.snapshot.relationships[0].data["status"], "REVOKED")
        self.assertEqual(historical.snapshot.relationships[0].data["revoked_reason"], revoked["revoked_reason"])
        self.assertEqual(historical.snapshot.relationships[0].provenance.event_seq, 6)

    def test_event_above_watermark_is_cursor_integrity_error(self):
        self.store.connection.execute(
            "DROP TRIGGER events_no_update"
        )
        event = self.store.connection.execute(
            "SELECT * FROM events WHERE task_id = ? ORDER BY event_seq DESC LIMIT 1",
            (self.task["task_id"],),
        ).fetchone()
        self.store.connection.execute(
            "UPDATE events SET event_seq = 2 WHERE event_id = ?", (event["event_id"],)
        )
        self.store.connection.execute(
            "CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END"
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=1)

    def test_relationship_before_endpoint_is_rejected_by_historical_replay(self):
        source = self._item("source", "source")
        target = self._item("target", "target")
        relationship = self.rsm.create_relationship(
            idempotency_key="relation", source_item_id=source["item_id"],
            target_item_id=target["item_id"], relation_type="DEPENDS_ON",
            reason="create", actor="tester",
        )
        event = self.rsm.get_events(task_id=self.task["task_id"])[-1]
        payload = json.loads(event["payload_json"])
        payload["relationship"]["source_item_id"] = "future-item"
        self.store.connection.execute("DROP TRIGGER events_no_update")
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload), event["event_id"]),
        )
        self.store.connection.execute(
            "CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END"
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=4)
        self.assertEqual(relationship["relationship_id"], event["aggregate_id"])

    def test_historical_reconstruction_uses_one_snapshot_with_explicit_commit_signal(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/historical-snapshot.sqlite"
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            task = writer.create_task(idempotency_key="snapshot-task", title="Snapshot")
            item = writer.add_item(idempotency_key="snapshot-item", task_id=task["task_id"], item_type="FACT", content="before")
            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            committed = threading.Event()
            started = threading.Event()
            errors = []

            def write_after_snapshot():
                change_store = None
                try:
                    started.set()
                    change_store = SQLiteStore(path)
                    ReasoningStateManager(change_store, FixedClock()).apply_transition(
                        idempotency_key="snapshot-change", item_id=item["item_id"],
                        expected_version=1, target_status="UNDER_REVIEW", reason="changed",
                    )
                    committed.set()
                except Exception as exc:
                    errors.append(exc)
                finally:
                    if change_store is not None:
                        change_store.close()

            thread = threading.Thread(target=write_after_snapshot)

            def after_snapshot():
                thread.start()
                self.assertTrue(started.wait(5))
                self.assertTrue(committed.wait(5))
                self.assertEqual(errors, [])

            reader_store.connection = AfterTaskSelectConnection(reader_store.connection, after_snapshot)
            result = reader.reconstruct_historical_context(task_id=task["task_id"], as_of_sequence=2)
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(result.snapshot.last_event_seq, 2)
            self.assertEqual(result.snapshot.items[0].data["status"], "ACTIVE")
            self.assertEqual(result.snapshot.items[0].provenance.event_seq, 2)
            self.assertEqual(result.current_watermark, 2)
            reader_store.close()
            writer_store.close()

    def _tamper_event(self, event_id: str, *, payload: dict | None = None, **columns) -> None:
        self.store.connection.execute("DROP TRIGGER IF EXISTS events_no_update")
        assignments = []
        values = []
        if payload is not None:
            assignments.append("payload_json = ?")
            values.append(json.dumps(payload))
        for column, value in columns.items():
            assignments.append(f"{column} = ?")
            values.append(value)
        values.append(event_id)
        self.store.connection.execute(
            f"UPDATE events SET {', '.join(assignments)} WHERE event_id = ?", values
        )
        self.store.connection.execute(
            "CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END"
        )

    def _event_at(self, sequence: int) -> dict:
        return dict(self.store.connection.execute(
            "SELECT * FROM events WHERE task_id = ? AND event_seq = ?",
            (self.task["task_id"], sequence),
        ).fetchone())

    def test_historical_replay_rejects_manipulated_event_headers(self):
        item = self._item("header-item", "claim")
        event = self._event_at(2)
        cases = (("aggregate_type", "EVIDENCE"), ("aggregate_id", "wrong-id"), ("event_type", "EVIDENCE_CREATED"))
        for column, value in cases:
            with self.subTest(column=column):
                self._tamper_event(event["event_id"], **{column: value})
                with self.assertRaises(IntegrityViolation):
                    self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)
                self._tamper_event(event["event_id"], **{column: event[column]})
        payload = json.loads(event["payload_json"])
        payload["event"]["task_id"] = "foreign-task"
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)
        self.assertEqual(item["item_id"], event["aggregate_id"])

    def test_historical_replay_rejects_sequence_inconsistency(self):
        self._item("sequence-item", "claim")
        self.store.connection.execute("UPDATE tasks SET last_event_seq = 3 WHERE task_id = ?", (self.task["task_id"],))
        event = self._event_at(2)
        self._tamper_event(event["event_id"], event_seq=3)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=3)

    def test_historical_replay_rejects_invalid_payload_json_type(self):
        event = self._event_at(1)
        self._tamper_event(event["event_id"], payload=[])
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=1)

    def test_historical_replay_rejects_missing_payload_field(self):
        self._item("missing-field", "claim")
        event = self._event_at(2)
        payload = json.loads(event["payload_json"])
        del payload["item"]["content"]
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)

    def test_historical_replay_rejects_wrong_payload_field_type_and_value(self):
        self._item("wrong-type", "claim")
        event = self._event_at(2)
        payload = json.loads(event["payload_json"])
        payload["item"]["version"] = "one"
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)

    def test_historical_replay_rejects_cross_task_item_evidence_payload(self):
        item = self._item("cross-item", "claim")
        evidence = self.rsm.add_evidence(idempotency_key="cross-evidence", task_id=self.task["task_id"], kind="source", content="source")
        self.rsm.link_evidence(idempotency_key="cross-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")
        event = self._event_at(4)
        payload = json.loads(event["payload_json"])
        payload["item_evidence"]["evidence_task_id"] = "foreign-task"
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=4)

    def test_historical_replay_rejects_relationship_foreign_or_missing_endpoint(self):
        source = self._item("cross-source", "source")
        target = self._item("cross-target", "target")
        self.rsm.create_relationship(idempotency_key="cross-relationship", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="link", actor="tester")
        event = self._event_at(4)
        payload = json.loads(event["payload_json"])
        payload["relationship"]["source_item_id"] = "foreign-or-missing-item"
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=4)

    def test_historical_replay_rejects_wrong_previous_version(self):
        item = self._item("version-item", "claim")
        self.rsm.apply_transition(idempotency_key="version-transition", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="review")
        event = self._event_at(3)
        payload = json.loads(event["payload_json"])
        payload["previous_version"] = 99
        self._tamper_event(event["event_id"], payload=payload, previous_version=99)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=3)

    def test_historical_replay_rejects_invalid_item_lifecycle_transition(self):
        item = self._item("lifecycle-item", "claim")
        self.rsm.apply_transition(idempotency_key="lifecycle-transition", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="review")
        event = self._event_at(3)
        payload = json.loads(event["payload_json"])
        payload["item"]["version"] = 3
        payload["event"]["new_version"] = 3
        self._tamper_event(event["event_id"], payload=payload, new_version=3)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=3)

    def test_historical_replay_rejects_item_created_version_two(self):
        item = self._item("created-version-two", "claim")
        event = self._event_at(2)
        payload = json.loads(event["payload_json"])
        payload["item"]["version"] = 2
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)
        self.assertEqual(item["version"], 1)

    def test_historical_replay_rejects_item_created_version_zero(self):
        item = self._item("created-version-zero", "claim")
        event = self._event_at(2)
        payload = json.loads(event["payload_json"])
        payload["item"]["version"] = 0
        self._tamper_event(event["event_id"], payload=payload)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=2)
        self.assertEqual(item["version"], 1)

    def _relationship_for_version_tampering(self) -> dict:
        source = self._item("version-source", "source")
        target = self._item("version-target", "target")
        return self.rsm.create_relationship(
            idempotency_key="version-relationship",
            source_item_id=source["item_id"], target_item_id=target["item_id"],
            relation_type="DEPENDS_ON", reason="create", actor="tester",
        )

    def _tamper_relationship_version(self, sequence: int, version: int) -> None:
        event = self._event_at(sequence)
        payload = json.loads(event["payload_json"])
        payload["relationship"]["relationship_version"] = version
        self._tamper_event(event["event_id"], payload=payload, new_version=version)
        with self.assertRaises(IntegrityViolation):
            self.rsm.reconstruct_historical_context(task_id=self.task["task_id"], as_of_sequence=sequence)

    def test_historical_replay_rejects_relationship_change_skipped_version(self):
        relationship = self._relationship_for_version_tampering()
        self.rsm.change_relationship(idempotency_key="version-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="change", actor="tester")
        self._tamper_relationship_version(5, 3)

    def test_historical_replay_rejects_relationship_change_backward_version(self):
        relationship = self._relationship_for_version_tampering()
        self.rsm.change_relationship(idempotency_key="version-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="change", actor="tester")
        self._tamper_relationship_version(5, 0)

    def test_historical_replay_rejects_relationship_revoke_skipped_version(self):
        relationship = self._relationship_for_version_tampering()
        self.rsm.change_relationship(idempotency_key="version-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="change", actor="tester")
        self.rsm.revoke_relationship(idempotency_key="version-revoke", relationship_id=relationship["relationship_id"], expected_version=2, reason="revoke", actor="tester")
        self._tamper_relationship_version(6, 4)

    def test_historical_replay_rejects_relationship_revoke_backward_version(self):
        relationship = self._relationship_for_version_tampering()
        self.rsm.change_relationship(idempotency_key="version-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="change", actor="tester")
        self.rsm.revoke_relationship(idempotency_key="version-revoke", relationship_id=relationship["relationship_id"], expected_version=2, reason="revoke", actor="tester")
        self._tamper_relationship_version(6, 1)


if __name__ == "__main__":
    unittest.main()
