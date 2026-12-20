from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import CrossTaskReferenceError, DuplicateRelationship, EvidenceNotFound, IdempotencyConflict, IntegrityViolation, InvalidRelationshipChange, InvalidTransition, MissingEvidenceOrReason, RelationshipNotFound, StorageError, ValidationError, VersionConflict


EXPECTED_TRANSITIONS = {
    "FACT": {
        ("ACTIVE", "UNDER_REVIEW"),
        ("UNDER_REVIEW", "CONFIRMED"),
        ("UNDER_REVIEW", "ACTIVE"),
        ("CONFIRMED", "INVALIDATED"),
    },
    "HYPOTHESIS": {
        ("ACTIVE", "UNDER_REVIEW"),
        ("UNDER_REVIEW", "CONFIRMED"),
        ("UNDER_REVIEW", "REJECTED"),
        ("UNDER_REVIEW", "ACTIVE"),
        ("CONFIRMED", "INVALIDATED"),
    },
    "DECISION": {
        ("ACTIVE", "UNDER_REVIEW"),
        ("UNDER_REVIEW", "CONFIRMED"),
        ("UNDER_REVIEW", "ACTIVE"),
        ("CONFIRMED", "INVALIDATED"),
        ("ACTIVE", "RESOLVED"),
    },
    "CONSTRAINT": {
        ("ACTIVE", "UNDER_REVIEW"),
        ("UNDER_REVIEW", "CONFIRMED"),
        ("UNDER_REVIEW", "REJECTED"),
        ("UNDER_REVIEW", "ACTIVE"),
        ("CONFIRMED", "INVALIDATED"),
    },
    "OPEN": {
        ("ACTIVE", "UNDER_REVIEW"),
        ("UNDER_REVIEW", "RESOLVED"),
        ("UNDER_REVIEW", "ACTIVE"),
        ("RESOLVED", "ACTIVE"),
    },
}

REACHABLE_PATHS = {
    "FACT": {"ACTIVE": [], "UNDER_REVIEW": ["UNDER_REVIEW"], "CONFIRMED": ["UNDER_REVIEW", "CONFIRMED"], "INVALIDATED": ["UNDER_REVIEW", "CONFIRMED", "INVALIDATED"]},
    "HYPOTHESIS": {"ACTIVE": [], "UNDER_REVIEW": ["UNDER_REVIEW"], "CONFIRMED": ["UNDER_REVIEW", "CONFIRMED"], "REJECTED": ["UNDER_REVIEW", "REJECTED"], "INVALIDATED": ["UNDER_REVIEW", "CONFIRMED", "INVALIDATED"]},
    "DECISION": {"ACTIVE": [], "UNDER_REVIEW": ["UNDER_REVIEW"], "CONFIRMED": ["UNDER_REVIEW", "CONFIRMED"], "INVALIDATED": ["UNDER_REVIEW", "CONFIRMED", "INVALIDATED"], "RESOLVED": ["RESOLVED"]},
    "CONSTRAINT": {"ACTIVE": [], "UNDER_REVIEW": ["UNDER_REVIEW"], "CONFIRMED": ["UNDER_REVIEW", "CONFIRMED"], "REJECTED": ["UNDER_REVIEW", "REJECTED"], "INVALIDATED": ["UNDER_REVIEW", "CONFIRMED", "INVALIDATED"]},
    "OPEN": {"ACTIVE": [], "UNDER_REVIEW": ["UNDER_REVIEW"], "RESOLVED": ["UNDER_REVIEW", "RESOLVED"]},
}


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


class InterleavingConnection:
    def __init__(self, connection, callback):
        self.connection = connection
        self.callback = callback
        self.interleaved = False

    def execute(self, sql, parameters=()):
        result = self.connection.execute(sql, parameters)
        if not self.interleaved and sql.startswith("SELECT * FROM tasks WHERE task_id = ?"):
            self.interleaved = True
            self.callback()
        return result

    def close(self):
        self.connection.close()


class QueryInterleavingConnection:
    def __init__(self, connection, marker, callback):
        self.connection = connection
        self.marker = marker
        self.callback = callback
        self.interleaved = False

    def execute(self, sql, parameters=()):
        result = self.connection.execute(sql, parameters)
        if not self.interleaved and self.marker in sql:
            self.interleaved = True
            self.callback()
        return result

    def close(self):
        self.connection.close()


class BeforeSelectConnection:
    """Feuert einen Callback einmalig unmittelbar vor der ersten
    SELECT-Ausführung, deren SQL ``marker`` enthält. Simuliert einen
    parallelen Schreibvorgang, der zwischen zwei zusammengehörigen
    Leseabfragen committed."""

    def __init__(self, connection, marker, callback):
        self.connection = connection
        self.marker = marker
        self.callback = callback
        self.interleaved = False

    def execute(self, sql, parameters=()):
        if not self.interleaved and self.marker in sql:
            self.interleaved = True
            self.callback()
        return self.connection.execute(sql, parameters)

    def close(self):
        self.connection.close()


class RSMTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task-1", title="Test task")

    def tearDown(self) -> None:
        self.store.close()

    def add_item(self, item_type="HYPOTHESIS"):
        return self.rsm.add_item(idempotency_key=f"item-{item_type}", task_id=self.task["task_id"], item_type=item_type, content="claim", metadata={"stable": True})

    def add_evidence(self):
        return self.rsm.add_evidence(idempotency_key="e-1", task_id=self.task["task_id"], kind="TEST_RESULT", content="observed", provenance={"source": "test"}, metadata={"x": 1})

    def test_create_and_replay_reconstructs_all_fields(self):
        item = self.add_item()
        evidence = self.add_evidence()
        self.rsm.link_evidence(idempotency_key="link-1", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="SUPPORTS", created_by="test")
        self.rsm.apply_transition(idempotency_key="transition-1", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="inspect")
        result = self.rsm.verify_replay(self.task["task_id"])
        self.assertTrue(result.consistent)
        self.assertEqual(result.event_count, 5)

    def test_idempotency_repeats_and_conflicts(self):
        first = self.add_item()
        self.assertEqual(first, self.add_item())
        with self.assertRaises(IdempotencyConflict):
            self.rsm.add_item(idempotency_key="item-HYPOTHESIS", task_id=self.task["task_id"], item_type="FACT", content="different")
        events = self.rsm.get_events(task_id=self.task["task_id"])
        self.assertEqual(len([e for e in events if e["event_type"] == "ITEM_CREATED"]), 1)

    def test_transition_matrix_and_version(self):
        item = self.add_item()
        with self.assertRaises(InvalidTransition):
            self.rsm.apply_transition(idempotency_key="bad", item_id=item["item_id"], expected_version=1, target_status="CONFIRMED", reason="no review")
        self.rsm.apply_transition(idempotency_key="review", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="inspect")
        with self.assertRaises(VersionConflict):
            self.rsm.apply_transition(idempotency_key="stale", item_id=item["item_id"], expected_version=1, target_status="CONFIRMED", reason="stale")

    def test_final_transition_requires_reason_or_evidence(self):
        item = self.add_item()
        self.rsm.apply_transition(idempotency_key="review", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="inspect")
        with self.assertRaises(MissingEvidenceOrReason):
            self.rsm.apply_transition(idempotency_key="confirm", item_id=item["item_id"], expected_version=2, target_status="CONFIRMED", reason="")

    def test_cross_task_link_is_rejected(self):
        other = self.rsm.create_task(idempotency_key="task-2", title="Other")
        evidence = self.rsm.add_evidence(idempotency_key="e-2", task_id=other["task_id"], kind="OBSERVATION", content="other")
        item = self.add_item()
        with self.assertRaises(CrossTaskReferenceError):
            self.rsm.link_evidence(idempotency_key="bad-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")

    def test_event_log_is_append_only(self):
        event = self.rsm.get_events(task_id=self.task["task_id"])[0]
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.connection.execute("UPDATE events SET reason = 'tampered' WHERE event_id = ?", (event["event_id"],))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.connection.execute("DELETE FROM events WHERE event_id = ?", (event["event_id"],))

    def test_projection_tampering_is_detected_by_replay(self):
        item = self.add_item()
        self.store.connection.execute("UPDATE items SET content = 'tampered' WHERE item_id = ?", (item["item_id"],))
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_connection_pragmas_are_applied(self):
        self.assertEqual(self.store.connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(self.store.connection.execute("PRAGMA synchronous").fetchone()[0], 2)
        self.assertEqual(self.store.connection.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        connection = self.store.new_connection()
        try:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA synchronous").fetchone()[0], 2)
            self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 5000)
        finally:
            connection.close()

    def test_failed_transition_leaves_no_event(self):
        item = self.add_item()
        before = len(self.rsm.get_events(task_id=self.task["task_id"]))
        with self.assertRaises(InvalidTransition):
            self.rsm.apply_transition(idempotency_key="bad", item_id=item["item_id"], expected_version=1, target_status="CONFIRMED", reason="invalid")
        self.assertEqual(len(self.rsm.get_events(task_id=self.task["task_id"])), before)

    def test_file_backed_wal_and_concurrent_version_check(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/rsm.sqlite"
            first_store = SQLiteStore(path)
            first = ReasoningStateManager(first_store, FixedClock())
            task = first.create_task(idempotency_key="task", title="Concurrent")
            item = first.add_item(idempotency_key="item", task_id=task["task_id"], item_type="HYPOTHESIS", content="claim")
            second_store = SQLiteStore(path)
            second = ReasoningStateManager(second_store, FixedClock())
            self.assertEqual(first_store.connection.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            first.apply_transition(idempotency_key="first-review", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="first")
            with self.assertRaises(VersionConflict):
                second.apply_transition(idempotency_key="second-review", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="second")
            first_store.close()
            second_store.close()

    def test_get_item_reads_item_and_links_from_one_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/get-item-snapshot.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="snap-task", title="Snapshot")
            item = setup.add_item(idempotency_key="snap-item", task_id=task["task_id"], item_type="FACT", content="claim")
            evidence = setup.add_evidence(idempotency_key="snap-evidence", task_id=task["task_id"], kind="TEST_RESULT", content="observed")
            setup.link_evidence(idempotency_key="snap-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="SUPPORTS", created_by="tester")
            setup_store.close()

            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            late_evidence = writer.add_evidence(idempotency_key="snap-late-evidence", task_id=task["task_id"], kind="TEST_RESULT", content="late")
            errors = []

            def link_during_read():
                try:
                    writer.link_evidence(idempotency_key="snap-late-link", item_id=item["item_id"], evidence_id=late_evidence["evidence_id"], relation="CONTEXT", created_by="tester")
                except Exception as exc:
                    errors.append(exc)

            wrapped = BeforeSelectConnection(reader_store.connection, "FROM item_evidence", link_during_read)
            reader_store.connection = wrapped
            try:
                result = reader.get_item(item["item_id"])
            finally:
                reader_store.close()
                writer_store.close()

            self.assertEqual(errors, [])
            self.assertTrue(wrapped.interleaved)
            self.assertEqual(result["item_id"], item["item_id"])
            self.assertEqual(result["version"], item["version"])
            self.assertEqual([link["evidence_id"] for link in result["evidence"]], [evidence["evidence_id"]])

            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            persisted = check.get_item(item["item_id"])
            check_store.close()
            self.assertEqual(len(persisted["evidence"]), 2)

    def test_list_items_reads_task_check_and_rows_from_one_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/list-items-snapshot.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="snap-task", title="Snapshot")
            first = setup.add_item(idempotency_key="snap-item-1", task_id=task["task_id"], item_type="FACT", content="first")
            setup_store.close()

            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            errors = []

            def add_during_read():
                try:
                    writer.add_item(idempotency_key="snap-item-2", task_id=task["task_id"], item_type="FACT", content="second")
                except Exception as exc:
                    errors.append(exc)

            wrapped = BeforeSelectConnection(reader_store.connection, "FROM items WHERE task_id", add_during_read)
            reader_store.connection = wrapped
            try:
                result = reader.list_items(task_id=task["task_id"])
            finally:
                reader_store.close()
                writer_store.close()

            self.assertEqual(errors, [])
            self.assertTrue(wrapped.interleaved)
            self.assertEqual([entry["item_id"] for entry in result], [first["item_id"]])

            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            persisted = check.list_items(task_id=task["task_id"])
            check_store.close()
            self.assertEqual(len(persisted), 2)

    def test_propose_transition_validates_refs_from_one_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/propose-snapshot.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="snap-task", title="Snapshot")
            item = setup.add_item(idempotency_key="snap-item", task_id=task["task_id"], item_type="HYPOTHESIS", content="claim")
            setup_store.close()

            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            errors = []

            def add_evidence_during_read():
                try:
                    writer.add_evidence(idempotency_key="snap-late-evidence", task_id=task["task_id"], kind="TEST_RESULT", content="late")
                except Exception as exc:
                    errors.append(exc)

            wrapped = BeforeSelectConnection(reader_store.connection, "FROM evidence WHERE evidence_id", add_evidence_during_read)
            reader_store.connection = wrapped
            from rsm import core as rsm_core

            real_new_id = rsm_core._new_id
            issued = []

            def controlled_new_id():
                if not issued:
                    issued.append(True)
                    return "mid-read-evidence"
                return real_new_id()

            try:
                with mock.patch("rsm.core._new_id", side_effect=controlled_new_id):
                    with self.assertRaises(EvidenceNotFound):
                        reader.propose_transition(item_id=item["item_id"], target_status="UNDER_REVIEW", reason="review", evidence_refs=("mid-read-evidence",))
            finally:
                reader_store.close()
                writer_store.close()

            self.assertEqual(errors, [])
            self.assertTrue(wrapped.interleaved)
            self.assertEqual(issued, [True])

            check_store = SQLiteStore(path)
            try:
                persisted = check_store.connection.execute("SELECT COUNT(*) FROM evidence WHERE evidence_id = 'mid-read-evidence'").fetchone()[0]
            finally:
                check_store.close()
            self.assertEqual(persisted, 1)

    def test_replay_rejects_each_manipulated_event_header(self):
        item = self.add_item()
        other_task = self.rsm.create_task(idempotency_key="header-task-2", title="Header target")
        event = self.rsm.get_events(task_id=self.task["task_id"], item_id=item["item_id"])[0]
        fields = {
            "task_id": other_task["task_id"],
            "aggregate_id": "wrong-aggregate",
            "aggregate_type": "EVIDENCE",
            "event_type": "EVIDENCE_CREATED",
            "previous_status": "ACTIVE",
            "new_status": "CONFIRMED",
            "previous_version": 9,
            "new_version": 10,
            "reason": "tampered reason",
            "evidence_refs_json": '["wrong-evidence"]',
            "created_at": "2020-01-01T00:00:00+00:00",
        }
        for field, value in fields.items():
            with self.subTest(field=field):
                self.store.connection.execute("DROP TRIGGER events_no_update")
                try:
                    self.store.connection.execute(f"UPDATE events SET {field} = ? WHERE event_id = ?", (value, event["event_id"]))
                    with self.assertRaises(IntegrityViolation):
                        self.rsm.verify_replay(self.task["task_id"])
                    self.store.connection.execute("UPDATE events SET {} = ? WHERE event_id = ?".format(field), (event[field], event["event_id"]))
                finally:
                    self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")

    def test_replay_requires_task_created_as_first_event(self):
        item = self.add_item()
        self.store.connection.execute("DROP TRIGGER events_no_delete")
        self.store.connection.execute("DELETE FROM events WHERE event_type = 'TASK_CREATED'")
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_parallel_identical_writes_are_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/parallel.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="task", title="Parallel")
            setup_store.close()
            barrier = threading.Barrier(2)
            results = []
            errors = []

            def write():
                store = SQLiteStore(path)
                try:
                    manager = ReasoningStateManager(store, FixedClock())
                    barrier.wait()
                    results.append(manager.add_item(idempotency_key="same-key", task_id=task["task_id"], item_type="FACT", content="same"))
                except Exception as exc:  # test collects both worker outcomes
                    errors.append(exc)
                finally:
                    store.close()

            threads = [threading.Thread(target=write) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            self.assertEqual(results[0], results[1])
            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            events = check.get_events(task_id=task["task_id"])
            self.assertEqual(len([event for event in events if event["event_type"] == "ITEM_CREATED"]), 1)
            check_store.close()

    def test_failure_after_projection_update_rolls_back_everything(self):
        item = self.add_item()
        before_item = self.rsm.get_item(item["item_id"])
        before_events = self.rsm.get_events(task_id=self.task["task_id"])
        self.store.connection.execute("CREATE TRIGGER fail_event_insert BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT, 'injected event failure'); END")
        with self.assertRaises(StorageError):
            self.rsm.apply_transition(idempotency_key="injected", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="inspect")
        self.store.connection.execute("DROP TRIGGER fail_event_insert")
        self.assertEqual(self.rsm.get_item(item["item_id"]), before_item)
        self.assertEqual(self.rsm.get_events(task_id=self.task["task_id"]), before_events)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records WHERE idempotency_key = 'injected'").fetchone()[0], 0)

    def test_sqlite_rejects_direct_cross_task_reference(self):
        other = self.rsm.create_task(idempotency_key="task-2", title="Other")
        item = self.add_item()
        evidence = self.rsm.add_evidence(idempotency_key="e-2", task_id=other["task_id"], kind="OBSERVATION", content="other")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.connection.execute("INSERT INTO item_evidence VALUES (?, ?, ?, ?, ?, ?, ?)", (item["item_id"], item["task_id"], evidence["evidence_id"], other["task_id"], "CONTEXT", "now", "test"))

    def test_sqlite_rejects_direct_cross_task_event_aggregates(self):
        cases = ("TASK", "ITEM", "EVIDENCE", "ITEM_EVIDENCE")
        for aggregate_type in cases:
            with self.subTest(aggregate_type=aggregate_type):
                store = SQLiteStore(":memory:")
                manager = ReasoningStateManager(store, FixedClock())
                task_a = manager.create_task(idempotency_key="event-a", title="A")
                task_b = manager.create_task(idempotency_key="event-b", title="B")
                item_b = manager.add_item(idempotency_key="event-item-b", task_id=task_b["task_id"], item_type="FACT", content="B")
                evidence_b = manager.add_evidence(idempotency_key="event-evidence-b", task_id=task_b["task_id"], kind="TEST", content="B")
                manager.link_evidence(idempotency_key="event-link-b", item_id=item_b["item_id"], evidence_id=evidence_b["evidence_id"], relation="CONTEXT")
                aggregate_id = {"TASK": task_b["task_id"], "ITEM": item_b["item_id"], "EVIDENCE": evidence_b["evidence_id"], "ITEM_EVIDENCE": item_b["item_id"]}[aggregate_type]
                payload = {"item_evidence": {"item_id": item_b["item_id"], "evidence_id": evidence_b["evidence_id"]}} if aggregate_type == "ITEM_EVIDENCE" else {}
                next_seq = store.connection.execute("SELECT last_event_seq + 1 FROM tasks WHERE task_id = ?", (task_a["task_id"],)).fetchone()[0]
                with self.assertRaises(sqlite3.IntegrityError):
                    store.connection.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (f"cross-{aggregate_type}", task_a["task_id"], next_seq, aggregate_type, aggregate_id, f"{aggregate_type}_CREATED", None, None, None, None, "direct", "[]", json.dumps(payload), "now"))
                store.close()

    def _assert_bad_payload(self, payload):
        store = SQLiteStore(":memory:")
        manager = ReasoningStateManager(store, FixedClock())
        task = manager.create_task(idempotency_key="payload-task", title="Payload")
        item = manager.add_item(idempotency_key="payload-item", task_id=task["task_id"], item_type="FACT", content="claim")
        store.connection.execute("DROP TRIGGER events_no_update")
        event_id = manager.get_events(task_id=task["task_id"], item_id=item["item_id"])[0]["event_id"]
        store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", (payload, event_id))
        try:
            with self.assertRaises(IntegrityViolation):
                manager.verify_replay(task["task_id"])
        finally:
            store.close()

    def test_replay_rejects_invalid_json_payload(self):
        self._assert_bad_payload("{")

    def test_replay_rejects_wrong_payload_top_level_types(self):
        for payload in ("[]", '"text"', "null", "123"):
            with self.subTest(payload=payload):
                self._assert_bad_payload(payload)

    def test_replay_rejects_missing_and_wrong_type_fields(self):
        store = SQLiteStore(":memory:")
        manager = ReasoningStateManager(store, FixedClock())
        task = manager.create_task(idempotency_key="field-task", title="Fields")
        item = manager.add_item(idempotency_key="field-item", task_id=task["task_id"], item_type="FACT", content="claim")
        event = manager.get_events(task_id=task["task_id"], item_id=item["item_id"])[0]
        payload = json.loads(event["payload_json"])
        store.connection.execute("DROP TRIGGER events_no_update")
        payload.pop("item")
        store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", (json.dumps(payload), event["event_id"]))
        with self.assertRaises(IntegrityViolation):
            manager.verify_replay(task["task_id"])
        store.close()

        store = SQLiteStore(":memory:")
        manager = ReasoningStateManager(store, FixedClock())
        task = manager.create_task(idempotency_key="type-task", title="Types")
        item = manager.add_item(idempotency_key="type-item", task_id=task["task_id"], item_type="FACT", content="claim")
        event = manager.get_events(task_id=task["task_id"], item_id=item["item_id"])[0]
        payload = json.loads(event["payload_json"])
        payload["event"]["evidence_refs"] = {}
        store.connection.execute("DROP TRIGGER events_no_update")
        store.connection.execute("UPDATE events SET payload_json = ?, evidence_refs_json = '{}' WHERE event_id = ?", (json.dumps(payload), event["event_id"]))
        with self.assertRaises(IntegrityViolation):
            manager.verify_replay(task["task_id"])
        store.close()

    def _assert_bad_item_evidence_payload(self, mutate):
        store = SQLiteStore(":memory:")
        manager = ReasoningStateManager(store, FixedClock())
        task = manager.create_task(idempotency_key="link-payload-task", title="Link payload")
        item = manager.add_item(idempotency_key="link-payload-item", task_id=task["task_id"], item_type="FACT", content="claim")
        evidence = manager.add_evidence(idempotency_key="link-payload-evidence", task_id=task["task_id"], kind="TEST", content="evidence")
        manager.link_evidence(idempotency_key="link-payload-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")
        event = manager.get_events(task_id=task["task_id"], item_id=item["item_id"])[-1]
        payload = json.loads(event["payload_json"])
        mutate(payload["item_evidence"])
        store.connection.execute("DROP TRIGGER events_no_update")
        store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", (json.dumps(payload), event["event_id"]))
        try:
            with self.assertRaises(IntegrityViolation):
                manager.verify_replay(task["task_id"])
        finally:
            store.close()

    def test_replay_rejects_missing_item_evidence_item_id(self):
        self._assert_bad_item_evidence_payload(lambda link: link.pop("item_id"))

    def test_replay_rejects_missing_item_evidence_evidence_id(self):
        self._assert_bad_item_evidence_payload(lambda link: link.pop("evidence_id"))

    def test_replay_rejects_missing_item_evidence_relation(self):
        self._assert_bad_item_evidence_payload(lambda link: link.pop("relation"))

    def test_replay_rejects_wrong_item_evidence_field_types(self):
        for field, value in (("item_id", 42), ("evidence_id", []), ("relation", {"bad": True})):
            with self.subTest(field=field):
                self._assert_bad_item_evidence_payload(lambda link, field=field, value=value: link.__setitem__(field, value))

    def test_replay_rejects_structurally_invalid_item_evidence(self):
        self._assert_bad_item_evidence_payload(lambda payload: payload.clear())

    def test_apply_transition_rejects_unknown_evidence_without_mutation(self):
        item = self.add_item("FACT")
        before_item = self.rsm.get_item(item["item_id"])
        before_events = self.rsm.get_events(task_id=self.task["task_id"])
        with self.assertRaises(EvidenceNotFound):
            self.rsm.apply_transition(idempotency_key="unknown-evidence", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="inspect", evidence_refs=("does-not-exist",))
        self.assertEqual(self.rsm.get_item(item["item_id"]), before_item)
        self.assertEqual(self.rsm.get_events(task_id=self.task["task_id"]), before_events)
        self.assertEqual(self.store.connection.execute("SELECT last_event_seq FROM tasks WHERE task_id = ?", (self.task["task_id"],)).fetchone()[0], before_events[-1]["event_seq"])

    def test_replay_uses_one_consistent_read_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/snapshot.sqlite"
            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            task = reader.create_task(idempotency_key="snapshot-task", title="Snapshot")
            item = reader.add_item(idempotency_key="snapshot-item", task_id=task["task_id"], item_type="FACT", content="claim")
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())

            def mutate_after_task_read():
                writer.apply_transition(idempotency_key="snapshot-transition", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="concurrent")

            reader_store.connection = InterleavingConnection(reader_store.connection, mutate_after_task_read)
            try:
                result = reader.verify_replay(task["task_id"])
                self.assertTrue(result.consistent)
            finally:
                reader_store.close()
                writer_store.close()

    def test_parallel_competing_transitions_have_one_winner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/competing.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="competing-task", title="Competing")
            item = setup.add_item(idempotency_key="competing-item", task_id=task["task_id"], item_type="FACT", content="claim")
            setup_store.close()
            barrier = threading.Barrier(2)
            outcomes = []
            errors = []
            errors = []

            def transition(reason):
                store = SQLiteStore(path)
                try:
                    manager = ReasoningStateManager(store, FixedClock())
                    barrier.wait()
                    manager.apply_transition(idempotency_key=f"competing-{reason}", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason=reason)
                    outcomes.append("success")
                except VersionConflict:
                    outcomes.append("version_conflict")
                finally:
                    store.close()

            threads = [threading.Thread(target=transition, args=(reason,)) for reason in ("one", "two")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertCountEqual(outcomes, ["success", "version_conflict"])
            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            current = check.get_item(item["item_id"])
            events = check.get_events(task_id=task["task_id"])
            self.assertEqual(current["version"], 2)
            self.assertEqual(len([event for event in events if event["event_type"] == "ITEM_TRANSITIONED"]), 1)
            check_store.close()

    def test_failure_after_event_insert_rolls_back_everything(self):
        item = self.add_item()
        before_item = self.rsm.get_item(item["item_id"])
        before_events = self.rsm.get_events(task_id=self.task["task_id"])
        self.store.connection.execute("CREATE TRIGGER fail_idempotency_insert BEFORE INSERT ON idempotency_records BEGIN SELECT RAISE(ABORT, 'injected idempotency failure'); END")
        with self.assertRaises(StorageError):
            self.rsm.apply_transition(idempotency_key="after-event", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="inspect")
        self.store.connection.execute("DROP TRIGGER fail_idempotency_insert")
        self.assertEqual(self.rsm.get_item(item["item_id"]), before_item)
        self.assertEqual(self.rsm.get_events(task_id=self.task["task_id"]), before_events)
        self.assertEqual(self.store.connection.execute("SELECT last_event_seq FROM tasks WHERE task_id = ?", (self.task["task_id"],)).fetchone()[0], before_events[-1]["event_seq"])
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records WHERE idempotency_key = 'after-event'").fetchone()[0], 0)
        self.rsm.apply_transition(idempotency_key="after-event-retry", item_id=item["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="retry")

    def test_transition_matrix_matches_independent_specification(self):
        statuses = ("ACTIVE", "UNDER_REVIEW", "CONFIRMED", "REJECTED", "INVALIDATED", "RESOLVED")
        for item_type, allowed in EXPECTED_TRANSITIONS.items():
            for source, path in REACHABLE_PATHS[item_type].items():
                for target in statuses:
                    if source == target:
                        expected_allowed = False
                    else:
                        expected_allowed = (source, target) in allowed
                    with self.subTest(item_type=item_type, source=source, target=target):
                        item = self.rsm.add_item(idempotency_key=f"matrix-{item_type}-{source}-{target}", task_id=self.task["task_id"], item_type=item_type, content="matrix")
                        current_version = 1
                        for step, next_status in enumerate(path, 1):
                            self.rsm.apply_transition(idempotency_key=f"path-{item['item_id']}-{step}", item_id=item["item_id"], expected_version=current_version, target_status=next_status, reason="path")
                            current_version += 1
                        try:
                            self.rsm.apply_transition(idempotency_key=f"matrix-apply-{item['item_id']}", item_id=item["item_id"], expected_version=current_version, target_status=target, reason="matrix")
                        except InvalidTransition:
                            actual_allowed = False
                        else:
                            actual_allowed = True
                        self.assertEqual(actual_allowed, expected_allowed)

    def test_replay_rejects_second_task_created(self):
        item = self.add_item()
        first_event = self.rsm.get_events(task_id=self.task["task_id"], after_sequence=0, limit=1)[0]
        second_event = self.rsm.get_events(task_id=self.task["task_id"], after_sequence=1, limit=1)[0]
        payload = json.loads(first_event["payload_json"])
        payload["task"]["last_event_seq"] = 2
        payload["event"]["event_type"] = "TASK_CREATED"
        payload["event"]["aggregate_type"] = "TASK"
        payload["event"]["aggregate_id"] = self.task["task_id"]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        self.store.connection.execute("UPDATE events SET aggregate_type = 'TASK', aggregate_id = ?, event_type = 'TASK_CREATED', previous_status = NULL, new_status = NULL, previous_version = NULL, new_version = NULL, reason = 'task created', evidence_refs_json = '[]', payload_json = ?, created_at = ? WHERE event_id = ?", (self.task["task_id"], json.dumps(payload), first_event["created_at"], second_event["event_id"]))
        self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_replay_rejects_wrong_event_type_at_sequence_one(self):
        self.store.connection.execute("DROP TRIGGER events_no_update")
        self.store.connection.execute("UPDATE events SET event_type = 'ITEM_CREATED' WHERE event_seq = 1")
        self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_replay_rejects_internal_and_terminal_event_gaps(self):
        item = self.add_item()
        evidence = self.add_evidence()
        self.rsm.link_evidence(idempotency_key="gap-link", item_id=item["item_id"], evidence_id=evidence["evidence_id"], relation="CONTEXT")
        self.store.connection.execute("DROP TRIGGER events_no_delete")
        self.store.connection.execute("DELETE FROM events WHERE event_seq = 2")
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

        store = SQLiteStore(":memory:")
        manager = ReasoningStateManager(store, FixedClock())
        task = manager.create_task(idempotency_key="terminal-gap-task", title="Gap")
        manager.add_item(idempotency_key="terminal-gap-item", task_id=task["task_id"], item_type="FACT", content="claim")
        store.connection.execute("DROP TRIGGER events_no_delete")
        store.connection.execute("DELETE FROM events WHERE event_seq = 2")
        with self.assertRaises(IntegrityViolation):
            manager.verify_replay(task["task_id"])
        store.close()

    def test_relationship_lifecycle_snapshot_replay_and_impact(self):
        source = self.rsm.add_item(idempotency_key="relationship-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="relationship-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        relationship = self.rsm.create_relationship(idempotency_key="relationship-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
        self.assertEqual(relationship["relationship_version"], 1)
        self.assertEqual(self.rsm.get_relationship(relationship["relationship_id"]), relationship)
        self.assertEqual(self.rsm.get_potential_impact_candidates(item_id=target["item_id"]), [{"affected_item_id": source["item_id"], "relationship_id": relationship["relationship_id"], "changed_item_role": "target", "impact_kind": "POTENTIAL_DIRECT_CANDIDATE"}])

        changed = self.rsm.change_relationship(idempotency_key="relationship-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="explicit prerequisite", actor="reviewer")
        self.assertEqual(changed["relationship_id"], relationship["relationship_id"])
        self.assertEqual(changed["relationship_version"], 2)
        self.assertEqual((changed["source_item_id"], changed["target_item_id"]), (source["item_id"], target["item_id"]))

        revoked = self.rsm.revoke_relationship(idempotency_key="relationship-revoke", relationship_id=relationship["relationship_id"], expected_version=2, reason="no longer needed", actor="reviewer")
        self.assertEqual(revoked["status"], "REVOKED")
        self.assertEqual(revoked["relationship_version"], 3)
        self.assertEqual(self.rsm.get_potential_impact_candidates(item_id=target["item_id"]), [])
        snapshot = self.rsm.get_snapshot(self.task["task_id"])
        self.assertEqual(snapshot.relationships, (revoked,))
        self.assertTrue(self.rsm.verify_replay(self.task["task_id"]).consistent)

    def test_relationships_are_canonical_and_cross_class_change_is_rejected(self):
        first = self.rsm.add_item(idempotency_key="canonical-first", task_id=self.task["task_id"], item_type="FACT", content="first")
        second = self.rsm.add_item(idempotency_key="canonical-second", task_id=self.task["task_id"], item_type="FACT", content="second")
        relation = self.rsm.create_relationship(idempotency_key="canonical-create", source_item_id=second["item_id"], target_item_id=first["item_id"], relation_type="CONTRADICTS", reason="conflict", actor="tester")
        self.assertLess(relation["source_item_id"], relation["target_item_id"])
        with self.assertRaises(InvalidRelationshipChange):
            self.rsm.change_relationship(idempotency_key="canonical-invalid", relationship_id=relation["relationship_id"], expected_version=1, relation_type="DEPENDS_ON", reason="direction", actor="tester")

    def test_relationship_event_filter_uses_both_historical_endpoints(self):
        source = self.rsm.add_item(idempotency_key="events-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="events-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        relation = self.rsm.create_relationship(idempotency_key="events-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
        self.rsm.revoke_relationship(idempotency_key="events-revoke", relationship_id=relation["relationship_id"], expected_version=1, reason="removed", actor="tester")
        source_events = self.rsm.get_events(task_id=self.task["task_id"], item_id=source["item_id"])
        target_events = self.rsm.get_events(task_id=self.task["task_id"], item_id=target["item_id"])
        self.assertEqual([event["event_type"] for event in source_events].count("RELATIONSHIP_CREATED"), 1)
        self.assertEqual([event["event_type"] for event in source_events].count("RELATIONSHIP_REVOKED"), 1)
        self.assertEqual([event["event_type"] for event in target_events].count("RELATIONSHIP_CREATED"), 1)
        self.assertEqual([event["event_type"] for event in target_events].count("RELATIONSHIP_REVOKED"), 1)

    def test_relationship_actor_reason_validation_and_trimming(self):
        source = self.rsm.add_item(idempotency_key="actor-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="actor-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        for value in (None, 42, []):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.rsm.create_relationship(idempotency_key=f"actor-type-{repr(value)}", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="RELATES_TO", reason="reason", actor=value)
        for field in ("reason", "actor"):
            with self.subTest(field=field):
                kwargs = {"reason": "reason", "actor": "actor", field: "   "}
                with self.assertRaises(ValidationError):
                    self.rsm.create_relationship(idempotency_key=f"actor-space-{field}", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="RELATES_TO", **kwargs)
        created = self.rsm.create_relationship(idempotency_key="actor-trimmed", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="  reason  ", actor="  actor  ")
        self.assertEqual(created["created_by"], "actor")
        event = self.rsm.get_events(task_id=self.task["task_id"], item_id=source["item_id"])[-1]
        payload = json.loads(event["payload_json"])
        self.assertEqual(payload["event"]["reason"], "reason")
        self.assertEqual(payload["event"]["actor"], "actor")

    def test_relationship_impact_response_has_exactly_four_fields(self):
        source = self.rsm.add_item(idempotency_key="impact-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="impact-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        self.rsm.create_relationship(idempotency_key="impact-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
        result = self.rsm.get_potential_impact_candidates(item_id=target["item_id"])[0]
        self.assertEqual(set(result), {"affected_item_id", "relationship_id", "changed_item_role", "impact_kind"})

    def test_relationship_replay_rejects_changed_endpoints_and_duplicate_identity(self):
        source = self.rsm.add_item(idempotency_key="replay-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="replay-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        relation = self.rsm.create_relationship(idempotency_key="replay-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
        self.rsm.change_relationship(idempotency_key="replay-change", relationship_id=relation["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="requires", actor="tester")
        event = self.rsm.get_events(task_id=self.task["task_id"], item_id=source["item_id"])[-1]
        payload = json.loads(event["payload_json"])
        payload["relationship"]["target_item_id"] = source["item_id"]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        self.store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", (json.dumps(payload), event["event_id"]))
        self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_relationship_duplicate_idempotency_cross_task_and_recreate_after_revoke(self):
        source = self.rsm.add_item(idempotency_key="duplicate-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="duplicate-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        first = self.rsm.create_relationship(idempotency_key="duplicate-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="RELATES_TO", reason="link", actor="tester")
        self.assertEqual(first, self.rsm.create_relationship(idempotency_key="duplicate-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="RELATES_TO", reason="link", actor="tester"))
        with self.assertRaises(DuplicateRelationship):
            self.rsm.create_relationship(idempotency_key="duplicate-other", source_item_id=target["item_id"], target_item_id=source["item_id"], relation_type="RELATES_TO", reason="duplicate", actor="tester")
        with self.assertRaises(IdempotencyConflict):
            self.rsm.create_relationship(idempotency_key="duplicate-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="CONTRADICTS", reason="changed", actor="tester")
        self.rsm.revoke_relationship(idempotency_key="duplicate-revoke", relationship_id=first["relationship_id"], expected_version=1, reason="removed", actor="tester")
        second = self.rsm.create_relationship(idempotency_key="duplicate-recreate", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="RELATES_TO", reason="recreated", actor="tester")
        self.assertNotEqual(first["relationship_id"], second["relationship_id"])
        self.assertTrue(self.rsm.verify_replay(self.task["task_id"]).consistent)

    def test_relationship_cross_task_and_terminal_items_are_handled(self):
        other_task = self.rsm.create_task(idempotency_key="relationship-other-task", title="Other")
        source = self.rsm.add_item(idempotency_key="terminal-source", task_id=self.task["task_id"], item_type="DECISION", content="source")
        target = self.rsm.add_item(idempotency_key="terminal-target", task_id=self.task["task_id"], item_type="DECISION", content="target")
        self.rsm.apply_transition(idempotency_key="terminal-review-source", item_id=source["item_id"], expected_version=1, target_status="UNDER_REVIEW", reason="review")
        self.rsm.apply_transition(idempotency_key="terminal-confirm-source", item_id=source["item_id"], expected_version=2, target_status="CONFIRMED", reason="confirm")
        foreign = self.rsm.add_item(idempotency_key="foreign-item", task_id=other_task["task_id"], item_type="FACT", content="foreign")
        with self.assertRaises(CrossTaskReferenceError):
            self.rsm.create_relationship(idempotency_key="cross-task-relationship", source_item_id=source["item_id"], target_item_id=foreign["item_id"], relation_type="DEPENDS_ON", reason="cross", actor="tester")
        relationship = self.rsm.create_relationship(idempotency_key="terminal-relationship", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="REQUIRES", reason="terminal is structural", actor="tester")
        self.assertEqual(relationship["status"], "ACTIVE")

    def test_relationship_replay_rejects_previous_header_mismatch(self):
        source = self.rsm.add_item(idempotency_key="header-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="header-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        relationship = self.rsm.create_relationship(idempotency_key="header-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
        self.rsm.change_relationship(idempotency_key="header-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="requirement", actor="tester")
        event = self.rsm.get_events(task_id=self.task["task_id"], item_id=source["item_id"])[-1]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        self.store.connection.execute("UPDATE events SET previous_version = 99 WHERE event_id = ?", (event["event_id"],))
        self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_parallel_relationship_creates_have_one_winner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/relationships.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="parallel-task", title="Parallel")
            source = setup.add_item(idempotency_key="parallel-source", task_id=task["task_id"], item_type="FACT", content="source")
            target = setup.add_item(idempotency_key="parallel-target", task_id=task["task_id"], item_type="FACT", content="target")
            setup_store.close()
            barrier = threading.Barrier(2)
            outcomes = []
            errors = []

            def create(key):
                store = SQLiteStore(path)
                try:
                    manager = ReasoningStateManager(store, FixedClock())
                    barrier.wait()
                    manager.create_relationship(idempotency_key=key, source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="parallel", actor="tester")
                    outcomes.append("success")
                except DuplicateRelationship:
                    outcomes.append("duplicate")
                except Exception as exc:
                    errors.append(exc)
                finally:
                    store.close()

            threads = [threading.Thread(target=create, args=(f"parallel-create-{index}",)) for index in (1, 2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertCountEqual(outcomes, ["success", "duplicate"])
            self.assertEqual(errors, [])
            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            self.assertEqual(len(check.list_relationships(task_id=task["task_id"])), 1)
            self.assertTrue(check.verify_replay(task["task_id"]).consistent)
            check_store.close()

    def test_parallel_store_initialization_collects_all_thread_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/parallel-initialize.sqlite"
            errors = []
            lock = threading.Lock()

            def open_store():
                store = None
                try:
                    store = SQLiteStore(path)
                except Exception as exc:
                    with lock:
                        errors.append(exc)
                finally:
                    if store is not None:
                        store.close()

            threads = [threading.Thread(target=open_store) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])

    def test_phase1_database_is_migrated_additively(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/phase1.sqlite"
            connection = sqlite3.connect(path)
            connection.executescript("""
                PRAGMA foreign_keys = ON;
                CREATE TABLE tasks (task_id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_event_seq INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE items (item_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, item_type TEXT NOT NULL, status TEXT NOT NULL, content TEXT NOT NULL, content_revision INTEGER NOT NULL DEFAULT 1, metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1, UNIQUE(item_id, task_id), FOREIGN KEY(task_id) REFERENCES tasks(task_id));
                CREATE TABLE evidence (evidence_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, kind TEXT NOT NULL, locator TEXT, content TEXT NOT NULL, content_hash TEXT NOT NULL, provenance_json TEXT NOT NULL DEFAULT '{}', metadata_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, UNIQUE(evidence_id, task_id), FOREIGN KEY(task_id) REFERENCES tasks(task_id));
                CREATE TABLE item_evidence (item_id TEXT NOT NULL, item_task_id TEXT NOT NULL, evidence_id TEXT NOT NULL, evidence_task_id TEXT NOT NULL, relation TEXT NOT NULL, created_at TEXT NOT NULL, created_by TEXT, PRIMARY KEY(item_id, evidence_id, relation), FOREIGN KEY(item_id, item_task_id) REFERENCES items(item_id, task_id), FOREIGN KEY(evidence_id, evidence_task_id) REFERENCES evidence(evidence_id, task_id));
                CREATE TABLE events (event_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, event_seq INTEGER NOT NULL, aggregate_type TEXT NOT NULL, aggregate_id TEXT NOT NULL, event_type TEXT NOT NULL, previous_status TEXT, new_status TEXT, previous_version INTEGER, new_version INTEGER, reason TEXT NOT NULL, evidence_refs_json TEXT NOT NULL DEFAULT '[]', payload_json TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(task_id, event_seq), FOREIGN KEY(task_id) REFERENCES tasks(task_id));
                CREATE TABLE idempotency_records (operation TEXT NOT NULL, idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL, response_json TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(operation, idempotency_key));
            """)
            task_id = "phase1-task"
            item_id = "phase1-item"
            now = "2026-12-19T00:00:00+00:00"
            task = {"task_id": task_id, "title": "legacy", "status": "ACTIVE", "created_at": now, "updated_at": now, "last_event_seq": 1}
            item = {"item_id": item_id, "task_id": task_id, "item_type": "FACT", "status": "ACTIVE", "content": "legacy claim", "content_revision": 1, "metadata": {}, "created_at": now, "updated_at": now, "version": 1}
            connection.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)", (task_id, "legacy", "ACTIVE", now, now, 2))
            connection.execute("INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (item_id, task_id, "FACT", "ACTIVE", "legacy claim", 1, "{}", now, now, 1))
            connection.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ("legacy-task-event", task_id, 1, "TASK", task_id, "TASK_CREATED", None, None, None, None, "created", "[]", json.dumps({"schema_version": 1, "task": task, "event": {"task_id": task_id, "aggregate_id": task_id, "aggregate_type": "TASK", "event_type": "TASK_CREATED", "previous_status": None, "new_status": None, "previous_version": None, "new_version": None, "reason": "created", "evidence_refs": [], "created_at": now}}), now))
            item_task = {**task, "last_event_seq": 2}
            connection.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", ("legacy-item-event", task_id, 2, "ITEM", item_id, "ITEM_CREATED", None, None, None, None, "created", "[]", json.dumps({"schema_version": 1, "item": item, "task": item_task, "event": {"task_id": task_id, "aggregate_id": item_id, "aggregate_type": "ITEM", "event_type": "ITEM_CREATED", "previous_status": None, "new_status": None, "previous_version": None, "new_version": None, "reason": "created", "evidence_refs": [], "created_at": now}}), now))
            connection.commit()
            connection.close()

            store = SQLiteStore(path)
            manager = ReasoningStateManager(store, FixedClock())
            target = manager.add_item(idempotency_key="migration-target", task_id=task_id, item_type="FACT", content="new target")
            relationship = manager.create_relationship(idempotency_key="migration-create", source_item_id=item_id, target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="migration", actor="tester")
            changed = manager.change_relationship(idempotency_key="migration-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="migration change", actor="tester")
            revoked = manager.revoke_relationship(idempotency_key="migration-revoke", relationship_id=relationship["relationship_id"], expected_version=2, reason="migration revoke", actor="tester")
            self.assertEqual(manager.get_item(item_id)["content"], "legacy claim")
            self.assertEqual(manager.get_events(task_id=task_id)[0]["event_id"], "legacy-task-event")
            self.assertEqual(manager.get_events(task_id=task_id)[1]["event_id"], "legacy-item-event")
            self.assertEqual(revoked["status"], "REVOKED")
            self.assertTrue(manager.verify_replay(task_id).consistent)
            self.assertEqual(store.connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            store.close()

    def test_relationship_replay_rejects_lifecycle_field_tampering(self):
        source = self.rsm.add_item(idempotency_key="tamper-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="tamper-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        relationship = self.rsm.create_relationship(idempotency_key="tamper-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="create", actor="creator")
        self.rsm.change_relationship(idempotency_key="tamper-change", relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="change", actor="changer")
        self.rsm.revoke_relationship(idempotency_key="tamper-revoke", relationship_id=relationship["relationship_id"], expected_version=2, reason="revoke", actor="revoker")
        events = self.rsm.get_events(task_id=self.task["task_id"])

        cases = (("RELATIONSHIP_CREATED", "updated_at", "bad"), ("RELATIONSHIP_CHANGED", "revoked_reason", "bad"), ("RELATIONSHIP_REVOKED", "relation_type", "DEPENDS_ON"), ("RELATIONSHIP_REVOKED", "created_by", "other"), ("RELATIONSHIP_REVOKED", "revoked_reason", ""))
        for event_type, field, value in cases:
            with self.subTest(event_type=event_type, field=field):
                event = next(event for event in events if event["event_type"] == event_type)
                payload = json.loads(event["payload_json"])
                payload["relationship"][field] = value
                self.store.connection.execute("DROP TRIGGER events_no_update")
                try:
                    self.store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", (json.dumps(payload), event["event_id"]))
                    with self.assertRaises(IntegrityViolation):
                        self.rsm.verify_replay(self.task["task_id"])
                finally:
                    self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")

    def test_relationship_actor_reason_boundaries(self):
        source = self.rsm.add_item(idempotency_key="bounds-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="bounds-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        accepted = self.rsm.create_relationship(idempotency_key="bounds-valid", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="RELATES_TO", reason="r" * 2000, actor="a" * 128)
        self.assertEqual(len(accepted["created_by"]), 128)
        for field, value in (("actor", "a" * 129), ("reason", "r" * 2001)):
            kwargs = {"actor": "actor", "reason": "reason", field: value}
            with self.subTest(field=field):
                with self.assertRaises(ValidationError):
                    self.rsm.create_relationship(idempotency_key=f"bounds-invalid-{field}", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", **kwargs)

    def test_replay_rejects_duplicate_active_identity_independent_of_index(self):
        source = self.rsm.add_item(idempotency_key="identity-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="identity-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        first = self.rsm.create_relationship(idempotency_key="identity-first", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="first", actor="tester")
        second_source = self.rsm.add_item(idempotency_key="identity-second-source", task_id=self.task["task_id"], item_type="FACT", content="other")
        second = self.rsm.create_relationship(idempotency_key="identity-second", source_item_id=second_source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="second", actor="tester")
        event = self.rsm.get_events(task_id=self.task["task_id"], item_id=second_source["item_id"])[-1]
        payload = json.loads(event["payload_json"])
        payload["relationship"]["source_item_id"] = first["source_item_id"]
        payload["relationship"]["source_item_task_id"] = first["source_item_task_id"]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        self.store.connection.execute("UPDATE events SET payload_json = ? WHERE event_id = ?", (json.dumps(payload), event["event_id"]))
        self.store.connection.execute("CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END")
        self.assertEqual(second["relationship_id"], event["aggregate_id"])
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.task["task_id"])

    def test_parallel_relationship_changes_have_one_winner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/relationship-changes.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="change-task", title="Change")
            source = setup.add_item(idempotency_key="change-source", task_id=task["task_id"], item_type="FACT", content="source")
            target = setup.add_item(idempotency_key="change-target", task_id=task["task_id"], item_type="FACT", content="target")
            relationship = setup.create_relationship(idempotency_key="change-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
            setup_store.close()
            barrier = threading.Barrier(2)
            outcomes = []
            errors = []

            def change(key):
                store = SQLiteStore(path)
                try:
                    manager = ReasoningStateManager(store, FixedClock())
                    barrier.wait()
                    manager.change_relationship(idempotency_key=key, relationship_id=relationship["relationship_id"], expected_version=1, relation_type="REQUIRES", reason="requirement", actor="tester")
                    outcomes.append("success")
                except VersionConflict:
                    outcomes.append("version_conflict")
                except Exception as exc:
                    errors.append(exc)
                finally:
                    store.close()

            threads = [threading.Thread(target=change, args=(f"change-{index}",)) for index in (1, 2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertCountEqual(outcomes, ["success", "version_conflict"])
            self.assertEqual(errors, [])
            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            self.assertTrue(check.verify_replay(task["task_id"]).consistent)
            self.assertEqual(len([event for event in check.get_events(task_id=task["task_id"]) if event["event_type"] == "RELATIONSHIP_CHANGED"]), 1)
            check_store.close()

    def test_parallel_relationship_revokes_have_one_winner(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/relationship-revokes.sqlite"
            setup_store = SQLiteStore(path)
            setup = ReasoningStateManager(setup_store, FixedClock())
            task = setup.create_task(idempotency_key="revoke-task", title="Revoke")
            source = setup.add_item(idempotency_key="revoke-source", task_id=task["task_id"], item_type="FACT", content="source")
            target = setup.add_item(idempotency_key="revoke-target", task_id=task["task_id"], item_type="FACT", content="target")
            relationship = setup.create_relationship(idempotency_key="revoke-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
            setup_store.close()
            barrier = threading.Barrier(2)
            outcomes = []
            errors = []

            def revoke(key):
                store = SQLiteStore(path)
                try:
                    manager = ReasoningStateManager(store, FixedClock())
                    barrier.wait()
                    manager.revoke_relationship(idempotency_key=key, relationship_id=relationship["relationship_id"], expected_version=1, reason="removed", actor="tester")
                    outcomes.append("success")
                except VersionConflict:
                    outcomes.append("version_conflict")
                except Exception as exc:
                    errors.append(exc)
                finally:
                    store.close()

            threads = [threading.Thread(target=revoke, args=(f"revoke-{index}",)) for index in (1, 2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertCountEqual(outcomes, ["success", "version_conflict"])
            self.assertEqual(errors, [])
            check_store = SQLiteStore(path)
            check = ReasoningStateManager(check_store, FixedClock())
            self.assertTrue(check.verify_replay(task["task_id"]).consistent)
            self.assertEqual(len([event for event in check.get_events(task_id=task["task_id"]) if event["event_type"] == "RELATIONSHIP_REVOKED"]), 1)
            check_store.close()

    def test_relationship_write_rolls_back_projection_event_cursor_and_idempotency(self):
        source = self.rsm.add_item(idempotency_key="rollback-source", task_id=self.task["task_id"], item_type="FACT", content="source")
        target = self.rsm.add_item(idempotency_key="rollback-target", task_id=self.task["task_id"], item_type="FACT", content="target")
        before_events = self.rsm.get_events(task_id=self.task["task_id"])
        before_cursor = self.store.connection.execute("SELECT last_event_seq FROM tasks WHERE task_id = ?", (self.task["task_id"],)).fetchone()[0]
        self.store.connection.execute("CREATE TRIGGER fail_relationship_idempotency BEFORE INSERT ON idempotency_records BEGIN SELECT RAISE(ABORT, 'injected relationship failure'); END")
        with self.assertRaises(StorageError):
            self.rsm.create_relationship(idempotency_key="rollback-relationship", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
        self.store.connection.execute("DROP TRIGGER fail_relationship_idempotency")
        self.assertEqual(self.rsm.list_relationships(task_id=self.task["task_id"]), [])
        self.assertEqual(self.rsm.get_events(task_id=self.task["task_id"]), before_events)
        self.assertEqual(self.store.connection.execute("SELECT last_event_seq FROM tasks WHERE task_id = ?", (self.task["task_id"],)).fetchone()[0], before_cursor)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records WHERE idempotency_key = 'rollback-relationship'").fetchone()[0], 0)

    def test_relationship_reads_use_one_consistent_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/relationship-snapshot.sqlite"
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            task = writer.create_task(idempotency_key="read-task", title="Read")
            source = writer.add_item(idempotency_key="read-source", task_id=task["task_id"], item_type="FACT", content="source")
            target = writer.add_item(idempotency_key="read-target", task_id=task["task_id"], item_type="FACT", content="target")
            relationship = writer.create_relationship(idempotency_key="read-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")
            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())

            def revoke():
                writer.revoke_relationship(idempotency_key="read-revoke", relationship_id=relationship["relationship_id"], expected_version=1, reason="removed", actor="tester")

            reader_store.connection = QueryInterleavingConnection(reader_store.connection, "SELECT * FROM relationships WHERE", revoke)
            listed = reader.list_relationships(task_id=task["task_id"])
            self.assertEqual(listed[0]["status"], "ACTIVE")
            reader_store.close()
            writer_store.close()

    def test_relationship_get_and_impact_reads_use_one_consistent_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/relationship-read-snapshots.sqlite"
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            task = writer.create_task(idempotency_key="read2-task", title="Read two")
            source = writer.add_item(idempotency_key="read2-source", task_id=task["task_id"], item_type="FACT", content="source")
            target = writer.add_item(idempotency_key="read2-target", task_id=task["task_id"], item_type="FACT", content="target")
            relationship = writer.create_relationship(idempotency_key="read2-create", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="DEPENDS_ON", reason="dependency", actor="tester")

            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())

            def revoke_for_get():
                writer.revoke_relationship(idempotency_key="read2-revoke-get", relationship_id=relationship["relationship_id"], expected_version=1, reason="removed", actor="tester")

            reader_store.connection = QueryInterleavingConnection(reader_store.connection, "SELECT * FROM relationships WHERE relationship_id", revoke_for_get)
            self.assertEqual(reader.get_relationship(relationship["relationship_id"])["status"], "ACTIVE")
            reader_store.close()

            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())

            def create_for_impact():
                writer.create_relationship(idempotency_key="read2-create-second", source_item_id=source["item_id"], target_item_id=target["item_id"], relation_type="REQUIRES", reason="requirement", actor="tester")

            reader_store.connection = QueryInterleavingConnection(reader_store.connection, "SELECT item_id, task_id FROM items WHERE item_id", create_for_impact)
            self.assertEqual(reader.get_potential_impact_candidates(item_id=target["item_id"]), [])
            reader_store.close()
            writer_store.close()


class AdvancingClock:
    """Clock, der pro now()-Aufruf um eine Sekunde weiterzählt."""

    def __init__(self) -> None:
        self.calls = 0

    def now(self) -> datetime:
        self.calls += 1
        return datetime(2026, 12, 19, tzinfo=timezone.utc) + timedelta(
            seconds=self.calls
        )


class ListTasksCoreTests(unittest.TestCase):
    """Core-Methode ``list_tasks`` (Keyset-Pagination, read-only)."""

    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())

    def tearDown(self) -> None:
        self.store.close()

    def _task_ids(self) -> list[str]:
        rows = self.store.connection.execute(
            "SELECT task_id FROM tasks ORDER BY created_at, task_id"
        ).fetchall()
        return [row[0] for row in rows]

    def _page_ids(self, page) -> list[str]:
        return [t["task_id"] for t in page.tasks]

    # -- Sortierung --------------------------------------------------------

    def test_same_created_at_sorted_by_task_id(self):
        # FixedClock: identische created_at für alle Tasks.
        ids = []
        for i in range(4):
            task = self.rsm.create_task(
                idempotency_key=f"k{i}", title=f"t{i}"
            )
            ids.append(task["task_id"])
        page = self.rsm.list_tasks(limit=10)
        self.assertEqual(self._page_ids(page), sorted(ids))
        self.assertFalse(page.has_more)

    def test_distinct_created_at_sorted_chronologically(self):
        store = SQLiteStore(":memory:")
        try:
            rsm = ReasoningStateManager(store, AdvancingClock())
            created = []
            for i in range(4):
                task = rsm.create_task(
                    idempotency_key=f"k{i}", title=f"t{i}"
                )
                created.append(task["task_id"])
            rows = store.connection.execute(
                "SELECT task_id, created_at FROM tasks"
            ).fetchall()
            expected = [r[0] for r in sorted(rows, key=lambda r: r[1])]
            page = rsm.list_tasks(limit=10)
            self.assertEqual(self._page_ids(page), expected)
            self.assertEqual(page.tasks[0]["created_at"], min(
                r[1] for r in rows
            ))
        finally:
            store.close()

    # -- Keyset-Pagination ---------------------------------------------------

    def test_keyset_pages_cover_all_rows_once(self):
        for i in range(5):
            self.rsm.create_task(idempotency_key=f"k{i}", title=f"t{i}")
        seen: list[str] = []
        cursor_created_at = None
        cursor_task_id = None
        while True:
            page = self.rsm.list_tasks(
                cursor_created_at=cursor_created_at,
                cursor_task_id=cursor_task_id,
                limit=2,
            )
            self.assertLessEqual(len(page.tasks), 2)
            seen.extend(self._page_ids(page))
            if not page.has_more:
                break
            last = page.tasks[-1]
            cursor_created_at = last["created_at"]
            cursor_task_id = last["task_id"]
        self.assertEqual(seen, self._task_ids())

    def test_has_more_uses_limit_plus_one_probe(self):
        # Exakt limit+1 Zeilen vorhanden: has_more muss True sein,
        # die Sonde darf nicht in tasks auftauchen.
        for i in range(3):
            self.rsm.create_task(idempotency_key=f"k{i}", title=f"t{i}")
        page = self.rsm.list_tasks(limit=2)
        self.assertEqual(len(page.tasks), 2)
        self.assertTrue(page.has_more)
        probe_id = self._task_ids()[2]
        self.assertNotIn(probe_id, self._page_ids(page))

    def test_exact_multiple_of_limit_has_no_extra_probe(self):
        # 4 Tasks, limit=2: zweite Seite hat exakt 2, keine Sonde →
        # has_more=False.
        for i in range(4):
            self.rsm.create_task(idempotency_key=f"k{i}", title=f"t{i}")
        first = self.rsm.list_tasks(limit=2)
        self.assertTrue(first.has_more)
        last = first.tasks[-1]
        second = self.rsm.list_tasks(
            cursor_created_at=last["created_at"],
            cursor_task_id=last["task_id"],
            limit=2,
        )
        self.assertEqual(len(second.tasks), 2)
        self.assertFalse(second.has_more)

    def test_empty_result(self):
        page = self.rsm.list_tasks(limit=5)
        self.assertEqual(page.tasks, ())
        self.assertFalse(page.has_more)

    def test_cursor_is_exclusive_lower_bound(self):
        for i in range(3):
            self.rsm.create_task(idempotency_key=f"k{i}", title=f"t{i}")
        ids = self._task_ids()
        row = self.store.connection.execute(
            "SELECT created_at FROM tasks WHERE task_id = ?", (ids[1],)
        ).fetchone()
        page = self.rsm.list_tasks(
            cursor_created_at=row[0], cursor_task_id=ids[1], limit=10
        )
        self.assertEqual(self._page_ids(page), ids[2:])

    def test_task_created_after_cursor_appears_on_next_page(self):
        # Append-only mit fortschreitender Uhr: der neue Task hat einen
        # Sortierschlüssel > Cursor und erscheint auf der Folgeseite.
        # (Gleiche created_at mit kleinerer task_id wäre der dokumentierte
        # Skip-Fall — siehe Spec §5.5.)
        store = SQLiteStore(":memory:")
        try:
            rsm = ReasoningStateManager(store, AdvancingClock())
            rsm.create_task(idempotency_key="a", title="a")
            page1 = rsm.list_tasks(limit=1)
            self.assertFalse(page1.has_more)
            cursor_created_at = page1.tasks[-1]["created_at"]
            cursor_task_id = page1.tasks[-1]["task_id"]
            rsm.create_task(idempotency_key="b", title="b")
            page2 = rsm.list_tasks(
                cursor_created_at=cursor_created_at,
                cursor_task_id=cursor_task_id,
                limit=10,
            )
            ids = [t["task_id"] for t in page2.tasks]
            b_row = store.connection.execute(
                "SELECT task_id FROM tasks WHERE title = 'b'"
            ).fetchone()
            self.assertIn(b_row[0], ids)
        finally:
            store.close()

    def test_mixed_timestamp_formats_all_reachable_via_keyset(self):
        # Legacy-Row mit nicht-kanonischem created_at zwischen kanonischen
        # Werten: Keyset-Walk muss alle Rows genau einmal erreichen —
        # der Cursor ist ein opaker Positionsmarker (§3 Spec-Revision).
        for i in range(3):
            self.rsm.create_task(idempotency_key=f"k{i}", title=f"t{i}")
        canon = self.store.connection.execute(
            "SELECT created_at FROM tasks ORDER BY created_at, task_id"
        ).fetchall()
        middle = canon[1][0]
        # Legacy-Variante: gleicher Zeitpunkt, Sekundenformat ohne µs —
        # sortiert direkt vor dem kanonischen Zwilling ('+' < '.').
        legacy_ts = middle.split(".")[0] + "+00:00"
        self.store.connection.execute(
            "INSERT INTO tasks VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-x", "legacy", "ACTIVE", legacy_ts, legacy_ts, 1),
        )
        self.store.connection.commit()

        expected = self._task_ids()
        self.assertIn("legacy-x", expected)
        seen: list[str] = []
        cursor_created_at = None
        cursor_task_id = None
        while True:
            page = self.rsm.list_tasks(
                cursor_created_at=cursor_created_at,
                cursor_task_id=cursor_task_id,
                limit=1,
            )
            seen.extend(self._page_ids(page))
            if not page.has_more:
                break
            last = page.tasks[-1]
            cursor_created_at = last["created_at"]
            cursor_task_id = last["task_id"]
        self.assertEqual(seen, expected)

    # -- Argumentvalidierung -------------------------------------------------

    def test_limit_must_be_positive_int(self):
        for bad in (0, -1, True, "5", 1.5, None):
            with self.subTest(limit=bad):
                if bad is None:
                    # None ist kein gültiger Core-Wert (Gateway mappt
                    # fehlend/null auf Default).
                    with self.assertRaises(ValidationError):
                        self.rsm.list_tasks(limit=None)
                else:
                    with self.assertRaises(ValidationError):
                        self.rsm.list_tasks(limit=bad)

    def test_cursor_arguments_must_be_supplied_together(self):
        with self.assertRaises(ValidationError):
            self.rsm.list_tasks(cursor_created_at="x")
        with self.assertRaises(ValidationError):
            self.rsm.list_tasks(cursor_task_id="y")

    def test_cursor_values_must_be_nonempty_strings(self):
        for pair in (("", "id"), ("ts", ""), (123, "id"), ("ts", None)):
            with self.subTest(pair=pair):
                with self.assertRaises(ValidationError):
                    self.rsm.list_tasks(
                        cursor_created_at=pair[0],
                        cursor_task_id=pair[1],
                    )

    def test_page_entries_contain_only_discovery_fields(self):
        self.rsm.create_task(idempotency_key="k", title="t")
        page = self.rsm.list_tasks(limit=10)
        self.assertEqual(len(page.tasks), 1)
        self.assertEqual(
            set(page.tasks[0]),
            {
                "task_id", "title", "status", "created_at",
                "updated_at", "last_event_seq",
            },
        )

    def test_list_tasks_writes_nothing(self):
        self.rsm.create_task(idempotency_key="k", title="t")
        before = {
            table: [
                tuple(r)
                for r in self.store.connection.execute(
                    f"SELECT * FROM {table} ORDER BY 1, 2"
                ).fetchall()
            ]
            for table in (
                "tasks", "items", "evidence", "item_evidence",
                "relationships", "events", "idempotency_records",
            )
        }
        self.rsm.list_tasks(limit=10)
        after = {
            table: [
                tuple(r)
                for r in self.store.connection.execute(
                    f"SELECT * FROM {table} ORDER BY 1, 2"
                ).fetchall()
            ]
            for table in before
        }
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
