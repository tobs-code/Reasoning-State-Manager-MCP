"""Crash-Recovery-Tests fuer ``execute_change_request`` (Robustheitsphase).

Echte Kindprozesse (``subprocess``) auf einer gemeinsamen dateibasierten
SQLite-Datenbank; Crash-Punkte werden deterministisch ueber ``os._exit``
im Kindprozess gesetzt (aequivalent zu SIGKILL/TerminateProcess: kein
Cleanup, keine finally-Pfade). Fuer A5 wird der Prozess extern waehrend
des Commit-Fensters getötet (Ready-File-Synchronisation, externer Kill).

Geprueft werden nach jedem Crash und nach dem Retry unabhaengig ueber
eine frische SQLite-Verbindung: Items, Events, Idempotenz-Records,
``PRAGMA integrity_check`` und ``verify_replay().consistent``.

Grenzen: ein Prozessabbruch simuliert keinen Stromausfall oder
Hardware-Defekt; WAL/``synchronous=FULL``-Garantien decken den
Commit-Punkt, sind hier aber nur auf Prozessebene beobachtet.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest

from rsm import ReasoningStateManager, SQLiteStore

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
CHILD = REPO_ROOT / "tests" / "crash_child.py"

CHILD_TIMEOUT = 60
A5_ITERATIONS = 6


class _Env:
    """Eine isolierte Crash-Umgebung: Tempdir, File-DB, Task, Request."""

    def __init__(self, parent: "ExecuteCrashTests", tag: str):
        self._tmp = tempfile.TemporaryDirectory(prefix=f"rsm-crash-{tag}-")
        parent.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.db = str(self.dir / "rsm.sqlite")
        self.ready = str(self.dir / "ready.flag")
        self.req_file = str(self.dir / "request.json")
        self._setup()

    def _child(self, args, timeout=CHILD_TIMEOUT):
        return subprocess.run(
            [sys.executable, str(CHILD)] + args,
            capture_output=True, text=True, timeout=timeout,
        )

    def _setup(self):
        proc = self._child(["setup", "--db", self.db])
        if proc.returncode != 0:
            raise AssertionError(f"setup failed: {proc.stderr}")
        self.task_id = json.loads(proc.stdout)["task_id"]
        req = {
            "schema_version": 1,
            "operation": "ADD_ITEM",
            "task_id": self.task_id,
            "actor": "agent-1",
            "fields": {
                "task_id": self.task_id,
                "item_type": "FACT",
                "content": "crash-probe",
            },
            "idempotency_key": "k-crash",
        }
        pathlib.Path(self.req_file).write_text(json.dumps(req))

    # -- crash execution -------------------------------------------------

    def crash(self, point: str):
        """Kindprozess mit Crash-Hook starten; os._exit-Punkte."""
        args = ["execute", "--db", self.db, "--request", self.req_file,
                "--crash", point]
        if point == "commit_inflight":
            args += ["--ready", self.ready]
        proc = self._child(args)
        if proc.returncode == 0:
            raise AssertionError(
                f"{point}: child exited cleanly "
                f"(rc={proc.returncode}): {proc.stdout[:300]}"
            )
        return proc.returncode

    def crash_external_kill(self, point="commit_inflight"):
        """A5: externer Prozessabbruch — Parent toetet das Kind, sobald
        die Ready-File (direkt vor COMMIT) existiert."""
        args = ["execute", "--db", self.db, "--request", self.req_file,
                "--crash", point, "--ready", self.ready]
        proc = subprocess.Popen(
            [sys.executable, str(CHILD)] + args,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            deadline = time.time() + CHILD_TIMEOUT
            while not os.path.exists(self.ready):
                if proc.poll() is not None:
                    proc.communicate(timeout=CHILD_TIMEOUT)
                    raise AssertionError(
                        f"child exited before ready file "
                        f"(rc={proc.returncode})"
                    )
                if time.time() > deadline:
                    proc.kill()
                    proc.communicate(timeout=CHILD_TIMEOUT)
                    raise AssertionError("ready file timeout")
                time.sleep(0.002)
            proc.kill()
            proc.communicate(timeout=CHILD_TIMEOUT)
            if proc.returncode == 0:
                raise AssertionError("kill failed: rc=0")
            return proc.returncode
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=CHILD_TIMEOUT)

    # -- inspection -------------------------------------------------------

    def inspect(self):
        """Unabhaengiger Zustand ueber frische SQLite-Verbindung."""
        store = SQLiteStore(self.db)
        try:
            conn = store.connection
            row = conn.execute(
                "SELECT task_id FROM tasks LIMIT 1").fetchone()
            mgr = ReasoningStateManager(store)
            replay = mgr.verify_replay(row["task_id"])
            return {
                "items": conn.execute(
                    "SELECT item_id, content FROM items").fetchall(),
                "events": conn.execute(
                    "SELECT event_seq, event_type FROM events"
                    " ORDER BY event_seq").fetchall(),
                "records": conn.execute(
                    "SELECT operation, idempotency_key, response_json"
                    " FROM idempotency_records").fetchall(),
                "integrity": conn.execute(
                    "PRAGMA integrity_check").fetchone()[0],
                "replay_consistent": replay.consistent,
                "replay_events": replay.event_count,
            }
        finally:
            store.close()

    # -- retry ------------------------------------------------------------

    def retry(self):
        proc = self._child(
            ["retry", "--db", self.db, "--request", self.req_file])
        if proc.returncode != 0:
            raise AssertionError(
                f"retry child failed rc={proc.returncode}: "
                f"{proc.stderr[:400]}"
            )
        return json.loads(proc.stdout)


class ExecuteCrashTests(unittest.TestCase):
    """A1–A7: Crash-Fenster des Execute-Pfads."""

    @staticmethod
    def _add_item_records(state):
        return [r for r in state["records"]
                if r["operation"] == "add_item"
                and r["idempotency_key"] == "k-crash"]

    @staticmethod
    def _item_events(state):
        return [e for e in state["events"]
                if e["event_type"] == "ITEM_CREATED"]

    def _env(self, tag):
        return _Env(self, tag)

    # -- assertions --------------------------------------------------------

    def _assert_rolled_back(self, state, ctx):
        self.assertEqual(state["integrity"], "ok", ctx)
        self.assertTrue(state["replay_consistent"], ctx)
        self.assertEqual(len(state["items"]), 0, ctx)
        self.assertEqual(self._item_events(state), [], ctx)
        self.assertEqual(self._add_item_records(state), [], ctx)
        # Nur der Task-Setup-Event bleibt.
        self.assertEqual(
            [e["event_type"] for e in state["events"]],
            ["TASK_CREATED"], ctx)

    def _assert_committed_once(self, state, ctx):
        self.assertEqual(state["integrity"], "ok", ctx)
        self.assertTrue(state["replay_consistent"], ctx)
        self.assertEqual(len(state["items"]), 1, ctx)
        events = self._item_events(state)
        self.assertEqual(len(events), 1, ctx)
        records = self._add_item_records(state)
        self.assertEqual(len(records), 1, ctx)
        return events[0]["event_seq"], records[0]

    def _assert_retry_fresh(self, env, state_after):
        """Rollback-Fall: Retry fuehrt frisch aus, keine Dublette."""
        result = env.retry()
        self.assertIsNone(result.get("error"), result)
        self.assertTrue(result["executed"], result)
        self.assertFalse(result["replayed"], result)
        seq, record = self._assert_committed_once(
            env.inspect(), "after fresh retry")
        self.assertEqual(result["executed_at_sequence"], seq)
        stored = json.loads(record["response_json"])
        self.assertEqual(stored["executed_at_sequence"], seq)
        self.assertEqual(result["result"]["item_id"],
                         stored["response"]["item_id"])
        return result

    def _assert_retry_replays(self, env, seq_before):
        """Commit-Fall: Retry liefert gespeicherte Response."""
        result = env.retry()
        self.assertIsNone(result.get("error"), result)
        self.assertFalse(result["executed"], result)
        self.assertTrue(result["replayed"], result)
        self.assertEqual(result["executed_at_sequence"], seq_before)
        state = env.inspect()
        seq, record = self._assert_committed_once(
            state, "after replay retry")
        self.assertEqual(seq, seq_before)
        stored = json.loads(record["response_json"])
        self.assertEqual(stored["executed_at_sequence"], seq_before)
        self.assertEqual(result["result"]["item_id"],
                         stored["response"]["item_id"])
        return result

    # -- A1–A7 -------------------------------------------------------------

    def test_a1_crash_during_probe1(self):
        env = self._env("a1")
        env.crash("probe1")
        self._assert_rolled_back(env.inspect(), "after probe1 crash")
        self._assert_retry_fresh(env, env.inspect())

    def test_a2_crash_after_snapshot_before_core(self):
        env = self._env("a2")
        env.crash("gate")
        self._assert_rolled_back(env.inspect(), "after gate crash")
        self._assert_retry_fresh(env, env.inspect())

    def test_a3_crash_mid_transaction_before_event(self):
        env = self._env("a3")
        env.crash("mid_tx")
        self._assert_rolled_back(env.inspect(), "after mid-tx crash")
        self._assert_retry_fresh(env, env.inspect())

    def test_a4_crash_inside_transaction_before_commit(self):
        env = self._env("a4")
        env.crash("in_tx")
        self._assert_rolled_back(env.inspect(), "after in-tx crash")
        self._assert_retry_fresh(env, env.inspect())

    def test_a5_external_kill_during_commit_both_outcomes_valid(self):
        """Externer Kill im Commit-Fenster: beide atomaren Zustaende
        (Rollback ODER Commit) sind valide — der Test erzwingt keine
        Verteilung."""
        outcomes = set()
        for i in range(A5_ITERATIONS):
            with self.subTest(iteration=i):
                env = self._env(f"a5-{i}")
                env.crash_external_kill()
                state = env.inspect()
                self.assertEqual(state["integrity"], "ok")
                self.assertTrue(state["replay_consistent"])
                n_items = len(state["items"])
                n_events = len(self._item_events(state))
                n_records = len(self._add_item_records(state))
                # Atomaritaet: entweder alles oder nichts.
                self.assertIn(
                    (n_items, n_events, n_records), {(0, 0, 0), (1, 1, 1)},
                    f"partial commit state: {state}")
                if n_items == 0:
                    outcomes.add("rollback")
                    self._assert_retry_fresh(env, state)
                else:
                    outcomes.add("commit")
                    seq = self._item_events(state)[0]["event_seq"]
                    self._assert_retry_replays(env, seq)
        # Beide Ausgaenge koennen auftreten; keine Verteilung wird
        # eingefordert — nur dokumentiert.
        self.assertTrue(outcomes <= {"rollback", "commit"})

    def test_a6_crash_after_commit_before_core_return(self):
        env = self._env("a6")
        env.crash("post_commit")
        seq, _ = self._assert_committed_once(
            env.inspect(), "after post-commit crash")
        self._assert_retry_replays(env, seq)

    def test_a7_crash_after_readback_before_client(self):
        env = self._env("a7")
        env.crash("post_readback")
        seq, _ = self._assert_committed_once(
            env.inspect(), "after post-readback crash")
        self._assert_retry_replays(env, seq)


if __name__ == "__main__":
    unittest.main()
