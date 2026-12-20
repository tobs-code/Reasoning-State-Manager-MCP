"""Helper fuer tests/test_execute_crash.py — wird als eigener
Kindprozess gestartet (``sys.executable crash_child.py ...``).

Enthaelt die Crash-Hooks (``os._exit`` an definierten Punkten) und die
CLI fuer setup/execute/retry. Wird von pytest nicht als Test
gesammelt (Dateiname passt nicht zum Discovery-Pattern).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway


def build(db_path):
    store = SQLiteStore(db_path)
    mgr = ReasoningStateManager(store)
    gw = AgentGateway(mgr)
    return store, mgr, gw


def install_crash(point, store, mgr, gw, ready_file):
    """Deterministische Abbruchpunkte via ``os._exit`` (kein Cleanup,
    keine finally-Pfade — aequivalent zu SIGKILL/TerminateProcess)."""
    if point == "probe1":
        # A1: Crash im ersten idempotent_replay-Aufruf (Probe 1).
        orig = mgr.idempotent_replay
        calls = {"n": 0}

        def probe(*a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                os._exit(40)
            return orig(*a, **k)

        mgr.idempotent_replay = probe
    elif point == "gate":
        # A2: Crash nach erstem Snapshot-Read in der Gate-Region,
        # vor jeder Schreibtransaktion.
        orig = mgr.get_snapshot

        def snap(*a, **k):
            r = orig(*a, **k)
            os._exit(41)

        mgr.get_snapshot = snap
    elif point == "mid_tx":
        # A3: Crash mitten in der Core-Transaktion — Task-Cursor und
        # Item-INSERT sind gelaufen, Event-INSERT noch nicht.
        from rsm.core import ReasoningStateManager as _RSM

        def die(*a, **k):
            os._exit(43)

        _RSM._insert_event = staticmethod(die)
    elif point == "in_tx":
        # A4: Clone von store.transaction — os._exit statt COMMIT,
        # nachdem der gesamte With-Body (inkl. _save) lief.
        @contextlib.contextmanager
        def tx():
            conn = store.connection
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                os._exit(42)
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        store.transaction = tx
    elif point == "commit_inflight":
        # A5: Ready-File direkt vor COMMIT; der Parent toetet den
        # Prozess extern (proc.kill()) — der Kill kann vor, waehrend
        # oder nach dem COMMIT landen.
        @contextlib.contextmanager
        def tx():
            conn = store.connection
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                pathlib.Path(ready_file).write_text("ready")
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise

        store.transaction = tx
    elif point == "post_commit":
        # A6: COMMIT durable, os._exit bevor die Core-Methode an den
        # Gateway zurueckkehrt (vor Read-Back).
        @contextlib.contextmanager
        def tx():
            conn = store.connection
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except Exception:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            os._exit(44)

        store.transaction = tx
    elif point == "post_readback":
        # A7: komplette Response (inkl. Read-Back) gebaut, os._exit
        # bevor sie an den Aufrufer zurueckgegeben wird.
        orig = gw._post_commit_response

        def pr(*a, **k):
            r = orig(*a, **k)
            os._exit(45)

        gw._post_commit_response = pr
    else:
        raise SystemExit(f"unknown crash point: {point}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["setup", "execute", "retry"])
    ap.add_argument("--db", required=True)
    ap.add_argument("--request")
    ap.add_argument("--crash", default=None)
    ap.add_argument("--ready", default=None)
    args = ap.parse_args()

    if args.mode == "setup":
        store, mgr, _ = build(args.db)
        try:
            task = mgr.create_task(
                idempotency_key="task-setup", title="Crash"
            )
            print(json.dumps({"task_id": task["task_id"]}))
        finally:
            store.close()
        return

    with open(args.request, "r", encoding="utf-8") as fh:
        req = json.load(fh)
    store, mgr, gw = build(args.db)
    try:
        if args.crash:
            install_crash(args.crash, store, mgr, gw, args.ready)
        result = gw.execute_change_request(req)
        print(json.dumps(result))
    finally:
        store.close()


if __name__ == "__main__":
    main()
