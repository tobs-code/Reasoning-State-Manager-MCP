"""Isolationstests fuer reconstruct_context/reconstruct_historical_context.

Sichert ab, dass Caller-Mutationen an Rueckgabeobjekten weder andere
Eintraege im selben Ergebnis noch spaetere Reconstructions beeinflussen
und dass persistenter Zustand (Events, Snapshot, Idempotency, Replay)
unveraendert bleibt.
"""

from __future__ import annotations

import dataclasses
import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.canonical import canonical_json


def _freeze(obj) -> str:
    """Kanonische Serialisierung beliebiger Context-/Snapshot-Objekte."""
    return canonical_json(dataclasses.asdict(obj))


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


class ContextIsolationTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(
            idempotency_key="task", title="Isolation"
        )
        self.task_id = self.task["task_id"]
        self.item1 = self.rsm.add_item(
            idempotency_key="i1",
            task_id=self.task_id,
            item_type="FACT",
            content="claim one",
            metadata={"nested": {"a": 1}, "tag": "x"},
        )
        self.item2 = self.rsm.add_item(
            idempotency_key="i2",
            task_id=self.task_id,
            item_type="FACT",
            content="claim two",
            metadata={"nested": {"b": 2}},
        )
        self.ev1 = self.rsm.add_evidence(
            idempotency_key="e1",
            task_id=self.task_id,
            kind="OBSERVATION",
            content="obs",
            provenance={"src": {"deep": True}},
        )
        self.rsm.link_evidence(
            idempotency_key="l1",
            item_id=self.item1["item_id"],
            evidence_id=self.ev1["evidence_id"],
            relation="SUPPORTS",
        )
        self.rsm.create_relationship(
            idempotency_key="r1",
            source_item_id=self.item1["item_id"],
            target_item_id=self.item2["item_id"],
            relation_type="DEPENDS_ON",
            reason="dep",
            actor="tester",
        )

    def tearDown(self):
        self.store.close()

    # -- Hilfsmethoden -------------------------------------------------

    def _fingerprint(self):
        snap = self.rsm.get_snapshot(self.task_id)
        return {
            "events": len(self.rsm.get_events(task_id=self.task_id)),
            "watermark": snap.task["last_event_seq"],
            "snapshot": _freeze(snap),
            "idem": self.store.connection.execute(
                "SELECT COUNT(*) FROM idempotency_records"
            ).fetchone()[0],
        }

    def _mutate_current(self, ctx):
        item = ctx.snapshot.items[0]
        item.data["content"] = "MUTATED"
        item.data["metadata"]["nested"]["a"] = 999
        item.data["metadata"]["injected"] = True
        ev = ctx.snapshot.evidence[0]
        ev.data["provenance"]["src"]["deep"] = False
        ev.data["content"] = "MUTATED-EV"
        link = ctx.snapshot.item_evidence[0]
        link.data["relation"] = "CONTEXT"
        rel = ctx.snapshot.relationships[0]
        rel.data["reason"] = "MUTATED-REL" if "reason" in rel.data else rel.data.get("reason")
        if ctx.history.events:
            ctx.history.events[0].data["reason"] = "MUTATED-EVENT"
            ctx.history.events[0].data["event_type"] = "MUTATED"
        ctx.task.data["title"] = "MUTATED-TASK"

    def _mutate_historical(self, ctx):
        item = ctx.snapshot.items[0]
        item.data["content"] = "MUTATED-HIST"
        item.data["metadata"]["nested"]["a"] = 999
        ev = ctx.snapshot.evidence[0]
        ev.data["provenance"]["src"]["deep"] = False
        rel = ctx.snapshot.relationships[0]
        for key in ("reason", "created_by"):
            if key in rel.data:
                rel.data[key] = "MUTATED"
        ctx.task.data["title"] = "MUTATED-HIST-TASK"

    # -- Aktueller Kontext ----------------------------------------------

    def test_current_context_mutation_isolated(self):
        before_fp = self._fingerprint()
        first = self.rsm.reconstruct_context(
            task_id=self.task_id, include_events=True
        )
        reference = _freeze(first)
        self._mutate_current(first)
        second = self.rsm.reconstruct_context(
            task_id=self.task_id, include_events=True
        )
        self.assertEqual(_freeze(second), reference)
        self.assertEqual(self._fingerprint(), before_fp)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_current_cross_entry_isolation(self):
        ctx = self.rsm.reconstruct_context(task_id=self.task_id)
        items = {e.data["item_id"]: e for e in ctx.snapshot.items}
        other = items[self.item2["item_id"]]
        target = items[self.item1["item_id"]]
        target.data["metadata"]["nested"]["a"] = "changed"
        target.data["content"] = "changed"
        self.assertEqual(other.data["content"], "claim two")
        self.assertEqual(other.data["metadata"]["nested"], {"b": 2})
        self.assertNotIn("injected", other.data["metadata"])

    # -- Historischer Kontext -------------------------------------------

    def test_historical_context_mutation_isolated(self):
        watermark = self._fingerprint()["watermark"]
        before_fp = self._fingerprint()
        first = self.rsm.reconstruct_historical_context(
            task_id=self.task_id, as_of_sequence=watermark
        )
        reference = _freeze(first)
        self._mutate_historical(first)
        second = self.rsm.reconstruct_historical_context(
            task_id=self.task_id, as_of_sequence=watermark
        )
        self.assertEqual(_freeze(second), reference)
        self.assertEqual(self._fingerprint(), before_fp)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_historical_cross_entry_isolation(self):
        watermark = self._fingerprint()["watermark"]
        ctx = self.rsm.reconstruct_historical_context(
            task_id=self.task_id, as_of_sequence=watermark
        )
        items = {e.data["item_id"]: e for e in ctx.snapshot.items}
        target = items[self.item1["item_id"]]
        other = items[self.item2["item_id"]]
        target.data["metadata"]["nested"]["a"] = "changed"
        target.data["content"] = "changed"
        self.assertEqual(other.data["content"], "claim two")
        self.assertEqual(other.data["metadata"]["nested"], {"b": 2})


if __name__ == "__main__":
    unittest.main()
