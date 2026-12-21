"""Read-only Dependency Validity Analysis.

Deckt die Core-Fassade ``analyze_dependency_validity`` ab: strukturelle
Statusauswertung aktiver direkter ``REQUIRES``-Relationships von
``DECISION``-Items zu ihren Voraussetzungen.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from rsm import (
    DecisionDependencyState,
    DecisionDependencyValidity,
    DependencyValidityReport,
    PrerequisiteAssessment,
    ReasoningStateManager,
    SQLiteStore,
)
from rsm.errors import IntegrityViolation, TaskNotFound
from rsm.models import ItemStatus, ItemType, RelationshipType


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class DependencyValidityCoreTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Validity")
        self.task_id = self.task["task_id"]

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, item_type: str = "FACT") -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type=item_type,
            content=f"content-{key}",
        )

    def _decision(self, key: str) -> dict:
        return self._item(key, "DECISION")

    def _move(self, item: dict, targets: tuple[str, ...], key: str) -> dict:
        current = item
        for index, target in enumerate(targets):
            current = self.rsm.apply_transition(
                idempotency_key=f"{key}-t{index}",
                item_id=item["item_id"],
                expected_version=current["version"],
                target_status=target,
                reason=f"move to {target}",
            )
        return current

    def _rel(
        self,
        source: dict,
        target: dict,
        key: str,
        relation_type: str = "REQUIRES",
    ) -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type=relation_type,
            reason="rel",
            actor="tester",
        )

    def _analyze(self, *, task_id: str | None = None) -> DependencyValidityReport:
        return self.rsm.analyze_dependency_validity(
            task_id=self.task_id if task_id is None else task_id
        )

    def _single(self, report: DependencyValidityReport) -> DecisionDependencyValidity:
        self.assertEqual(len(report.decisions), 1)
        return report.decisions[0]

    def _watermark(self) -> int:
        return self.rsm.get_snapshot(self.task_id).task["last_event_seq"]

    def _state_dump(self) -> dict:
        dump = {}
        for table in (
            "tasks",
            "items",
            "evidence",
            "item_evidence",
            "relationships",
            "events",
            "idempotency_records",
        ):
            rows = self.store.connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
            dump[table] = [tuple(row) for row in rows]
        return dump

    # -- status semantics -------------------------------------------------

    def test_active_prerequisite_has_no_finding(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        rel = self._rel(decision, prerequisite, "rel")

        report = self._analyze()

        self.assertIsInstance(report, DependencyValidityReport)
        self.assertEqual(report.task_id, self.task_id)
        self.assertEqual(report.relation_type, RelationshipType.REQUIRES)
        self.assertEqual(report.evaluated_at_sequence, self._watermark())
        row = self._single(report)
        self.assertEqual(row.decision_item_id, decision["item_id"])
        self.assertEqual(row.decision_status, ItemStatus.ACTIVE)
        self.assertEqual(row.state, DecisionDependencyState.ALL_PREREQUISITES_ACTIVE)
        self.assertEqual(
            row.prerequisites,
            (
                PrerequisiteAssessment(
                    relationship_id=rel["relationship_id"],
                    prerequisite_item_id=prerequisite["item_id"],
                    prerequisite_status=ItemStatus.ACTIVE,
                    finding=None,
                ),
            ),
        )

    def test_non_active_prerequisite_statuses_are_preserved_exactly(self):
        cases = (
            ("UNDER_REVIEW", "FACT", ("UNDER_REVIEW",)),
            ("CONFIRMED", "FACT", ("UNDER_REVIEW", "CONFIRMED")),
            ("REJECTED", "HYPOTHESIS", ("UNDER_REVIEW", "REJECTED")),
            (
                "INVALIDATED",
                "FACT",
                ("UNDER_REVIEW", "CONFIRMED", "INVALIDATED"),
            ),
            ("RESOLVED", "OPEN", ("UNDER_REVIEW", "RESOLVED")),
        )
        for status, item_type, path in cases:
            with self.subTest(status=status):
                self.tearDown()
                self.setUp()
                decision = self._decision("decision")
                prerequisite = self._item("prereq", item_type)
                prerequisite = self._move(prerequisite, path, "prereq")
                rel = self._rel(decision, prerequisite, "rel")

                row = self._single(self._analyze())

                self.assertEqual(
                    row.state, DecisionDependencyState.HAS_NON_ACTIVE_PREREQUISITE
                )
                assessment = row.prerequisites[0]
                self.assertEqual(assessment.relationship_id, rel["relationship_id"])
                self.assertEqual(
                    assessment.prerequisite_item_id, prerequisite["item_id"]
                )
                self.assertEqual(
                    assessment.prerequisite_status, ItemStatus(status)
                )
                self.assertEqual(
                    assessment.finding, "DECISION_HAS_NON_ACTIVE_PREREQUISITE"
                )

    # -- state classification ---------------------------------------------

    def test_decision_without_active_requires_has_no_active_prerequisites(self):
        decision = self._decision("decision")

        row = self._single(self._analyze())

        self.assertEqual(row.decision_status, ItemStatus.ACTIVE)
        self.assertEqual(row.state, DecisionDependencyState.NO_ACTIVE_PREREQUISITES)
        self.assertEqual(row.prerequisites, ())

    def test_decision_with_multiple_active_prerequisites(self):
        decision = self._decision("decision")
        first = self._item("prereq-a")
        second = self._item("prereq-b")
        self._rel(decision, first, "rel-a")
        self._rel(decision, second, "rel-b")

        row = self._single(self._analyze())

        self.assertEqual(row.state, DecisionDependencyState.ALL_PREREQUISITES_ACTIVE)
        self.assertEqual(len(row.prerequisites), 2)
        self.assertTrue(all(p.finding is None for p in row.prerequisites))

    def test_mixed_prerequisites_report_all_and_find_only_non_active(self):
        decision = self._decision("decision")
        active = self._item("prereq-active")
        invalidated = self._item("prereq-invalidated")
        invalidated = self._move(
            invalidated,
            ("UNDER_REVIEW", "CONFIRMED", "INVALIDATED"),
            "invalidated",
        )
        rel_active = self._rel(decision, active, "rel-active")
        rel_invalidated = self._rel(decision, invalidated, "rel-invalidated")

        row = self._single(self._analyze())

        self.assertEqual(
            row.state, DecisionDependencyState.HAS_NON_ACTIVE_PREREQUISITE
        )
        expected = sorted(
            (
                PrerequisiteAssessment(
                    relationship_id=rel_active["relationship_id"],
                    prerequisite_item_id=active["item_id"],
                    prerequisite_status=ItemStatus.ACTIVE,
                    finding=None,
                ),
                PrerequisiteAssessment(
                    relationship_id=rel_invalidated["relationship_id"],
                    prerequisite_item_id=invalidated["item_id"],
                    prerequisite_status=ItemStatus.INVALIDATED,
                    finding="DECISION_HAS_NON_ACTIVE_PREREQUISITE",
                ),
            ),
            key=lambda assessment: (
                assessment.prerequisite_item_id,
                assessment.relationship_id,
            ),
        )
        self.assertEqual(row.prerequisites, tuple(expected))

    def test_multiple_non_active_prerequisites_keep_individual_statuses(self):
        decision = self._decision("decision")
        rejected = self._item("prereq-rejected", "HYPOTHESIS")
        rejected = self._move(rejected, ("UNDER_REVIEW", "REJECTED"), "rejected")
        confirmed = self._item("prereq-confirmed")
        confirmed = self._move(
            confirmed, ("UNDER_REVIEW", "CONFIRMED"), "confirmed"
        )
        self._rel(decision, rejected, "rel-rejected")
        self._rel(decision, confirmed, "rel-confirmed")

        row = self._single(self._analyze())

        self.assertEqual(
            row.state, DecisionDependencyState.HAS_NON_ACTIVE_PREREQUISITE
        )
        expected_statuses = dict(
            sorted(
                (
                    (rejected["item_id"], ItemStatus.REJECTED),
                    (confirmed["item_id"], ItemStatus.CONFIRMED),
                )
            )
        )
        self.assertEqual(
            [p.prerequisite_status for p in row.prerequisites],
            list(expected_statuses.values()),
        )
        self.assertTrue(
            all(
                p.finding == "DECISION_HAS_NON_ACTIVE_PREREQUISITE"
                for p in row.prerequisites
            )
        )

    # -- relationship semantics -------------------------------------------

    def test_only_requires_relationships_are_considered(self):
        decision = self._decision("decision")
        for relation_type in ("DEPENDS_ON", "RELATES_TO", "CONTRADICTS"):
            with self.subTest(relation_type=relation_type):
                prerequisite = self._item(f"prereq-{relation_type}")
                prerequisite = self._move(
                    prerequisite, ("UNDER_REVIEW",), f"review-{relation_type}"
                )
                self._rel(
                    decision,
                    prerequisite,
                    f"rel-{relation_type}",
                    relation_type=relation_type,
                )

        row = self._single(self._analyze())

        self.assertEqual(row.state, DecisionDependencyState.NO_ACTIVE_PREREQUISITES)
        self.assertEqual(row.prerequisites, ())

    def test_revoked_relationship_is_ignored_and_creates_no_finding(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        prerequisite = self._move(
            prerequisite, ("UNDER_REVIEW", "CONFIRMED", "INVALIDATED"), "prereq"
        )
        rel = self._rel(decision, prerequisite, "rel")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="withdrawn",
            actor="tester",
        )

        row = self._single(self._analyze())

        self.assertEqual(row.state, DecisionDependencyState.NO_ACTIVE_PREREQUISITES)
        self.assertEqual(row.prerequisites, ())

    def test_recreated_requires_relationship_is_evaluated(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        first = self._rel(decision, prerequisite, "rel-old")
        self.rsm.revoke_relationship(
            idempotency_key="revoke-old",
            relationship_id=first["relationship_id"],
            expected_version=1,
            reason="superseded",
            actor="tester",
        )
        second = self._rel(decision, prerequisite, "rel-new")

        row = self._single(self._analyze())

        self.assertEqual(row.state, DecisionDependencyState.ALL_PREREQUISITES_ACTIVE)
        self.assertEqual(len(row.prerequisites), 1)
        self.assertEqual(
            row.prerequisites[0].relationship_id, second["relationship_id"]
        )

    def test_direction_decision_is_source_and_prerequisite_is_target(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        prerequisite = self._move(prerequisite, ("UNDER_REVIEW",), "prereq")
        # Umgekehrte Richtung: prerequisite REQUIRES decision.
        self._rel(prerequisite, decision, "reverse")

        decision_row = self._single(self._analyze())

        self.assertEqual(
            decision_row.state,
            DecisionDependencyState.NO_ACTIVE_PREREQUISITES,
        )
        self.assertEqual(decision_row.prerequisites, ())

    def test_transitive_dependencies_are_not_evaluated(self):
        first = self._decision("decision-a")
        second = self._decision("decision-b")
        inactive = self._item("prereq")
        inactive = self._move(inactive, ("UNDER_REVIEW",), "prereq")
        self._rel(first, second, "rel-a-b")
        self._rel(second, inactive, "rel-b-c")

        report = self._analyze()
        by_id = {row.decision_item_id: row for row in report.decisions}

        self.assertEqual(
            by_id[first["item_id"]].state,
            DecisionDependencyState.ALL_PREREQUISITES_ACTIVE,
        )
        self.assertEqual(
            by_id[second["item_id"]].state,
            DecisionDependencyState.HAS_NON_ACTIVE_PREREQUISITE,
        )

    # -- item semantics ---------------------------------------------------

    def test_only_decision_items_are_reported(self):
        fact = self._item("fact")
        self._decision("decision")
        prerequisite = self._item("prereq")
        self._rel(fact, prerequisite, "rel-fact")

        report = self._analyze()

        expected = sorted(
            item["item_id"]
            for item in self.rsm.get_snapshot(self.task_id).items
            if item["item_type"] == ItemType.DECISION
        )
        self.assertEqual(
            [row.decision_item_id for row in report.decisions], expected
        )
        self.assertEqual(len(report.decisions), 1)
        self.assertEqual(report.decisions[0].decision_status, ItemStatus.ACTIVE)

    def test_all_decision_statuses_remain_analyzable_and_exact(self):
        cases = (
            ("ACTIVE", ()),
            ("UNDER_REVIEW", ("UNDER_REVIEW",)),
            ("CONFIRMED", ("UNDER_REVIEW", "CONFIRMED")),
            (
                "INVALIDATED",
                ("UNDER_REVIEW", "CONFIRMED", "INVALIDATED"),
            ),
            ("RESOLVED", ("RESOLVED",)),
        )
        expected: dict[str, ItemStatus] = {}
        for status, path in cases:
            decision = self._decision(f"decision-{status.lower()}")
            if path:
                decision = self._move(decision, path, f"decision-{status}")
            expected[decision["item_id"]] = ItemStatus(status)

        report = self._analyze()

        self.assertEqual(
            {row.decision_item_id: row.decision_status for row in report.decisions},
            expected,
        )

    # -- integrity and transaction ---------------------------------------

    def test_task_not_found(self):
        with self.assertRaises(TaskNotFound):
            self._analyze(task_id="missing-task")

    def test_task_scope_is_respected(self):
        other_task = self.rsm.create_task(idempotency_key="task-2", title="Other")
        other_decision = self.rsm.add_item(
            idempotency_key="other-decision",
            task_id=other_task["task_id"],
            item_type="DECISION",
            content="other",
        )
        other_prereq = self.rsm.add_item(
            idempotency_key="other-prereq",
            task_id=other_task["task_id"],
            item_type="FACT",
            content="other-prereq",
        )
        self.rsm.create_relationship(
            idempotency_key="other-rel",
            source_item_id=other_decision["item_id"],
            target_item_id=other_prereq["item_id"],
            relation_type="REQUIRES",
            reason="rel",
            actor="tester",
        )
        decision = self._decision("decision")

        report = self._analyze()

        self.assertEqual(
            [row.decision_item_id for row in report.decisions],
            [decision["item_id"]],
        )

    def test_corrupted_relationship_projection_raises_integrity_violation(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        rel = self._rel(decision, prerequisite, "rel")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET target_item_id = ? WHERE relationship_id = ?",
            ("missing-endpoint", rel["relationship_id"]),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")

        with self.assertRaises(IntegrityViolation):
            self._analyze()

    def test_corrupted_unselected_relationship_is_not_ignored(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        other = self._item("other")
        self._rel(decision, prerequisite, "rel-selected")
        unselected = self._rel(other, prerequisite, "rel-unselected", "DEPENDS_ON")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET source_item_id = ? WHERE relationship_id = ?",
            ("missing-endpoint", unselected["relationship_id"]),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")

        with self.assertRaises(IntegrityViolation):
            self._analyze()

    def test_corrupted_revoked_relationship_is_not_ignored(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        rel = self._rel(decision, prerequisite, "rel")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="revoked",
            actor="tester",
        )
        self.store.connection.execute(
            "UPDATE relationships SET revoked_reason = ? WHERE relationship_id = ?",
            ("  padded reason  ", rel["relationship_id"]),
        )

        with self.assertRaises(IntegrityViolation):
            self._analyze()

    def test_duplicate_active_relationship_identity_is_integrity_violation(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        rel = self._rel(decision, prerequisite, "rel")
        self.store.connection.execute("DROP INDEX relationships_active_identity")
        self.store.connection.execute(
            "INSERT INTO relationships SELECT ?, task_id, source_item_id, "
            "source_item_task_id, target_item_id, target_item_task_id, "
            "relation_type, status, relationship_version, created_at, "
            "updated_at, created_by, revoked_at, revoked_reason "
            "FROM relationships WHERE relationship_id = ?",
            ("duplicate-relationship-id", rel["relationship_id"]),
        )

        with self.assertRaises(IntegrityViolation):
            self._analyze()

    def test_corrupted_item_status_is_integrity_violation(self):
        decision = self._decision("decision")
        self.store.connection.execute("PRAGMA ignore_check_constraints = ON")
        self.store.connection.execute(
            "UPDATE items SET status = ? WHERE item_id = ?",
            ("UNKNOWN", decision["item_id"]),
        )
        self.store.connection.execute("PRAGMA ignore_check_constraints = OFF")

        with self.assertRaises(IntegrityViolation):
            self._analyze()

    # -- determinism, snapshot and read-only guarantees -------------------

    def test_results_are_deterministic_and_sorted(self):
        decision_b = self._decision("decision-b")
        decision_a = self._decision("decision-a")
        prereq_b = self._item("prereq-b")
        prereq_a = self._item("prereq-a")
        prereq_a = self._move(prereq_a, ("UNDER_REVIEW",), "prereq-a")
        self._rel(decision_b, prereq_b, "rel-b")
        self._rel(decision_b, prereq_a, "rel-a")
        self._rel(decision_a, prereq_b, "rel-c")

        first = self._analyze()
        second = self._analyze()

        self.assertEqual(first, second)
        self.assertEqual(
            [row.decision_item_id for row in first.decisions],
            sorted([decision_a["item_id"], decision_b["item_id"]]),
        )
        row_b = next(
            row
            for row in first.decisions
            if row.decision_item_id == decision_b["item_id"]
        )
        self.assertEqual(
            [p.prerequisite_item_id for p in row_b.prerequisites],
            sorted([prereq_a["item_id"], prereq_b["item_id"]]),
        )
        self.assertEqual(row_b.state, DecisionDependencyState.HAS_NON_ACTIVE_PREREQUISITE)

    def test_watermark_comes_from_same_snapshot_and_advances_with_mutations(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        first = self._analyze()
        self.assertEqual(first.evaluated_at_sequence, self._watermark())

        self._rel(decision, prerequisite, "rel")
        second = self._analyze()
        self.assertEqual(second.evaluated_at_sequence, self._watermark())
        self.assertEqual(
            second.evaluated_at_sequence, first.evaluated_at_sequence + 1
        )

    def test_analysis_is_read_only_and_decision_remains_untouched(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        prerequisite = self._move(
            prerequisite, ("UNDER_REVIEW", "CONFIRMED", "INVALIDATED"), "prereq"
        )
        self._rel(decision, prerequisite, "rel")
        before = self._state_dump()
        replay_before = self.rsm.verify_replay(self.task_id)

        report = self._analyze()
        with self.assertRaises(TaskNotFound):
            self._analyze(task_id="missing-task")

        self.assertEqual(report.decisions[0].decision_status, ItemStatus.ACTIVE)
        snapshot_decision = next(
            item
            for item in self.rsm.get_snapshot(self.task_id).items
            if item["item_id"] == decision["item_id"]
        )
        self.assertEqual(snapshot_decision["status"], "ACTIVE")
        self.assertEqual(snapshot_decision["version"], decision["version"])
        self.assertEqual(self._state_dump(), before)
        replay_after = self.rsm.verify_replay(self.task_id)
        self.assertTrue(replay_after.consistent)
        self.assertEqual(replay_after.event_count, replay_before.event_count)

    def test_existing_graph_analysis_is_unchanged(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        self._rel(decision, prerequisite, "rel")
        before = self.rsm.analyze_item_graph(
            task_id=self.task_id,
            item_id=decision["item_id"],
            analysis="dependencies",
        )

        self._analyze()

        after = self.rsm.analyze_item_graph(
            task_id=self.task_id,
            item_id=decision["item_id"],
            analysis="dependencies",
        )
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
