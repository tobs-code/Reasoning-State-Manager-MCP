"""Paket B Schritt 6 — Race-, Retry- und Robustheitstests.

Deckt konkurrierende ``execute_change_request``-Aufrufe, gezielte
Race-Fenster (deterministisch über ``threading.Event``/Patch-Inject-
Punkte, keine Sleep-Tests), Retry-Szenarien und Storage-Fehler-
Injektion ab. Jede Prüfung umfasst neben der Gateway-Response auch
den persistenten Zustand (Events, Idempotenzdatensätze, Replay).

Unterscheidung (Architektur §4.6.1): Retry-Sicherheit garantiert
keine Doppelmutation; Concurrent Request Coalescing wird nicht
behauptet — legitime Gate-Fehler vor Sichtbarkeit des Records sind
zulässig und werden nicht als Fehler klassifiziert.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch

import rsm.agent as agent_module
from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway
from rsm.errors import IntegrityViolation, StorageBusy, StorageError
from tests.test_execute_gateway import ExecuteGatewayBase, FixedClock


class ExecuteRaceBase(ExecuteGatewayBase):
    """File-backed SQLite pro Worker — jeder Thread/Worker öffnet eine
    eigene ``SQLiteStore``-Verbindung auf dieselbe WAL-Datenbank."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "rsm.sqlite")
        store = SQLiteStore(self.path)
        try:
            rsm = ReasoningStateManager(store, FixedClock())
            self.task = rsm.create_task(idempotency_key="task", title="GW")
            self.task_id = self.task["task_id"]
        finally:
            store.close()
        # Basis-Attribute für die geerbten Helper (_change_request etc.).
        self.store = SQLiteStore(self.path)
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.gw = AgentGateway(self.rsm)

    # -- worker helpers --------------------------------------------------

    def _execute_file(self, doc, patches=()):
        """Eigenständige Store/Manager/Gateway-Instanz auf der geteilten
        Datei; ``patches``: ("manager", attr, kwargs) |
        ("manager_fn", attr, factory(mgr)->callable) |
        ("module", attr, factory()->callable)."""
        store = SQLiteStore(self.path)
        try:
            mgr = ReasoningStateManager(store, FixedClock())
            gw = AgentGateway(mgr)
            active = []
            try:
                for kind, attr, factory in patches:
                    if kind == "manager":
                        p = patch.object(mgr, attr, **factory)
                    elif kind == "manager_fn":
                        p = patch.object(mgr, attr, new=factory(mgr))
                    elif kind == "module":
                        p = patch.object(agent_module, attr, new=factory())
                    else:
                        raise AssertionError(f"unknown patch kind {kind}")
                    p.start()
                    active.append(p)
                return gw.execute_change_request(doc)
            finally:
                for p in active:
                    p.stop()
        finally:
            store.close()

    def _run_workers(self, funcs):
        results: list = [None] * len(funcs)
        errors: list = [None] * len(funcs)

        def wrap(index, func):
            try:
                results[index] = func()
            except Exception as exc:  # Worker-Fehler sammeln, nicht verwerfen
                errors[index] = exc

        threads = [
            threading.Thread(target=wrap, args=(i, f), daemon=True)
            for i, f in enumerate(funcs)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertFalse(
            any(t.is_alive() for t in threads), "worker thread hung"
        )
        return results, errors

    # -- independent state inspection ------------------------------------

    def _inspect(self):
        """Persistenter Zustand über eine frische Verbindung — unabhängig
        von jeder Gateway-Antwort."""
        store = SQLiteStore(self.path)
        try:
            mgr = ReasoningStateManager(store, FixedClock())
            conn = store.connection
            return {
                "events": mgr.get_events(task_id=self.task_id),
                "records": conn.execute(
                    "SELECT operation, idempotency_key, request_hash,"
                    " response_json FROM idempotency_records"
                ).fetchall(),
                "items": conn.execute(
                    "SELECT COUNT(*) c FROM items"
                ).fetchone()["c"],
                "replay": mgr.verify_replay(self.task_id),
            }
        finally:
            store.close()

    def _records_for(self, key: str) -> list:
        return [
            r for r in self._inspect()["records"]
            if r["idempotency_key"] == key
        ]

    def _stored_entity(self, key: str) -> dict:
        rec = self._records_for(key)[0]
        blob = json.loads(rec["response_json"])
        return blob["response"] if isinstance(blob, dict) and "response" in blob else blob

    def _add_item_doc(self, key: str, content: str = "same", **overrides):
        return self._change_request(
            "ADD_ITEM",
            self._add_item_fields(content=content),
            idempotency_key=key,
            **overrides,
        )


class ConcurrentIdenticalRequestTests(ExecuteRaceBase):
    """Gruppe A: identische Requests, gleiche Idempotency-Identität."""

    def test_identical_requests_single_mutation(self):
        doc = self._add_item_doc("k-same", content="identical")
        barrier = threading.Barrier(2)

        def worker():
            barrier.wait(10)
            return self._execute_file(doc)

        results, errors = self._run_workers([worker, worker])
        self.assertEqual(errors, [None, None])
        for result in results:
            self.assertIsNone(result["error"], result)
            self.assertIsNotNone(result["result"])
            # Erlaubt: frische Ausführung inkl. Core-internem Replay
            # (executed:true, replayed:false) oder Probe-Replay
            # (executed:false, replayed:true). Kein drittes Outcome.
            self.assertIn(
                (result["executed"], result["replayed"]),
                {(True, False), (False, True)},
                result,
            )
        self.assertEqual(results[0]["result"], results[1]["result"])

        state = self._inspect()
        self.assertEqual(state["items"], 1)
        item_events = [
            e for e in state["events"] if e["event_type"] == "ITEM_CREATED"
        ]
        self.assertEqual(len(item_events), 1)
        self.assertEqual(len(self._records_for("k-same")), 1)
        seqs = {
            r["executed_at_sequence"] for r in results
        }
        self.assertEqual(seqs, {item_events[0]["event_seq"]})
        self.assertTrue(state["replay"].consistent)

    def test_both_probe1_no_replay_core_serializes(self):
        """C1/C4: beide Probe-1-Ergebnisse erzwungen NO_REPLAY → beide
        erreichen den Core; ``_idempotent`` in der Schreibtransaktion
        bleibt die letzte atomare Instanz."""
        doc = self._add_item_doc("k-c1", content="serialized")
        barrier = threading.Barrier(2)

        def probe_factory(mgr):
            orig = mgr.idempotent_replay
            calls = {"n": 0}

            def probe(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return None  # Probe 1 erzwungen NO_REPLAY
                return orig(*args, **kwargs)

            return probe

        def worker():
            barrier.wait(10)
            return self._execute_file(
                doc,
                patches=[("manager_fn", "idempotent_replay", probe_factory)],
            )

        results, errors = self._run_workers([worker, worker])
        self.assertEqual(errors, [None, None])
        for result in results:
            self.assertIsNone(result["error"], result)
            # Beide passieren die Gates; der zweite bekommt die gespeicherte
            # Response über den Core-Pfad (OQ-9: replayed bleibt false).
            self.assertTrue(result["executed"], result)
            self.assertFalse(result["replayed"], result)
        self.assertEqual(results[0]["result"], results[1]["result"])

        state = self._inspect()
        self.assertEqual(state["items"], 1)
        self.assertEqual(
            len(
                [
                    e for e in state["events"]
                    if e["event_type"] == "ITEM_CREATED"
                ]
            ),
            1,
        )
        self.assertEqual(len(self._records_for("k-c1")), 1)
        self.assertTrue(state["replay"].consistent)


class SameKeyDifferentContentTests(ExecuteRaceBase):
    """Gruppe B: gleicher Key, abweichender Core-Request-Inhalt."""

    def test_concurrent_same_key_different_content_conflicts(self):
        doc_alpha = self._add_item_doc("k-conf", content="alpha")
        doc_beta = self._add_item_doc("k-conf", content="beta")
        barrier = threading.Barrier(2)

        results, errors = self._run_workers(
            [
                lambda: (barrier.wait(10), self._execute_file(doc_alpha))[1],
                lambda: (barrier.wait(10), self._execute_file(doc_beta))[1],
            ]
        )
        self.assertEqual(errors, [None, None])

        winners = [r for r in results if r["error"] is None]
        losers = [r for r in results if r["error"] is not None]
        self.assertEqual(len(winners), 1, results)
        self.assertEqual(len(losers), 1, results)

        loser = losers[0]
        self.assertEqual(loser["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertFalse(loser["executed"])
        self.assertFalse(loser["replayed"])
        self.assertIsNone(loser["result"])
        self.assertIsNone(loser["executed_at_sequence"])

        winner = winners[0]
        self.assertTrue(winner["executed"])
        self.assertFalse(winner["replayed"])
        self.assertIn(winner["result"]["content"], {"alpha", "beta"})

        state = self._inspect()
        self.assertEqual(state["items"], 1)
        self.assertEqual(len(self._records_for("k-conf")), 1)
        self.assertEqual(
            self._stored_entity("k-conf")["content"],
            winner["result"]["content"],
        )
        self.assertTrue(state["replay"].consistent)


class TargetedRaceWindowTests(ExecuteRaceBase):
    """Gruppe C: reproduzierbare Synchronisationspunkte."""

    def test_commit_during_gate_probe2_finds_record(self):
        """C2/C3-Variante 2 (Arch §4.6 Fall 2 + Matrix Fall 3):
        B passiert Probe 1 (NO_REPLAY), blockiert in der Gate-Region;
        A committet; Bs ``based_on`` ist danach stale → Probe 2 findet
        den Record → ``replayed:true`` statt STALE_CONTEXT."""
        doc = self._add_item_doc(
            "k-race",
            content="race-window",
            based_on={"kind": "SNAPSHOT", "sequence": 1},
        )
        b_in_gate = threading.Event()
        a_done = threading.Event()
        b_result: list = [None]
        b_error: list = [None]

        def snapshot_factory(mgr):
            orig = mgr.get_snapshot

            def snapshot(*args, **kwargs):
                b_in_gate.set()
                self.assertTrue(a_done.wait(10), "A-Commit blieb aus")
                return orig(*args, **kwargs)

            return snapshot

        def run_b():
            try:
                b_result[0] = self._execute_file(
                    doc,
                    patches=[
                        ("manager_fn", "get_snapshot", snapshot_factory)
                    ],
                )
            except Exception as exc:
                b_error[0] = exc

        thread = threading.Thread(target=run_b, daemon=True)
        thread.start()
        self.assertTrue(b_in_gate.wait(10), "B erreichte die Gates nicht")
        a_result = self._execute_file(doc)
        a_done.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertIsNone(b_error[0])

        self.assertIsNone(a_result["error"], a_result)
        self.assertTrue(a_result["executed"], a_result)

        b = b_result[0]
        self.assertIsNone(b["error"], b)
        self.assertFalse(b["executed"])
        self.assertTrue(b["replayed"])
        self.assertEqual(b["result"], a_result["result"])
        self.assertEqual(
            b["executed_at_sequence"], a_result["executed_at_sequence"]
        )
        self.assertEqual(b["evaluated_at_sequence"], 2)
        self.assertIsNotNone(b["validation"])

        state = self._inspect()
        self.assertEqual(state["items"], 1)
        self.assertEqual(len(self._records_for("k-race")), 1)
        self.assertTrue(state["replay"].consistent)

    def test_gate_error_before_commit_then_retry_replays(self):
        """C3-Variante 1 (Arch §4.6 Fall 4): Bscheitert an Probe 2 mit
        NO_REPLAY (legitimer Gate-Fehler), A committet danach; ein
        späterer identischer Retry findet den Record."""
        self._item("i-advance")  # Watermark 2
        stale_doc = self._add_item_doc(
            "k-c3",
            content="retry-me",
            based_on={"kind": "SNAPSHOT", "sequence": 1},
        )
        first = self.gw.execute_change_request(stale_doc)
        self.assertFalse(first["executed"])
        self.assertFalse(first["replayed"])
        self.assertEqual(first["error"]["code"], "STALE_CONTEXT")
        self.assertEqual(self._inspect()["items"], 1)  # nur i-advance

        fresh_doc = self._add_item_doc(
            "k-c3",
            content="retry-me",
            based_on={"kind": "SNAPSHOT", "sequence": 2},
        )
        committed = self.gw.execute_change_request(fresh_doc)
        self.assertIsNone(committed["error"], committed)
        self.assertTrue(committed["executed"], committed)

        retry = self.gw.execute_change_request(stale_doc)
        self.assertIsNone(retry["error"], retry)
        self.assertFalse(retry["executed"])
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["result"], committed["result"])
        self.assertEqual(
            retry["executed_at_sequence"],
            committed["executed_at_sequence"],
        )
        state = self._inspect()
        self.assertEqual(
            len(
                [
                    e for e in state["events"]
                    if e["event_type"] == "ITEM_CREATED"
                ]
            ),
            2,  # i-advance + retry-me; kein Duplikat
        )
        self.assertEqual(len(self._records_for("k-c3")), 1)
        self.assertTrue(state["replay"].consistent)


class RetryScenarioTests(ExecuteRaceBase):
    """Gruppe D: Retry mit identischem Key und identischem Request."""

    def test_retry_after_commit_outcome_unknown_replays(self):
        """Core-Commit erfolgt, aber Probe 2′ schlägt fehl →
        ``executed:null``/``COMMIT_OUTCOME_UNKNOWN``; der spätere
        Replay rekonstruiert den Commit-Ausgang eindeutig."""
        doc = self._add_item_doc("k-unk", content="unknown-outcome")

        def replay_factory(mgr):
            orig = mgr.idempotent_replay
            calls = {"n": 0}

            def probe(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:  # Probe 2′ nach Core-Exception
                    raise StorageError("probe2 down")
                return orig(*args, **kwargs)

            return probe

        def add_item_factory(mgr):
            orig = mgr.add_item

            def flaky(*args, **kwargs):
                orig(*args, **kwargs)  # Commit + Record persistieren
                raise StorageError("post-commit simulation")

            return flaky

        first = self._execute_file(
            doc,
            patches=[
                ("manager_fn", "idempotent_replay", replay_factory),
                ("manager_fn", "add_item", add_item_factory),
            ],
        )
        self.assertIsNone(first["executed"])
        self.assertFalse(first["replayed"])
        self.assertEqual(first["error"]["code"], "COMMIT_OUTCOME_UNKNOWN")
        self.assertIsNone(first["result"])
        # Der Commit ist tatsächlich erfolgt — genau ein Record.
        self.assertEqual(len(self._records_for("k-unk")), 1)

        retry = self.gw.execute_change_request(doc)
        self.assertIsNone(retry["error"], retry)
        self.assertFalse(retry["executed"])
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["result"], self._stored_entity("k-unk"))
        self.assertIsNotNone(retry["executed_at_sequence"])
        state = self._inspect()
        self.assertEqual(state["items"], 1)
        self.assertTrue(state["replay"].consistent)

    def test_retry_after_gate_failure_identical_request(self):
        """Identischer Retry nach Gate-Ablehnung liefert deterministisch
        denselben Fehler — keine stille Umdeutung."""
        self._item("i-advance")
        doc = self._add_item_doc(
            "k-gate",
            based_on={"kind": "SNAPSHOT", "sequence": 1},
        )
        first = self.gw.execute_change_request(doc)
        second = self.gw.execute_change_request(doc)
        for result in (first, second):
            self.assertFalse(result["executed"])
            self.assertFalse(result["replayed"])
            self.assertEqual(result["error"]["code"], "STALE_CONTEXT")
            self.assertEqual(
                result["error"]["details"]["current_sequence"], 2
            )
        self.assertEqual(self._inspect()["items"], 1)

    def test_retry_after_integrity_violation(self):
        """Post-Commit-``INTEGRITY_VIOLATION`` (``executed:true``); danach
        beschädigter Record → Probe 1 schlägt fehl → ``INTERNAL_ERROR``,
        keine weitere Mutation."""
        doc = self._add_item_doc("k-int", content="integrity")

        def replay_factory(mgr):
            orig = mgr.idempotent_replay
            calls = {"n": 0}

            def probe(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 2:  # Post-Commit-Read-Back
                    raise IntegrityViolation("corrupt record")
                return orig(*args, **kwargs)

            return probe

        first = self._execute_file(
            doc,
            patches=[("manager_fn", "idempotent_replay", replay_factory)],
        )
        self.assertTrue(first["executed"])
        self.assertFalse(first["replayed"])
        self.assertEqual(first["error"]["code"], "INTEGRITY_VIOLATION")
        self.assertTrue(first["error"]["details"]["post_commit"])
        self.assertIsNone(first["result"])

        # Record tatsächlich beschädigen → Probe 1 kann nicht lesen.
        self.store.connection.execute(
            "UPDATE idempotency_records SET response_json='{bad json'"
            " WHERE idempotency_key='k-int'"
        )
        self.store.connection.commit()
        retry = self.gw.execute_change_request(doc)
        self.assertFalse(retry["executed"])
        self.assertFalse(retry["replayed"])
        self.assertEqual(retry["error"]["code"], "INTERNAL_ERROR")
        self.assertIsNone(retry["result"])
        state = self._inspect()
        self.assertEqual(state["items"], 1)
        self.assertEqual(len(self._records_for("k-int")), 1)

    def test_retry_after_storage_busy(self):
        """``STORAGE_BUSY`` in der Gate-Region → Probe 2 → NO_REPLAY →
        Originalfehler; identischer Retry führt regulär aus."""
        doc = self._add_item_doc("k-busy", content="busy-retry")

        def busy_factory(mgr):
            def snapshot(*args, **kwargs):
                raise StorageBusy("database is locked")

            return snapshot

        first = self._execute_file(
            doc,
            patches=[("manager_fn", "get_snapshot", busy_factory)],
        )
        self.assertFalse(first["executed"])
        self.assertEqual(first["error"]["code"], "STORAGE_BUSY")
        self.assertIsNone(first["evaluated_at_sequence"])

        retry = self.gw.execute_change_request(doc)
        self.assertIsNone(retry["error"], retry)
        self.assertTrue(retry["executed"], retry)
        self.assertFalse(retry["replayed"], retry)
        state = self._inspect()
        self.assertEqual(state["items"], 1)
        self.assertEqual(len(self._records_for("k-busy")), 1)


class StorageFaultInjectionTests(ExecuteRaceBase):
    """Gruppe E: Fehlgrenze Handoff-Prüfung (übrige Grenzen sind in
    ``tests/test_execute_gateway.py`` abgedeckt)."""

    def test_handoff_parse_storage_error_via_probe2(self):
        """Storage-Fehler in der Handoff-Parse-Phase → Gate-Abbruch →
        Probe 2 → NO_REPLAY → ``STORAGE_BUSY`` (nicht als Handoff-
        REJECTED fehlinterpretiert)."""
        item = self._item("i1")
        doc = self._handoff_request(item)

        def parse_factory():
            def parse(*args, **kwargs):
                raise StorageBusy("handoff store locked")

            return parse

        result = self._execute_file(
            doc,
            patches=[("module", "_parse_handoff_documents", parse_factory)],
        )
        self.assertFalse(result["executed"])
        self.assertFalse(result["replayed"])
        self.assertEqual(result["error"]["code"], "STORAGE_BUSY")
        self.assertEqual(self._inspect()["items"], 1)  # nur i1


class ParallelDifferentTasksTests(ExecuteRaceBase):
    """Gruppen F + C5: unabhängige Tasks und unterschiedliche Keys."""

    def test_two_tasks_parallel_no_cross_contamination(self):
        other = self.rsm.create_task(
            idempotency_key="task-2", title="Other"
        )
        other_id = other["task_id"]
        doc1 = self._add_item_doc("k-t1", content="task-one")
        doc2 = self._change_request(
            "ADD_ITEM",
            {
                "task_id": other_id,
                "item_type": "FACT",
                "content": "task-two",
            },
            task_id=other_id,
            idempotency_key="k-t2",
        )
        barrier = threading.Barrier(2)

        results, errors = self._run_workers(
            [
                lambda: (barrier.wait(10), self._execute_file(doc1))[1],
                lambda: (barrier.wait(10), self._execute_file(doc2))[1],
            ]
        )
        self.assertEqual(errors, [None, None])
        for result, expected_task in zip(results, (self.task_id, other_id)):
            self.assertIsNone(result["error"], result)
            self.assertTrue(result["executed"], result)
            self.assertEqual(result["task_id"], expected_task)
            self.assertEqual(result["result"]["task_id"], expected_task)

        store = SQLiteStore(self.path)
        try:
            mgr = ReasoningStateManager(store, FixedClock())
            for task_id in (self.task_id, other_id):
                replay = mgr.verify_replay(task_id)
                self.assertTrue(replay.consistent)
                self.assertEqual(replay.event_count, 2)
            counts = store.connection.execute(
                "SELECT task_id, COUNT(*) c FROM items GROUP BY task_id"
            ).fetchall()
            self.assertEqual(
                {r["task_id"]: r["c"] for r in counts},
                {self.task_id: 1, other_id: 1},
            )
        finally:
            store.close()

    def test_different_keys_same_operation_both_execute(self):
        """C5: unterschiedliche Keys = unterschiedliche Idempotenz-
        Identitäten — Idempotenz verhindert hier bewusst **keine**
        zweite fachliche Operation."""
        doc1 = self._add_item_doc("k-one", content="dup-content")
        doc2 = self._add_item_doc("k-two", content="dup-content")
        first = self.gw.execute_change_request(doc1)
        second = self.gw.execute_change_request(doc2)
        for result in (first, second):
            self.assertIsNone(result["error"], result)
            self.assertTrue(result["executed"], result)
            self.assertFalse(result["replayed"], result)
        self.assertNotEqual(first["result"]["item_id"], second["result"]["item_id"])
        state = self._inspect()
        self.assertEqual(state["items"], 2)
        item_events = [
            e for e in state["events"] if e["event_type"] == "ITEM_CREATED"
        ]
        self.assertEqual(len(item_events), 2)
        self.assertEqual(
            sorted(e["event_seq"] for e in item_events), [2, 3]
        )
        self.assertEqual(len(self._records_for("k-one")), 1)
        self.assertEqual(len(self._records_for("k-two")), 1)
        self.assertTrue(state["replay"].consistent)


if __name__ == "__main__":
    unittest.main()
