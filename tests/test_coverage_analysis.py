"""Read-only Coverage Analysis (docs/rsm-coverage-analysis-spec.md).

Deckt die Core-Fassade ``analyze_coverage`` mit explizit übergebenen
Requirement-/Verification-IDs und explizit gewähltem Relationship-Typ ab.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timezone

from rsm import (
    CoverageLink,
    CoverageReport,
    CoverageStatus,
    ReasoningStateManager,
    RequirementCoverage,
    SQLiteStore,
)
from rsm.errors import IntegrityViolation, ItemNotFound, TaskNotFound, ValidationError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class CoverageAnalysisCoreTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Coverage")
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

    def _rel(
        self,
        source: dict,
        target: dict,
        key: str,
        relation_type: str = "DEPENDS_ON",
    ) -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type=relation_type,
            reason="rel",
            actor="tester",
        )

    def _analyze(
        self,
        requirements: list[dict],
        verifications: list[dict],
        relation_type: str = "DEPENDS_ON",
        *,
        task_id: str | None = None,
    ) -> CoverageReport:
        return self.rsm.analyze_coverage(
            task_id=self.task_id if task_id is None else task_id,
            requirement_ids=[item["item_id"] for item in requirements],
            verification_ids=[item["item_id"] for item in verifications],
            relation_type=relation_type,
        )

    def _transition(self, item: dict, target_status: str, key: str) -> dict:
        current = self.rsm.apply_transition(
            idempotency_key=f"{key}-review",
            item_id=item["item_id"],
            expected_version=item["version"],
            target_status="UNDER_REVIEW",
            reason="review",
        )
        return self.rsm.apply_transition(
            idempotency_key=f"{key}-{target_status.lower()}",
            item_id=item["item_id"],
            expected_version=current["version"],
            target_status=target_status,
            reason="final decision",
        )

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

    # -- result shape and basic semantics --------------------------------

    def test_direct_active_link_covers_requirement(self):
        req = self._item("req")
        ver = self._item("ver")
        rel = self._rel(req, ver, "rel")

        report = self._analyze([req], [ver])

        self.assertIsInstance(report, CoverageReport)
        self.assertEqual(report.task_id, self.task_id)
        self.assertEqual(report.relation_type, "DEPENDS_ON")
        self.assertEqual(report.verification_item_ids, (ver["item_id"],))
        self.assertEqual(report.evaluated_at_sequence, self._watermark())
        self.assertEqual(len(report.requirements), 1)
        row = report.requirements[0]
        self.assertIsInstance(row, RequirementCoverage)
        self.assertEqual(row.requirement_item_id, req["item_id"])
        self.assertEqual(row.status, CoverageStatus.COVERED)
        self.assertEqual(len(row.links), 1)
        link = row.links[0]
        self.assertIsInstance(link, CoverageLink)
        self.assertEqual(link.relationship_id, rel["relationship_id"])
        self.assertEqual(link.verification_item_id, ver["item_id"])
        self.assertEqual(link.source_item_id, rel["source_item_id"])
        self.assertEqual(link.target_item_id, rel["target_item_id"])

    def test_direction_is_irrelevant_and_endpoints_are_reported_verbatim(self):
        req = self._item("req")
        ver = self._item("ver")
        # Verification is stored as the source; coverage must still match.
        rel = self._rel(ver, req, "rel")

        report = self._analyze([req], [ver])

        self.assertEqual(report.requirements[0].status, CoverageStatus.COVERED)
        link = report.requirements[0].links[0]
        self.assertEqual(link.source_item_id, ver["item_id"])
        self.assertEqual(link.target_item_id, req["item_id"])
        self.assertEqual(link.source_item_id, rel["source_item_id"])
        self.assertEqual(link.target_item_id, rel["target_item_id"])

    def test_symmetric_relationship_covers_requirement(self):
        req = self._item("req")
        ver = self._item("ver")
        rel = self._rel(req, ver, "rel", "RELATES_TO")

        report = self._analyze([req], [ver], "RELATES_TO")

        self.assertEqual(report.requirements[0].status, CoverageStatus.COVERED)
        link = report.requirements[0].links[0]
        self.assertEqual(link.source_item_id, rel["source_item_id"])
        self.assertEqual(link.target_item_id, rel["target_item_id"])

    def test_multiple_verifications_cover_one_requirement_in_sorted_order(self):
        req = self._item("req")
        ver_a = self._item("ver-a")
        ver_b = self._item("ver-b")
        rel_a = self._rel(req, ver_a, "rel-a")
        rel_b = self._rel(ver_b, req, "rel-b")

        report = self._analyze([req], [ver_b, ver_a])

        row = report.requirements[0]
        self.assertEqual(row.status, CoverageStatus.COVERED)
        self.assertEqual(
            [(link.verification_item_id, link.relationship_id) for link in row.links],
            sorted(
                [
                    (ver_a["item_id"], rel_a["relationship_id"]),
                    (ver_b["item_id"], rel_b["relationship_id"]),
                ]
            ),
        )
        self.assertEqual(
            report.verification_item_ids,
            tuple(sorted((ver_a["item_id"], ver_b["item_id"]))),
        )

    def test_requirements_are_sorted_and_uncovered_requirement_is_reported(self):
        req_a = self._item("req-a")
        req_b = self._item("req-b")
        ver = self._item("ver")
        self._rel(req_b, ver, "rel")

        report = self._analyze([req_b, req_a], [ver])

        self.assertEqual(
            [row.requirement_item_id for row in report.requirements],
            sorted((req_a["item_id"], req_b["item_id"])),
        )
        by_id = {
            row.requirement_item_id: row for row in report.requirements
        }
        self.assertEqual(
            by_id[req_a["item_id"]].status, CoverageStatus.UNCOVERED
        )
        self.assertEqual(by_id[req_a["item_id"]].links, ())
        self.assertEqual(
            by_id[req_b["item_id"]].status, CoverageStatus.COVERED
        )

    def test_selection_boundaries_and_direct_only_semantics(self):
        req = self._item("req")
        req_other = self._item("req-other")
        ver = self._item("ver")
        ver_other = self._item("ver-other")
        unselected = self._item("unselected")
        # Direct req -> ver link.
        direct = self._rel(req, ver, "rel-direct")
        # Same type but target is not selected as Verification.
        self._rel(req, unselected, "rel-unselected")
        # Different relation type.
        self._rel(req, ver_other, "rel-other-type", "RELATES_TO")
        # Requirement-to-Requirement edge must not create coverage.
        self._rel(req, req_other, "rel-req-req")
        # Verification-to-Verification edge must not create coverage.
        self._rel(ver, ver_other, "rel-ver-ver")

        report = self._analyze([req], [ver])

        row = report.requirements[0]
        self.assertEqual(row.status, CoverageStatus.COVERED)
        self.assertEqual(len(row.links), 1)
        # Only the direct req -> selected-ver link counts.
        self.assertEqual(
            row.links[0].relationship_id, direct["relationship_id"]
        )
        self.assertEqual(row.links[0].verification_item_id, ver["item_id"])

    def test_no_transitive_coverage(self):
        req = self._item("req")
        ver_direct = self._item("ver-direct")
        ver_indirect = self._item("ver-indirect")
        rel = self._rel(req, ver_direct, "rel-direct")
        self._rel(ver_direct, ver_indirect, "rel-indirect")

        report = self._analyze([req], [ver_direct, ver_indirect])

        links = report.requirements[0].links
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].relationship_id, rel["relationship_id"])
        self.assertEqual(links[0].verification_item_id, ver_direct["item_id"])

    # -- lifecycle and item status ----------------------------------------

    def test_only_active_relationships_count_and_recreated_link_replaces_revoked(self):
        req = self._item("req")
        ver = self._item("ver")
        old = self._rel(req, ver, "rel-old")
        self.rsm.revoke_relationship(
            idempotency_key="revoke-old",
            relationship_id=old["relationship_id"],
            expected_version=1,
            reason="superseded",
            actor="tester",
        )

        revoked_report = self._analyze([req], [ver])
        self.assertEqual(
            revoked_report.requirements[0].status, CoverageStatus.UNCOVERED
        )
        self.assertEqual(revoked_report.requirements[0].links, ())

        new = self._rel(req, ver, "rel-new")
        active_report = self._analyze([req], [ver])
        row = active_report.requirements[0]
        self.assertEqual(row.status, CoverageStatus.COVERED)
        self.assertEqual(len(row.links), 1)
        self.assertEqual(
            row.links[0].relationship_id, new["relationship_id"]
        )
        self.assertNotEqual(old["relationship_id"], new["relationship_id"])

    def test_relationship_type_change_updates_coverage_for_selected_type(self):
        req = self._item("req")
        ver = self._item("ver")
        rel = self._rel(req, ver, "rel")
        self.rsm.change_relationship(
            idempotency_key="change",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            relation_type="REQUIRES",
            reason="change type",
            actor="tester",
        )

        self.assertEqual(
            self._analyze([req], [ver], "DEPENDS_ON").requirements[0].status,
            CoverageStatus.UNCOVERED,
        )
        self.assertEqual(
            self._analyze([req], [ver], "REQUIRES").requirements[0].status,
            CoverageStatus.COVERED,
        )

    def test_item_status_is_ignored(self):
        req = self._item("req", "HYPOTHESIS")
        ver = self._item("ver", "HYPOTHESIS")
        self._rel(req, ver, "rel")
        self._transition(req, "REJECTED", "req")
        self._transition(ver, "REJECTED", "ver")

        report = self._analyze([req], [ver])

        self.assertEqual(report.requirements[0].status, CoverageStatus.COVERED)

    # -- validation and integrity -----------------------------------------

    def test_invalid_relation_type_rejected(self):
        req = self._item("req")
        ver = self._item("ver")
        for bad in ("VERIFIES", "COVERS", "", "DEPENDS_ON ", None, 1):
            with self.subTest(relation_type=bad):
                with self.assertRaises(ValidationError):
                    self._analyze([req], [ver], bad)

    def test_invalid_id_lists_rejected(self):
        req = self._item("req")
        ver = self._item("ver")
        cases = (
            ([], [ver["item_id"]]),
            ([req["item_id"]], []),
            ([req["item_id"], req["item_id"]], [ver["item_id"]]),
            ([req["item_id"]], [ver["item_id"], ver["item_id"]]),
            ([req["item_id"]], [req["item_id"]]),
            ([req["item_id"]], [ver["item_id"], req["item_id"]]),
            ([""], [ver["item_id"]]),
            ([req["item_id"]], [None]),
            ([req["item_id"]], [1]),
            (req["item_id"], [ver["item_id"]]),
            (None, [ver["item_id"]]),
        )
        for requirement_ids, verification_ids in cases:
            with self.subTest(
                requirement_ids=requirement_ids,
                verification_ids=verification_ids,
            ), self.assertRaises(ValidationError):
                self.rsm.analyze_coverage(
                    task_id=self.task_id,
                    requirement_ids=requirement_ids,
                    verification_ids=verification_ids,
                    relation_type="DEPENDS_ON",
                )

    def test_missing_task_and_missing_or_cross_task_items(self):
        req = self._item("req")
        ver = self._item("ver")
        other_task = self.rsm.create_task(
            idempotency_key="other-task", title="Other"
        )
        foreign = self.rsm.add_item(
            idempotency_key="foreign",
            task_id=other_task["task_id"],
            item_type="FACT",
            content="foreign",
        )

        with self.assertRaises(TaskNotFound):
            self._analyze([req], [ver], task_id="missing-task")
        with self.assertRaises(ItemNotFound):
            self.rsm.analyze_coverage(
                task_id=self.task_id,
                requirement_ids=["missing-req"],
                verification_ids=[ver["item_id"]],
                relation_type="DEPENDS_ON",
            )
        with self.assertRaises(ItemNotFound):
            self.rsm.analyze_coverage(
                task_id=self.task_id,
                requirement_ids=[req["item_id"]],
                verification_ids=["missing-ver"],
                relation_type="DEPENDS_ON",
            )
        with self.assertRaises(ItemNotFound):
            self._analyze([foreign], [ver])
        with self.assertRaises(ItemNotFound):
            self._analyze([req], [foreign])

    def test_corrupted_relationship_projection_raises_integrity_violation(self):
        req = self._item("req")
        ver = self._item("ver")
        self._rel(req, ver, "rel")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET source_item_id = ? WHERE task_id = ?",
            ("missing-endpoint", self.task_id),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")

        with self.assertRaises(IntegrityViolation):
            self._analyze([req], [ver])

    def test_corrupted_unselected_relationship_is_not_silently_ignored(self):
        req = self._item("req")
        ver = self._item("ver")
        other = self._item("other")
        self._rel(req, ver, "rel-selected")
        unselected = self._rel(other, req, "rel-unselected")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET target_item_id = ? WHERE relationship_id = ?",
            ("missing-endpoint", unselected["relationship_id"]),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")

        with self.assertRaises(IntegrityViolation):
            self._analyze([req], [ver])

    def test_corrupted_revoked_relationship_is_not_silently_ignored(self):
        req = self._item("req")
        ver = self._item("ver")
        other = self._item("other")
        rel = self._rel(other, req, "rel")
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
            self._analyze([req], [ver])

    def test_corrupted_created_by_is_not_accepted(self):
        req = self._item("req")
        ver = self._item("ver")
        rel = self._rel(req, ver, "rel")
        self.store.connection.execute(
            "UPDATE relationships SET created_by = ? WHERE relationship_id = ?",
            ("  tester  ", rel["relationship_id"]),
        )

        with self.assertRaises(IntegrityViolation):
            self._analyze([req], [ver])

    def test_duplicate_active_relationship_identity_is_integrity_violation(self):
        req = self._item("req")
        ver = self._item("ver")
        rel = self._rel(req, ver, "rel")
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
            self._analyze([req], [ver])

    # -- determinism, snapshot and read-only guarantees -------------------

    def test_input_order_does_not_change_report(self):
        req_a = self._item("req-a")
        req_b = self._item("req-b")
        ver_a = self._item("ver-a")
        ver_b = self._item("ver-b")
        self._rel(req_a, ver_a, "rel-a")
        self._rel(req_b, ver_b, "rel-b")

        first = self._analyze([req_a, req_b], [ver_a, ver_b])
        second = self._analyze([req_b, req_a], [ver_b, ver_a])

        self.assertEqual(first, second)

    def test_watermark_comes_from_same_snapshot_and_advances_with_mutations(self):
        req = self._item("req")
        ver = self._item("ver")
        first = self._analyze([req], [ver])
        self.assertEqual(first.evaluated_at_sequence, self._watermark())

        self._rel(req, ver, "rel")
        second = self._analyze([req], [ver])
        self.assertEqual(second.evaluated_at_sequence, self._watermark())
        self.assertEqual(
            second.evaluated_at_sequence, first.evaluated_at_sequence + 1
        )

    def test_analysis_writes_nothing_including_error_paths(self):
        req = self._item("req")
        ver = self._item("ver")
        self._rel(req, ver, "rel")
        before = self._state_dump()
        replay_before = self.rsm.verify_replay(self.task_id)

        self._analyze([req], [ver])
        with self.assertRaises(ItemNotFound):
            self.rsm.analyze_coverage(
                task_id=self.task_id,
                requirement_ids=["missing"],
                verification_ids=[ver["item_id"]],
                relation_type="DEPENDS_ON",
            )
        with self.assertRaises(ValidationError):
            self._analyze([req], [ver], "VERIFIES")

        self.assertEqual(self._state_dump(), before)
        replay_after = self.rsm.verify_replay(self.task_id)
        self.assertTrue(replay_after.consistent)
        self.assertEqual(replay_after.event_count, replay_before.event_count)


if __name__ == "__main__":
    unittest.main()
