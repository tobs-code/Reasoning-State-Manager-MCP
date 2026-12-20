"""B3-Tally-Test: wiederholte konkurrierende identische Executes.

Ergaenzt ``tests/test_execute_race.py`` um eine Statistik ueber viele
Iterationen. Echte Threads, eigene ``SQLiteStore``-/Manager-/Gateway-
Kontexte und SQLite-Verbindungen pro Worker, gemeinsame dateibasierte
WAL-Datenbank, ``threading.Barrier``-Synchronisation.

**Keine Concurrent-Coalescing-Garantie.** Erwartet und zulaessig ist
unter anderem, dass beide Aufrufe ``executed:true``/``replayed:false``
melden (Core-interner Idempotenzpfad liefert die gespeicherte Response).
Der Test dokumentiert die beobachtete Outcome-Verteilung, erzwingt aber
keine feste Verteilung von ``executed``/``replayed``.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway

ITERATIONS = 20
WORKERS = 2


def _add_item_doc(task_id: str, key: str, content: str) -> dict:
    return {
        "schema_version": 1,
        "operation": "ADD_ITEM",
        "task_id": task_id,
        "actor": "agent-1",
        "fields": {
            "task_id": task_id,
            "item_type": "FACT",
            "content": content,
        },
        "idempotency_key": key,
    }


class ConcurrentIdenticalTallyTests(unittest.TestCase):
    """20 Iterationen identischer Requests auf frischer File-DB."""

    def _fresh_task(self, db_path: str) -> str:
        store = SQLiteStore(db_path)
        try:
            mgr = ReasoningStateManager(store)
            task = mgr.create_task(
                idempotency_key="task", title="Tally")
            return task["task_id"]
        finally:
            store.close()

    def _worker(self, db_path, doc, barrier, out, idx):
        store = SQLiteStore(db_path)
        try:
            mgr = ReasoningStateManager(store)
            gw = AgentGateway(mgr)
            barrier.wait(10)
            out[idx] = gw.execute_change_request(doc)
        except Exception as exc:  # nicht verschlucken
            out[idx] = {"exception": repr(exc)}
        finally:
            store.close()

    def _inspect(self, db_path):
        store = SQLiteStore(db_path)
        try:
            conn = store.connection
            row = conn.execute(
                "SELECT task_id FROM tasks LIMIT 1").fetchone()
            mgr = ReasoningStateManager(store)
            replay = mgr.verify_replay(row["task_id"])
            return {
                "items": conn.execute(
                    "SELECT item_id FROM items").fetchall(),
                "item_events": [
                    e for e in conn.execute(
                        "SELECT event_seq, event_type FROM events"
                    ).fetchall()
                    if e["event_type"] == "ITEM_CREATED"
                ],
                "records": [
                    r for r in conn.execute(
                        "SELECT idempotency_key, response_json"
                        " FROM idempotency_records"
                        " WHERE operation = 'add_item'"
                    ).fetchall()
                    if r["idempotency_key"] == "k-idem"
                ],
                "replay_consistent": replay.consistent,
            }
        finally:
            store.close()

    def test_identical_concurrent_requests_single_mutation(self):
        tally: dict[tuple, int] = {}
        for it in range(ITERATIONS):
            with self.subTest(iteration=it):
                tmp = tempfile.TemporaryDirectory(
                    prefix=f"rsm-tally-{it}-")
                self.addCleanup(tmp.cleanup)
                db_path = os.path.join(tmp.name, "rsm.sqlite")
                task_id = self._fresh_task(db_path)
                doc = _add_item_doc(task_id, "k-idem", "same-content")

                barrier = threading.Barrier(WORKERS)
                out: list = [None] * WORKERS
                threads = [
                    threading.Thread(
                        target=self._worker,
                        args=(db_path, doc, barrier, out, i),
                        daemon=True,
                    )
                    for i in range(WORKERS)
                ]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(60)
                self.assertFalse(
                    any(t.is_alive() for t in threads),
                    f"iter {it}: worker thread hung",
                )

                for r in out:
                    self.assertIsInstance(r, dict, out)
                    self.assertNotIn("exception", r, r)
                    self.assertIsNone(r.get("error"), r)
                    self.assertIsNotNone(r.get("result"), r)
                    # Kein drittes Outcome: (executed, replayed) ist
                    # entweder (True, False) oder (False, True).
                    self.assertIn(
                        (r["executed"], r["replayed"]),
                        {(True, False), (False, True)}, r)

                # Beide Antworten tragen dieselbe fachliche Response
                # und dieselbe Sequenz-Provenienz.
                self.assertEqual(out[0]["result"], out[1]["result"])
                self.assertEqual(
                    out[0]["executed_at_sequence"],
                    out[1]["executed_at_sequence"],
                )
                self.assertIsNotNone(out[0]["executed_at_sequence"])

                state = self._inspect(db_path)
                self.assertTrue(state["replay_consistent"])
                self.assertEqual(len(state["items"]), 1)
                self.assertEqual(len(state["item_events"]), 1)
                self.assertEqual(len(state["records"]), 1)
                stored = json.loads(state["records"][0]["response_json"])
                self.assertEqual(
                    stored["executed_at_sequence"],
                    state["item_events"][0]["event_seq"],
                )
                self.assertEqual(
                    out[0]["executed_at_sequence"],
                    state["item_events"][0]["event_seq"],
                )

                pair = tuple(sorted(
                    (r["executed"], r["replayed"]) for r in out))
                tally[pair] = tally.get(pair, 0) + 1

        # Dokumentation der beobachteten Verteilung — keine
        # Coalescing-Garantie: ((True,False),(True,False)) ist equally
        # zulaessig wie ((False,True),(True,False)).
        print(f"\nB3 outcome tally over {ITERATIONS} iterations: {tally}")


if __name__ == "__main__":
    unittest.main()
