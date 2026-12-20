"""Gateway-Tests für ``AgentGateway.create_task`` (CreateTaskRequest).

Deckt den dedizierten Task-Anlage-Pfad ab: Request-Validierung,
Execute-Envelope, Idempotenzklammer (Replay/Conflict), Core-Fehler-
Mapping und atomare Persistenz (Task + TASK_CREATED-Event +
Idempotency-Record in einer Transaktion).
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway
from rsm.errors import StorageError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class CreateTaskGatewayTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.gw = AgentGateway(self.rsm)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _doc(self, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "title": "Gateway Task",
            "idempotency_key": "create-k1",
        }
        doc.update(overrides)
        return doc

    def _counts(self) -> dict:
        out = {}
        for table in ("tasks", "events", "idempotency_records"):
            out[table] = self.store.connection.execute(
                f"SELECT COUNT(*) c FROM {table}"
            ).fetchone()["c"]
        return out

    def _events(self, task_id: str):
        return self.rsm.get_events(task_id=task_id)

    # -- success path ----------------------------------------------------

    def test_success_returns_task_identity_and_envelope(self):
        result = self.gw.create_task(json.dumps(self._doc()))
        self.assertTrue(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["operation"], "CREATE_TASK")
        self.assertEqual(result["idempotency_key"], "create-k1")
        self.assertEqual(result["executed_at_sequence"], 1)
        self.assertEqual(
            result["contract_versions"],
            {
                "create_task_request": 1,
                "execution": 1,
                "error_codes": 1,
            },
        )
        task = result["result"]
        self.assertEqual(result["task_id"], task["task_id"])
        self.assertEqual(task["title"], "Gateway Task")
        self.assertEqual(task["status"], "ACTIVE")
        self.assertEqual(task["last_event_seq"], 1)

    def test_success_persists_task_event_and_idempotency_atomically(self):
        result = self.gw.create_task(json.dumps(self._doc()))
        task_id = result["result"]["task_id"]
        counts = self._counts()
        self.assertEqual(counts["tasks"], 1)
        self.assertEqual(counts["events"], 1)
        self.assertEqual(counts["idempotency_records"], 1)

        events = self._events(task_id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["event_type"], "TASK_CREATED")
        self.assertEqual(events[0]["event_seq"], 1)

        replay = self.rsm.verify_replay(task_id=task_id)
        self.assertTrue(replay.consistent)

    def test_created_task_is_immediately_usable(self):
        result = self.gw.create_task(json.dumps(self._doc()))
        task_id = result["result"]["task_id"]
        ctx = self.gw.get_context(
            {"schema_version": 1, "kind": "CURRENT", "task_id": task_id}
        )
        self.assertEqual(ctx["task_id"], task_id)
        self.assertEqual(ctx["snapshot_sequence"], 1)
        self.assertEqual(ctx["task"]["title"], "Gateway Task")

        # ChangeRequest-Pfad akzeptiert den neuen Task.
        item = self.gw.execute_change_request(
            json.dumps(
                {
                    "schema_version": 1,
                    "operation": "ADD_ITEM",
                    "task_id": task_id,
                    "actor": "agent-1",
                    "idempotency_key": "add-after-create",
                    "fields": {
                        "task_id": task_id,
                        "item_type": "FACT",
                        "content": "first item",
                    },
                }
            )
        )
        self.assertTrue(item["executed"])
        self.assertIsNone(item["error"])

    # -- idempotency -----------------------------------------------------

    def test_same_key_same_request_replays_without_second_task(self):
        first = self.gw.create_task(json.dumps(self._doc()))
        second = self.gw.create_task(json.dumps(self._doc()))
        self.assertTrue(first["executed"])
        self.assertFalse(first["replayed"])
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["result"], first["result"])
        self.assertEqual(second["executed_at_sequence"], 1)
        counts = self._counts()
        self.assertEqual(counts["tasks"], 1)
        self.assertEqual(counts["events"], 1)
        self.assertEqual(counts["idempotency_records"], 1)

    def test_same_key_different_request_is_conflict(self):
        self.gw.create_task(json.dumps(self._doc()))
        other = self.gw.create_task(
            json.dumps(self._doc(title="Different Title"))
        )
        self.assertFalse(other["executed"])
        self.assertIsNone(other["result"])
        self.assertEqual(other["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertEqual(self._counts()["tasks"], 1)

    def test_deterministic_default_key_replays_identical_requests(self):
        doc = self._doc()
        del doc["idempotency_key"]
        first = self.gw.create_task(json.dumps(doc))
        second = self.gw.create_task(json.dumps(doc))
        self.assertTrue(first["executed"])
        self.assertTrue(second["replayed"])
        self.assertTrue(first["idempotency_key"].startswith("agent:"))
        self.assertEqual(first["idempotency_key"], second["idempotency_key"])
        self.assertEqual(self._counts()["tasks"], 1)

    def test_different_title_without_key_creates_second_task(self):
        first = self.gw.create_task(json.dumps({"schema_version": 1, "title": "A"}))
        second = self.gw.create_task(json.dumps({"schema_version": 1, "title": "B"}))
        self.assertTrue(second["executed"])
        self.assertNotEqual(
            second["result"]["task_id"], first["result"]["task_id"]
        )
        self.assertEqual(self._counts()["tasks"], 2)

    # -- request validation ----------------------------------------------

    def test_duplicate_json_keys_rejected(self):
        raw = '{"schema_version": 1, "schema_version": 1, "title": "x"}'
        json.loads(raw)  # Selbstcheck: gültige Syntax
        result = self.gw.create_task(raw)
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("duplicate", result["error"]["message"])
        self.assertEqual(self._counts()["tasks"], 0)

    def test_nan_and_infinity_rejected(self):
        for raw in (
            '{"schema_version": 1, "title": NaN}',
            '{"schema_version": 1, "title": Infinity}',
            '{"schema_version": 1, "title": -Infinity}',
        ):
            with self.subTest(raw=raw):
                result = self.gw.create_task(raw)
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["tasks"], 0)

    def test_non_object_root_rejected(self):
        for raw in ("[1, 2]", '"text"', "123", "null", "true"):
            with self.subTest(raw=raw):
                result = self.gw.create_task(raw)
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["tasks"], 0)

    def test_missing_required_fields_rejected(self):
        for doc in (
            {"title": "x"},
            {"schema_version": 1},
            {"schema_version": 1, "title": "x", "extra": 1},
        ):
            with self.subTest(doc=doc):
                result = self.gw.create_task(json.dumps(doc))
                self.assertFalse(result["executed"])
                self.assertIsNotNone(result["error"])
        self.assertEqual(self._counts()["tasks"], 0)

    def test_unsupported_schema_version_rejected(self):
        result = self.gw.create_task(
            json.dumps(self._doc(schema_version=2))
        )
        self.assertFalse(result["executed"])
        self.assertEqual(
            result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION"
        )
        self.assertEqual(self._counts()["tasks"], 0)

    def test_invalid_titles_rejected(self):
        for title in ("", "   ", 123, None, ["x"], {"a": 1}):
            with self.subTest(title=title):
                result = self.gw.create_task(
                    json.dumps(self._doc(title=title))
                )
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["tasks"], 0)

    def test_invalid_idempotency_key_rejected(self):
        for key in ("", "   ", 123, ["k"]):
            with self.subTest(key=key):
                result = self.gw.create_task(
                    json.dumps(self._doc(idempotency_key=key))
                )
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["tasks"], 0)

    def test_mapping_input_accepted(self):
        result = self.gw.create_task(self._doc())
        self.assertTrue(result["executed"])
        self.assertEqual(self._counts()["tasks"], 1)

    # -- core error mapping / atomicity ----------------------------------

    def test_core_error_maps_to_structured_envelope(self):
        with patch.object(
            self.rsm, "create_task", side_effect=StorageError("disk gone")
        ):
            result = self.gw.create_task(json.dumps(self._doc()))
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")
        # Kein Task, kein Event, kein Idempotency-Record.
        self.assertEqual(self._counts(), {
            "tasks": 0, "events": 0, "idempotency_records": 0
        })

    def test_failed_creation_leaves_no_partial_state(self):
        before = self._counts()
        self.gw.create_task(json.dumps(self._doc(title="")))
        self.gw.create_task("{broken")
        self.assertEqual(self._counts(), before)


if __name__ == "__main__":
    unittest.main()
