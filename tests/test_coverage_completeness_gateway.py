"""Gateway-Tests für ``AgentGateway.analyze_coverage_completeness``.

Deckt den read-only Analysepfad ab: Request-Validierung, Response-
Struktur, Fehler-Mapping (``TASK_NOT_FOUND``), Status- und
Relationship-Semantik (exakte Statuswerte, ``VERIFIES``-Richtung,
``NOT_APPLICABLE``, nonconforming Links), Read-only-Nachweis und
deterministisches Ergebnis. Zusätzlich der Kompatibilitätsnachweis,
dass ``REQUIREMENT``/``VERIFICATION``/``VERIFIES`` über den normalen
Gateway-ChangeRequest-Pfad erzeugt und serialisiert werden.

Die Core-Semantik wird nicht dupliziert — der Gateway validiert nur und
delegiert.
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


class CoverageCompletenessGatewayTests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.gw = AgentGateway(self.rsm)
        self.task = self.rsm.create_task(
            idempotency_key="task", title="Completeness"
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
        relation_type: str = "VERIFIES",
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

    def _change_request(self, operation: str, fields: dict, **overrides) -> dict:
        doc = {
            "schema_version": 1,
            "operation": operation,
            "task_id": self.task_id,
            "actor": "agent-1",
            "fields": fields,
        }
        doc.update(overrides)
        return doc

    # -- success path ----------------------------------------------------

    def test_success_returns_complete_response_structure(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._item("ver", "VERIFICATION")
        rel = self._rel(verification, requirement, "rel")
        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )

        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(result["kind"], "COVERAGE_COMPLETENESS_ANALYSIS")
        self.assertEqual(result["task_id"], self.task_id)
        self.assertEqual(result["relation_type"], "VERIFIES")
        self.assertEqual(result["evaluated_at_sequence"], self._watermark())
        self.assertEqual(result["consistency"], "single_read_snapshot")
        self.assertEqual(
            result["contract_versions"],
            {"coverage_completeness_analysis": 1},
        )
        self.assertNotIn("error", result)
        self.assertEqual(result["requirement_count"], 1)
        self.assertEqual(result["assessed_count"], 1)
        self.assertEqual(result["covered_count"], 0)
        self.assertEqual(result["uncovered_count"], 1)
        self.assertEqual(result["not_applicable_count"], 0)
        self.assertEqual(
            result["state_counts"],
            {"COVERED": 0, "UNCOVERED": 1, "NOT_APPLICABLE": 0},
        )
        row = result["requirements"][0]
        self.assertEqual(row["requirement_item_id"], requirement["item_id"])
        self.assertEqual(row["requirement_status"], "ACTIVE")
        self.assertEqual(row["state"], "UNCOVERED")
        self.assertEqual(len(row["links"]), 1)
        link = row["links"][0]
        self.assertEqual(link["relationship_id"], rel["relationship_id"])
        self.assertEqual(
            link["verification_item_id"], verification["item_id"]
        )
        self.assertEqual(link["verification_status"], "ACTIVE")
        self.assertEqual(link["source_item_id"], verification["item_id"])
        self.assertEqual(link["target_item_id"], requirement["item_id"])
        self.assertEqual(result["nonconforming_links"], [])
        self.assertIn("trust", result)
        self.assertEqual(
            result["trust"]["content_trust"], "NO_AGENT_CONTENT"
        )
        self.assertTrue(result["limitations"])

    def test_covered_requires_confirmed_verification(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._move(
            self._item("ver", "VERIFICATION"),
            ("UNDER_REVIEW", "CONFIRMED"),
            "ver",
        )
        self._rel(verification, requirement, "rel")

        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        row = result["requirements"][0]
        self.assertEqual(row["state"], "COVERED")
        self.assertEqual(result["covered_count"], 1)
        self.assertEqual(result["uncovered_count"], 0)
        self.assertEqual(
            row["links"][0]["verification_status"], "CONFIRMED"
        )

    def test_non_assessed_requirement_status_is_not_applicable(self):
        # Erreichbare nicht-bewertete Status für REQUIREMENT:
        # REJECTED (via UNDER_REVIEW) und INVALIDATED (via CONFIRMED).
        # RESOLVED ist für REQUIREMENT nicht erreichbar.
        for status_path, key in (
            (("UNDER_REVIEW", "REJECTED"), "rej"),
            (("UNDER_REVIEW", "CONFIRMED", "INVALIDATED"), "inv"),
        ):
            with self.subTest(key=key):
                requirement = self._move(
                    self._item(f"req-{key}", "REQUIREMENT"),
                    status_path,
                    f"req-{key}",
                )
                verification = self._move(
                    self._item(f"ver-{key}", "VERIFICATION"),
                    ("UNDER_REVIEW", "CONFIRMED"),
                    f"ver-{key}",
                )
                self._rel(verification, requirement, f"rel-{key}")

        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        self.assertEqual(result["requirement_count"], 2)
        self.assertEqual(result["assessed_count"], 0)
        self.assertEqual(result["covered_count"], 0)
        self.assertEqual(result["uncovered_count"], 0)
        self.assertEqual(result["not_applicable_count"], 2)
        self.assertTrue(
            all(
                row["state"] == "NOT_APPLICABLE"
                for row in result["requirements"]
            )
        )
        # Links bleiben sichtbar — Statussemantik ändert nichts an der
        # strukturellen Berichterstattung.
        self.assertTrue(
            all(len(row["links"]) == 1 for row in result["requirements"])
        )

    def test_reversed_or_wrong_typed_verifies_is_nonconforming(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._item("ver", "VERIFICATION")
        fact = self._item("fact", "FACT")
        # Falsche Richtung: REQUIREMENT -> VERIFICATION.
        rel_bad_dir = self._rel(requirement, verification, "rel-bad-dir")
        # Falsche Endpoint-Typen: FACT -> REQUIREMENT.
        rel_bad_type = self._rel(fact, requirement, "rel-bad-type")
        # Falsche Endpoint-Typen: VERIFICATION -> FACT.
        rel_bad_target = self._rel(verification, fact, "rel-bad-target")

        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        self.assertEqual(result["uncovered_count"], 1)
        reasons = {
            link["reason"]
            for link in result["nonconforming_links"]
        }
        self.assertEqual(
            reasons, {"NOT_VERIFICATION_TO_REQUIREMENT"}
        )
        self.assertEqual(len(result["nonconforming_links"]), 3)
        # Die berichteten Endpoint-Typen müssen den tatsächlichen
        # Item-Typen der verknüpften Items entsprechen — keine
        # vertauschten oder erfundenen Typen.
        expected_types = {
            rel_bad_dir["relationship_id"]: ("REQUIREMENT", "VERIFICATION"),
            rel_bad_type["relationship_id"]: ("FACT", "REQUIREMENT"),
            rel_bad_target["relationship_id"]: ("VERIFICATION", "FACT"),
        }
        expected_endpoints = {
            rel_bad_dir["relationship_id"]: (
                requirement["item_id"], verification["item_id"]
            ),
            rel_bad_type["relationship_id"]: (
                fact["item_id"], requirement["item_id"]
            ),
            rel_bad_target["relationship_id"]: (
                verification["item_id"], fact["item_id"]
            ),
        }
        seen = set()
        for link in result["nonconforming_links"]:
            rel_id = link["relationship_id"]
            seen.add(rel_id)
            self.assertEqual(
                (link["source_item_type"], link["target_item_type"]),
                expected_types[rel_id],
            )
            self.assertEqual(
                (link["source_item_id"], link["target_item_id"]),
                expected_endpoints[rel_id],
            )
        self.assertEqual(seen, set(expected_types))

    def test_revoked_verifies_is_invisible(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._move(
            self._item("ver", "VERIFICATION"),
            ("UNDER_REVIEW", "CONFIRMED"),
            "ver",
        )
        rel = self._rel(verification, requirement, "rel")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="withdrawn",
            actor="tester",
        )

        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        row = result["requirements"][0]
        self.assertEqual(row["state"], "UNCOVERED")
        self.assertEqual(row["links"], [])
        self.assertEqual(result["nonconforming_links"], [])

    def test_other_relation_types_do_not_count(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._item("ver", "VERIFICATION")
        for relation_type in ("DEPENDS_ON", "REQUIRES", "RELATES_TO"):
            self._rel(
                verification,
                requirement,
                f"rel-{relation_type}",
                relation_type=relation_type,
            )

        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        row = result["requirements"][0]
        self.assertEqual(row["state"], "UNCOVERED")
        self.assertEqual(row["links"], [])

    def test_non_requirement_items_are_not_evaluated(self):
        fact = self._item("fact", "FACT")
        decision = self._item("dec", "DECISION")
        verification = self._item("ver", "VERIFICATION")
        self._rel(verification, fact, "rel-fact")
        self._rel(verification, decision, "rel-dec")

        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        self.assertEqual(result["requirement_count"], 0)
        self.assertEqual(result["requirements"], [])
        # VERIFIES auf Nicht-REQUIREMENT-Ziele sind nonconforming.
        self.assertEqual(len(result["nonconforming_links"]), 2)

    # -- request validation ----------------------------------------------

    def test_missing_and_unknown_fields_rejected(self):
        for doc in (
            {"task_id": self.task_id},
            {"schema_version": 1},
            {"schema_version": 1, "task_id": self.task_id, "extra": 1},
        ):
            with self.subTest(doc=doc):
                result = self.gw.analyze_coverage_completeness(
                    json.dumps(doc)
                )
                self.assertIn("error", result)
                self.assertIsNotNone(result["error"])

    def test_unsupported_schema_version_rejected(self):
        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc(schema_version=2))
        )
        self.assertEqual(
            result["error"]["code"], "UNSUPPORTED_SCHEMA_VERSION"
        )

    def test_invalid_task_id_rejected(self):
        for value in ("", 123, None, ["x"], {"a": 1}, True):
            with self.subTest(value=value):
                result = self.gw.analyze_coverage_completeness(
                    json.dumps(self._doc(task_id=value))
                )
                self.assertIn("error", result)
                self.assertEqual(
                    result["error"]["code"], "VALIDATION_ERROR"
                )
        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc(task_id="   "))
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_unknown_task_maps_to_task_not_found(self):
        result = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc(task_id="no-such-task"))
        )
        self.assertEqual(result["error"]["code"], "TASK_NOT_FOUND")

    def test_mapping_and_duplicate_key_inputs(self):
        result = self.gw.analyze_coverage_completeness(self._doc())
        self.assertNotIn("error", result)
        raw = (
            '{"schema_version": 1, "schema_version": 1, '
            f'"task_id": "{self.task_id}"}}'
        )
        json.loads(raw)
        result = self.gw.analyze_coverage_completeness(raw)
        self.assertEqual(result["error"]["code"], "VALIDATION_ERROR")
        self.assertIn("duplicate", result["error"]["message"])

    # -- read-only / determinism / errors --------------------------------

    def test_read_only_no_state_changes(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._item("ver", "VERIFICATION")
        self._rel(verification, requirement, "rel")
        before = self._state_dump()
        self.gw.analyze_coverage_completeness(json.dumps(self._doc()))
        self.gw.analyze_coverage_completeness("{broken")
        self.assertEqual(self._state_dump(), before)

    def test_deterministic_result(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._item("ver", "VERIFICATION")
        self._rel(verification, requirement, "rel")
        first = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        second = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        self.assertEqual(first, second)

    def test_core_error_maps_to_structured_error(self):
        with patch.object(
            self.rsm,
            "analyze_coverage_completeness",
            side_effect=StorageError("disk gone"),
        ):
            result = self.gw.analyze_coverage_completeness(
                json.dumps(self._doc())
            )
        self.assertEqual(result["error"]["code"], "STORAGE_ERROR")

    def test_integrity_violation_maps_to_error(self):
        with patch.object(
            self.rsm,
            "analyze_coverage_completeness",
            side_effect=IntegrityViolation("corrupt"),
        ):
            result = self.gw.analyze_coverage_completeness(
                json.dumps(self._doc())
            )
        self.assertEqual(result["error"]["code"], "INTEGRITY_VIOLATION")

    # -- Domänentyp-Kompatibilität über den Gateway-Write-Pfad ----------

    def test_requirement_and_verification_via_execute_change_request(self):
        for item_type in ("REQUIREMENT", "VERIFICATION"):
            with self.subTest(item_type=item_type):
                doc = self._change_request(
                    "ADD_ITEM",
                    {
                        "task_id": self.task_id,
                        "item_type": item_type,
                        "content": f"{item_type} via gateway",
                    },
                    idempotency_key=f"add-{item_type}",
                )
                result = self.gw.execute_change_request(doc)
                self.assertIsNone(result["error"], result)
                self.assertTrue(result["executed"], result)
                self.assertEqual(
                    result["result"]["item_type"], item_type
                )

        snapshot = self.rsm.get_snapshot(self.task_id)
        types = {item["item_type"] for item in snapshot.items}
        self.assertIn("REQUIREMENT", types)
        self.assertIn("VERIFICATION", types)

    def test_verifies_relationship_via_execute_change_request(self):
        requirement = self._item("req", "REQUIREMENT")
        verification = self._item("ver", "VERIFICATION")
        doc = self._change_request(
            "CREATE_RELATIONSHIP",
            {
                "source_item_id": verification["item_id"],
                "target_item_id": requirement["item_id"],
                "relation_type": "VERIFIES",
                "reason": "verification covers requirement",
            },
            idempotency_key="rel-verifies",
        )
        # Submit-Pfad validiert VERIFIES ebenfalls (kein Execute).
        submit = self.gw.submit_change_request(doc)
        self.assertTrue(submit["valid"], submit)
        self.assertIsNone(submit.get("error"))

        result = self.gw.execute_change_request(doc)
        self.assertIsNone(result["error"], result)
        self.assertTrue(result["executed"], result)
        self.assertEqual(
            result["result"]["relation_type"], "VERIFIES"
        )
        self.assertEqual(
            result["result"]["source_item_id"], verification["item_id"]
        )
        self.assertEqual(
            result["result"]["target_item_id"], requirement["item_id"]
        )

        # Serialize-Roundtrip: Snapshot liefert die Enum-Werte unverändert.
        snapshot = self.rsm.get_snapshot(self.task_id)
        rel = next(
            r for r in snapshot.relationships
            if r["relation_type"] == "VERIFIES"
        )
        self.assertEqual(rel["status"], "ACTIVE")

        # Die neue Analyse sieht die Edge.
        analysis = self.gw.analyze_coverage_completeness(
            json.dumps(self._doc())
        )
        self.assertEqual(analysis["requirements"][0]["links"][0][
            "relationship_id"
        ], rel["relationship_id"])


if __name__ == "__main__":
    unittest.main()
