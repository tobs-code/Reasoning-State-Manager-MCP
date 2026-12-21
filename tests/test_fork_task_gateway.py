"""Gateway-Tests für ``AgentGateway.fork_task`` (ForkTaskRequest).

Deckt den dedizierten Fork-Pfad ab: Request-Validierung, Execute-
Envelope, Idempotenzklammer (Replay/Conflict), Core-Fehler-Mapping
(``TASK_NOT_FOUND`` für unbekannte Quell-Tasks) und Delegation an
``ReasoningStateManager.fork_task`` ohne eigene Gateway-Transaktion.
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


class ForkTaskGatewayTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.gw = AgentGateway(self.rsm)
        self.source = self.rsm.create_task(
            idempotency_key="src-task", title="Source Task"
        )
        self.source_id = self.source["task_id"]
        self.item = self.rsm.add_item(
            idempotency_key="src-item",
            task_id=self.source_id,
            item_type="FACT",
            content="source fact",
        )
        self.evidence = self.rsm.add_evidence(
            idempotency_key="src-ev",
            task_id=self.source_id,
            kind="document",
            content="source evidence",
        )
        self.rsm.link_evidence(
            idempotency_key="src-link",
            item_id=self.item["item_id"],
            evidence_id=self.evidence["evidence_id"],
            relation="SUPPORTS",
            created_by="agent-1",
        )

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _doc(self, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "source_task_id": self.source_id,
            "idempotency_key": "fork-k1",
        }
        doc.update(overrides)
        return doc

    def _counts(self) -> dict:
        out = {}
        for table in (
            "tasks", "events", "idempotency_records",
            "task_forks", "fork_id_map", "fork_link_map",
        ):
            out[table] = self.store.connection.execute(
                f"SELECT COUNT(*) c FROM {table}"
            ).fetchone()["c"]
        return out

    # -- success path ----------------------------------------------------

    def test_success_returns_fork_identity_and_envelope(self):
        result = self.gw.fork_task(json.dumps(self._doc()))
        self.assertTrue(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertIsNone(result["error"])
        self.assertEqual(result["operation"], "FORK_TASK")
        self.assertEqual(result["idempotency_key"], "fork-k1")
        self.assertEqual(
            result["contract_versions"],
            {
                "fork_task_request": 1,
                "execution": 1,
                "error_codes": 1,
            },
        )
        fork_result = result["result"]
        self.assertEqual(
            set(fork_result), {"task", "fork", "id_map"}
        )
        fork_task_id = fork_result["fork"]["fork_task_id"]
        self.assertEqual(result["task_id"], fork_task_id)
        self.assertNotEqual(fork_task_id, self.source_id)
        self.assertEqual(
            fork_result["fork"]["source_task_id"], self.source_id
        )
        self.assertEqual(fork_result["task"]["title"], "Source Task")
        self.assertEqual(fork_result["task"]["status"], "ACTIVE")
        # Source→Fork-ID-Mapping für Item, Evidence und Link.
        id_map = fork_result["id_map"]
        self.assertEqual(
            set(id_map["items"]), {self.item["item_id"]}
        )
        self.assertEqual(
            set(id_map["evidence"]), {self.evidence["evidence_id"]}
        )
        self.assertIn("relationships", id_map)

    def test_fork_copies_state_and_leaves_source_unchanged(self):
        before = self.rsm.get_snapshot(self.source_id)
        result = self.gw.fork_task(json.dumps(self._doc()))
        fork_id = result["result"]["fork"]["fork_task_id"]

        fork_ctx = self.gw.get_context(
            {"schema_version": 1, "kind": "CURRENT", "task_id": fork_id}
        )
        self.assertEqual(len(fork_ctx["items"]), 1)
        self.assertEqual(len(fork_ctx["evidence"]), 1)
        self.assertEqual(len(fork_ctx["item_evidence"]), 1)
        fork_item = fork_ctx["items"][0]
        self.assertNotEqual(fork_item["item_id"], self.item["item_id"])
        self.assertEqual(fork_item["content"], "source fact")
        self.assertEqual(fork_item["status"], "ACTIVE")

        after = self.rsm.get_snapshot(self.source_id)
        self.assertEqual(before, after)
        replay = self.rsm.verify_replay(task_id=fork_id)
        self.assertTrue(replay.consistent)

    def test_as_of_sequence_forks_historical_watermark(self):
        # Watermark nach TASK_CREATED + ITEM_CREATED (seq 2).
        result = self.gw.fork_task(
            json.dumps(self._doc(as_of_sequence=2, idempotency_key="fork-hist"))
        )
        self.assertTrue(result["executed"])
        fork_id = result["result"]["fork"]["fork_task_id"]
        self.assertEqual(result["result"]["fork"]["source_sequence"], 2)
        ctx = self.gw.get_context(
            {"schema_version": 1, "kind": "CURRENT", "task_id": fork_id}
        )
        self.assertEqual(len(ctx["items"]), 1)
        self.assertEqual(len(ctx["evidence"]), 0)
        self.assertEqual(len(ctx["item_evidence"]), 0)

    def test_title_override_applies_to_fork(self):
        result = self.gw.fork_task(
            json.dumps(self._doc(title="Fork Title", idempotency_key="fork-t"))
        )
        self.assertTrue(result["executed"])
        self.assertEqual(result["result"]["task"]["title"], "Fork Title")

    def test_missing_idempotency_key_uses_deterministic_default(self):
        doc = self._doc()
        del doc["idempotency_key"]
        first = self.gw.fork_task(json.dumps(doc))
        second = self.gw.fork_task(json.dumps(doc))
        self.assertTrue(first["executed"])
        self.assertTrue(second["replayed"])
        self.assertTrue(first["idempotency_key"].startswith("agent:"))
        self.assertEqual(first["idempotency_key"], second["idempotency_key"])
        self.assertEqual(
            second["result"]["fork"]["fork_task_id"],
            first["result"]["fork"]["fork_task_id"],
        )

    # -- idempotency -----------------------------------------------------

    def test_same_key_same_request_replays_without_second_fork(self):
        first = self.gw.fork_task(json.dumps(self._doc()))
        second = self.gw.fork_task(json.dumps(self._doc()))
        self.assertTrue(first["executed"])
        self.assertFalse(first["replayed"])
        self.assertFalse(second["executed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["result"], first["result"])
        counts = self._counts()
        self.assertEqual(counts["tasks"], 2)  # source + fork
        self.assertEqual(counts["task_forks"], 1)

    def test_same_key_different_request_is_conflict(self):
        self.gw.fork_task(json.dumps(self._doc()))
        other = self.gw.fork_task(
            json.dumps(self._doc(title="Different Fork"))
        )
        self.assertFalse(other["executed"])
        self.assertIsNone(other["result"])
        self.assertEqual(other["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertEqual(self._counts()["task_forks"], 1)
        self.assertEqual(self._counts()["tasks"], 2)

    def test_as_of_sequence_difference_is_conflict_under_same_key(self):
        self.gw.fork_task(json.dumps(self._doc()))
        other = self.gw.fork_task(
            json.dumps(self._doc(as_of_sequence=2))
        )
        self.assertEqual(other["error"]["code"], "IDEMPOTENCY_CONFLICT")

    # -- request validation ----------------------------------------------

    def test_missing_required_fields_rejected(self):
        for doc in (
            {"schema_version": 1, "idempotency_key": "k"},
            {"source_task_id": self.source_id, "idempotency_key": "k"},
            {
                "schema_version": 1,
                "source_task_id": self.source_id,
                "idempotency_key": "k",
                "extra": 1,
            },
        ):
            with self.subTest(doc=doc):
                result = self.gw.fork_task(json.dumps(doc))
                self.assertFalse(result["executed"])
                self.assertIsNotNone(result["error"])
        self.assertEqual(self._counts()["task_forks"], 0)

    def test_unsupported_schema_version_rejected(self):
        result = self.gw.fork_task(
            json.dumps(self._doc(schema_version=2))
        )
        self.assertFalse(result["executed"])
        self.assertEqual(
            result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION"
        )

    def test_invalid_source_task_id_rejected(self):
        for value in ("", "   ", 123, None, ["x"], {"a": 1}, True):
            with self.subTest(value=value):
                result = self.gw.fork_task(
                    json.dumps(self._doc(source_task_id=value))
                )
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["task_forks"], 0)

    def test_invalid_as_of_sequence_rejected(self):
        for value in ("2", 2.0, True, [2], {"a": 1}):
            with self.subTest(value=value):
                result = self.gw.fork_task(
                    json.dumps(self._doc(as_of_sequence=value))
                )
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["task_forks"], 0)

    def test_invalid_title_rejected(self):
        for title in ("", "   ", 123, ["x"], {"a": 1}, True):
            with self.subTest(title=title):
                result = self.gw.fork_task(
                    json.dumps(self._doc(title=title))
                )
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["task_forks"], 0)

    def test_invalid_idempotency_key_rejected(self):
        for key in ("", "   ", 123, ["k"]):
            with self.subTest(key=key):
                result = self.gw.fork_task(
                    json.dumps(self._doc(idempotency_key=key))
                )
                self.assertFalse(result["executed"])
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["task_forks"], 0)

    def test_mapping_input_accepted(self):
        result = self.gw.fork_task(self._doc())
        self.assertTrue(result["executed"])
        self.assertEqual(self._counts()["task_forks"], 1)

    def test_duplicate_json_keys_rejected(self):
        raw = (
            '{"schema_version": 1, "schema_version": 1, '
            f'"source_task_id": "{self.source_id}"}}'
        )
        json.loads(raw)  # Selbstcheck: gültige Syntax
        result = self.gw.fork_task(raw)
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("duplicate", result["error"]["message"])

    # -- core error mapping ----------------------------------------------

    def test_unknown_source_task_maps_to_task_not_found(self):
        result = self.gw.fork_task(
            json.dumps(self._doc(source_task_id="no-such-task"))
        )
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")
        self.assertEqual(self._counts()["task_forks"], 0)
        self.assertEqual(self._counts()["tasks"], 1)

    def test_out_of_range_watermark_maps_to_validation_error(self):
        result = self.gw.fork_task(
            json.dumps(self._doc(as_of_sequence=999))
        )
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertEqual(self._counts()["task_forks"], 0)

    def test_core_error_maps_to_structured_envelope(self):
        with patch.object(
            self.rsm, "fork_task", side_effect=StorageError("disk gone")
        ):
            result = self.gw.fork_task(json.dumps(self._doc()))
        self.assertFalse(result["executed"])
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")
        # Kein Fork, kein Idempotency-Record für den Fehlversuch.
        self.assertEqual(self._counts()["task_forks"], 0)
        self.assertEqual(self._counts()["tasks"], 1)

    def test_failed_fork_leaves_no_partial_state(self):
        before = self._counts()
        self.gw.fork_task(json.dumps(self._doc(source_task_id="missing")))
        self.gw.fork_task("{broken")
        self.gw.fork_task(json.dumps(self._doc(title="")))
        self.assertEqual(self._counts(), before)


if __name__ == "__main__":
    unittest.main()
