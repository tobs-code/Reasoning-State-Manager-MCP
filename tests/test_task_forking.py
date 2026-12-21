"""Task Branching / Fork v1 tests.

Deckt vollständige historische Snapshots, Watermark-Grenzen, neue Fork-Events
und Replay, die drei Provenienz-Projektionen, Schema-/FK-Migration,
Idempotenz/Atomarität und ``get_fork_provenance`` ab.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rsm import (
    ForkLinkMapping,
    ForkProvenance,
    ReasoningStateManager,
    SQLiteStore,
)
from rsm.agent import AgentGateway
from rsm.errors import (
    IdempotencyConflict,
    IntegrityViolation,
    StorageError,
    TaskNotFound,
    ValidationError,
)


class SteppingClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 12, 20, tzinfo=timezone.utc)

    def now(self) -> datetime:
        current = self.value
        self.value = current + timedelta(seconds=1)
        return current


def _table_state(store: SQLiteStore, table: str) -> list[dict]:
    return [dict(row) for row in store.connection.execute(f"SELECT * FROM {table} ORDER BY 1, 2, 3")]


def _all_fork_tables(store: SQLiteStore) -> dict[str, list[dict]]:
    return {
        table: _table_state(store, table)
        for table in ("task_forks", "fork_id_map", "fork_link_map")
    }


class ForkTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, SteppingClock())

    def tearDown(self) -> None:
        self.store.close()

    def _item(self, key: str, task_id: str, item_type: str = "FACT",
              content: str = "content", metadata: dict | None = None) -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=task_id,
            item_type=item_type,
            content=content,
            metadata=metadata,
        )

    def _evidence(self, key: str, task_id: str, **kwargs) -> dict:
        kwargs.setdefault("kind", "document")
        kwargs.setdefault("content", "evidence content")
        return self.rsm.add_evidence(
            idempotency_key=key, task_id=task_id, **kwargs
        )

    def _build_source(self, task_id: str) -> dict[str, str]:
        item1 = self._item(
            f"{task_id}-item1", task_id, "FACT", "fact content", {"tag": 1}
        )
        item2 = self._item(f"{task_id}-item2", task_id, "OPEN", "open content")
        item3 = self._item(f"{task_id}-item3", task_id, "HYPOTHESIS", "hyp content")
        # Terminal status with version > 1
        self.rsm.apply_transition(
            idempotency_key=f"{task_id}-tr1",
            item_id=item1["item_id"],
            expected_version=1,
            target_status="UNDER_REVIEW",
            reason="review",
        )
        self.rsm.apply_transition(
            idempotency_key=f"{task_id}-tr2",
            item_id=item1["item_id"],
            expected_version=2,
            target_status="CONFIRMED",
            reason="confirmed",
        )
        ev1 = self._evidence(
            f"{task_id}-ev1", task_id, locator="facts://1",
            provenance={"source": "doc-1"}, metadata={"rank": 1},
        )
        ev2 = self._evidence(f"{task_id}-ev2", task_id, content="second evidence")
        # Two relations between the same item/evidence pair are distinct links.
        self.rsm.link_evidence(
            idempotency_key=f"{task_id}-link1",
            item_id=item1["item_id"], evidence_id=ev1["evidence_id"],
            relation="SUPPORTS", created_by="agent-1",
        )
        self.rsm.link_evidence(
            idempotency_key=f"{task_id}-link2",
            item_id=item1["item_id"], evidence_id=ev1["evidence_id"],
            relation="CONTRADICTS",
        )
        self.rsm.link_evidence(
            idempotency_key=f"{task_id}-link3",
            item_id=item2["item_id"], evidence_id=ev2["evidence_id"],
            relation="CONTEXT", created_by="agent-2",
        )
        rel_active = self.rsm.create_relationship(
            idempotency_key=f"{task_id}-rel1",
            source_item_id=item1["item_id"], target_item_id=item2["item_id"],
            relation_type="DEPENDS_ON", reason="depends", actor="agent-1",
        )
        # Active relationship with version 2 after a change.
        self.rsm.change_relationship(
            idempotency_key=f"{task_id}-relchange",
            relationship_id=rel_active["relationship_id"],
            expected_version=1, relation_type="REQUIRES",
            reason="change", actor="agent-2",
        )
        rel_revoked = self.rsm.create_relationship(
            idempotency_key=f"{task_id}-rel2",
            source_item_id=item1["item_id"], target_item_id=item3["item_id"],
            relation_type="DEPENDS_ON", reason="temp", actor="agent-1",
        )
        self.rsm.revoke_relationship(
            idempotency_key=f"{task_id}-relrevoke",
            relationship_id=rel_revoked["relationship_id"],
            expected_version=1, reason="obsolete", actor="agent-2",
        )
        self.rsm.create_relationship(
            idempotency_key=f"{task_id}-rel3",
            source_item_id=item2["item_id"], target_item_id=item3["item_id"],
            relation_type="RELATES_TO", reason="related", actor="agent-1",
        )
        return {
            "item1": item1["item_id"],
            "item2": item2["item_id"],
            "item3": item3["item_id"],
            "ev1": ev1["evidence_id"],
            "ev2": ev2["evidence_id"],
            "rel_active": rel_active["relationship_id"],
            "rel_revoked": rel_revoked["relationship_id"],
        }


class ForkSnapshotTests(ForkTestBase):
    def test_fork_complete_snapshot_and_new_events(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source Task")
        source_id = source["task_id"]
        ids = self._build_source(source_id)
        source_snapshot = self.rsm.get_snapshot(source_id)
        source_seq = source_snapshot.task["last_event_seq"]

        result = self.rsm.fork_task(
            idempotency_key="fork-1",
            source_task_id=source_id,
        )
        fork_id = result["task"]["task_id"]
        self.assertNotEqual(fork_id, source_id)
        self.assertEqual(result["task"]["title"], "Source Task")
        self.assertEqual(result["task"]["status"], "ACTIVE")
        self.assertEqual(result["task"]["created_at"], result["fork"]["forked_at"])
        self.assertEqual(result["task"]["updated_at"], result["fork"]["forked_at"])
        self.assertEqual(result["fork"]["source_task_id"], source_id)
        self.assertEqual(result["fork"]["source_sequence"], source_seq)
        # Source is unchanged.
        self.assertEqual(self.rsm.get_snapshot(source_id), source_snapshot)

        fork_snapshot = self.rsm.get_snapshot(fork_id)
        self.assertEqual(fork_snapshot.task["last_event_seq"], 13)
        self.assertEqual(len(fork_snapshot.items), len(source_snapshot.items))
        self.assertEqual(len(fork_snapshot.evidence), len(source_snapshot.evidence))
        self.assertEqual(len(fork_snapshot.item_evidence), len(source_snapshot.item_evidence))
        self.assertEqual(len(fork_snapshot.relationships), len(source_snapshot.relationships))

        item_map = {entry["item_id"]: entry for entry in fork_snapshot.items}
        for item in source_snapshot.items:
            copied = item_map[result["id_map"]["items"][item["item_id"]]]
            self.assertNotEqual(copied["item_id"], item["item_id"])
            self.assertEqual(copied["task_id"], fork_id)
            for field in ("item_type", "status", "content", "content_revision",
                          "metadata", "created_at", "updated_at", "version"):
                self.assertEqual(copied[field], item[field], field)
        # Terminal status and version > 1 preserved.
        terminal = item_map[result["id_map"]["items"][ids["item1"]]]
        self.assertEqual(terminal["status"], "CONFIRMED")
        self.assertEqual(terminal["version"], 3)

        evidence_map = {entry["evidence_id"]: entry for entry in fork_snapshot.evidence}
        for ev in source_snapshot.evidence:
            copied = evidence_map[result["id_map"]["evidence"][ev["evidence_id"]]]
            self.assertNotEqual(copied["evidence_id"], ev["evidence_id"])
            self.assertEqual(copied["task_id"], fork_id)
            for field in ("kind", "locator", "content", "content_hash",
                          "provenance", "metadata", "created_at"):
                self.assertEqual(copied[field], ev[field], field)

        link_lookup = {
            (row["item_id"], row["evidence_id"], row["relation"]): row
            for row in fork_snapshot.item_evidence
        }
        self.assertEqual(len(link_lookup), 3)
        for link in source_snapshot.item_evidence:
            expected_key = (
                result["id_map"]["items"][link["item_id"]],
                result["id_map"]["evidence"][link["evidence_id"]],
                link["relation"],
            )
            copied = link_lookup[expected_key]
            self.assertEqual(copied["item_task_id"], fork_id)
            self.assertEqual(copied["evidence_task_id"], fork_id)
            self.assertEqual(copied["created_at"], link["created_at"])
            self.assertEqual(copied["created_by"], link["created_by"])

        rel_lookup = {
            row["relationship_id"]: row for row in fork_snapshot.relationships
        }
        for rel in source_snapshot.relationships:
            copied = rel_lookup[result["id_map"]["relationships"][rel["relationship_id"]]]
            self.assertNotEqual(copied["relationship_id"], rel["relationship_id"])
            for field in ("task_id",):
                self.assertEqual(copied[field], fork_id)
            for field in ("relation_type", "status", "relationship_version",
                          "created_at", "updated_at", "created_by",
                          "revoked_at", "revoked_reason"):
                self.assertEqual(copied[field], rel[field], field)
            mapped_source = result["id_map"]["items"][rel["source_item_id"]]
            mapped_target = result["id_map"]["items"][rel["target_item_id"]]
            if rel["relation_type"] in {"RELATES_TO", "CONTRADICTS"}:
                mapped_source, mapped_target = sorted((mapped_source, mapped_target))
            self.assertEqual(copied["source_item_id"], mapped_source)
            self.assertEqual(copied["target_item_id"], mapped_target)
        revoked = rel_lookup[result["id_map"]["relationships"][ids["rel_revoked"]]]
        self.assertEqual(revoked["status"], "REVOKED")
        self.assertEqual(revoked["relationship_version"], 2)
        active_changed = rel_lookup[result["id_map"]["relationships"][ids["rel_active"]]]
        self.assertEqual(active_changed["status"], "ACTIVE")
        self.assertEqual(active_changed["relationship_version"], 2)
        self.assertEqual(active_changed["relation_type"], "REQUIRES")

        events = self.rsm.get_events(task_id=fork_id)
        event_types = [event["event_type"] for event in events]
        expected_types = (
            ["TASK_CREATED", "TASK_FORK_RECORDED"]
            + ["ITEM_FORKED"] * 3
            + ["EVIDENCE_FORKED"] * 2
            + ["ITEM_EVIDENCE_FORKED"] * 3
            + ["RELATIONSHIP_FORKED"] * 3
        )
        self.assertEqual(event_types, expected_types)
        self.assertEqual(len(self.rsm.get_events(task_id=source_id)), source_seq)
        # Deterministic sorting by source identity.
        item_refs = [
            json.loads(event["payload_json"])["fork_ref"]["source_entity_id"]
            for event in events
            if event["event_type"] == "ITEM_FORKED"
        ]
        self.assertEqual(item_refs, sorted(item_refs))
        link_refs = [
            (
                json.loads(event["payload_json"])["fork_ref"]["source_item_id"],
                json.loads(event["payload_json"])["fork_ref"]["source_evidence_id"],
                json.loads(event["payload_json"])["fork_ref"]["relation"],
            )
            for event in events
            if event["event_type"] == "ITEM_EVIDENCE_FORKED"
        ]
        self.assertEqual(link_refs, sorted(link_refs))
        for event in events[2:]:
            payload = json.loads(event["payload_json"])
            self.assertEqual(payload["fork_ref"]["source_task_id"], source_id)
            self.assertEqual(payload["fork_ref"]["source_sequence"], source_seq)
        self.assertTrue(self.rsm.verify_replay(fork_id).consistent)
        self.assertTrue(self.rsm.verify_replay(source_id).consistent)

    def test_explicit_title_override(self):
        source = self.rsm.create_task(idempotency_key="source", title="Original")
        result = self.rsm.fork_task(
            idempotency_key="fork", source_task_id=source["task_id"],
            title="Fork Title",
        )
        self.assertEqual(result["task"]["title"], "Fork Title")
        self.assertEqual(
            self.rsm.get_snapshot(result["task"]["task_id"]).task["title"],
            "Fork Title",
        )
        self.assertTrue(self.rsm.verify_replay(result["task"]["task_id"]).consistent)

    def test_fork_of_fork_keeps_direct_predecessor(self):
        root = self.rsm.create_task(idempotency_key="root", title="Root")
        root_id = root["task_id"]
        self._build_source(root_id)
        first = self.rsm.fork_task(idempotency_key="f1", source_task_id=root_id)
        first_id = first["task"]["task_id"]
        second = self.rsm.fork_task(
            idempotency_key="f2", source_task_id=first_id, title="Grandchild"
        )
        second_id = second["task"]["task_id"]
        self.assertEqual(second["fork"]["source_task_id"], first_id)
        self.assertEqual(second["fork"]["source_sequence"],
                         self.rsm.get_snapshot(first_id).task["last_event_seq"])
        provenance = self.rsm.get_fork_provenance(task_id=second_id)
        self.assertIsNotNone(provenance)
        self.assertEqual(provenance.source_task_id, first_id)
        self.assertEqual(provenance.source_sequence, second["fork"]["source_sequence"])
        # Copying the fork again creates fresh IDs, never reuses intermediate IDs.
        self.assertTrue(
            set(second["id_map"]["items"].values()).isdisjoint(
                set(first["id_map"]["items"].values())
            )
        )
        second_snapshot = self.rsm.get_snapshot(second_id)
        self.assertEqual(len(second_snapshot.items), 3)
        self.assertEqual(len(second_snapshot.evidence), 2)
        self.assertEqual(len(second_snapshot.relationships), 3)
        self.assertTrue(self.rsm.verify_replay(root_id).consistent)
        self.assertTrue(self.rsm.verify_replay(first_id).consistent)
        self.assertTrue(self.rsm.verify_replay(second_id).consistent)

    def test_follow_up_core_operations_and_context_on_fork(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        ids = self._build_source(source_id)
        result = self.rsm.fork_task(idempotency_key="fork", source_task_id=source_id)
        fork_id = result["task"]["task_id"]
        fork_item = result["id_map"]["items"][ids["item2"]]
        fork_evidence = result["id_map"]["evidence"][ids["ev2"]]

        new_item = self.rsm.add_item(
            idempotency_key="fork-new-item", task_id=fork_id,
            item_type="FACT", content="after fork", metadata={"after": True},
        )
        self.rsm.apply_transition(
            idempotency_key="fork-transition", item_id=fork_item,
            expected_version=1, target_status="UNDER_REVIEW", reason="review fork",
        )
        new_ev = self._evidence("fork-new-ev", fork_id, content="new evidence")
        self.rsm.link_evidence(
            idempotency_key="fork-link", item_id=new_item["item_id"],
            evidence_id=new_ev["evidence_id"], relation="SUPPORTS",
            created_by="fork-agent",
        )
        rel = self.rsm.create_relationship(
            idempotency_key="fork-rel", source_item_id=new_item["item_id"],
            target_item_id=fork_item, relation_type="DEPENDS_ON",
            reason="new", actor="fork-agent",
        )
        self.rsm.revoke_relationship(
            idempotency_key="fork-revoke", relationship_id=rel["relationship_id"],
            expected_version=1, reason="done", actor="fork-agent",
        )
        # Existing copied evidence remains usable.
        self.rsm.link_evidence(
            idempotency_key="fork-link-original-ev", item_id=new_item["item_id"],
            evidence_id=fork_evidence, relation="CONTEXT",
        )
        self.assertTrue(self.rsm.verify_replay(fork_id).consistent)
        # Historical reconstruction and context work at every watermark.
        for seq in range(1, self.rsm.get_snapshot(fork_id).task["last_event_seq"] + 1):
            historical = self.rsm.reconstruct_historical_context(
                task_id=fork_id, as_of_sequence=seq
            )
            self.assertEqual(historical.as_of_sequence, seq)
        context = self.rsm.reconstruct_context(task_id=fork_id, include_events=True)
        self.assertEqual(context.task.data["task_id"], fork_id)
        self.assertIn("ITEM_FORKED", {e.data["event_type"] for e in context.history.events})

        gateway = AgentGateway(self.rsm)
        current = gateway.get_context({
            "schema_version": 1, "kind": "CURRENT", "task_id": fork_id,
        })
        self.assertEqual(current["task_id"], fork_id)
        self.assertEqual(current["snapshot_sequence"],
                         self.rsm.get_snapshot(fork_id).task["last_event_seq"])
        historical_doc = gateway.get_context({
            "schema_version": 1, "kind": "HISTORICAL",
            "task_id": fork_id, "as_of_sequence": 3,
        })
        self.assertEqual(historical_doc["snapshot_sequence"], 3)


class ForkWatermarkTests(ForkTestBase):
    def test_explicit_historical_watermark_remains_valid_after_source_advances(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        item = self._item("item1", source_id)
        watermark = self.rsm.get_snapshot(source_id).task["last_event_seq"]
        self._item("item2", source_id)
        result = self.rsm.fork_task(
            idempotency_key="fork-historical",
            source_task_id=source_id, as_of_sequence=watermark,
        )
        fork_id = result["task"]["task_id"]
        self.assertEqual(
            [entry["item_id"] for entry in self.rsm.get_snapshot(fork_id).items],
            [result["id_map"]["items"][item["item_id"]]],
        )
        self.assertEqual(result["fork"]["source_sequence"], watermark)
        # Advancing the source after the fork does not alter the fork.
        self._item("item3", source_id)
        self.assertTrue(self.rsm.verify_replay(fork_id).consistent)
        self.assertEqual(
            self.rsm.get_fork_provenance(task_id=fork_id).source_sequence,
            watermark,
        )

    def test_invalid_watermark_and_unknown_source(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        self._item("item1", source_id)
        current = self.rsm.get_snapshot(source_id).task["last_event_seq"]
        invalid_values = [True, False, "1", 1.0, 0, -1, current + 1]
        for index, value in enumerate(invalid_values):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError):
                    self.rsm.fork_task(
                        idempotency_key=f"bad-{index}",
                        source_task_id=source_id, as_of_sequence=value,
                    )
        with self.assertRaises(TaskNotFound):
            self.rsm.fork_task(idempotency_key="missing", source_task_id="unknown")
        # No partial data from failed calls.
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM task_forks").fetchone()[0], 0)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records WHERE operation = 'fork_task'"
        ).fetchone()[0], 0)
        # None resolves to current watermark inside the transaction.
        result = self.rsm.fork_task(
            idempotency_key="none-watermark", source_task_id=source_id,
            as_of_sequence=None,
        )
        self.assertEqual(result["fork"]["source_sequence"], current)

    def test_corrupt_source_watermark_and_history(self):
        # Missing watermark event.
        source = self.rsm.create_task(idempotency_key="s1", title="S1")
        self.store.connection.execute(
            "UPDATE tasks SET last_event_seq = 999 WHERE task_id = ?",
            (source["task_id"],),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.fork_task(idempotency_key="f-missing", source_task_id=source["task_id"])

        # Events above cursor.
        source2 = self.rsm.create_task(idempotency_key="s2", title="S2")
        self._item("s2-item", source2["task_id"])
        self.store.connection.execute(
            "UPDATE tasks SET last_event_seq = 1 WHERE task_id = ?",
            (source2["task_id"],),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.fork_task(idempotency_key="f-above", source_task_id=source2["task_id"])

        # Gap in event sequence: rewrite seq 3 to seq 4 and watermark 4.
        source3 = self.rsm.create_task(idempotency_key="s3", title="S3")
        item = self._item("s3-item", source3["task_id"])
        self.store.connection.execute("DROP TRIGGER events_no_update")
        row = self.store.connection.execute(
            "SELECT * FROM events WHERE task_id = ? AND event_seq = 2",
            (source3["task_id"],),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["task"]["last_event_seq"] = 3
        self.store.connection.execute(
            "UPDATE events SET event_seq = 3, payload_json = ? "
            "WHERE event_id = ?",
            (json.dumps(payload), row["event_id"]),
        )
        self.store.connection.execute(
            "UPDATE tasks SET last_event_seq = 3 WHERE task_id = ?",
            (source3["task_id"],),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.fork_task(idempotency_key="f-gap", source_task_id=source3["task_id"])

        # Bad payload on an event.
        source4 = self.rsm.create_task(idempotency_key="s4", title="S4")
        self._item("s4-item", source4["task_id"])
        self.store.connection.execute("DROP TRIGGER IF EXISTS events_no_update")
        row = self.store.connection.execute(
            "SELECT * FROM events WHERE task_id = ? AND event_seq = 2",
            (source4["task_id"],),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        del payload["schema_version"]
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload), row["event_id"]),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.fork_task(idempotency_key="f-payload", source_task_id=source4["task_id"])


class ForkProjectionAndProvenanceTests(ForkTestBase):
    def setUp(self) -> None:
        super().setUp()
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        self.source_id = source["task_id"]
        self.ids = self._build_source(self.source_id)
        self.result = self.rsm.fork_task(
            idempotency_key="fork", source_task_id=self.source_id
        )
        self.fork_id = self.result["task"]["task_id"]

    def test_projection_tables_exact_and_get_fork_provenance_read_only(self):
        forks = _table_state(self.store, "task_forks")
        self.assertEqual(len(forks), 1)
        self.assertEqual(forks[0]["fork_task_id"], self.fork_id)
        self.assertEqual(forks[0]["source_task_id"], self.source_id)
        self.assertEqual(forks[0]["source_sequence"], self.result["fork"]["source_sequence"])
        self.assertEqual(forks[0]["forked_at"], self.result["fork"]["forked_at"])
        self.assertEqual(forks[0]["schema_version"], 1)

        id_rows = _table_state(self.store, "fork_id_map")
        self.assertEqual(len(id_rows), 8)
        link_rows = _table_state(self.store, "fork_link_map")
        self.assertEqual(len(link_rows), 3)
        self.assertEqual(
            {(row["relation"], row["source_item_id"], row["source_evidence_id"])
             for row in link_rows},
            {
                ("SUPPORTS", self.ids["item1"], self.ids["ev1"]),
                ("CONTRADICTS", self.ids["item1"], self.ids["ev1"]),
                ("CONTEXT", self.ids["item2"], self.ids["ev2"]),
            },
        )

        before = {
            table: _table_state(self.store, table)
            for table in ("tasks", "items", "evidence", "item_evidence",
                          "relationships", "events", "idempotency_records",
                          "task_forks", "fork_id_map", "fork_link_map")
        }
        provenance = self.rsm.get_fork_provenance(task_id=self.fork_id)
        self.assertIsInstance(provenance, ForkProvenance)
        self.assertEqual(provenance.fork_task_id, self.fork_id)
        self.assertEqual(provenance.source_task_id, self.source_id)
        self.assertEqual(provenance.source_sequence, self.result["fork"]["source_sequence"])
        self.assertEqual(provenance.forked_at, self.result["fork"]["forked_at"])
        self.assertEqual(provenance.schema_version, 1)
        self.assertEqual(provenance.item_id_map, self.result["id_map"]["items"])
        self.assertEqual(provenance.evidence_id_map, self.result["id_map"]["evidence"])
        self.assertEqual(provenance.relationship_id_map, self.result["id_map"]["relationships"])
        self.assertEqual(len(provenance.link_map), 3)
        self.assertTrue(all(isinstance(entry, ForkLinkMapping) for entry in provenance.link_map))
        self.assertIn(
            ForkLinkMapping(
                self.ids["item1"], self.ids["ev1"], "SUPPORTS",
                self.result["id_map"]["items"][self.ids["item1"]],
                self.result["id_map"]["evidence"][self.ids["ev1"]],
            ),
            provenance.link_map,
        )
        after = {
            table: _table_state(self.store, table)
            for table in before
        }
        self.assertEqual(before, after)
        # Non-fork tasks yield None; unknown tasks raise TaskNotFound.
        self.assertIsNone(self.rsm.get_fork_provenance(task_id=self.source_id))
        with self.assertRaises(TaskNotFound):
            self.rsm.get_fork_provenance(task_id="unknown-task")

    def test_missing_projection_is_not_proof_of_non_fork(self):
        self.store.connection.execute(
            "DELETE FROM fork_link_map WHERE fork_task_id = ?", (self.fork_id,)
        )
        self.store.connection.execute(
            "DELETE FROM fork_id_map WHERE fork_task_id = ?", (self.fork_id,)
        )
        self.store.connection.execute(
            "DELETE FROM task_forks WHERE fork_task_id = ?", (self.fork_id,)
        )
        # Projection-only None semantics: no task_forks row -> None.
        self.assertIsNone(self.rsm.get_fork_provenance(task_id=self.fork_id))
        # Integrity checking remains solely verify_replay; no repair occurs.
        for _ in range(2):
            with self.assertRaises(IntegrityViolation):
                self.rsm.verify_replay(self.fork_id)
        self.assertEqual(self.store.connection.execute(
            "SELECT COUNT(*) FROM task_forks WHERE fork_task_id = ?", (self.fork_id,)
        ).fetchone()[0], 0)

    def test_verify_replay_detects_each_projection_corruption_without_repair(self):
        # Missing link mapping and missing id mapping remain visible in provenance.
        self.store.connection.execute(
            "DELETE FROM fork_id_map WHERE fork_task_id = ? AND entity_type = 'ITEM' "
            "AND source_entity_id = ?",
            (self.fork_id, self.ids["item2"]),
        )
        provenance = self.rsm.get_fork_provenance(task_id=self.fork_id)
        self.assertNotIn(self.ids["item2"], provenance.item_id_map)
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.fork_id)
        # Re-add exact row, then corrupt value.
        item2_fork = self.result["id_map"]["items"][self.ids["item2"]]
        self.store.connection.execute(
            "INSERT INTO fork_id_map VALUES (?, 'ITEM', ?, ?)",
            (self.fork_id, self.ids["item2"], item2_fork),
        )
        self.assertTrue(self.rsm.verify_replay(self.fork_id).consistent)
        original_row = dict(self.store.connection.execute(
            "SELECT * FROM task_forks WHERE fork_task_id = ?", (self.fork_id,)
        ).fetchone())
        corrupt_sequence = 2 if original_row["source_sequence"] != 2 else 1
        self.store.connection.execute(
            "UPDATE task_forks SET source_sequence = ? WHERE fork_task_id = ?",
            (corrupt_sequence, self.fork_id),
        )
        snapshot_before = _all_fork_tables(self.store)
        for _ in range(2):
            with self.assertRaises(IntegrityViolation):
                self.rsm.verify_replay(self.fork_id)
        self.assertEqual(_all_fork_tables(self.store), snapshot_before)
        self.store.connection.execute(
            "UPDATE task_forks SET source_sequence = ? WHERE fork_task_id = ?",
            (original_row["source_sequence"], self.fork_id),
        )

        # Extra id map entry.
        self.store.connection.execute(
            "INSERT INTO fork_id_map VALUES (?, 'ITEM', 'extra-source', 'extra-fork')",
            (self.fork_id,),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.fork_id)
        self.store.connection.execute(
            "DELETE FROM fork_id_map WHERE fork_task_id = ? AND source_entity_id = 'extra-source'",
            (self.fork_id,),
        )

        # Corrupt link map: create a valid post-fork item_evidence row, then
        # point the SUPPORTS projection at it (FK remains valid).
        item1_fork = self.result["id_map"]["items"][self.ids["item1"]]
        item2_fork = self.result["id_map"]["items"][self.ids["item2"]]
        ev1_fork = self.result["id_map"]["evidence"][self.ids["ev1"]]
        self.rsm.link_evidence(
            idempotency_key="post-fork-link", item_id=item2_fork,
            evidence_id=ev1_fork, relation="SUPPORTS",
        )
        self.assertTrue(self.rsm.verify_replay(self.fork_id).consistent)
        link_row = self.store.connection.execute(
            "SELECT * FROM fork_link_map WHERE fork_task_id = ? AND relation = 'SUPPORTS'",
            (self.fork_id,),
        ).fetchone()
        self.store.connection.execute(
            "UPDATE fork_link_map SET fork_item_id = ?, fork_evidence_id = ? "
            "WHERE fork_task_id = ? AND source_item_id = ? AND source_evidence_id = ? "
            "AND relation = 'SUPPORTS'",
            (item2_fork, ev1_fork, self.fork_id,
             link_row["source_item_id"], link_row["source_evidence_id"]),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.fork_id)
        # Restore.
        self.store.connection.execute(
            "UPDATE fork_link_map SET fork_item_id = ?, fork_evidence_id = ? "
            "WHERE fork_task_id = ? AND source_item_id = ? AND source_evidence_id = ? "
            "AND relation = 'SUPPORTS'",
            (item1_fork, ev1_fork, self.fork_id,
             link_row["source_item_id"], link_row["source_evidence_id"]),
        )
        self.assertTrue(self.rsm.verify_replay(self.fork_id).consistent)
        # Extra/missing link identity: rewrite a source identity without touching
        # the referenced item_evidence row (FK remains valid).
        self.store.connection.execute(
            "UPDATE fork_link_map SET source_item_id = 'extra-item', "
            "source_evidence_id = 'extra-ev' WHERE fork_task_id = ? AND relation = 'CONTEXT'",
            (self.fork_id,),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(self.fork_id)

    def test_provenance_projection_for_non_fork_task_is_integrity_violation(self):
        other = self.rsm.create_task(idempotency_key="other", title="Other")
        other_id = other["task_id"]
        self.store.connection.execute(
            "INSERT INTO task_forks (fork_task_id, source_task_id, source_sequence, "
            "forked_at, schema_version) VALUES (?, ?, 1, ?, 1)",
            (other_id, self.source_id, "2026-12-20T00:00:00+00:00"),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(other_id)
        # Projection exists, so provenance API returns it; it is not a proof.
        self.assertIsInstance(
            self.rsm.get_fork_provenance(task_id=other_id), ForkProvenance
        )
        # Existing non-fork replay behavior of source is unaffected.
        self.assertTrue(self.rsm.verify_replay(self.source_id).consistent)


class ForkIdempotencyAtomicityTests(ForkTestBase):
    def test_idempotent_replay_after_source_changes_and_probe_before_source_lookup(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        self._item("item1", source_id)
        first = self.rsm.fork_task(
            idempotency_key="fork-key", source_task_id=source_id
        )
        fork_id = first["task"]["task_id"]
        # Source advances; same key/request still returns stored response unchanged.
        self._item("item2", source_id)
        events_before = _table_state(self.store, "events")
        forks_before = _table_state(self.store, "task_forks")
        replay = self.rsm.fork_task(
            idempotency_key="fork-key", source_task_id=source_id
        )
        self.assertEqual(replay, first)
        self.assertEqual(_table_state(self.store, "events"), events_before)
        self.assertEqual(_table_state(self.store, "task_forks"), forks_before)
        # Corrupt source so a fresh reconstruction would fail. The idempotent probe
        # must still return the stored response before any source lookup.
        self.store.connection.execute(
            "UPDATE tasks SET last_event_seq = 999 WHERE task_id = ?", (source_id,)
        )
        self.assertEqual(
            self.rsm.fork_task(idempotency_key="fork-key", source_task_id=source_id),
            first,
        )
        # Same key with a different request conflicts before source validation too.
        with self.assertRaises(IdempotencyConflict):
            self.rsm.fork_task(
                idempotency_key="fork-key", source_task_id=source_id, title="Other"
            )
        # A new key fails on the corrupted source and leaves no partial state.
        tasks_before = self.store.connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        with self.assertRaises(IntegrityViolation):
            self.rsm.fork_task(idempotency_key="new-key", source_task_id=source_id)
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0],
            tasks_before,
        )
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) FROM idempotency_records WHERE operation = 'fork_task'"
            ).fetchone()[0], 1,
        )

    def test_unresolved_none_parameters_are_part_of_canonical_request(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        self._item("item1", source_id)
        seq = self.rsm.get_snapshot(source_id).task["last_event_seq"]
        first = self.rsm.fork_task(
            idempotency_key="k", source_task_id=source_id,
            as_of_sequence=None, title=None,
        )
        with self.assertRaises(IdempotencyConflict):
            self.rsm.fork_task(
                idempotency_key="k", source_task_id=source_id,
                as_of_sequence=seq, title=None,
            )
        with self.assertRaises(IdempotencyConflict):
            self.rsm.fork_task(
                idempotency_key="k", source_task_id=source_id,
                as_of_sequence=None, title="Source",
            )
        # New key creates an independent fork.
        second = self.rsm.fork_task(
            idempotency_key="k2", source_task_id=source_id,
            as_of_sequence=None, title=None,
        )
        self.assertNotEqual(second["task"]["task_id"], first["task"]["task_id"])
        # Stored wrapper has fork sequence.
        raw = self.store.connection.execute(
            "SELECT response_json FROM idempotency_records "
            "WHERE operation = 'fork_task' AND idempotency_key = 'k'"
        ).fetchone()[0]
        stored = json.loads(raw)
        self.assertEqual(stored["executed_at_sequence"], first["task"]["last_event_seq"])
        self.assertEqual(stored["response"], first)

    def test_validation_syntax_and_request_errors_write_nothing(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        bad_cases = [
            dict(idempotency_key="", source_task_id=source_id),
            dict(idempotency_key="k", source_task_id=""),
            dict(idempotency_key="k1", source_task_id=source_id, as_of_sequence=True),
            dict(idempotency_key="k2", source_task_id=source_id, as_of_sequence="1"),
            dict(idempotency_key="k3", source_task_id=source_id, title=""),
            dict(idempotency_key="k4", source_task_id=source_id, title=123),
        ]
        for index, kwargs in enumerate(bad_cases):
            with self.subTest(index=index):
                with self.assertRaises(ValidationError):
                    self.rsm.fork_task(**kwargs)
        self.assertEqual(
            self.store.connection.execute(
                "SELECT COUNT(*) FROM idempotency_records WHERE operation = 'fork_task'"
            ).fetchone()[0], 0,
        )
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM task_forks").fetchone()[0], 0
        )

    def test_fk_failure_rolls_back_entire_fork_and_retry_succeeds(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        self._build_source(source_id)
        # The trigger fires on fork_link_map, i.e. after task, all fork events
        # and the id-map projections were already written: the latest possible
        # failure point inside the fork transaction.
        watched = (
            "tasks", "items", "evidence", "item_evidence", "relationships",
            "events", "idempotency_records",
        )
        baseline = {table: _table_state(self.store, table) for table in watched}
        self.store.connection.execute(
            "CREATE TRIGGER fail_fork_link BEFORE INSERT ON fork_link_map "
            "BEGIN SELECT RAISE(ABORT, 'FOREIGN KEY constraint failed'); END"
        )
        with self.assertRaises(StorageError):
            self.rsm.fork_task(idempotency_key="fork-fk", source_task_id=source_id)
        for table in watched:
            self.assertEqual(
                _table_state(self.store, table), baseline[table], table
            )
        self.assertEqual(_all_fork_tables(self.store), {
            "task_forks": [], "fork_id_map": [], "fork_link_map": [],
        })
        # Rollback removed the idempotency record; same key can retry.
        self.store.connection.execute("DROP TRIGGER fail_fork_link")
        result = self.rsm.fork_task(idempotency_key="fork-fk", source_task_id=source_id)
        self.assertTrue(self.rsm.verify_replay(result["task"]["task_id"]).consistent)


class ForkSchemaMigrationTests(unittest.TestCase):
    def test_foreign_keys_enabled_and_fk_schema_valid(self):
        store = SQLiteStore(":memory:")
        try:
            self.assertEqual(store.connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            other = store.new_connection()
            try:
                self.assertEqual(other.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            finally:
                other.close()
            self.assertEqual(store.connection.execute("PRAGMA foreign_key_check").fetchall(), [])
            fk_rows = [
                row for row in store.connection.execute("PRAGMA foreign_key_list(fork_link_map)")
                if row["table"] == "item_evidence"
            ]
            self.assertEqual(
                ([row["from"] for row in sorted(fk_rows, key=lambda r: r["seq"])],
                 [row["to"] for row in sorted(fk_rows, key=lambda r: r["seq"])]),
                (["fork_item_id", "fork_evidence_id", "relation"],
                 ["item_id", "evidence_id", "relation"]),
            )
        finally:
            store.close()

    def test_legacy_item_evidence_without_relation_parent_key_fails_controlled(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "legacy.db"
            conn = sqlite3.connect(path)
            try:
                conn.execute(
                    "CREATE TABLE item_evidence ("
                    "item_id TEXT NOT NULL, evidence_id TEXT NOT NULL, "
                    "relation TEXT NOT NULL, PRIMARY KEY (item_id, evidence_id))"
                )
                conn.commit()
            finally:
                conn.close()
            with self.assertRaises(StorageError):
                SQLiteStore(path)
            # Failed initialization rolled back schema additions; legacy table remains.
            conn = sqlite3.connect(path)
            try:
                columns = [row[1] for row in conn.execute("PRAGMA table_info(item_evidence)")]
                self.assertEqual(columns, ["item_id", "evidence_id", "relation"])
                self.assertIsNone(
                    conn.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'task_forks'"
                    ).fetchone()
                )
            finally:
                conn.close()

    def test_existing_database_migrates_and_forks_without_rewriting_old_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "existing.db"
            store = SQLiteStore(path)
            rsm = ReasoningStateManager(store, SteppingClock())
            source = rsm.create_task(idempotency_key="source", title="Existing")
            item = rsm.add_item(
                idempotency_key="item", task_id=source["task_id"],
                item_type="FACT", content="old content",
            )
            old_events = _table_state(store, "events")
            old_tasks = _table_state(store, "tasks")
            store.close()

            reopened = SQLiteStore(path)
            try:
                rsm2 = ReasoningStateManager(reopened, SteppingClock())
                self.assertTrue(rsm2.verify_replay(source["task_id"]).consistent)
                self.assertEqual(_table_state(reopened, "events"), old_events)
                self.assertEqual(_table_state(reopened, "tasks"), old_tasks)
                result = rsm2.fork_task(
                    idempotency_key="fork", source_task_id=source["task_id"]
                )
                self.assertTrue(rsm2.verify_replay(result["task"]["task_id"]).consistent)
                # Old events still have no fork-specific mandatory payload.
                source_events = [
                    dict(row) for row in reopened.connection.execute(
                        "SELECT * FROM events WHERE task_id = ? ORDER BY 1, 2, 3",
                        (source["task_id"],),
                    )
                ]
                self.assertEqual(source_events, old_events)
                self.assertIn(item["item_id"], result["id_map"]["items"])
            finally:
                reopened.close()

    def test_fork_link_map_rejects_orphan_reference_under_foreign_keys(self):
        store = SQLiteStore(":memory:")
        try:
            rsm = ReasoningStateManager(store, SteppingClock())
            source = rsm.create_task(idempotency_key="source", title="Source")
            item = rsm.add_item(
                idempotency_key="item", task_id=source["task_id"],
                item_type="FACT", content="content",
            )
            evidence = rsm.add_evidence(
                idempotency_key="ev", task_id=source["task_id"],
                kind="document", content="content",
            )
            rsm.link_evidence(
                idempotency_key="link", item_id=item["item_id"],
                evidence_id=evidence["evidence_id"], relation="SUPPORTS",
            )
            result = rsm.fork_task(
                idempotency_key="fork", source_task_id=source["task_id"]
            )
            fork_id = result["task"]["task_id"]
            # A mapping row whose fork endpoints have no item_evidence row
            # must be rejected by the real FK enforcement.
            with self.assertRaises(sqlite3.IntegrityError):
                store.connection.execute(
                    "INSERT INTO fork_link_map (fork_task_id, source_item_id, "
                    "source_evidence_id, relation, fork_item_id, fork_evidence_id) "
                    "VALUES (?, 'ghost-item', 'ghost-ev', 'SUPPORTS', 'ghost-item', 'ghost-ev')",
                    (fork_id,),
                )
            self.assertEqual(
                store.connection.execute("PRAGMA foreign_key_check").fetchall(), []
            )
            self.assertTrue(rsm.verify_replay(fork_id).consistent)
        finally:
            store.close()

    def test_existing_fork_database_passes_foreign_key_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "forked.db"
            store = SQLiteStore(path)
            try:
                rsm = ReasoningStateManager(store, SteppingClock())
                source = rsm.create_task(idempotency_key="source", title="Source")
                item = rsm.add_item(
                    idempotency_key="item", task_id=source["task_id"],
                    item_type="FACT", content="content",
                )
                evidence = rsm.add_evidence(
                    idempotency_key="ev", task_id=source["task_id"],
                    kind="document", content="content",
                )
                rsm.link_evidence(
                    idempotency_key="link", item_id=item["item_id"],
                    evidence_id=evidence["evidence_id"], relation="SUPPORTS",
                )
                result = rsm.fork_task(
                    idempotency_key="fork", source_task_id=source["task_id"]
                )
                fork_id = result["task"]["task_id"]
            finally:
                store.close()
            reopened = SQLiteStore(path)
            try:
                self.assertEqual(
                    reopened.connection.execute("PRAGMA foreign_key_check").fetchall(),
                    [],
                )
                self.assertTrue(
                    ReasoningStateManager(reopened, SteppingClock())
                    .verify_replay(fork_id).consistent
                )
            finally:
                reopened.close()


class ForkEventReplayTests(ForkTestBase):
    def test_replay_rejects_corrupted_fork_payload_and_order(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        self._build_source(source_id)
        result = self.rsm.fork_task(idempotency_key="fork", source_task_id=source_id)
        fork_id = result["task"]["task_id"]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        # Tamper with ITEM_FORKED metadata: provenance source sequence mismatch.
        row = self.store.connection.execute(
            "SELECT * FROM events WHERE task_id = ? AND event_type = 'ITEM_FORKED' "
            "ORDER BY event_seq LIMIT 1", (fork_id,),
        ).fetchone()
        original_payload = row["payload_json"]
        payload = json.loads(original_payload)
        payload["fork_ref"]["source_sequence"] += 1
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload), row["event_id"]),
        )
        for _ in range(2):
            with self.assertRaises(IntegrityViolation):
                self.rsm.verify_replay(fork_id)
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (original_payload, row["event_id"]),
        )
        self.assertTrue(self.rsm.verify_replay(fork_id).consistent)

        # Swap two ITEM_FORKED payloads to break canonical source ordering.
        rows = self.store.connection.execute(
            "SELECT event_id, payload_json FROM events WHERE task_id = ? "
            "AND event_type = 'ITEM_FORKED' ORDER BY event_seq", (fork_id,),
        ).fetchall()
        self.assertEqual(len(rows), 3)
        first_payload, second_payload = rows[0]["payload_json"], rows[1]["payload_json"]
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (second_payload, rows[0]["event_id"]),
        )
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (first_payload, rows[1]["event_id"]),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(fork_id)

    def test_replay_enforces_link_mapping_identity_and_relation(self):
        source = self.rsm.create_task(idempotency_key="source", title="Source")
        source_id = source["task_id"]
        item = self._item("item", source_id)
        ev = self._evidence("ev", source_id)
        self.rsm.link_evidence(
            idempotency_key="link", item_id=item["item_id"],
            evidence_id=ev["evidence_id"], relation="SUPPORTS",
        )
        result = self.rsm.fork_task(idempotency_key="fork", source_task_id=source_id)
        fork_id = result["task"]["task_id"]
        self.store.connection.execute("DROP TRIGGER events_no_update")
        row = self.store.connection.execute(
            "SELECT * FROM events WHERE task_id = ? AND event_type = 'ITEM_EVIDENCE_FORKED'",
            (fork_id,),
        ).fetchone()
        payload = json.loads(row["payload_json"])
        original = row["payload_json"]
        # Change relation only in fork_ref, disagreeing with entity.
        payload["fork_ref"]["relation"] = "CONTRADICTS"
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload), row["event_id"]),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(fork_id)
        # Change both entity and ref relation; source mapping has no CONTRADICTS
        # link in fork_link_map so projection comparison must fail.
        payload["item_evidence"]["relation"] = "CONTRADICTS"
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload), row["event_id"]),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.verify_replay(fork_id)
        self.store.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (original, row["event_id"]),
        )
        self.assertTrue(self.rsm.verify_replay(fork_id).consistent)


class ForkConcurrencyTests(unittest.TestCase):
    """Parallele fork_task-Aufrufe auf einer geteilten Datei-SQLite (WAL).

    Jeder Worker öffnet eine eigene SQLiteStore-Instanz, wie in
    test_execute_race.py. ``threading.Barrier`` startet die Aufrufe
    gleichzeitig; es gibt keine Sleep-Tests.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "rsm.sqlite")
        store = SQLiteStore(self.path)
        try:
            rsm = ReasoningStateManager(store, SteppingClock())
            source = rsm.create_task(idempotency_key="source", title="Source")
            self.source_id = source["task_id"]
            rsm.add_item(
                idempotency_key="item", task_id=self.source_id,
                item_type="FACT", content="content",
            )
            self.source_seq = rsm.get_snapshot(self.source_id).task[
                "last_event_seq"
            ]
        finally:
            store.close()

    def _run_workers(self, funcs):
        results: list = [None] * len(funcs)
        errors: list = [None] * len(funcs)
        barrier = threading.Barrier(len(funcs))

        def wrap(index, func):
            try:
                barrier.wait(timeout=10)
                results[index] = func()
            except Exception as exc:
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

    def _fork_file(self, **kwargs):
        store = SQLiteStore(self.path)
        try:
            mgr = ReasoningStateManager(store, SteppingClock())
            return mgr.fork_task(**kwargs)
        finally:
            store.close()

    def _inspect(self):
        store = SQLiteStore(self.path)
        try:
            conn = store.connection
            return {
                "fork_rows": conn.execute(
                    "SELECT * FROM task_forks ORDER BY fork_task_id"
                ).fetchall(),
                "idem": conn.execute(
                    "SELECT * FROM idempotency_records "
                    "WHERE operation = 'fork_task' ORDER BY idempotency_key"
                ).fetchall(),
                "tasks": conn.execute(
                    "SELECT task_id FROM tasks ORDER BY task_id"
                ).fetchall(),
            }
        finally:
            store.close()

    def test_parallel_identical_key_and_request_single_fork(self):
        funcs = [
            lambda: self._fork_file(
                idempotency_key="fork-key", source_task_id=self.source_id
            )
            for _ in range(2)
        ]
        results, errors = self._run_workers(funcs)
        self.assertEqual(errors, [None, None])
        self.assertEqual(results[0], results[1])
        state = self._inspect()
        self.assertEqual(len(state["fork_rows"]), 1)
        self.assertEqual(len(state["idem"]), 1)
        self.assertEqual(len(state["tasks"]), 2)
        fork_id = results[0]["task"]["task_id"]
        store = SQLiteStore(self.path)
        try:
            rsm = ReasoningStateManager(store, SteppingClock())
            self.assertTrue(rsm.verify_replay(fork_id).consistent)
            self.assertTrue(rsm.verify_replay(self.source_id).consistent)
            # The stored response is returned unchanged on later calls.
            self.assertEqual(
                rsm.fork_task(
                    idempotency_key="fork-key", source_task_id=self.source_id
                ),
                results[0],
            )
        finally:
            store.close()

    def test_parallel_same_key_different_request_conflicts(self):
        funcs = [
            lambda: self._fork_file(
                idempotency_key="fork-key", source_task_id=self.source_id
            ),
            lambda: self._fork_file(
                idempotency_key="fork-key", source_task_id=self.source_id,
                title="Other Title",
            ),
        ]
        results, errors = self._run_workers(funcs)
        self.assertEqual(len([e for e in errors if e is None]), 1)
        conflicts = [e for e in errors if isinstance(e, IdempotencyConflict)]
        self.assertEqual(len(conflicts), 1)
        winner = 0 if errors[0] is None else 1
        state = self._inspect()
        self.assertEqual(len(state["fork_rows"]), 1)
        self.assertEqual(len(state["tasks"]), 2)
        expected_title = "Other Title" if winner == 1 else "Source"
        self.assertEqual(results[winner]["task"]["title"], expected_title)
        store = SQLiteStore(self.path)
        try:
            rsm = ReasoningStateManager(store, SteppingClock())
            fork_id = results[winner]["task"]["task_id"]
            self.assertTrue(rsm.verify_replay(fork_id).consistent)
        finally:
            store.close()

    def test_parallel_different_keys_create_independent_forks(self):
        funcs = [
            lambda key=key: self._fork_file(
                idempotency_key=key, source_task_id=self.source_id
            )
            for key in ("fork-a", "fork-b")
        ]
        results, errors = self._run_workers(funcs)
        self.assertEqual(errors, [None, None])
        self.assertNotEqual(
            results[0]["task"]["task_id"], results[1]["task"]["task_id"]
        )
        state = self._inspect()
        self.assertEqual(len(state["fork_rows"]), 2)
        self.assertEqual(len(state["idem"]), 2)
        self.assertEqual(len(state["tasks"]), 3)
        store = SQLiteStore(self.path)
        try:
            rsm = ReasoningStateManager(store, SteppingClock())
            for result in results:
                fork_id = result["task"]["task_id"]
                self.assertTrue(rsm.verify_replay(fork_id).consistent)
                self.assertIsNotNone(rsm.get_fork_provenance(task_id=fork_id))
            self.assertTrue(rsm.verify_replay(self.source_id).consistent)
        finally:
            store.close()

    def test_fork_parallel_to_source_mutation_consistent_watermark(self):
        def mutate():
            store = SQLiteStore(self.path)
            try:
                mgr = ReasoningStateManager(store, SteppingClock())
                return mgr.add_item(
                    idempotency_key="mut-item", task_id=self.source_id,
                    item_type="FACT", content="added during race",
                )
            finally:
                store.close()

        funcs = [
            lambda: self._fork_file(
                idempotency_key="fork-key", source_task_id=self.source_id
            ),
            mutate,
        ]
        results, errors = self._run_workers(funcs)
        self.assertEqual(errors, [None, None])
        fork = results[0]
        fork_id = fork["task"]["task_id"]
        source_seq = fork["fork"]["source_sequence"]
        # The watermark must be a real, committed source watermark.
        self.assertGreaterEqual(source_seq, self.source_seq)
        store = SQLiteStore(self.path)
        try:
            rsm = ReasoningStateManager(store, SteppingClock())
            final_seq = rsm.get_snapshot(self.source_id).task["last_event_seq"]
            self.assertLessEqual(source_seq, final_seq)
            historical = rsm.reconstruct_historical_context(
                task_id=self.source_id, as_of_sequence=source_seq
            )
            # The fork contains exactly the state at its recorded watermark.
            self.assertEqual(
                len(historical.snapshot.items),
                len(rsm.get_snapshot(fork_id).items),
            )
            self.assertTrue(rsm.verify_replay(fork_id).consistent)
            self.assertTrue(rsm.verify_replay(self.source_id).consistent)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
