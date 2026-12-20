from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import ValidationError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class EvidenceLocatorTests(unittest.TestCase):
    """Maintenance tests: add_evidence locator must satisfy the event contract (str | None)."""

    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task-1", title="Locator task")
        self.task_id = self.task["task_id"]

    def tearDown(self) -> None:
        self.store.close()

    def _add_evidence(self, key: str, locator=None):
        return self.rsm.add_evidence(
            idempotency_key=key,
            task_id=self.task_id,
            kind="SOURCE",
            content="evidence content",
            locator=locator,
        )

    def _evidence_row(self, evidence_id: str):
        return self.store.connection.execute(
            "SELECT * FROM evidence WHERE evidence_id = ?", (evidence_id,)
        ).fetchone()

    def _evidence_event_payload(self, evidence_id: str):
        row = self.store.connection.execute(
            "SELECT payload_json FROM events WHERE task_id = ? AND event_type = 'EVIDENCE_CREATED' AND aggregate_id = ?",
            (self.task_id, evidence_id),
        ).fetchone()
        return json.loads(row["payload_json"])

    def _counts(self):
        evidence = self.store.connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]
        events = self.store.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        idem = self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records").fetchone()[0]
        return evidence, events, idem

    def test_locator_none_is_accepted_and_replay_consistent(self):
        evidence = self._add_evidence("ev-none", locator=None)
        self.assertIsNone(evidence["locator"])
        self.assertIsNone(self._evidence_row(evidence["evidence_id"])["locator"])
        payload = self._evidence_event_payload(evidence["evidence_id"])
        self.assertIsNone(payload["evidence"]["locator"])
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)
        watermark = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        historical = self.rsm.reconstruct_historical_context(task_id=self.task_id, as_of_sequence=watermark)
        self.assertEqual(len(historical.snapshot.evidence), 1)
        self.assertIsNone(historical.snapshot.evidence[0].data["locator"])

    def test_locator_string_is_accepted_projection_event_and_replay_agree(self):
        locator = "https://example.invalid/evidence"
        evidence = self._add_evidence("ev-str", locator=locator)
        self.assertEqual(evidence["locator"], locator)
        self.assertEqual(self._evidence_row(evidence["evidence_id"])["locator"], locator)
        payload = self._evidence_event_payload(evidence["evidence_id"])
        self.assertEqual(payload["evidence"]["locator"], locator)
        self.assertIsInstance(payload["evidence"]["locator"], str)
        snapshot = self.rsm.get_snapshot(self.task_id)
        self.assertEqual(snapshot.evidence[0]["locator"], locator)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)
        watermark = snapshot.task["last_event_seq"]
        historical = self.rsm.reconstruct_historical_context(task_id=self.task_id, as_of_sequence=watermark)
        self.assertEqual(historical.snapshot.evidence[0].data["locator"], locator)

    def test_invalid_locator_types_are_rejected_without_side_effects(self):
        invalid_locators = [123, True, 1.5, [], {}]
        for index, locator in enumerate(invalid_locators):
            with self.subTest(locator=locator):
                before_snapshot = self.rsm.get_snapshot(self.task_id)
                before_counts = self._counts()
                key = f"ev-bad-{index}"
                with self.assertRaises(ValidationError):
                    self._add_evidence(key, locator=locator)
                # A repeated identical invalid request must fail again, not replay a success.
                with self.assertRaises(ValidationError):
                    self._add_evidence(key, locator=locator)
                self.assertEqual(self._counts(), before_counts)
                self.assertEqual(self.rsm.get_snapshot(self.task_id), before_snapshot)
                self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_valid_locator_keeps_idempotency_semantics(self):
        locator = "https://example.invalid/evidence"
        first = self._add_evidence("ev-idem", locator=locator)
        second = self._add_evidence("ev-idem", locator=locator)
        self.assertEqual(first, second)
        events = self.rsm.get_events(task_id=self.task_id)
        self.assertEqual(len([e for e in events if e["event_type"] == "EVIDENCE_CREATED"]), 1)
        idem_count = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records WHERE operation = 'add_evidence' AND idempotency_key = 'ev-idem'"
        ).fetchone()[0]
        self.assertEqual(idem_count, 1)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)


if __name__ == "__main__":
    unittest.main()
