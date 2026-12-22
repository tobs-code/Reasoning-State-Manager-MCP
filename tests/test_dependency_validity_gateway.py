"""Gateway-Tests für ``AgentGateway.analyze_dependency_validity``.

Deckt den read-only Analysepfad ab: Request-Validierung, Response-
Struktur, Fehler-Mapping (``TASK_NOT_FOUND``), Status- und
Relationship-Semantik (exakte Prerequisite-Statuswerte, REVOKED wird
ignoriert, ``DEPENDS_ON`` wird nicht als ``REQUIRES`` interpretiert),
Read-only-Nachweis und deterministisches Ergebnis. Die Core-Semantik
wird nicht dupliziert — der Gateway validiert nur und delegiert.
"""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway
from rsm.errors import IntegrityViolation, StorageError


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 20, tzinfo=timezone.utc)


class DependencyValidityGatewayTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.gw = AgentGateway(self.rsm)
        self.task = self.rsm.create_task(
            idempotency_key="task", title="Validity"
        )
        self.task_id = self.task["task_id"]

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _doc(self, **overrides) -> dict:
        doc = {"schema_version": 1, "task_id": self.task_id}
        doc.update(overrides)
        return doc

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

    def _watermark(self) -> int:
        return self.rsm.get_snapshot(self.task_id).task["last_event_seq"]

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

    # -- success path ----------------------------------------------------

    def test_success_returns_complete_response_structure(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        rel = self._rel(decision, prerequisite, "rel")
        result = self.gw.analyze_dependency_validity(json.dumps(self._doc()))

        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "DEPENDENCY_VALIDITY_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["relation_type"], "REQUIRES")
        self.assertEqual(result["evaluated_at_sequence"], self._watermark())
        self.assertEqual(result["consistency"], "single_read_snapshot")
        self.assertEqual(
            result["contract_versions"],
            {"dependency_validity_analysis": 1},
        )
        self.assertNotIn("error", result)
        self.assertEqual(result["decision_count"], 1)
        self.assertEqual(
            result["state_counts"],
            {
                "NO_ACTIVE_PREREQUISITES": 0,
                "ALL_PREREQUISITES_ACTIVE": 1,
                "HAS_NON_ACTIVE_PREREQUISITE": 0,
            },
        )
        row = result["decisions"][0]
        self.assertEqual(row["decision_item_id"], decision["item_id"])
        self.assertEqual(row["decision_status"], "ACTIVE")
        self.assertEqual(row["state"], "ALL_PREREQUISITES_ACTIVE")
        self.assertEqual(len(row["prerequisites"]), 1)
        prereq = row["prerequisites"][0]
        self.assertEqual(prereq["relationship_id"], rel["relationship_id"])
        self.assertEqual(
            prereq["prerequisite_item_id"], prerequisite["item_id"]
        )
        self.assertEqual(prereq["prerequisite_status"], "ACTIVE")
        self.assertIsNone(prereq["finding"])
        self.assertIn("trust", result)
        self.assertTrue(result["limitations"])

    def test_all_three_states_are_reported(self):
        # Decision ohne Voraussetzungen.
        self._decision("d-none")
        # Decision mit aktivem Prerequisite.
        d_active = self._decision("d-active")
        p_active = self._item("p-active")
        self._rel(d_active, p_active, "rel-active")
        # Decision mit nicht-aktivem Prerequisite.
        d_nonactive = self._decision("d-nonactive")
        p_nonactive = self._move(
            self._item("p-nonactive"), ("UNDER_REVIEW",), "p-nonactive"
        )
        self._rel(d_nonactive, p_nonactive, "rel-nonactive")

        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc())
        )
        states = {
            row["decision_item_id"]: row["state"]
            for row in result["decisions"]
        }
        self.assertEqual(len(states), 3)
        self.assertEqual(
            set(states.values()),
            {
                "NO_ACTIVE_PREREQUISITES",
                "ALL_PREREQUISITES_ACTIVE",
                "HAS_NON_ACTIVE_PREREQUISITE",
            },
        )
        self.assertEqual(
            result["state_counts"]["HAS_NON_ACTIVE_PREREQUISITE"], 1
        )

    def test_exact_prerequisite_statuses_are_preserved(self):
        decision = self._decision("decision")
        confirmed = self._move(
            self._item("p-confirmed"), ("UNDER_REVIEW", "CONFIRMED"), "c"
        )
        under_review = self._move(
            self._item("p-review"), ("UNDER_REVIEW",), "r"
        )
        rejected = self._move(
            self._item("p-rejected", "HYPOTHESIS"),
            ("UNDER_REVIEW", "REJECTED"),
            "rj",
        )
        self._rel(decision, confirmed, "rel-c")
        self._rel(decision, under_review, "rel-r")
        self._rel(decision, rejected, "rel-rj")

        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc())
        )
        prereqs = result["decisions"][0]["prerequisites"]
        statuses = {
            p["prerequisite_item_id"]: p["prerequisite_status"]
            for p in prereqs
        }
        # CONFIRMED/UNDER_REVIEW/REJECTED werden exakt berichtet —
        # keine Umdeutung zu "ungültig".
        self.assertEqual(statuses[confirmed["item_id"]], "CONFIRMED")
        self.assertEqual(statuses[under_review["item_id"]], "UNDER_REVIEW")
        self.assertEqual(statuses[rejected["item_id"]], "REJECTED")
        self.assertTrue(
            all(
                p["finding"] == "DECISION_HAS_NON_ACTIVE_PREREQUISITE"
                for p in prereqs
            )
        )
        self.assertEqual(
            result["decisions"][0]["state"],
            "HAS_NON_ACTIVE_PREREQUISITE",
        )

    def test_revoked_relationship_is_not_an_active_prerequisite(self):
        decision = self._decision("decision")
        prerequisite = self._move(
            self._item("prereq"), ("UNDER_REVIEW",), "prereq"
        )
        rel = self._rel(decision, prerequisite, "rel")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="withdrawn",
            actor="tester",
        )

        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc())
        )
        row = result["decisions"][0]
        self.assertEqual(row["state"], "NO_ACTIVE_PREREQUISITES")
        self.assertEqual(row["prerequisites"], [])

    def test_depends_on_is_not_interpreted_as_requires(self):
        decision = self._decision("decision")
        prerequisite = self._move(
            self._item("prereq"), ("UNDER_REVIEW",), "prereq"
        )
        for relation_type in ("DEPENDS_ON", "RELATES_TO", "CONTRADICTS"):
            self._rel(
                decision,
                prerequisite,
                f"rel-{relation_type}",
                relation_type=relation_type,
            )

        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc())
        )
        self.assertEqual(
            result["decisions"][0]["state"], "NO_ACTIVE_PREREQUISITES"
        )
        self.assertEqual(result["decisions"][0]["prerequisites"], [])

    def test_non_decision_items_are_not_evaluated(self):
        fact = self._item("fact")
        prerequisite = self._move(
            self._item("prereq"), ("UNDER_REVIEW",), "prereq"
        )
        self._rel(fact, prerequisite, "rel")

        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc())
        )
        self.assertEqual(result["decision_count"], 0)
        self.assertEqual(result["decisions"], [])

    # -- request validation ----------------------------------------------

    def test_missing_and_unknown_fields_rejected(self):
        for doc in (
            {"task_id": self.task_id},
            {"schema_version": 1},
            {"schema_version": 1, "task_id": self.task_id, "extra": 1},
        ):
            with self.subTest(doc=doc):
                result = self.gw.analyze_dependency_validity(
                    json.dumps(doc)
                )
                self.assertIn("error", result)
                self.assertIsNotNone(result["error"])

    def test_unsupported_schema_version_rejected(self):
        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc(schema_version=2))
        )
        self.assertEqual(
            result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION"
        )

    def test_invalid_task_id_rejected(self):
        # Leerer String und falsche Typen → VALIDATION_ERROR.
        for value in ("", 123, None, ["x"], {"a": 1}, True):
            with self.subTest(value=value):
                result = self.gw.analyze_dependency_validity(
                    json.dumps(self._doc(task_id=value))
                )
                self.assertIn("error", result)
                self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        # Whitespace-ID wird nicht gestrippt (IDs werden exakt
        # verglichen) → Core meldet TASK_NOT_FOUND.
        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc(task_id="   "))
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_unknown_task_maps_to_task_not_found(self):
        result = self.gw.analyze_dependency_validity(
            json.dumps(self._doc(task_id="no-such-task"))
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_mapping_and_duplicate_key_inputs(self):
        result = self.gw.analyze_dependency_validity(self._doc())
        self.assertNotIn("error", result)
        raw = (
            '{"schema_version": 1, "schema_version": 1, '
            f'"task_id": "{self.task_id}"}}'
        )
        json.loads(raw)
        result = self.gw.analyze_dependency_validity(raw)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("duplicate", result["error"]["message"])

    # -- read-only / determinism / errors --------------------------------

    def test_read_only_no_state_changes(self):
        decision = self._decision("decision")
        prerequisite = self._item("prereq")
        self._rel(decision, prerequisite, "rel")
        before = self._state_dump()
        self.gw.analyze_dependency_validity(json.dumps(self._doc()))
        self.gw.analyze_dependency_validity("{broken")
        self.assertEqual(self._state_dump(), before)

    def test_deterministic_result(self):
        decision = self._decision("decision")
        self._rel(decision, self._item("prereq"), "rel")
        first = self.gw.analyze_dependency_validity(json.dumps(self._doc()))
        second = self.gw.analyze_dependency_validity(json.dumps(self._doc()))
        self.assertEqual(first, second)

    def test_core_error_maps_to_structured_error(self):
        with patch.object(
            self.rsm,
            "analyze_dependency_validity",
            side_effect=StorageError("disk gone"),
        ):
            result = self.gw.analyze_dependency_validity(
                json.dumps(self._doc())
            )
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")

    def test_integrity_violation_maps_to_error(self):
        with patch.object(
            self.rsm,
            "analyze_dependency_validity",
            side_effect=IntegrityViolation("corrupt"),
        ):
            result = self.gw.analyze_dependency_validity(
                json.dumps(self._doc())
            )
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")


if __name__ == "__main__":
    unittest.main()
