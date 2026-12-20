"""Phase 10 — Core-Wrapper ``analyze_item_graph``
(docs/rsm-phase-10-graph-analysis-spec.md).

Deckt den neuen öffentlichen Core-Einstiegspunkt ab: ``GraphAnalysisResult``
mit Task-Watermark und ``incomplete_reasons`` aus demselben Read-Snapshot.
Die Traversierungssemantik selbst ist durch tests/test_phase5.py abgedeckt
und darf sich nicht ändern.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import IntegrityViolation, ItemNotFound, TaskNotFound, ValidationError
from rsm.models import AnalysisResult, GraphAnalysisResult, ImpactResult


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class AnalyzeItemGraphCoreTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Graph")
        self.task_id = self.task["task_id"]

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, content: str = "x") -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type="FACT",
            content=content,
        )

    def _rel(self, source: dict, target: dict, relation_type: str, key: str) -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type=relation_type,
            reason="rel",
            actor="tester",
        )

    def _depends_on(self, source: dict, target: dict, key: str) -> dict:
        return self._rel(source, target, "DEPENDS_ON", key)

    def _analyze(self, item: dict, analysis: str = "dependencies", **kwargs) -> GraphAnalysisResult:
        return self.rsm.analyze_item_graph(
            task_id=self.task_id,
            item_id=item["item_id"],
            analysis=analysis,
            **kwargs,
        )

    def _watermark(self) -> int:
        return self.rsm.get_snapshot(self.task_id).task["last_event_seq"]

    # -- C1: Ergebnisform und Watermark ------------------------------------

    def test_returns_graph_analysis_result_with_same_snapshot_watermark(self):
        a = self._item("a")
        b = self._item("b")
        self._depends_on(a, b, "rel-ab")

        graph = self._analyze(a)

        self.assertIsInstance(graph, GraphAnalysisResult)
        self.assertIsInstance(graph.result, AnalysisResult)
        self.assertEqual(graph.result.analysis_id, "dependencies")
        self.assertEqual(graph.result.start_item_id, a["item_id"])
        self.assertEqual(graph.evaluated_at_sequence, self._watermark())
        self.assertEqual(graph.incomplete_reasons, ())
        self.assertTrue(graph.result.complete)

    def test_watermark_advances_with_mutations(self):
        a = self._item("a")
        first = self._analyze(a)
        self._item("b")
        second = self._analyze(a)
        self.assertEqual(second.evaluated_at_sequence, first.evaluated_at_sequence + 1)

    # -- C2: beide Modi auf gemischtem Graphen ------------------------------

    def test_dependencies_mode_sees_only_directed_dependency_edges(self):
        a = self._item("a")
        b = self._item("b")
        c = self._item("c")
        d = self._item("d")
        self._depends_on(a, b, "rel-ab")
        self._rel(a, c, "RELATES_TO", "rel-ac")
        self._depends_on(b, d, "rel-bd")

        graph = self._analyze(a, "dependencies")

        self.assertEqual(
            [(e.item_id, e.distance) for e in graph.result.results],
            [(b["item_id"], 1), (d["item_id"], 2)],
        )
        self.assertNotIn(c["item_id"], [e.item_id for e in graph.result.results])
        self.assertTrue(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ())

    def test_impact_mode_reverses_directed_and_both_ways_symmetric(self):
        a = self._item("a")
        b = self._item("b")
        c = self._item("c")
        d = self._item("d")
        self._depends_on(a, b, "rel-ab")
        self._rel(a, c, "RELATES_TO", "rel-ac")
        self._depends_on(b, d, "rel-bd")

        # Impact von d: umgekehrte DEPENDS_ON-Kette d -> b -> a; von a aus
        # ist das symmetrische RELATES_TO a-c in beiden Richtungen aktiv,
        # daher ist c in Distanz 3 ebenfalls erreichbar.
        impact_d = self._analyze(d, "impact")
        self.assertIsInstance(impact_d.result.results[0], ImpactResult)
        self.assertEqual(
            [(e.affected_item_id, e.distance) for e in impact_d.result.results],
            [(b["item_id"], 1), (a["item_id"], 2), (c["item_id"], 3)],
        )

        # Impact von a: kein umgekehrter DEPENDS_ON-Nachbar, aber
        # RELATES_TO ist symmetrisch → c in beide Richtungen.
        impact_a = self._analyze(a, "impact")
        self.assertEqual(
            [e.affected_item_id for e in impact_a.result.results],
            [c["item_id"]],
        )

        # DEPENDENCIES und IMPACT sind keine Inversen: dependencies von a
        # sieht b und d, impact von a sieht nur c.
        deps_a = self._analyze(a, "dependencies")
        self.assertEqual(
            {e.item_id for e in deps_a.result.results},
            {b["item_id"], d["item_id"]},
        )

    # -- C3: REVOKED-Edges unsichtbar ----------------------------------------

    def test_revoked_relationship_is_invisible_in_both_modes(self):
        a = self._item("a")
        b = self._item("b")
        rel = self._depends_on(a, b, "rel-ab")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="revoke",
            actor="tester",
        )

        deps = self._analyze(a, "dependencies")
        self.assertEqual(deps.result.results, ())
        self.assertTrue(deps.result.complete)
        self.assertEqual(deps.incomplete_reasons, ())

        impact = self._analyze(b, "impact")
        self.assertEqual(impact.result.results, ())
        self.assertTrue(impact.result.complete)
        self.assertEqual(impact.incomplete_reasons, ())

    # -- C4: Cross-Task / fehlende Items -------------------------------------

    def test_cross_task_and_missing_items_raise_item_not_found(self):
        other = self.rsm.create_task(idempotency_key="other", title="Other")
        foreign = self.rsm.add_item(
            idempotency_key="foreign", task_id=other["task_id"],
            item_type="FACT", content="foreign",
        )
        local = self._item("local")

        with self.assertRaises(ItemNotFound):
            self._analyze(foreign)
        with self.assertRaises(ItemNotFound):
            self.rsm.analyze_item_graph(
                task_id=self.task_id, item_id="missing-item", analysis="dependencies"
            )
        with self.assertRaises(TaskNotFound):
            self.rsm.analyze_item_graph(
                task_id="missing-task", item_id=local["item_id"], analysis="dependencies"
            )

    # -- C5: korrumpierter Graph → IntegrityViolation -------------------------

    def test_corrupted_relationship_raises_integrity_violation(self):
        a = self._item("a")
        b = self._item("b")
        self._depends_on(a, b, "rel-ab")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET source_item_id = ? WHERE task_id = ?",
            ("missing-endpoint", self.task_id),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")
        with self.assertRaises(IntegrityViolation):
            self._analyze(a)

    # -- C6: incomplete_reasons ----------------------------------------------

    def test_complete_walk_has_empty_reasons(self):
        a = self._item("a")
        b = self._item("b")
        self._depends_on(a, b, "rel-ab")

        graph = self._analyze(a, max_depth=10, max_nodes=100)
        self.assertTrue(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ())

    def test_max_depth_cut_reports_max_depth_reason(self):
        a = self._item("a")
        b = self._item("b")
        c = self._item("c")
        d = self._item("d")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(b, c, "rel-bc")
        self._depends_on(c, d, "rel-cd")

        graph = self._analyze(a, max_depth=1)
        self.assertFalse(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ("max_depth",))

    def test_max_nodes_cut_reports_max_nodes_reason(self):
        a = self._item("a")
        b = self._item("b")
        c = self._item("c")
        d = self._item("d")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(a, c, "rel-ac")
        self._depends_on(a, d, "rel-ad")

        graph = self._analyze(a, max_nodes=2)
        self.assertFalse(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ("max_nodes",))
        self.assertEqual(len(graph.result.results), 1)

    def test_both_bounds_hit_report_both_reasons_canonically(self):
        a = self._item("a")
        b = self._item("b")
        c = self._item("c")
        d = self._item("d")
        e = self._item("e")
        self._depends_on(a, b, "rel-ab")
        self._depends_on(a, c, "rel-ac")
        self._depends_on(b, d, "rel-bd")
        self._depends_on(c, e, "rel-ce")

        # max_nodes=2 lässt nur ein Level-1-Kind zu (Start + 1);
        # max_depth=1 stoppt vor dessen Expansion → beide Gründe.
        graph = self._analyze(a, max_depth=1, max_nodes=2)
        self.assertFalse(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ("max_depth", "max_nodes"))

    def test_max_depth_zero_with_neighbors_reports_max_depth(self):
        a = self._item("a")
        b = self._item("b")
        self._depends_on(a, b, "rel-ab")

        graph = self._analyze(a, max_depth=0)
        self.assertEqual(graph.result.results, ())
        self.assertFalse(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ("max_depth",))

    def test_max_depth_zero_without_neighbors_is_complete(self):
        a = self._item("a")

        graph = self._analyze(a, max_depth=0)
        self.assertEqual(graph.result.results, ())
        self.assertTrue(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ())

    def test_max_nodes_one_reports_max_nodes_when_neighbors_exist(self):
        a = self._item("a")
        b = self._item("b")
        self._depends_on(a, b, "rel-ab")

        graph = self._analyze(a, max_nodes=1)
        self.assertEqual(graph.result.results, ())
        self.assertFalse(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ("max_nodes",))

    def test_isolated_item_is_complete_with_empty_results(self):
        a = self._item("a")

        graph = self._analyze(a)
        self.assertEqual(graph.result.results, ())
        self.assertTrue(graph.result.complete)
        self.assertEqual(graph.incomplete_reasons, ())

    # -- Argumentvalidierung -------------------------------------------------

    def test_invalid_analysis_rejected(self):
        a = self._item("a")
        for bad in ("DEPENDENCIES", "dependencies ", "nonsense", "", None, 1):
            with self.subTest(analysis=bad):
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_item_graph(
                        task_id=self.task_id, item_id=a["item_id"], analysis=bad
                    )

    def test_invalid_limits_rejected(self):
        a = self._item("a")
        for kwargs in (
            {"max_depth": -1}, {"max_depth": True}, {"max_depth": "1"},
            {"max_nodes": 0}, {"max_nodes": -2}, {"max_nodes": True},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                self._analyze(a, **kwargs)

    # -- Read-only -------------------------------------------------------------

    def test_analysis_writes_nothing(self):
        a = self._item("a")
        b = self._item("b")
        self._depends_on(a, b, "rel-ab")
        before = {
            table: [
                tuple(r)
                for r in self.store.connection.execute(
                    f"SELECT * FROM {table} ORDER BY 1, 2"
                ).fetchall()
            ]
            for table in (
                "tasks", "items", "evidence", "item_evidence",
                "relationships", "events", "idempotency_records",
            )
        }
        self._analyze(a)
        self._analyze(b, "impact")
        after = {
            table: [
                tuple(r)
                for r in self.store.connection.execute(
                    f"SELECT * FROM {table} ORDER BY 1, 2"
                ).fetchall()
            ]
            for table in before
        }
        self.assertEqual(before, after)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)


if __name__ == "__main__":
    unittest.main()
