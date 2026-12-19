from __future__ import annotations

import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import IntegrityViolation, ItemNotFound, TaskNotFound, ValidationError
from rsm.models import AnalysisResult, DependencyResult


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


class AfterTaskSelectConnection:
    def __init__(self, connection, callback):
        self.connection = connection
        self.callback = callback
        self.called = False

    def execute(self, sql, parameters=()):
        result = self.connection.execute(sql, parameters)
        if not self.called and sql == "SELECT * FROM tasks WHERE task_id = ?":
            self.called = True
            self.callback()
        return result

    def close(self):
        self.connection.close()


class Phase5Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Analysis")

    def tearDown(self):
        self.store.close()

    def _item(self, key: str, content: str) -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task["task_id"],
            item_type="FACT",
            content=content,
        )

    def _depends_on(self, source: dict, target: dict, key: str = "rel") -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type="DEPENDS_ON",
            reason="dependency",
            actor="tester",
        )

    def test_transitive_dependencies_returns_analysis_result_for_direct_edge(self):
        source = self._item("source", "A")
        target = self._item("target", "B")
        relationship = self._depends_on(source, target)

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=source["item_id"]
        )

        self.assertIsInstance(result, AnalysisResult)
        self.assertEqual(result.analysis_id, "dependencies")
        self.assertEqual(result.start_item_id, source["item_id"])
        self.assertEqual(len(result.results), 1)
        entry = result.results[0]
        self.assertIsInstance(entry, DependencyResult)
        self.assertEqual(entry.item_id, target["item_id"])
        self.assertEqual(entry.distance, 1)
        self.assertEqual(entry.path_item_ids, (source["item_id"], target["item_id"]))
        self.assertEqual(entry.path_relationship_ids, (relationship["relationship_id"],))
        self.assertTrue(result.complete)

    def test_transitive_dependencies_follows_chain_to_distance_two(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        rel_ab = self._depends_on(a, b, "rel-ab")
        rel_bc = self._depends_on(b, c, "rel-bc")

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual(
            [(entry.item_id, entry.distance) for entry in result.results],
            [(b["item_id"], 1), (c["item_id"], 2)],
        )
        self.assertEqual(result.results[1].path_item_ids, (a["item_id"], b["item_id"], c["item_id"]))
        self.assertEqual(result.results[1].path_relationship_ids, (rel_ab["relationship_id"], rel_bc["relationship_id"]))
        self.assertTrue(result.complete)

        reverse = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=c["item_id"]
        )
        self.assertEqual(reverse.results, ())
        self.assertTrue(reverse.complete)

    def test_dependency_edge_semantics(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        d = self._item("d", "D")
        requires = self.rsm.create_relationship(
            idempotency_key="rel-requires",
            source_item_id=a["item_id"], target_item_id=b["item_id"],
            relation_type="REQUIRES", reason="requires", actor="tester",
        )
        self.rsm.create_relationship(
            idempotency_key="rel-relates",
            source_item_id=a["item_id"], target_item_id=c["item_id"],
            relation_type="RELATES_TO", reason="relates", actor="tester",
        )
        revoked = self.rsm.create_relationship(
            idempotency_key="rel-revoked",
            source_item_id=a["item_id"], target_item_id=d["item_id"],
            relation_type="DEPENDS_ON", reason="revoked", actor="tester",
        )
        self.rsm.revoke_relationship(
            idempotency_key="revoke", relationship_id=revoked["relationship_id"],
            expected_version=1, reason="revoke", actor="tester",
        )

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual([entry.item_id for entry in result.results], [b["item_id"]])
        self.assertEqual(result.results[0].path_relationship_ids, (requires["relationship_id"],))
        self.assertTrue(result.complete)

        target_side = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=b["item_id"]
        )
        self.assertEqual(target_side.results, ())

    def test_direct_dependencies_returns_only_immediate_dependencies(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        rel_ab = self._depends_on(a, b, "rel-ab")
        self._depends_on(b, c, "rel-bc")

        result = self.rsm.get_direct_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertIsInstance(result, AnalysisResult)
        self.assertEqual(result.analysis_id, "dependencies")
        self.assertEqual(len(result.results), 1)
        entry = result.results[0]
        self.assertEqual(entry.item_id, b["item_id"])
        self.assertEqual(entry.distance, 1)
        self.assertEqual(entry.path_item_ids, (a["item_id"], b["item_id"]))
        self.assertEqual(entry.path_relationship_ids, (rel_ab["relationship_id"],))
        self.assertFalse(result.complete)

    def test_direct_dependencies_complete_when_no_further_reachable_items(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._depends_on(a, b)

        result = self.rsm.get_direct_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual(len(result.results), 1)
        self.assertTrue(result.complete)

    def test_max_depth_zero_returns_empty_incomplete_result(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._depends_on(a, b)

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_depth=0
        )

        self.assertEqual(result.results, ())
        self.assertFalse(result.complete)

    def test_max_depth_one_truncates_chain(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(b, c, "rel-bc")

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_depth=1
        )

        self.assertEqual([entry.item_id for entry in result.results], [b["item_id"]])
        self.assertFalse(result.complete)

    def test_max_nodes_limits_confirmed_nodes_deterministically(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        d = self._item("d", "D")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(a, c, "rel-ac")
        self._depends_on(a, d, "rel-ad")

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_nodes=2
        )

        expected_winner = min(b["item_id"], c["item_id"], d["item_id"])
        self.assertEqual(len(result.results), 1)
        self.assertEqual(result.results[0].item_id, expected_winner)
        self.assertEqual(result.results[0].distance, 1)
        self.assertEqual(result.results[0].path_item_ids, (a["item_id"], expected_winner))
        self.assertFalse(result.complete)

    def test_max_nodes_two_confirms_single_dependency(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._depends_on(a, b)

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_nodes=2
        )

        self.assertEqual(len(result.results), 1)
        self.assertTrue(result.complete)

    def test_invalid_limits_raise_validation_error(self):
        a = self._item("a", "A")
        for kwargs in ({"max_depth": -1}, {"max_depth": True}, {"max_nodes": 0}, {"max_nodes": -2}, {"max_nodes": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                self.rsm.get_transitive_dependencies(
                    task_id=self.task["task_id"], item_id=a["item_id"], **kwargs
                )

    def test_canonical_path_wins_among_equal_length_paths(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        d = self._item("d", "D")
        rel_ab = self._depends_on(a, b, "rel-ab")
        rel_ac = self._depends_on(a, c, "rel-ac")
        rel_bd = self._depends_on(b, d, "rel-bd")
        rel_cd = self._depends_on(c, d, "rel-cd")
        canonical_intermediate = min(b["item_id"], c["item_id"])
        expected_rel = rel_bd if canonical_intermediate == b["item_id"] else rel_cd

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        d_entries = [entry for entry in result.results if entry.item_id == d["item_id"]]
        self.assertEqual(len(d_entries), 1)
        self.assertEqual(d_entries[0].distance, 2)
        self.assertEqual(
            d_entries[0].path_item_ids,
            (a["item_id"], canonical_intermediate, d["item_id"]),
        )
        first_rel = rel_ab if canonical_intermediate == b["item_id"] else rel_ac
        self.assertEqual(
            d_entries[0].path_relationship_ids,
            (first_rel["relationship_id"], expected_rel["relationship_id"]),
        )
        self.assertTrue(result.complete)

    def test_canonical_relationship_path_breaks_item_path_tie(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        depends = self._depends_on(a, b, "rel-depends")
        requires = self.rsm.create_relationship(
            idempotency_key="rel-requires",
            source_item_id=a["item_id"], target_item_id=b["item_id"],
            relation_type="REQUIRES", reason="requires", actor="tester",
        )
        expected_rel = min(depends["relationship_id"], requires["relationship_id"])

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual(len(result.results), 1)
        self.assertEqual(result.results[0].path_item_ids, (a["item_id"], b["item_id"]))
        self.assertEqual(result.results[0].path_relationship_ids, (expected_rel,))

    def test_cycle_terminates_and_start_item_is_never_a_result(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(b, a, "rel-ba")

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual([entry.item_id for entry in result.results], [b["item_id"]])
        self.assertTrue(result.complete)

    def test_transitive_impact_traverses_against_dependency_direction(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        rel_ab = self._depends_on(a, b, "rel-ab")
        rel_bc = self._depends_on(b, c, "rel-bc")

        result = self.rsm.get_transitive_impact(
            task_id=self.task["task_id"], item_id=c["item_id"]
        )

        self.assertIsInstance(result, AnalysisResult)
        self.assertEqual(result.analysis_id, "impact")
        self.assertEqual(result.start_item_id, c["item_id"])
        self.assertEqual(
            [(entry.affected_item_id, entry.distance) for entry in result.results],
            [(b["item_id"], 1), (a["item_id"], 2)],
        )
        self.assertEqual(result.results[1].path_item_ids, (c["item_id"], b["item_id"], a["item_id"]))
        self.assertEqual(
            result.results[1].path_relationship_ids,
            (rel_bc["relationship_id"], rel_ab["relationship_id"]),
        )
        self.assertTrue(result.complete)

        forward = self.rsm.get_transitive_impact(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )
        self.assertEqual(forward.results, ())
        self.assertTrue(forward.complete)

    def test_transitive_impact_treats_symmetric_types_as_bidirectional(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        relationship = self.rsm.create_relationship(
            idempotency_key="rel-relates",
            source_item_id=a["item_id"], target_item_id=b["item_id"],
            relation_type="RELATES_TO", reason="relates", actor="tester",
        )

        from_high = self.rsm.get_transitive_impact(
            task_id=self.task["task_id"], item_id=b["item_id"]
        )
        self.assertEqual([entry.affected_item_id for entry in from_high.results], [a["item_id"]])
        self.assertEqual(from_high.results[0].path_item_ids, (b["item_id"], a["item_id"]))
        self.assertEqual(from_high.results[0].path_relationship_ids, (relationship["relationship_id"],))

        from_low = self.rsm.get_transitive_impact(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )
        self.assertEqual([entry.affected_item_id for entry in from_low.results], [b["item_id"]])

    def _historical_context(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        rel_ab = self._depends_on(a, b, "rel-ab")
        rel_bc = self._depends_on(b, c, "rel-bc")
        context = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"],
            as_of_sequence=self.rsm.get_snapshot(self.task["task_id"]).task["last_event_seq"],
        )
        return context, a, b, c, rel_ab, rel_bc

    def test_historical_transitive_dependencies_matches_current_analysis(self):
        context, a, b, c, rel_ab, rel_bc = self._historical_context()

        result = self.rsm.analyze_historical_context(
            context=context, item_id=a["item_id"], analysis="transitive_dependencies"
        )

        self.assertIsInstance(result, AnalysisResult)
        self.assertEqual(result.analysis_id, "dependencies")
        self.assertEqual(result.start_item_id, a["item_id"])
        self.assertEqual(
            [(entry.item_id, entry.distance) for entry in result.results],
            [(b["item_id"], 1), (c["item_id"], 2)],
        )
        self.assertEqual(
            result.results[1].path_relationship_ids,
            (rel_ab["relationship_id"], rel_bc["relationship_id"]),
        )
        self.assertTrue(result.complete)

    def test_historical_direct_dependencies_uses_depth_one(self):
        context, a, b, c, _rel_ab, _rel_bc = self._historical_context()

        result = self.rsm.analyze_historical_context(
            context=context, item_id=a["item_id"], analysis="direct_dependencies"
        )

        self.assertIsInstance(result, AnalysisResult)
        self.assertEqual([entry.item_id for entry in result.results], [b["item_id"]])
        self.assertFalse(result.complete)

    def test_historical_direct_impact_returns_four_field_list(self):
        context, a, b, c, rel_ab, rel_bc = self._historical_context()

        result = self.rsm.analyze_historical_context(
            context=context, item_id=c["item_id"], analysis="direct_impact"
        )

        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 1)
        self.assertEqual(
            result[0],
            {
                "affected_item_id": b["item_id"],
                "relationship_id": rel_bc["relationship_id"],
                "changed_item_role": "target",
                "impact_kind": "POTENTIAL_DIRECT_CANDIDATE",
            },
        )

    def test_historical_transitive_impact_uses_context_only(self):
        context, a, b, c, _rel_ab, _rel_bc = self._historical_context()

        result = self.rsm.analyze_historical_context(
            context=context, item_id=c["item_id"], analysis="transitive_impact"
        )

        self.assertIsInstance(result, AnalysisResult)
        self.assertEqual(result.analysis_id, "impact")
        self.assertEqual(
            [(entry.affected_item_id, entry.distance) for entry in result.results],
            [(b["item_id"], 1), (a["item_id"], 2)],
        )
        self.assertTrue(result.complete)

    def test_empty_graph_returns_empty_complete_result(self):
        a = self._item("a", "A")

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual(result.results, ())
        self.assertTrue(result.complete)

    def test_phase2_direct_impact_contract_is_unchanged(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        relationship = self._depends_on(a, b)

        result = self.rsm.get_potential_impact_candidates(item_id=b["item_id"])

        self.assertIsInstance(result, list)
        self.assertEqual(
            result,
            [{
                "affected_item_id": a["item_id"],
                "relationship_id": relationship["relationship_id"],
                "changed_item_role": "target",
                "impact_kind": "POTENTIAL_DIRECT_CANDIDATE",
            }],
        )

    def test_unknown_task_and_item_raise_typed_errors(self):
        a = self._item("a", "A")
        with self.assertRaises(TaskNotFound):
            self.rsm.get_transitive_dependencies(task_id="missing-task", item_id=a["item_id"])
        with self.assertRaises(ItemNotFound):
            self.rsm.get_transitive_dependencies(task_id=self.task["task_id"], item_id="missing-item")

        other_task = self.rsm.create_task(idempotency_key="other-task", title="Other")
        foreign = self.rsm.add_item(
            idempotency_key="foreign-item", task_id=other_task["task_id"],
            item_type="FACT", content="foreign",
        )
        with self.assertRaises(ItemNotFound):
            self.rsm.get_transitive_dependencies(task_id=self.task["task_id"], item_id=foreign["item_id"])

    def test_corrupted_active_relationship_raises_integrity_violation(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._depends_on(a, b)
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET source_item_id = ? WHERE task_id = ?",
            ("missing-endpoint", self.task["task_id"]),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")
        with self.assertRaises(IntegrityViolation):
            self.rsm.get_transitive_dependencies(task_id=self.task["task_id"], item_id=a["item_id"])

    def test_corrupted_revoked_relationship_still_raises_integrity_violation(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        relationship = self._depends_on(a, b)
        self.rsm.revoke_relationship(
            idempotency_key="revoke", relationship_id=relationship["relationship_id"],
            expected_version=1, reason="revoke", actor="tester",
        )
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET target_item_id = ? WHERE relationship_id = ?",
            ("missing-endpoint", relationship["relationship_id"]),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")
        with self.assertRaises(IntegrityViolation):
            self.rsm.get_transitive_dependencies(task_id=self.task["task_id"], item_id=a["item_id"])

    def test_terminal_item_remains_analyzable(self):
        a = self._item("a", "A")
        decision = self.rsm.add_item(
            idempotency_key="decision", task_id=self.task["task_id"],
            item_type="DECISION", content="decided",
        )
        self._depends_on(a, decision)
        self.rsm.apply_transition(
            idempotency_key="resolve", item_id=decision["item_id"],
            expected_version=1, target_status="RESOLVED", reason="done",
        )

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"]
        )

        self.assertEqual([entry.item_id for entry in result.results], [decision["item_id"]])

    def test_max_nodes_selection_sorts_globally_across_parents(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        x = self._item("x", "X")
        y = self._item("y", "Y")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(a, c, "rel-ac")
        self._depends_on(b, x, "rel-bx")
        self._depends_on(c, y, "rel-cy")
        branch = min(b["item_id"], c["item_id"])
        other = max(b["item_id"], c["item_id"])
        expected_leaf = x["item_id"] if branch == b["item_id"] else y["item_id"]

        result = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_nodes=4
        )

        self.assertEqual(
            [(entry.item_id, entry.distance) for entry in result.results],
            [(branch, 1), (other, 1), (expected_leaf, 2)],
        )
        leaf = result.results[2]
        self.assertEqual(leaf.path_item_ids, (a["item_id"], branch, expected_leaf))
        self.assertFalse(result.complete)

    def test_historical_analysis_ignores_later_current_changes(self):
        context, a, b, c, _rel_ab, rel_bc = self._historical_context()
        before = self.rsm.analyze_historical_context(
            context=context, item_id=a["item_id"], analysis="transitive_dependencies"
        )
        self.rsm.revoke_relationship(
            idempotency_key="late-revoke",
            relationship_id=rel_bc["relationship_id"],
            expected_version=1, reason="late", actor="tester",
        )
        self.rsm.create_relationship(
            idempotency_key="late-edge",
            source_item_id=c["item_id"], target_item_id=a["item_id"],
            relation_type="DEPENDS_ON", reason="late", actor="tester",
        )

        after = self.rsm.analyze_historical_context(
            context=context, item_id=a["item_id"], analysis="transitive_dependencies"
        )

        self.assertEqual(before, after)
        self.assertEqual([entry.item_id for entry in after.results], [b["item_id"], c["item_id"]])

    def test_historical_facade_rejects_invalid_arguments(self):
        context, a, _b, _c, _rel_ab, _rel_bc = self._historical_context()
        with self.assertRaises(ValidationError):
            self.rsm.analyze_historical_context(
                context=context, item_id=a["item_id"], analysis="nonsense"
            )
        with self.assertRaises(ValidationError):
            self.rsm.analyze_historical_context(
                context=context, item_id=a["item_id"], analysis="direct_dependencies", max_depth=1
            )
        with self.assertRaises(ValidationError):
            self.rsm.analyze_historical_context(
                context=context, item_id=a["item_id"], analysis="direct_impact", max_nodes=2
            )
        with self.assertRaises(ValidationError):
            self.rsm.analyze_historical_context(
                context=context, item_id=a["item_id"], analysis="transitive_dependencies", max_depth=-1
            )
        with self.assertRaises(ItemNotFound):
            self.rsm.analyze_historical_context(
                context=context, item_id="missing-item", analysis="transitive_dependencies"
            )

    def test_analysis_is_read_only(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._depends_on(a, b)
        events_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM events"
        ).fetchone()[0]
        idem_before = self.store.connection.execute(
            "SELECT COUNT(*) FROM idempotency_records"
        ).fetchone()[0]

        self.rsm.get_transitive_dependencies(task_id=self.task["task_id"], item_id=a["item_id"])
        self.rsm.get_transitive_impact(task_id=self.task["task_id"], item_id=b["item_id"])
        context = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"], as_of_sequence=4
        )
        self.rsm.analyze_historical_context(
            context=context, item_id=a["item_id"], analysis="transitive_dependencies"
        )

        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0],
            events_before,
        )
        self.assertEqual(
            self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records").fetchone()[0],
            idem_before,
        )
        self.assertTrue(self.rsm.verify_replay(self.task["task_id"]).consistent)

    def _context_with_relationship(self, context, relationship_id, transform):
        relationships = tuple(
            replace(entry, data=transform(entry.data))
            if entry.data.get("relationship_id") == relationship_id
            else entry
            for entry in context.snapshot.relationships
        )
        return replace(context, snapshot=replace(context.snapshot, relationships=relationships))

    def _context_with_item(self, context, item_id, transform):
        items = tuple(
            replace(entry, data=transform(entry.data))
            if entry.data.get("item_id") == item_id
            else entry
            for entry in context.snapshot.items
        )
        return replace(context, snapshot=replace(context.snapshot, items=items))

    def test_historical_context_rejects_inconsistent_active_lifecycle(self):
        context, a, _b, _c, rel_ab, _rel_bc = self._historical_context()
        cases = (
            {"revoked_at": "2026-01-01T00:00:00+00:00"},
            {"revoked_reason": "revoked"},
        )
        for fields in cases:
            with self.subTest(fields=fields):
                tampered = self._context_with_relationship(
                    context, rel_ab["relationship_id"], lambda data, f=fields: {**data, **f}
                )
                with self.assertRaises(IntegrityViolation):
                    self.rsm.analyze_historical_context(
                        context=tampered, item_id=a["item_id"], analysis="transitive_dependencies"
                    )

    def test_historical_context_rejects_inconsistent_revoked_lifecycle(self):
        context, a, _b, _c, rel_ab, _rel_bc = self._historical_context()
        cases = (
            {"status": "REVOKED"},
            {"status": "REVOKED", "revoked_at": "2026-01-01T00:00:00+00:00", "revoked_reason": ""},
            {"status": "REVOKED", "revoked_at": "2026-01-01T00:00:00+00:00", "revoked_reason": 42},
            {"status": "REVOKED", "revoked_reason": "revoked"},
        )
        for fields in cases:
            with self.subTest(fields=fields):
                tampered = self._context_with_relationship(
                    context, rel_ab["relationship_id"], lambda data, f=fields: {**data, **f}
                )
                with self.assertRaises(IntegrityViolation):
                    self.rsm.analyze_historical_context(
                        context=tampered, item_id=a["item_id"], analysis="transitive_dependencies"
                    )

    def test_historical_context_rejects_wrong_endpoint_task_ids(self):
        context, a, _b, _c, rel_ab, _rel_bc = self._historical_context()
        for field in ("source_item_task_id", "target_item_task_id"):
            with self.subTest(field=field):
                tampered = self._context_with_relationship(
                    context, rel_ab["relationship_id"], lambda data, f=field: {**data, f: "foreign-task"}
                )
                with self.assertRaises(IntegrityViolation):
                    self.rsm.analyze_historical_context(
                        context=tampered, item_id=a["item_id"], analysis="transitive_dependencies"
                    )

    def test_historical_context_rejects_malformed_structures(self):
        context, a, _b, _c, rel_ab, _rel_bc = self._historical_context()

        missing_item_field = self._context_with_item(
            context, a["item_id"], lambda data: {k: v for k, v in data.items() if k != "item_id"}
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=missing_item_field, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        missing_rel_field = self._context_with_relationship(
            context, rel_ab["relationship_id"], lambda data: {k: v for k, v in data.items() if k != "status"}
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=missing_rel_field, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        missing_task_field = replace(
            context,
            task=replace(context.task, data={k: v for k, v in context.task.data.items() if k != "task_id"}),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=missing_task_field, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        ghost_endpoint = self._context_with_relationship(
            context, rel_ab["relationship_id"], lambda data: {**data, "target_item_id": "ghost-item"}
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=ghost_endpoint, item_id=a["item_id"], analysis="transitive_dependencies"
            )

    def test_historical_context_rejects_wrong_structure_types(self):
        context, a, _b, _c, _rel_ab, _rel_bc = self._historical_context()

        wrong_task = replace(
            context,
            task=SimpleNamespace(data={"task_id": context.task.data["task_id"]}),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=wrong_task, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        wrong_snapshot = replace(
            context,
            snapshot=SimpleNamespace(
                items=context.snapshot.items,
                relationships=context.snapshot.relationships,
            ),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=wrong_snapshot, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        item_entry = context.snapshot.items[0]
        wrong_item_entry = replace(
            context,
            snapshot=replace(
                context.snapshot,
                items=(SimpleNamespace(data=item_entry.data),) + context.snapshot.items[1:],
            ),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=wrong_item_entry, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        rel_entry = context.snapshot.relationships[0]
        wrong_rel_entry = replace(
            context,
            snapshot=replace(
                context.snapshot,
                relationships=(SimpleNamespace(data=rel_entry.data),) + context.snapshot.relationships[1:],
            ),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=wrong_rel_entry, item_id=a["item_id"], analysis="transitive_dependencies"
            )

        list_items = replace(
            context,
            snapshot=replace(context.snapshot, items=list(context.snapshot.items)),
        )
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_context(
                context=list_items, item_id=a["item_id"], analysis="transitive_dependencies"
            )

    def test_combined_max_depth_and_max_nodes_limits(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        d = self._item("d", "D")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(b, c, "rel-bc")
        self._depends_on(c, d, "rel-cd")

        depth_and_nodes = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_depth=2, max_nodes=3
        )
        self.assertEqual(
            [(entry.item_id, entry.distance) for entry in depth_and_nodes.results],
            [(b["item_id"], 1), (c["item_id"], 2)],
        )
        self.assertFalse(depth_and_nodes.complete)

        nodes_only = self.rsm.get_transitive_dependencies(
            task_id=self.task["task_id"], item_id=a["item_id"], max_depth=10, max_nodes=2
        )
        self.assertEqual([entry.item_id for entry in nodes_only.results], [b["item_id"]])
        self.assertFalse(nodes_only.complete)

    def test_historical_direct_impact_symmetric_and_revoked(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        relates = self.rsm.create_relationship(
            idempotency_key="rel-relates",
            source_item_id=a["item_id"], target_item_id=b["item_id"],
            relation_type="RELATES_TO", reason="relates", actor="tester",
        )
        revoked_dep = self.rsm.create_relationship(
            idempotency_key="rel-dep",
            source_item_id=c["item_id"], target_item_id=a["item_id"],
            relation_type="DEPENDS_ON", reason="dep", actor="tester",
        )
        self.rsm.revoke_relationship(
            idempotency_key="revoke-dep",
            relationship_id=revoked_dep["relationship_id"],
            expected_version=1, reason="revoke", actor="tester",
        )
        context = self.rsm.reconstruct_historical_context(
            task_id=self.task["task_id"],
            as_of_sequence=self.rsm.get_snapshot(self.task["task_id"]).task["last_event_seq"],
        )

        result = self.rsm.analyze_historical_context(
            context=context, item_id=a["item_id"], analysis="direct_impact"
        )

        self.assertIsInstance(result, list)
        self.assertEqual(len(result), 1)
        self.assertEqual(
            result[0],
            {
                "affected_item_id": b["item_id"],
                "relationship_id": relates["relationship_id"],
                "changed_item_role": "endpoint",
                "impact_kind": "POTENTIAL_DIRECT_CANDIDATE",
            },
        )

    def test_current_analysis_uses_one_consistent_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/analysis-snapshot.sqlite"
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            task = writer.create_task(idempotency_key="snap-task", title="Snapshot")
            source = writer.add_item(
                idempotency_key="snap-a", task_id=task["task_id"],
                item_type="FACT", content="A",
            )
            target = writer.add_item(
                idempotency_key="snap-b", task_id=task["task_id"],
                item_type="FACT", content="B",
            )
            reader_store = SQLiteStore(path)
            reader = ReasoningStateManager(reader_store, FixedClock())
            committed = threading.Event()
            started = threading.Event()
            errors = []

            def write_after_snapshot():
                change_store = None
                try:
                    started.set()
                    change_store = SQLiteStore(path)
                    ReasoningStateManager(change_store, FixedClock()).create_relationship(
                        idempotency_key="snap-rel",
                        source_item_id=source["item_id"],
                        target_item_id=target["item_id"],
                        relation_type="DEPENDS_ON",
                        reason="late edge", actor="tester",
                    )
                    committed.set()
                except Exception as exc:
                    errors.append(exc)
                finally:
                    if change_store is not None:
                        change_store.close()

            thread = threading.Thread(target=write_after_snapshot)

            def after_snapshot():
                thread.start()
                self.assertTrue(started.wait(5))
                self.assertTrue(committed.wait(5))
                self.assertEqual(errors, [])

            reader_store.connection = AfterTaskSelectConnection(reader_store.connection, after_snapshot)
            result = reader.get_transitive_dependencies(
                task_id=task["task_id"], item_id=source["item_id"]
            )
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(result.results, ())
            self.assertTrue(result.complete)
            reader_store.close()
            writer_store.close()
