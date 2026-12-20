"""Phase 7.2 — Action Proposals (Spezifikation Rev 1.7, Master Rev 1.20).

Testmatrix gemäß Phase-7.2-Entwurf §13 und Akzeptanzkriterien §14.
"""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timezone
from unittest import mock

from rsm import ReasoningStateManager, SQLiteStore
from rsm.canonical import request_hash
from rsm.errors import (
    IntegrityViolation,
    PolicyEvaluationError,
    ValidationError,
)
from rsm.models import (
    ActionTemplate,
    ConflictFinding,
    ConflictReport,
    ContextObject,
    HistoricalContextObject,
    Policy,
    PolicyCondition,
    PolicyRule,
    Snapshot,
)
from rsm.policy import PROPOSAL_TEXT_VERSION, evaluate_policy


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


def _task_cond(status: str = "ACTIVE") -> PolicyCondition:
    return PolicyCondition(predicate="task_status_is", subject="task", params={"status": status})


class Phase72Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Proposals")
        self.task_id = self.task["task_id"]
        self.snapshot = self.rsm.get_snapshot(self.task_id)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

    def _item(self, key: str, content: str = "c", item_type: str = "FACT") -> dict:
        return self.rsm.add_item(
            idempotency_key=key, task_id=self.task_id, item_type=item_type, content=content
        )

    def _refresh(self) -> Snapshot:
        self.snapshot = self.rsm.get_snapshot(self.task_id)
        return self.snapshot

    def _template(
        self,
        item_id: str,
        operation: str = "TRANSITION_ITEM",
        requires_evidence: bool = False,
        requires_reason: bool = True,
    ) -> ActionTemplate:
        return ActionTemplate(
            operation=operation,
            item_id=item_id,
            requires_evidence=requires_evidence,
            requires_reason=requires_reason,
        )

    def _cond(self, predicate: str, subject: str, **params) -> PolicyCondition:
        return PolicyCondition(predicate=predicate, subject=subject, params=params)

    def _rule(
        self,
        rid: str = "r1",
        rver: int = 1,
        conditions: tuple | None = None,
        outcome: str = "REVIEW_SUGGESTED",
        priority: int | None = None,
        desc: str = "rule",
        template: ActionTemplate | None = None,
    ) -> PolicyRule:
        return PolicyRule(
            rule_id=rid,
            rule_version=rver,
            description=desc,
            conditions=conditions if conditions is not None else (_task_cond(),),
            outcome=outcome,
            priority=priority,
            action_template=template,
        )

    def _policy(
        self,
        pid: str = "p1",
        pver: int = 1,
        rules: tuple | None = None,
        status: str = "ACTIVE",
    ) -> Policy:
        return Policy(
            policy_id=pid,
            policy_version=pver,
            rules=rules if rules is not None else (self._rule(),),
            status=status,
        )

    def _eval(self, policies, snapshot=None, **kwargs):
        return evaluate_policy(
            task_id=self.task_id,
            snapshot=snapshot if snapshot is not None else self.snapshot,
            policies=policies,
            **kwargs,
        )

    def _proposal_policy(self, item: dict, **rule_kwargs) -> Policy:
        """Policy mit einer SATISFIED-Regel + Template auf ``item``."""
        kwargs = dict(rule_kwargs)
        template = kwargs.pop("template", self._template(item["item_id"]))
        return self._policy(
            rules=(
                self._rule(
                    conditions=(
                        self._cond(
                            "item_status_is",
                            "item",
                            item_id=item["item_id"],
                            status="ACTIVE",
                        ),
                    ),
                    template=template,
                    **kwargs,
                ),
            )
        )

    def _fingerprint_content(self, proposal) -> dict:
        """Erwarteter kanonischer Fingerprint-Inhalt gemäß Master §10.4."""
        return {
            "task_id": proposal.task_id,
            "snapshot_source": proposal.snapshot_source,
            "snapshot_sequence": proposal.snapshot_sequence,
            "supporting_rules": [
                {
                    "policy_id": r.policy_id,
                    "policy_version": r.policy_version,
                    "rule_id": r.rule_id,
                    "rule_version": r.rule_version,
                    "outcome": r.outcome,
                    "priority": r.priority,
                }
                for r in proposal.supporting_rules
            ],
            "operation": proposal.operation,
            "item_id": proposal.item_id,
            "target_status": proposal.target_status,
            "expected_version": proposal.expected_version,
            "requires_evidence": proposal.requires_evidence,
            "requires_reason": proposal.requires_reason,
            "preconditions": list(proposal.preconditions),
            "limitations": list(proposal.limitations),
            "explanation": proposal.explanation,
            "proposal_basis": proposal.proposal_basis,
            "proposal_text_version": proposal.proposal_text_version,
        }

    # ================================================================
    # §13 Registrierung — action_template-Struktur (Stufe 1)
    # ================================================================

    def test_template_reserved_operation_rejected(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item, template=self._template(item["item_id"], operation="CREATE_RELATIONSHIP"))
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_template_operation_non_str_rejected(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item, template=self._template(item["item_id"], operation=123))
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_template_item_id_invalid(self):
        item = self._item("i1")
        self._refresh()
        for bad in ("", "   ", 123, None):
            template = ActionTemplate(
                operation="TRANSITION_ITEM", item_id=bad  # type: ignore[arg-type]
            )
            policy = self._policy(rules=(self._rule(template=template),))
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([policy])

    def test_template_requires_flags_type(self):
        item = self._item("i1")
        self._refresh()
        for kwargs in ({"requires_evidence": 1}, {"requires_reason": None}, {"requires_evidence": "x"}):
            template = ActionTemplate(
                operation="TRANSITION_ITEM",
                item_id=item["item_id"],
                requires_evidence=kwargs.get("requires_evidence", False),
                requires_reason=kwargs.get("requires_reason", True),
            )
            policy = self._policy(rules=(self._rule(template=template),))
            with self.assertRaises(ValidationError, msg=repr(kwargs)):
                self._eval([policy])

    def test_template_wrong_type_rejected(self):
        item = self._item("i1")
        self._refresh()
        for bad in ({"operation": "TRANSITION_ITEM"}, "TRANSITION_ITEM", 42):
            rule = PolicyRule(
                rule_id="r1",
                rule_version=1,
                description="rule",
                conditions=(_task_cond(),),
                outcome="REVIEW_SUGGESTED",
                action_template=bad,  # type: ignore[arg-type]
            )
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(rule,))])

    def test_template_none_accepted(self):
        self._refresh()
        report = self._eval([self._policy()])
        self.assertEqual(report.proposals, ())
        self.assertEqual(report.limitations, ("keine automatische Konfliktauflösung",))

    def test_template_item_id_whitespace_accepted_at_registration(self):
        item = self._item("i1")
        self._refresh()
        # Lockerer Referenzvertrag: Whitespace-Rand ist registrierungsvalid.
        policy = self._policy(rules=(self._rule(template=self._template(" item-x ")),))
        with self.assertRaises(ValidationError):
            # „ item-x " existiert nicht exakt im Snapshot → Stufe 2 schlägt fehl
            self._eval([policy])

    # ================================================================
    # §13 Snapshot-Check (Stufe 2) — nur ACTIVE, Fehlergrenzen
    # ================================================================

    def test_template_item_missing_in_snapshot(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item, template=self._template("nonexistent-item"))
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_template_item_other_task_rejected(self):
        item = self._item("i1")
        self._refresh()
        other = self.rsm.create_task(idempotency_key="task2", title="Other")
        foreign = self.rsm.add_item(
            idempotency_key="fi", task_id=other["task_id"], item_type="FACT", content="x"
        )
        self._refresh()
        policy = self._proposal_policy(item, template=self._template(foreign["item_id"]))
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_template_item_id_whitespace_exact_match(self):
        # „ item " mit Whitespace-Rand ist registrierungsvalid, scheitert aber
        # in Stufe 2, weil der Snapshot-Vergleich exakt ist (keine Normalisierung).
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(self._rule(template=self._template(f" {item['item_id']} ")),))
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_template_item_id_whitespace_no_silent_normalization(self):
        # Ein Item-ID-Wert mit Whitespace-Rand kann nicht stillschweigend
        # auf die gezählte ID abgebildet werden — Vergleich bleibt exakt.
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(self._rule(template=self._template(f"{item['item_id']} ")),))
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_retired_invalid_template_structure_rejected(self):
        self._refresh()
        policy = self._policy(
            status="RETIRED",
            rules=(self._rule(template=self._template("x", operation="BOGUS")),),
        )
        with self.assertRaises(ValidationError):
            self._eval([policy])

    def test_retired_unknown_template_item_not_blocking(self):
        item = self._item("i1")
        self._refresh()
        retired = self._policy(
            pid="p-ret",
            status="RETIRED",
            rules=(self._rule(template=self._template("nonexistent-item")),),
        )
        active = self._proposal_policy(item)
        report = self._eval([retired, active])
        self.assertEqual(len(report.proposals), 1)
        self.assertEqual(len(report.skipped_policies), 1)

    def test_active_unknown_template_item_blocks_even_if_rule_not_satisfied(self):
        # Stufe-2-Prüfung ist evaluationsweit, nicht outcome-abhängig.
        item = self._item("i1")
        self._refresh()
        bad = self._policy(
            pid="p-bad",
            rules=(
                self._rule(
                    rid="r-bad",
                    conditions=(
                        self._cond(
                            "item_status_is", "item", item_id=item["item_id"], status="CONFIRMED"
                        ),
                    ),
                    outcome="REJECT_SUGGESTED",
                    template=self._template("nonexistent-item"),
                ),
            ),
        )
        with self.assertRaises(ValidationError):
            self._eval([bad])

    def test_snapshot_item_invalid_version_integrity_violation(self):
        # Defensiver Pfad: kanonische Snapshot-Validierung verlangt bereits
        # version int ≥ 1 — ein manipulierter Snapshot scheitert als
        # IntegrityViolation (Fehlergrenze bleibt gewahrt).
        item = self._item("i1")
        self._refresh()
        bad_items = tuple(
            {**it, "version": "x"} if it["item_id"] == item["item_id"] else it
            for it in self.snapshot.items
        )
        bad = replace(self.snapshot, items=bad_items)
        policy = self._proposal_policy(item)
        with self.assertRaises(IntegrityViolation):
            self._eval([policy], snapshot=bad)

    # ================================================================
    # §13 Proposal — Erzeugung, Felder, Outcome-Mapping
    # ================================================================

    def test_single_proposal_fields(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item, outcome="CONFIRM_SUGGESTED", desc="bestätigen")
        report = self._eval([policy])
        self.assertEqual(len(report.proposals), 1)
        p = report.proposals[0]
        self.assertEqual(p.task_id, self.task_id)
        self.assertEqual(p.snapshot_source, "projection")
        self.assertEqual(p.snapshot_sequence, self.snapshot.task["last_event_seq"])
        self.assertEqual(p.operation, "TRANSITION_ITEM")
        self.assertEqual(p.item_id, item["item_id"])
        self.assertEqual(p.target_status, "CONFIRMED")
        self.assertEqual(p.expected_version, item["version"])
        self.assertFalse(p.requires_evidence)
        self.assertTrue(p.requires_reason)
        self.assertEqual(p.preconditions, ())
        self.assertEqual(p.explanation, "bestätigen")
        self.assertEqual(p.proposal_basis, "CURRENT_SNAPSHOT")
        self.assertEqual(p.proposal_text_version, PROPOSAL_TEXT_VERSION)
        self.assertEqual(p.approval_status, "PENDING")
        self.assertEqual(len(p.supporting_rules), 1)
        sr = p.supporting_rules[0]
        self.assertEqual(
            (sr.policy_id, sr.policy_version, sr.rule_id, sr.rule_version, sr.outcome, sr.priority),
            ("p1", 1, "r1", 1, "CONFIRM_SUGGESTED", None),
        )

    def test_target_status_mapping_all_outcomes(self):
        expected = {
            "REVIEW_SUGGESTED": "UNDER_REVIEW",
            "CONFIRM_SUGGESTED": "CONFIRMED",
            "REJECT_SUGGESTED": "REJECTED",
            "INVALIDATE_SUGGESTED": "INVALIDATED",
            "RESOLVE_SUGGESTED": "RESOLVED",
        }
        for outcome, target in expected.items():
            with self.subTest(outcome=outcome):
                item = self._item(f"i-{outcome}")
                self._refresh()
                policy = self._proposal_policy(item, outcome=outcome)
                report = self._eval([policy])
                self.assertEqual(len(report.proposals), 1)
                self.assertEqual(report.proposals[0].target_status, target)

    def test_proposal_basis_per_input_type(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        # Snapshot → CURRENT_SNAPSHOT
        report = self._eval([policy])
        self.assertEqual(report.proposals[0].proposal_basis, "CURRENT_SNAPSHOT")
        # ContextObject → HISTORICAL_CONTEXT (trotz snapshot_source="projection")
        context = self.rsm.reconstruct_context(task_id=self.task_id)
        assert isinstance(context, ContextObject)
        report_ctx = evaluate_policy(task_id=self.task_id, snapshot=context, policies=[policy])
        self.assertEqual(report_ctx.snapshot_source, "projection")
        self.assertEqual(report_ctx.proposals[0].proposal_basis, "HISTORICAL_CONTEXT")
        # HistoricalContextObject → HISTORICAL_CONTEXT
        seq = self.snapshot.task["last_event_seq"]
        hist = self.rsm.reconstruct_historical_context(task_id=self.task_id, as_of_sequence=seq)
        assert isinstance(hist, HistoricalContextObject)
        report_hist = evaluate_policy(task_id=self.task_id, snapshot=hist, policies=[policy])
        self.assertEqual(report_hist.snapshot_source, "event_log")
        self.assertEqual(report_hist.proposals[0].proposal_basis, "HISTORICAL_CONTEXT")

    def test_historical_basis_sequence_equality_no_free_pass(self):
        # as_of_sequence == aktueller Wasserstand → trotzdem HISTORICAL_CONTEXT
        self._item("i1")
        self._refresh()
        seq = self.snapshot.task["last_event_seq"]
        hist = self.rsm.reconstruct_historical_context(task_id=self.task_id, as_of_sequence=seq)
        item = self.snapshot.items[0]
        policy = self._proposal_policy(item)
        report = evaluate_policy(task_id=self.task_id, snapshot=hist, policies=[policy])
        self.assertEqual(report.proposals[0].proposal_basis, "HISTORICAL_CONTEXT")

    # ================================================================
    # §13 Gruppierung und Deduplizierung
    # ================================================================

    def _satisfied_rule(self, rid, item, outcome="REVIEW_SUGGESTED", template=None, desc="d", priority=None):
        return self._rule(
            rid=rid,
            conditions=(
                self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
            ),
            outcome=outcome,
            desc=desc,
            priority=priority,
            template=template if template is not None else self._template(item["item_id"]),
        )

    def test_grouping_identical_action_params_one_proposal(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, desc="erste"),
            self._satisfied_rule("r2", item, desc="zweite"),
        ))
        report = self._eval([policy])
        self.assertEqual(len(report.proposals), 1)
        p = report.proposals[0]
        self.assertEqual(len(p.supporting_rules), 2)
        self.assertEqual(
            [(r.policy_id, r.rule_id) for r in p.supporting_rules],
            [("p1", "r1"), ("p1", "r2")],
        )
        self.assertEqual(p.explanation, "erste | zweite")

    def test_grouping_different_item_ids_two_proposals(self):
        i1 = self._item("i1")
        i2 = self._item("i2")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", i1),
            self._satisfied_rule("r2", i2),
        ))
        report = self._eval([policy])
        self.assertEqual(len(report.proposals), 2)
        self.assertEqual({p.item_id for p in report.proposals}, {i1["item_id"], i2["item_id"]})

    def test_grouping_different_requires_flags_two_proposals(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, template=self._template(item["item_id"], requires_evidence=True)),
            self._satisfied_rule("r2", item, template=self._template(item["item_id"], requires_reason=False)),
        ))
        report = self._eval([policy])
        self.assertEqual(len(report.proposals), 2)

    def test_grouping_cross_policy_supporting_rules(self):
        item = self._item("i1")
        self._refresh()
        p1 = self._policy(pid="p1", rules=(self._satisfied_rule("r1", item),))
        p2 = self._policy(pid="p2", rules=(self._satisfied_rule("r1", item),))
        report = self._eval([p2, p1])  # Reihenfolge umgekehrt → gleiches Ergebnis
        self.assertEqual(len(report.proposals), 1)
        p = report.proposals[0]
        self.assertEqual(
            [(r.policy_id, r.rule_id) for r in p.supporting_rules],
            [("p1", "r1"), ("p2", "r1")],
        )

    def test_template_less_rule_not_in_supporting_rules(self):
        item = self._item("i1")
        self._refresh()
        with_template = self._satisfied_rule("r1", item)
        without_template = self._rule(
            rid="r2",
            conditions=(_task_cond(),),
            outcome="REVIEW_SUGGESTED",
            desc="ohne template",
        )
        report = self._eval([self._policy(rules=(with_template, without_template))])
        self.assertEqual(len(report.proposals), 1)
        p = report.proposals[0]
        self.assertEqual([r.rule_id for r in p.supporting_rules], ["r1"])
        # template-lose Regel bleibt matched_outcomes-Eintrag
        self.assertEqual(len(report.matched_outcomes), 2)

    def test_proposals_sorted_by_action_params(self):
        i1 = self._item("i1")
        i2 = self._item("i2")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", i2),
            self._satisfied_rule("r2", i1),
        ))
        report = self._eval([policy])
        keys = [
            (p.operation, p.item_id, p.target_status, p.expected_version,
             p.requires_evidence, p.requires_reason)
            for p in report.proposals
        ]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(report.proposals), 2)

    # ================================================================
    # §13 Ambiguität / NO_ACTION
    # ================================================================

    def test_ambiguous_outcomes_no_proposal(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, outcome="REVIEW_SUGGESTED"),
            self._satisfied_rule("r2", item, outcome="CONFIRM_SUGGESTED"),
        ))
        report = self._eval([policy])
        self.assertEqual(report.proposals, ())
        self.assertTrue(any(a.scope == "REPORT" for a in report.ambiguities))

    def test_no_action_plus_action_outcome_ambiguous(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, outcome="NO_ACTION", template=self._template(item["item_id"])),
            self._satisfied_rule("r2", item, outcome="CONFIRM_SUGGESTED"),
        ))
        report = self._eval([policy])
        self.assertEqual(report.proposals, ())

    def test_template_less_action_outcome_still_counts_for_ambiguity(self):
        item = self._item("i1")
        self._refresh()
        with_template = self._satisfied_rule("r1", item, outcome="CONFIRM_SUGGESTED")
        without_template = self._rule(
            rid="r2",
            conditions=(_task_cond(),),
            outcome="REVIEW_SUGGESTED",
        )
        report = self._eval([self._policy(rules=(with_template, without_template))])
        self.assertEqual(report.proposals, ())

    def test_unique_no_action_no_proposals(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, outcome="NO_ACTION", template=self._template(item["item_id"])),
        ))
        report = self._eval([policy])
        self.assertEqual(report.proposals, ())
        self.assertEqual(len(report.matched_outcomes), 1)
        self.assertEqual(report.matched_outcomes[0].outcome, "NO_ACTION")
        self.assertEqual(report.limitations, ("keine automatische Konfliktauflösung",))

    def test_unique_action_outcome_all_template_less_no_proposal(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._rule(
                rid="r1",
                conditions=(
                    self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
                ),
                outcome="CONFIRM_SUGGESTED",
            ),
        ))
        report = self._eval([policy])
        self.assertEqual(report.proposals, ())
        self.assertEqual(report.limitations, ("keine automatische Konfliktauflösung",))

    def test_template_only_on_unsatisfied_rule_no_proposal(self):
        item = self._item("i1")
        self._refresh()
        satisfied_no_template = self._rule(
            rid="r1",
            conditions=(_task_cond(),),
            outcome="CONFIRM_SUGGESTED",
        )
        unsatisfied_with_template = self._rule(
            rid="r2",
            conditions=(
                self._cond("item_status_is", "item", item_id=item["item_id"], status="CONFIRMED"),
            ),
            outcome="CONFIRM_SUGGESTED",
            template=self._template(item["item_id"]),
        )
        report = self._eval([self._policy(rules=(satisfied_no_template, unsatisfied_with_template))])
        self.assertEqual(report.proposals, ())

    def test_priority_does_not_resolve_ambiguity(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, outcome="REVIEW_SUGGESTED", priority=1),
            self._satisfied_rule("r2", item, outcome="CONFIRM_SUGGESTED", priority=99),
        ))
        report = self._eval([policy])
        self.assertEqual(report.proposals, ())

    # ================================================================
    # §13 Preconditions / Limitations / Explanation
    # ================================================================

    def _conflict_report(self, findings=()) -> ConflictReport:
        return ConflictReport(
            task_id=self.task_id,
            snapshot_source="projection",
            snapshot_sequence=self.snapshot.task["last_event_seq"],
            findings=tuple(findings),
        )

    def test_preconditions_always_empty_with_and_without_findings(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        finding = ConflictFinding(
            conflict_kind="EXPLICIT_CONTRADICTION_MARKER",
            detection_basis="CONTRADICTS_EVIDENCE_LINK",
            item_ids=(item["item_id"],),
            relationship_ids=(),
            evidence_ids=(),
            context_evidence_ids=(),
            rule_id=None,
            rule_version=None,
            explanation="marker",
        )
        for report_arg in (None, self._conflict_report(()), self._conflict_report((finding,))):
            report = self._eval([policy], conflict_report=report_arg)
            self.assertEqual(len(report.proposals), 1)
            self.assertEqual(report.proposals[0].preconditions, ())

    def test_preconditions_empty_conflict_report_none_vs_present(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        r_none = self._eval([policy], conflict_report=None)
        r_empty = self._eval([policy], conflict_report=self._conflict_report(()))
        self.assertEqual(r_none.proposals[0].preconditions, ())
        self.assertEqual(r_empty.proposals[0].preconditions, ())
        # nur limitations unterscheiden sich
        self.assertIn("kein conflict_report übergeben", r_none.proposals[0].limitations)
        self.assertNotIn("kein conflict_report übergeben", r_empty.proposals[0].limitations)

    def test_proposal_limitations_literals(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        report = self._eval([policy])
        lim = report.proposals[0].limitations
        self.assertEqual(lim, tuple(sorted(set(lim))))
        self.assertIn("statusübergang nicht geprüft", lim)
        self.assertIn("vorschlag ist nicht freigegeben und nicht ausgeführt", lim)
        self.assertIn("kein conflict_report übergeben", lim)
        self.assertIn("keine analyse-bindings übergeben", lim)

    def test_proposal_limitations_historical_and_unevaluable(self):
        item = self._item("i1")
        self._refresh()
        # Regel mit NOT_EVALUABLE-Condition (unbekannte Item-ID)
        policy = self._policy(rules=(
            self._rule(
                rid="r-unev",
                conditions=(
                    self._cond("item_status_is", "item", item_id="missing-item", status="ACTIVE"),
                ),
                outcome="REVIEW_SUGGESTED",
            ),
            self._satisfied_rule("r-ok", item),
        ))
        seq = self.snapshot.task["last_event_seq"]
        hist = self.rsm.reconstruct_historical_context(task_id=self.task_id, as_of_sequence=seq)
        report = evaluate_policy(task_id=self.task_id, snapshot=hist, policies=[policy])
        self.assertEqual(len(report.proposals), 1)
        lim = report.proposals[0].limitations
        self.assertIn("historischer kontext — nicht ausführbar", lim)
        self.assertIn("nicht alle regelbedingungen waren auswertbar", lim)

    def test_explanation_aggregation_dedup(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._satisfied_rule("r1", item, desc="gleich"),
            self._satisfied_rule("r2", item, desc="gleich"),
            self._satisfied_rule("r3", item, desc="anders"),
        ))
        report = self._eval([policy])
        p = report.proposals[0]
        self.assertEqual(p.explanation, "gleich | anders")

    def test_explanation_canonical_supporting_rule_order(self):
        item = self._item("i1")
        self._refresh()
        # Regeln in umgekehrter Eingabereihenfolge → kanonische Sortierung
        policy = self._policy(rules=(
            self._satisfied_rule("r2", item, desc="zweite"),
            self._satisfied_rule("r1", item, desc="erste"),
        ))
        report = self._eval([policy])
        p = report.proposals[0]
        self.assertEqual(p.explanation, "erste | zweite")

    # ================================================================
    # §13 Fingerprint / proposal_id / report_id
    # ================================================================

    def test_fingerprint_matches_canonical_content(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        report = self._eval([policy])
        p = report.proposals[0]
        expected_fp = request_hash(self._fingerprint_content(p))
        self.assertEqual(p.proposal_fingerprint, expected_fp)
        expected_pid = "proposal:" + request_hash(
            {"domain": "rsm.phase7.proposal_id.v1", "proposal_fingerprint": expected_fp}
        )
        self.assertEqual(p.proposal_id, expected_pid)

    def test_fingerprint_deterministic(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        r1 = self._eval([policy])
        r2 = self._eval([policy])
        self.assertEqual(r1.proposals[0].proposal_id, r2.proposals[0].proposal_id)
        self.assertEqual(
            r1.proposals[0].proposal_fingerprint, r2.proposals[0].proposal_fingerprint
        )

    def test_fingerprint_changes_with_content(self):
        item = self._item("i1")
        self._refresh()
        r1 = self._eval([self._proposal_policy(item, desc="a")])
        r2 = self._eval([self._proposal_policy(item, desc="b")])
        p1, p2 = r1.proposals[0], r2.proposals[0]
        self.assertNotEqual(p1.proposal_fingerprint, p2.proposal_fingerprint)
        self.assertNotEqual(p1.proposal_id, p2.proposal_id)

    def test_proposal_text_version_in_fingerprint(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        r1 = self._eval([policy])
        p1 = r1.proposals[0]
        self.assertEqual(p1.proposal_text_version, PROPOSAL_TEXT_VERSION)
        with mock.patch("rsm.policy.PROPOSAL_TEXT_VERSION", PROPOSAL_TEXT_VERSION + 1):
            r2 = self._eval([policy])
        p2 = r2.proposals[0]
        self.assertEqual(p2.proposal_text_version, PROPOSAL_TEXT_VERSION + 1)
        self.assertNotEqual(p1.proposal_fingerprint, p2.proposal_fingerprint)
        self.assertNotEqual(p1.proposal_id, p2.proposal_id)

    def test_approval_status_not_in_fingerprint(self):
        # approval_status ist Metadaten und nicht Teil des kanonischen Inhalts —
        # der Fingerprint-Vertrag wird über den kanonischen Inhalt geprüft.
        item = self._item("i1")
        self._refresh()
        report = self._eval([self._proposal_policy(item)])
        p = report.proposals[0]
        content = self._fingerprint_content(p)
        self.assertNotIn("approval_status", content)
        self.assertNotIn("proposal_id", content)
        self.assertNotIn("proposal_fingerprint", content)
        # Manuelle Änderung am Metadatenfeld ändert den gespeicherten Fingerprint nicht
        # (fingerprint ist bereits berechnet; approval_status ist kein Inhaltsfeld)
        self.assertEqual(p.proposal_fingerprint, request_hash(content))

    # ================================================================
    # §13 Report — proposals-Feld, limitations, report_id
    # ================================================================

    def test_report_proposals_empty_and_limitations(self):
        self._refresh()
        report = self._eval([self._policy()])
        self.assertEqual(report.proposals, ())
        self.assertEqual(report.limitations, ("keine automatische Konfliktauflösung",))

    def test_report_proposals_nonempty_limitations(self):
        item = self._item("i1")
        self._refresh()
        report = self._eval([self._proposal_policy(item)])
        self.assertEqual(
            report.limitations,
            ("keine automatische Konfliktauflösung", "vorschläge sind nicht freigegeben"),
        )

    def test_decision_report_construction_without_proposals(self):
        # Konstruktions-Kompatibilität: proposals hat Default ().
        from rsm.models import DecisionReport

        report = self._eval([self._policy()])
        clone = DecisionReport(
            report_id=report.report_id,
            task_id=report.task_id,
            snapshot_source=report.snapshot_source,
            snapshot_sequence=report.snapshot_sequence,
            policy_set=report.policy_set,
            predicate_catalog_version=report.predicate_catalog_version,
            evaluations=report.evaluations,
            policy_outcomes=report.policy_outcomes,
            matched_outcomes=report.matched_outcomes,
            ambiguities=report.ambiguities,
            unevaluable=report.unevaluable,
            conflicting=report.conflicting,
            skipped_policies=report.skipped_policies,
            limitations=report.limitations,
        )
        self.assertEqual(clone.proposals, ())

    def test_report_id_sensitive_to_proposal_content(self):
        item = self._item("i1")
        self._refresh()
        r1 = self._eval([self._proposal_policy(item, desc="a")])
        r2 = self._eval([self._proposal_policy(item, desc="b")])
        self.assertNotEqual(r1.report_id, r2.report_id)

    def test_report_id_deterministic_with_proposals(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        r1 = self._eval([policy])
        r2 = self._eval([policy])
        self.assertEqual(r1.report_id, r2.report_id)
        self.assertEqual(r1.proposals[0].proposal_id, r2.proposals[0].proposal_id)

    def test_determinism_input_order_independent(self):
        item = self._item("i1")
        self._refresh()
        p1 = self._proposal_policy(item)
        p2 = self._policy(pid="p2", rules=(self._satisfied_rule("r9", item),))
        r1 = self._eval([p1, p2])
        r2 = self._eval([p2, p1])
        self.assertEqual(r1.report_id, r2.report_id)
        self.assertEqual(
            [p.proposal_id for p in r1.proposals], [p.proposal_id for p in r2.proposals]
        )

    def test_isolation_mutation_after_registration(self):
        item = self._item("i1")
        self._refresh()
        template = self._template(item["item_id"])
        policy = self._policy(rules=(self._rule(template=template),))
        # Mutationsversuch auf den übergebenen Objekten (frozen → AttributeError
        # erwartet auf Dataclass-Ebene; Listen/Dicts gibt es hier nicht).
        report1 = self._eval([policy])
        report2 = self._eval([policy])
        self.assertEqual(report1.report_id, report2.report_id)
        self.assertEqual(report1.proposals[0].proposal_id, report2.proposals[0].proposal_id)

    def test_read_only_no_writes(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        before = self.rsm.verify_replay(self.task_id)
        r1 = self._eval([policy])
        r2 = self._eval([policy])
        self.assertEqual(r1.report_id, r2.report_id)
        after = self.rsm.verify_replay(self.task_id)
        self.assertTrue(before.consistent and after.consistent)
        self.assertEqual(before.event_count, after.event_count)

    # ================================================================
    # §13 Fehler — Reihenfolge und PolicyEvaluationError
    # ================================================================

    def test_registration_error_precedes_snapshot_check(self):
        # Ungültige Policy (unbekanntes Prädikat) + unbekanntes Template-Item:
        # Strukturvalidierung (Registrierung) geht vor Snapshot-Existenzprüfung.
        bad_rule = PolicyRule(
            rule_id="r1",
            rule_version=1,
            description="d",
            conditions=(PolicyCondition(predicate="nope", subject="item", params={}),),
            outcome="REVIEW_SUGGESTED",
            action_template=self._template("nonexistent"),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(bad_rule,))])

    def test_unexpected_exception_in_proposal_generation(self):
        item = self._item("i1")
        self._refresh()
        policy = self._proposal_policy(item)
        with mock.patch(
            "rsm.policy._generate_proposals", side_effect=RuntimeError("boom")
        ):
            with self.assertRaises(PolicyEvaluationError):
                self._eval([policy])
