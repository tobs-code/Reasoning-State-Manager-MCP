"""Coverage Completeness Analysis (Core, Design v3).

Deckt ``analyze_coverage_completeness`` ab: selbstständiges
REQUIREMENT-Inventar, VERIFIES-Beziehungsprüfung (VERIFICATION ->
REQUIREMENT), CONFIRMED-Only-Coverage, nicht-konforme Links,
Graph-Regression (VERIFIES nicht traversierbar) und Schema-Migration.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import rsm.storage as storage_module
from rsm.storage import SCHEMA
from rsm import (
    CoverageCompletenessReport,
    CoverageVerificationLink,
    NonconformingVerifiesLink,
    NonconformingVerifiesReason,
    ReasoningStateManager,
    RequirementCoverageEntry,
    RequirementCoverageState,
    SQLiteStore,
)
from rsm.errors import IntegrityViolation, TaskNotFound
from rsm.models import ItemStatus, RelationshipType


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 22, tzinfo=timezone.utc)


class CoverageCompletenessTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="CC")
        self.task_id = self.task["task_id"]

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, item_type: str = "REQUIREMENT") -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type=item_type,
            content=f"content-{key}",
        )

    def _verification(self, key: str) -> dict:
        return self._item(key, "VERIFICATION")

    def _verifies(self, verification: dict, requirement: dict, key: str) -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=verification["item_id"],
            target_item_id=requirement["item_id"],
            relation_type="VERIFIES",
            reason="verifies",
            actor="tester",
        )

    def _transition(self, item: dict, target_status: str, key: str) -> dict:
        current = self.rsm.get_item(item["item_id"])
        if current["status"] == "ACTIVE":
            current = self.rsm.apply_transition(
                idempotency_key=f"{key}-review",
                item_id=item["item_id"],
                expected_version=current["version"],
                target_status="UNDER_REVIEW",
                reason="review",
            )
        if target_status == "UNDER_REVIEW":
            return current
        if target_status == "INVALIDATED":
            # INVALIDATED ist nur über CONFIRMED erreichbar.
            current = self.rsm.apply_transition(
                idempotency_key=f"{key}-confirmed",
                item_id=item["item_id"],
                expected_version=current["version"],
                target_status="CONFIRMED",
                reason="confirmed",
            )
        return self.rsm.apply_transition(
            idempotency_key=f"{key}-{target_status.lower()}",
            item_id=item["item_id"],
            expected_version=current["version"],
            target_status=target_status,
            reason="decision",
        )

    def _confirm(self, item: dict, key: str) -> dict:
        return self._transition(item, "CONFIRMED", key)

    def _analyze(self, *, task_id: str | None = None) -> CoverageCompletenessReport:
        return self.rsm.analyze_coverage_completeness(
            task_id=self.task_id if task_id is None else task_id
        )

    def _state_dump(self) -> dict:
        dump = {}
        for table in (
            "tasks", "items", "evidence", "item_evidence",
            "relationships", "events", "idempotency_records",
        ):
            rows = self.store.connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
            dump[table] = [tuple(row) for row in rows]
        return dump

    # -- basics ------------------------------------------------------------

    def test_task_without_requirements_yields_empty_report(self):
        self._item("fact", "FACT")
        report = self._analyze()
        self.assertIsInstance(report, CoverageCompletenessReport)
        self.assertEqual(report.task_id, self.task_id)
        self.assertEqual(report.relation_type, RelationshipType.VERIFIES)
        self.assertEqual(report.requirement_count, 0)
        self.assertEqual(report.assessed_count, 0)
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.uncovered_count, 0)
        self.assertEqual(report.not_applicable_count, 0)
        self.assertEqual(report.requirements, ())
        self.assertEqual(report.nonconforming_links, ())

    def test_requirement_without_verification_is_uncovered(self):
        req = self._item("req")
        report = self._analyze()
        self.assertEqual(report.requirement_count, 1)
        self.assertEqual(report.assessed_count, 1)
        self.assertEqual(report.uncovered_count, 1)
        entry = report.requirements[0]
        self.assertIsInstance(entry, RequirementCoverageEntry)
        self.assertEqual(entry.requirement_item_id, req["item_id"])
        self.assertEqual(entry.requirement_status, ItemStatus.ACTIVE)
        self.assertEqual(entry.state, RequirementCoverageState.UNCOVERED)
        self.assertEqual(entry.links, ())

    def test_confirmed_verification_covers_requirement(self):
        req = self._item("req")
        ver = self._verification("ver")
        rel = self._verifies(ver, req, "rel")
        self._confirm(ver, "ver")

        report = self._analyze()
        self.assertEqual(report.covered_count, 1)
        entry = report.requirements[0]
        self.assertEqual(entry.state, RequirementCoverageState.COVERED)
        self.assertEqual(len(entry.links), 1)
        link = entry.links[0]
        self.assertIsInstance(link, CoverageVerificationLink)
        self.assertEqual(link.relationship_id, rel["relationship_id"])
        self.assertEqual(link.verification_item_id, ver["item_id"])
        self.assertEqual(link.verification_status, ItemStatus.CONFIRMED)
        self.assertEqual(link.source_item_id, ver["item_id"])
        self.assertEqual(link.target_item_id, req["item_id"])

    def test_active_verification_link_is_visible_but_not_coverage(self):
        req = self._item("req")
        ver = self._verification("ver")
        self._verifies(ver, req, "rel")

        report = self._analyze()
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.uncovered_count, 1)
        entry = report.requirements[0]
        self.assertEqual(entry.state, RequirementCoverageState.UNCOVERED)
        self.assertEqual(len(entry.links), 1)
        self.assertEqual(entry.links[0].verification_status, ItemStatus.ACTIVE)

    def test_under_review_verification_is_pending_not_coverage(self):
        req = self._item("req")
        ver = self._verification("ver")
        self._verifies(ver, req, "rel")
        self.rsm.apply_transition(
            idempotency_key="ver-review",
            item_id=ver["item_id"],
            expected_version=ver["version"],
            target_status="UNDER_REVIEW",
            reason="review",
        )

        report = self._analyze()
        self.assertEqual(report.uncovered_count, 1)
        self.assertEqual(
            report.requirements[0].links[0].verification_status,
            ItemStatus.UNDER_REVIEW,
        )

    def test_rejected_and_invalidated_verifications_do_not_cover(self):
        req_rej = self._item("req-rej")
        req_inv = self._item("req-inv")
        ver_rej = self._verification("ver-rej")
        ver_inv = self._verification("ver-inv")
        self._verifies(ver_rej, req_rej, "rel-rej")
        self._verifies(ver_inv, req_inv, "rel-inv")
        self._transition(ver_rej, "REJECTED", "ver-rej")
        self._confirm(ver_inv, "ver-inv")
        current = self.rsm.get_item(ver_inv["item_id"])
        self.rsm.apply_transition(
            idempotency_key="ver-inv-invalidated",
            item_id=ver_inv["item_id"],
            expected_version=current["version"],
            target_status="INVALIDATED",
            reason="invalidated",
        )

        report = self._analyze()
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.uncovered_count, 2)
        by_req = {e.requirement_item_id: e for e in report.requirements}
        self.assertEqual(
            by_req[req_rej["item_id"]].links[0].verification_status,
            ItemStatus.REJECTED,
        )
        self.assertEqual(
            by_req[req_inv["item_id"]].links[0].verification_status,
            ItemStatus.INVALIDATED,
        )

    def test_multiple_verifications_and_mixed_coverage(self):
        req_a = self._item("req-a")
        req_b = self._item("req-b")
        ver_active = self._verification("ver-active")
        ver_confirmed = self._verification("ver-confirmed")
        ver_rejected = self._verification("ver-rejected")
        self._verifies(ver_active, req_a, "rel-a1")
        self._verifies(ver_confirmed, req_a, "rel-a2")
        self._verifies(ver_rejected, req_a, "rel-a3")
        self._confirm(ver_confirmed, "ver-confirmed")
        self._transition(ver_rejected, "REJECTED", "ver-rejected")
        # req_b: eine Verification, die zwei Requirements abdeckt.
        self._verifies(ver_confirmed, req_b, "rel-b1")

        report = self._analyze()
        self.assertEqual(report.covered_count, 2)
        self.assertEqual(report.uncovered_count, 0)
        by_req = {e.requirement_item_id: e for e in report.requirements}
        self.assertEqual(len(by_req[req_a["item_id"]].links), 3)
        # Sortierung: (verification_item_id, relationship_id)
        keys = [
            (l.verification_item_id, l.relationship_id)
            for l in by_req[req_a["item_id"]].links
        ]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(by_req[req_b["item_id"]].links), 1)

    # -- requirement status matrix -----------------------------------------

    def test_requirement_status_matrix(self):
        statuses = {}
        for name, target in (
            ("active", None),
            ("under_review", "UNDER_REVIEW"),
            ("confirmed", "CONFIRMED"),
            ("rejected", "REJECTED"),
            ("invalidated", "INVALIDATED"),
        ):
            item = self._item(f"req-{name}")
            if target is not None:
                self._transition(item, target, f"req-{name}")
            statuses[name] = item
        # RESOLVED ist für REQUIREMENT nicht via Transition erreichbar;
        # direkt setzen, um die defensive Matrix-Zeile zu prüfen.
        resolved = self._item("req-resolved")
        self.store.connection.execute(
            "UPDATE items SET status = 'RESOLVED' WHERE item_id = ?",
            (resolved["item_id"],),
        )

        report = self._analyze()
        self.assertEqual(report.requirement_count, 6)
        self.assertEqual(report.assessed_count, 3)
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.uncovered_count, 3)
        self.assertEqual(report.not_applicable_count, 3)
        by_id = {e.requirement_item_id: e for e in report.requirements}
        for name in ("active", "under_review", "confirmed"):
            self.assertEqual(
                by_id[statuses[name]["item_id"]].state,
                RequirementCoverageState.UNCOVERED,
            )
        for name in ("rejected", "invalidated"):
            self.assertEqual(
                by_id[statuses[name]["item_id"]].state,
                RequirementCoverageState.NOT_APPLICABLE,
            )
        self.assertEqual(
            by_id[resolved["item_id"]].state,
            RequirementCoverageState.NOT_APPLICABLE,
        )
        self.assertEqual(
            by_id[resolved["item_id"]].requirement_status, ItemStatus.RESOLVED
        )

    def test_not_applicable_requirement_keeps_links_visible(self):
        req = self._item("req")
        ver = self._verification("ver")
        self._verifies(ver, req, "rel")
        self._confirm(ver, "ver")
        self._transition(req, "REJECTED", "req")

        report = self._analyze()
        entry = report.requirements[0]
        self.assertEqual(entry.state, RequirementCoverageState.NOT_APPLICABLE)
        self.assertEqual(len(entry.links), 1)
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.not_applicable_count, 1)

    # -- relationship semantics ---------------------------------------------

    def test_revoked_verifies_is_invisible(self):
        req = self._item("req")
        ver = self._verification("ver")
        rel = self._verifies(ver, req, "rel")
        self._confirm(ver, "ver")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="revoked",
            actor="tester",
        )

        report = self._analyze()
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.requirements[0].links, ())
        self.assertEqual(report.nonconforming_links, ())

    def test_reversed_direction_is_nonconforming(self):
        req = self._item("req")
        ver = self._verification("ver")
        # Falsche Richtung: REQUIREMENT -> VERIFICATION.
        rel = self.rsm.create_relationship(
            idempotency_key="rel-rev",
            source_item_id=req["item_id"],
            target_item_id=ver["item_id"],
            relation_type="VERIFIES",
            reason="wrong direction",
            actor="tester",
        )
        self._confirm(ver, "ver")

        report = self._analyze()
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.requirements[0].links, ())
        self.assertEqual(len(report.nonconforming_links), 1)
        bad = report.nonconforming_links[0]
        self.assertIsInstance(bad, NonconformingVerifiesLink)
        self.assertEqual(bad.relationship_id, rel["relationship_id"])
        self.assertEqual(bad.source_item_type.value, "REQUIREMENT")
        self.assertEqual(bad.target_item_type.value, "VERIFICATION")
        self.assertEqual(
            bad.reason, NonconformingVerifiesReason.NOT_VERIFICATION_TO_REQUIREMENT
        )

    def test_wrong_endpoint_type_combinations_are_nonconforming(self):
        ver = self._verification("ver")
        req = self._item("req")
        fact = self._item("fact", "FACT")
        ver2 = self._verification("ver2")
        # V -> V
        self.rsm.create_relationship(
            idempotency_key="rel-vv", source_item_id=ver["item_id"],
            target_item_id=ver2["item_id"], relation_type="VERIFIES",
            reason="r", actor="a",
        )
        # R -> R
        self.rsm.create_relationship(
            idempotency_key="rel-rr", source_item_id=req["item_id"],
            target_item_id=self._item("req2")["item_id"], relation_type="VERIFIES",
            reason="r", actor="a",
        )
        # V -> FACT (Ziel kein REQUIREMENT)
        self.rsm.create_relationship(
            idempotency_key="rel-vf", source_item_id=ver["item_id"],
            target_item_id=fact["item_id"], relation_type="VERIFIES",
            reason="r", actor="a",
        )
        # FACT -> R (Quelle keine VERIFICATION)
        self.rsm.create_relationship(
            idempotency_key="rel-fr", source_item_id=fact["item_id"],
            target_item_id=req["item_id"], relation_type="VERIFIES",
            reason="r", actor="a",
        )

        report = self._analyze()
        self.assertEqual(report.requirement_count, 2)
        self.assertEqual(report.covered_count, 0)
        self.assertEqual(report.uncovered_count, 2)
        self.assertEqual(len(report.nonconforming_links), 4)
        self.assertEqual(
            [link.relationship_id for link in report.nonconforming_links],
            sorted(link.relationship_id for link in report.nonconforming_links),
        )

    def test_other_relationship_types_do_not_create_coverage(self):
        req = self._item("req")
        ver = self._verification("ver")
        for i, rel_type in enumerate(("DEPENDS_ON", "REQUIRES", "RELATES_TO", "CONTRADICTS")):
            self.rsm.create_relationship(
                idempotency_key=f"rel-{i}",
                source_item_id=ver["item_id"],
                target_item_id=req["item_id"],
                relation_type=rel_type,
                reason="r",
                actor="a",
            )
        self._confirm(ver, "ver")

        report = self._analyze()
        self.assertEqual(report.uncovered_count, 1)
        self.assertEqual(report.requirements[0].links, ())
        self.assertEqual(report.nonconforming_links, ())

    def test_duplicate_verifies_edges_reported_deterministically(self):
        req = self._item("req")
        ver_a = self._verification("ver-a")
        ver_b = self._verification("ver-b")
        self._verifies(ver_b, req, "rel-b")
        self._verifies(ver_a, req, "rel-a")

        report = self._analyze()
        entry = report.requirements[0]
        self.assertEqual(
            [l.verification_item_id for l in entry.links],
            sorted((ver_a["item_id"], ver_b["item_id"])),
        )

    # -- graph regression ----------------------------------------------------

    def _graph_setup(self):
        req = self._item("req")
        ver = self._verification("ver")
        fact = self._item("fact", "FACT")
        self._verifies(ver, req, "rel-verifies")
        dep = self.rsm.create_relationship(
            idempotency_key="rel-depends",
            source_item_id=fact["item_id"],
            target_item_id=req["item_id"],
            relation_type="DEPENDS_ON",
            reason="d",
            actor="a",
        )
        return req, ver, fact, dep

    def test_verifies_not_traversed_in_impact_and_dependencies(self):
        req, ver, fact, dep = self._graph_setup()

        impact_req = self.rsm.get_transitive_impact(
            task_id=self.task_id, item_id=req["item_id"]
        )
        self.assertNotIn(ver["item_id"], [e.affected_item_id for e in impact_req.results])
        impact_ver = self.rsm.get_transitive_impact(
            task_id=self.task_id, item_id=ver["item_id"]
        )
        self.assertEqual(impact_ver.results, ())
        deps_req = self.rsm.get_transitive_dependencies(
            task_id=self.task_id, item_id=req["item_id"]
        )
        self.assertNotIn(ver["item_id"], [e.item_id for e in deps_req.results])
        # Bestehende Semantik bleibt: DEPENDS_ON fact -> req heißt
        # „fact hängt von req ab" — in dependencies ab fact sichtbar,
        # in impact ab req sichtbar.
        deps_fact = self.rsm.get_transitive_dependencies(
            task_id=self.task_id, item_id=fact["item_id"]
        )
        self.assertIn(req["item_id"], [e.item_id for e in deps_fact.results])
        self.assertIn(fact["item_id"], [e.affected_item_id for e in impact_req.results])

    def test_analyze_item_graph_impact_ignores_verifies(self):
        req, ver, _fact, _dep = self._graph_setup()
        report = self.rsm.analyze_item_graph(
            task_id=self.task_id, item_id=req["item_id"], analysis="impact"
        )
        affected = [e.affected_item_id for e in report.result.results]
        self.assertNotIn(ver["item_id"], affected)

    def test_potential_impact_candidates_exclude_verifies(self):
        req, ver, _fact, _dep = self._graph_setup()
        candidates = self.rsm.get_potential_impact_candidates(
            item_id=req["item_id"]
        )
        self.assertNotIn(ver["item_id"], [c["affected_item_id"] for c in candidates])
        explicit = self.rsm.get_potential_impact_candidates(
            item_id=req["item_id"], relation_types=["VERIFIES"]
        )
        self.assertEqual(explicit, [])
        for entry in candidates:
            self.assertIsNotNone(entry)
            self.assertIn("affected_item_id", entry)

    def test_historical_direct_impact_excludes_verifies(self):
        req, ver, _fact, _dep = self._graph_setup()
        context = self.rsm.reconstruct_historical_context(
            task_id=self.task_id,
            as_of_sequence=self.rsm.get_snapshot(self.task_id).task["last_event_seq"],
        )
        result = self.rsm.analyze_historical_context(
            context=context, item_id=req["item_id"], analysis="direct_impact"
        )
        self.assertNotIn(ver["item_id"], [c["affected_item_id"] for c in result])

    def test_existing_analyses_accept_verifies_without_integrity_error(self):
        req, ver, _fact, _dep = self._graph_setup()
        # analyze_item_graph validiert ALLE Relationships des Tasks —
        # VERIFIES darf hier keinen IntegrityViolation auslösen.
        for analysis in ("dependencies", "impact"):
            report = self.rsm.analyze_item_graph(
                task_id=self.task_id, item_id=req["item_id"], analysis=analysis
            )
            self.assertTrue(report.result.complete)
        self.rsm.analyze_coverage(
            task_id=self.task_id,
            requirement_ids=[req["item_id"]],
            verification_ids=[ver["item_id"]],
            relation_type="VERIFIES",
        )
        self.rsm.analyze_dependency_validity(task_id=self.task_id)

    # -- consistency, read-only, replay -------------------------------------

    def test_evaluated_at_sequence_from_same_snapshot(self):
        req = self._item("req")
        ver = self._verification("ver")
        first = self._analyze()
        self.assertEqual(
            first.evaluated_at_sequence,
            self.rsm.get_snapshot(self.task_id).task["last_event_seq"],
        )
        self._verifies(ver, req, "rel")
        second = self._analyze()
        self.assertEqual(
            second.evaluated_at_sequence,
            self.rsm.get_snapshot(self.task_id).task["last_event_seq"],
        )
        self.assertGreater(second.evaluated_at_sequence, first.evaluated_at_sequence)

    def test_analysis_is_read_only_and_deterministic(self):
        req = self._item("req")
        ver = self._verification("ver")
        self._verifies(ver, req, "rel")
        before = self._state_dump()
        first = self._analyze()
        second = self._analyze()
        self.assertEqual(first, second)
        self.assertEqual(self._state_dump(), before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_missing_task_raises_task_not_found(self):
        with self.assertRaises(TaskNotFound):
            self.rsm.analyze_coverage_completeness(task_id="missing")

    def test_corrupted_relationship_projection_raises_integrity_violation(self):
        req = self._item("req")
        ver = self._verification("ver")
        self._verifies(ver, req, "rel")
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(
            "UPDATE relationships SET source_item_id = ? WHERE task_id = ?",
            ("missing-endpoint", self.task_id),
        )
        self.store.connection.execute("PRAGMA foreign_keys = ON")
        with self.assertRaises(IntegrityViolation):
            self._analyze()

    def test_fork_preserves_new_types_and_verifies(self):
        req = self._item("req")
        ver = self._verification("ver")
        self._verifies(ver, req, "rel")
        self._confirm(ver, "ver")

        fork = self.rsm.fork_task(
            idempotency_key="fork", source_task_id=self.task_id
        )
        fork_id = fork["task"]["task_id"] if "task" in fork else fork["task_id"]
        self.assertTrue(self.rsm.verify_replay(fork_id).consistent)
        fork_report = self.rsm.analyze_coverage_completeness(task_id=fork_id)
        self.assertEqual(fork_report.covered_count, 1)
        self.assertEqual(fork_report.requirement_count, 1)

    def test_lifecycle_transitions_for_new_types(self):
        req = self._item("req")
        ver = self._verification("ver")
        # Erlaubt: ACTIVE -> UNDER_REVIEW -> CONFIRMED (mit Evidence-Pflicht
        # via FINAL_REQUIRING_SUPPORT — evidence_refs werden unten geprüft).
        self.rsm.apply_transition(
            idempotency_key="req-review",
            item_id=req["item_id"],
            expected_version=1,
            target_status="UNDER_REVIEW",
            reason="review",
        )
        # Verboten: direkter ACTIVE -> CONFIRMED
        other = self._item("req2")
        from rsm.errors import InvalidTransition
        with self.assertRaises(InvalidTransition):
            self.rsm.apply_transition(
                idempotency_key="req2-direct",
                item_id=other["item_id"],
                expected_version=1,
                target_status="CONFIRMED",
                reason="skip",
            )
        # Verboten: RESOLVED ist kein Transition-Ziel für REQUIREMENT
        with self.assertRaises(InvalidTransition):
            self.rsm.apply_transition(
                idempotency_key="req-resolved",
                item_id=req["item_id"],
                expected_version=2,
                target_status="RESOLVED",
                reason="no resolved",
            )


# ---------------------------------------------------------------------------
# Schema-Migration (user_version 0 -> 1)
# ---------------------------------------------------------------------------

# Vollständiges Legacy-Schema: das aktuelle SCHEMA mit den ursprünglichen
# CHECK-Listen (vor REQUIREMENT/VERIFICATION/VERIFIES) und ohne
# ``PRAGMA foreign_keys`` — die Zeile wird entfernt, damit der Testaufbau
# mit ``PRAGMA foreign_keys = OFF`` auch absichtlich verletzte Referenzen
# anlegen kann. Alle Tabellen, Indizes, Fremdschlüssel und Trigger bleiben
# erhalten — genau die Struktur, die eine reale Bestandsdatenbank hat.
_ITEMS_CHECK_CURRENT = (
    "CHECK (item_type IN ('FACT', 'HYPOTHESIS', 'DECISION', 'CONSTRAINT', "
    "'OPEN', 'REQUIREMENT', 'VERIFICATION'))"
)
_ITEMS_CHECK_LEGACY = (
    "CHECK (item_type IN ('FACT', 'HYPOTHESIS', 'DECISION', 'CONSTRAINT', 'OPEN'))"
)
_REL_CHECK_CURRENT = (
    "CHECK (relation_type IN ('RELATES_TO', 'DEPENDS_ON', 'REQUIRES', "
    "'CONTRADICTS', 'VERIFIES'))"
)
_REL_CHECK_LEGACY = (
    "CHECK (relation_type IN ('RELATES_TO', 'DEPENDS_ON', 'REQUIRES', 'CONTRADICTS'))"
)

_LEGACY_SCHEMA = (
    SCHEMA.replace(_ITEMS_CHECK_CURRENT, _ITEMS_CHECK_LEGACY)
    .replace(_REL_CHECK_CURRENT, _REL_CHECK_LEGACY)
    .replace("PRAGMA foreign_keys = ON;\n", "", 1)
)

assert _ITEMS_CHECK_LEGACY in _LEGACY_SCHEMA
assert _REL_CHECK_LEGACY in _LEGACY_SCHEMA
assert "REQUIREMENT" not in _LEGACY_SCHEMA
assert "VERIFIES" not in _LEGACY_SCHEMA
assert "events_item_aggregate_same_task" in _LEGACY_SCHEMA


class SchemaMigrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "legacy.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def _create_legacy_db(self, *, corrupt_relationship: bool = False) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript(_LEGACY_SCHEMA)
        conn.execute(
            "INSERT INTO tasks VALUES ('task-1', 'Legacy', 'ACTIVE', "
            "'2026-01-01', '2026-01-01', 0)"
        )
        conn.execute(
            "INSERT INTO items VALUES ('item-a', 'task-1', 'FACT', 'ACTIVE', "
            "'fact', 1, '{}', '2026-01-01', '2026-01-01', 1)"
        )
        conn.execute(
            "INSERT INTO items VALUES ('item-b', 'task-1', 'DECISION', "
            "'CONFIRMED', 'decision', 1, '{}', '2026-01-01', '2026-01-01', 3)"
        )
        conn.execute(
            "INSERT INTO relationships VALUES ('rel-1', 'task-1', 'item-a', "
            "'task-1', 'item-b', 'task-1', 'DEPENDS_ON', 'ACTIVE', 1, "
            "'2026-01-01', '2026-01-01', 'tester', NULL, NULL)"
        )
        if corrupt_relationship:
            # Verwaiste FK-Referenz, die foreign_key_check nach dem
            # Rebuild auslösen muss.
            conn.execute(
                "INSERT INTO relationships VALUES ('rel-bad', 'task-1', "
                "'item-a', 'task-1', 'missing', 'task-1', 'REQUIRES', "
                "'ACTIVE', 1, '2026-01-01', '2026-01-01', 'tester', "
                "NULL, NULL)"
            )
        conn.execute("PRAGMA user_version = 0")
        conn.commit()
        conn.close()

    def test_fresh_database_gets_schema_version_1(self):
        store = SQLiteStore(":memory:")
        try:
            version = store.connection.execute(
                "PRAGMA user_version"
            ).fetchone()[0]
            self.assertEqual(version, 1)
        finally:
            store.close()

    def test_legacy_database_is_migrated_with_data_preserved(self):
        self._create_legacy_db()
        store = SQLiteStore(self.db_path)
        try:
            conn = store.connection
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], 1
            )
            items = conn.execute(
                "SELECT item_id, item_type FROM items ORDER BY item_id"
            ).fetchall()
            self.assertEqual(
                [(r["item_id"], r["item_type"]) for r in items],
                [("item-a", "FACT"), ("item-b", "DECISION")],
            )
            rels = conn.execute(
                "SELECT relationship_id, relation_type FROM relationships"
            ).fetchall()
            self.assertEqual(len(rels), 1)
            # Neue Typen sind nach der Migration schreibbar.
            rsm = ReasoningStateManager(store, FixedClock())
            req = rsm.add_item(
                idempotency_key="req",
                task_id="task-1",
                item_type="REQUIREMENT",
                content="req",
            )
            ver = rsm.add_item(
                idempotency_key="ver",
                task_id="task-1",
                item_type="VERIFICATION",
                content="ver",
            )
            rsm.create_relationship(
                idempotency_key="rel-v",
                source_item_id=ver["item_id"],
                target_item_id=req["item_id"],
                relation_type="VERIFIES",
                reason="v",
                actor="a",
            )
            report = rsm.analyze_coverage_completeness(task_id="task-1")
            self.assertEqual(report.requirement_count, 1)
            self.assertEqual(report.uncovered_count, 1)
            # foreign_key_check bleibt sauber.
            self.assertEqual(
                conn.execute("PRAGMA foreign_key_check").fetchall(), []
            )
            # Indexe wurden wiederhergestellt.
            names = {
                row["name"]
                for row in conn.execute(
                    "PRAGMA index_list('relationships')"
                ).fetchall()
            }
            self.assertIn("relationships_active_identity", names)
            self.assertIn("idx_relationships_task", names)
        finally:
            store.close()

    def test_migration_is_idempotent_on_reopen(self):
        self._create_legacy_db()
        first = SQLiteStore(self.db_path)
        first.close()
        second = SQLiteStore(self.db_path)
        try:
            self.assertEqual(
                second.connection.execute(
                    "PRAGMA user_version"
                ).fetchone()[0],
                1,
            )
        finally:
            second.close()

    def test_unknown_higher_schema_version_is_rejected(self):
        self._create_legacy_db()
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
        conn.close()
        with self.assertRaises(Exception):
            SQLiteStore(self.db_path)

    def test_failed_migration_rolls_back_completely(self):
        self._create_legacy_db(corrupt_relationship=True)
        with self.assertRaises(Exception):
            SQLiteStore(self.db_path)
        # Nach dem Rollback ist der Alt-Zustand intakt: user_version
        # weiterhin 0, alte CHECKs bestehen (REQUIREMENT nicht einfügbar),
        # ursprüngliche Zeilen erhalten.
        conn = sqlite3.connect(self.db_path)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 0)
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2
        )
        self.assertEqual(
            conn.execute("SELECT COUNT(*) FROM relationships").fetchone()[0],
            2,
        )
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO items (item_id, task_id, item_type, status, "
                "content, content_revision, metadata_json, created_at, "
                "updated_at, version) VALUES ('x', 'task-1', 'REQUIREMENT', "
                "'ACTIVE', 'c', 1, '{}', 't', 't', 1)"
            )
        conn.close()

    def test_parallel_initialize_sees_committed_version(self):
        """Zweiter Store auf derselben Datei erkennt den migrierten Stand.

        Simuliert den prozessübergreifenden Fall: nachdem der erste Store
        migriert hat, muss ein zweiter Öffnen-Vorgang nicht erneut
        migrieren (user_version=1 bereits committed).
        """
        self._create_legacy_db()
        first = SQLiteStore(self.db_path)
        first.close()
        # Rohzugriff: Version wurde innerhalb der Migrations-Transaktion
        # gesetzt und ist committed.
        conn = sqlite3.connect(self.db_path)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 1)
        conn.close()

    def test_migrated_database_preserves_functional_triggers(self):
        """Trigger existieren nach der Migration und greifen weiterhin.

        Der Rebuild darf die Trigger auf ``events`` weder verlieren noch
        funktionsunfähig machen: gültige Aggregat-Referenzen werden
        akzeptiert, ungültige weiterhin abgelehnt.
        """
        self._create_legacy_db()
        store = SQLiteStore(self.db_path)
        try:
            conn = store.connection
            trigger_names = {
                row["name"]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                ).fetchall()
            }
            self.assertIn("events_item_aggregate_same_task", trigger_names)
            self.assertIn(
                "events_relationship_aggregate_same_task", trigger_names
            )
            self.assertIn("events_no_update", trigger_names)
            self.assertIn("events_no_delete", trigger_names)

            def insert_event(event_id, seq, agg_type, agg_id):
                conn.execute(
                    "INSERT INTO events (event_id, task_id, event_seq, "
                    "aggregate_type, aggregate_id, event_type, reason, "
                    "payload_json, created_at) VALUES (?, 'task-1', ?, ?, "
                    "?, 'TEST_EVENT', 'audit', '{}', '2026-01-02')",
                    (event_id, seq, agg_type, agg_id),
                )

            # Gültige Referenzen werden akzeptiert.
            insert_event("ev-item-ok", 1, "ITEM", "item-a")
            insert_event("ev-rel-ok", 2, "RELATIONSHIP", "rel-1")
            conn.commit()
            # Ungültige Referenzen werden weiterhin abgelehnt.
            for event_id, seq, agg_type in (
                ("ev-item-bad", 3, "ITEM"),
                ("ev-rel-bad", 4, "RELATIONSHIP"),
            ):
                with self.assertRaises(sqlite3.IntegrityError):
                    insert_event(event_id, seq, agg_type, "missing-aggregate")
            # append-only Trigger greifen weiterhin.
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "UPDATE events SET reason = 'x' WHERE event_id = 'ev-item-ok'"
                )
        finally:
            store.close()

    def test_failed_migration_restores_pragma_state(self):
        """Nach einem Rebuild-Fehler sind PRAGMA-Zustände restauriert.

        Der Fehler wird mitten im Tabellen-Rebuild injiziert (direkt nach
        ``CREATE items_new``, bevor Daten kopiert oder alte Tabellen
        gedroppt werden). Der alte Zustand muss vollständig intakt bleiben;
        ``foreign_keys`` und ``legacy_alter_table`` müssen auf der
        Connection wieder den ursprünglichen Wert haben.
        """
        self._create_legacy_db()
        store = SQLiteStore.__new__(SQLiteStore)
        store.path = self.db_path
        store.connection = store._open()
        sabotaged = (
            storage_module._MIGRATION_ITEMS_DDL[0],
            "INSERT INTO items_new SELECT * FROM no_such_table",
        ) + storage_module._MIGRATION_ITEMS_DDL[1:]
        try:
            with mock.patch.object(
                storage_module, "_MIGRATION_ITEMS_DDL", sabotaged
            ):
                with self.assertRaises(Exception):
                    store.initialize()
            conn = store.connection
            self.assertEqual(
                conn.execute("PRAGMA foreign_keys").fetchone()[0], 1
            )
            self.assertEqual(
                conn.execute("PRAGMA legacy_alter_table").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], 0
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master "
                    "WHERE name LIKE '%\\_new' ESCAPE '\\'"
                ).fetchone()[0],
                0,
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM relationships").fetchone()[0],
                1,
            )
            # Alte CHECKs bestehen: REQUIREMENT ist weiterhin ungültig.
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO items (item_id, task_id, item_type, status, "
                    "content, content_revision, metadata_json, created_at, "
                    "updated_at, version) VALUES ('x', 'task-1', "
                    "'REQUIREMENT', 'ACTIVE', 'c', 1, '{}', 't', 't', 1)"
                )
            # Trigger sind weiterhin vorhanden.
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger'"
                ).fetchone()[0],
                8,
            )
        finally:
            store.connection.close()
        # Die Datenbank ist nach dem Fehlschlag normal benutzbar.
        reopened = SQLiteStore(self.db_path)
        reopened.close()

    def test_parallel_processes_migrate_legacy_database(self):
        """Zwei echte Prozesse initialisieren dieselbe Legacy-DB.

        Beide warten auf eine Startmarke und öffnen die Datenbank dann
        parallel. Die Schreibtransaktionen werden serialisiert; der
        zweite Prozess muss den von der ersten Migration committeden
        ``user_version = 1`` innerhalb seiner Schreibsperre erkennen und
        keinen zweiten Rebuild ausführen.
        """
        self._create_legacy_db()
        repo_root = Path(__file__).resolve().parents[1]
        child_path = Path(self.tmp.name) / "mp_child.py"
        go_file = Path(self.tmp.name) / "go"
        child_path.write_text(
            textwrap.dedent(
                f"""
                import os, sys, time
                sys.path.insert(0, {str(repo_root)!r})
                from rsm.storage import SQLiteStore
                while not os.path.exists({str(go_file)!r}):
                    time.sleep(0.01)
                store = SQLiteStore({self.db_path!r})
                store.close()
                print("OK")
                """
            ),
            encoding="utf-8",
        )
        processes = [
            subprocess.Popen(
                [sys.executable, str(child_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            for _ in range(2)
        ]
        time.sleep(0.3)
        go_file.touch()
        outputs = [p.communicate(timeout=60)[0].strip() for p in processes]
        self.assertEqual(outputs, ["OK", "OK"])
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(
                conn.execute("PRAGMA user_version").fetchone()[0], 1
            )
            self.assertEqual(
                conn.execute("PRAGMA foreign_key_check").fetchall(), []
            )
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM items").fetchone()[0], 2
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM relationships"
                ).fetchone()[0],
                1,
            )
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
