from __future__ import annotations

import copy
import unittest
from dataclasses import replace
from datetime import datetime, timezone

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import (
    IntegrityViolation,
    PolicyEvaluationError,
    ValidationError,
)
from rsm.models import (
    AnalysisBinding,
    AnalysisResult,
    ConditionStateRecord,
    ConflictFinding,
    ConflictReport,
    ContextObject,
    DependencyResult,
    HistoricalContextObject,
    ImpactResult,
    Policy,
    PolicyCondition,
    PolicyRule,
    RuleEvaluation,
    Snapshot,
)
from rsm.policy import aggregate_condition_states, evaluate_policy


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


def _task_cond(status: str = "ACTIVE") -> PolicyCondition:
    return PolicyCondition(predicate="task_status_is", subject="task", params={"status": status})


class Phase7Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Policy")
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

    def _depends_on(self, source: dict, target: dict, key: str = "rel") -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=source["item_id"],
            target_item_id=target["item_id"],
            relation_type="DEPENDS_ON",
            reason="dep",
            actor="tester",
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
    ) -> PolicyRule:
        return PolicyRule(
            rule_id=rid,
            rule_version=rver,
            description=desc,
            conditions=conditions if conditions is not None else (_task_cond(),),
            outcome=outcome,
            priority=priority,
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

    # ================================================================
    # Policy / Rule registration & validation
    # ================================================================

    def test_valid_policy_produces_report(self):
        item = self._item("i1")
        self._refresh()
        policy = self._policy(rules=(
            self._rule(conditions=(
                self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
            )),
        ))
        report = self._eval([policy])
        self.assertEqual(report.task_id, self.task_id)
        self.assertEqual(report.snapshot_source, "projection")
        self.assertEqual(report.snapshot_sequence, self.snapshot.task["last_event_seq"])
        self.assertEqual(report.predicate_catalog_version, 1)
        self.assertEqual(len(report.evaluations), 1)
        ev = report.evaluations[0]
        self.assertEqual(ev.rule_result, "SATISFIED")
        self.assertEqual(ev.outcome, "REVIEW_SUGGESTED")
        self.assertEqual(report.policy_outcomes[0].policy_outcome, "REVIEW_SUGGESTED")
        self.assertEqual(len(report.matched_outcomes), 1)

    def test_policies_not_iterable(self):
        with self.assertRaises(ValidationError):
            self._eval(42)

    def test_policies_iterator_raises(self):
        def gen():
            yield self._policy()
            raise RuntimeError("boom")
        with self.assertRaises(ValidationError):
            self._eval(gen())

    def test_policy_id_type_and_edges(self):
        for bad in (123, "", "  ", " p", "p ", None):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(pid=bad)])

    def test_policy_version_invalid(self):
        for bad in (0, -1, True, 1.5, "1"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(pver=bad)])

    def test_rule_version_invalid(self):
        for bad in (0, True, "1"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(self._rule(rver=bad),))])

    def test_duplicate_policy_id_version(self):
        with self.assertRaises(ValidationError):
            self._eval([self._policy(pid="p", pver=1), self._policy(pid="p", pver=1)])

    def test_same_policy_id_different_version_ok(self):
        report = self._eval([
            self._policy(pid="p", pver=1, rules=(self._rule(outcome="NO_ACTION"),)),
            self._policy(pid="p", pver=2, rules=(self._rule(outcome="NO_ACTION"),)),
        ])
        self.assertEqual(len(report.evaluations), 2)

    def test_duplicate_rule_id_version_within_policy(self):
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(rid="r", rver=1), self._rule(rid="r", rver=1)))])

    def test_empty_conditions_rejected(self):
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=()),))])

    def test_empty_description_rejected(self):
        for bad in ("", "   ", None, 5):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(self._rule(desc=bad),))])

    def test_invalid_outcome_rejected(self):
        for bad in ("DO_SOMETHING", "", None, 3):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(self._rule(outcome=bad),))])

    def test_priority_type_rules(self):
        for bad in (True, 0, -1, 1.5, "high"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(self._rule(priority=bad),))])
        # valid priorities
        for ok in (None, 1, 99):
            report = self._eval([self._policy(rules=(self._rule(priority=ok),))])
            self.assertEqual(report.evaluations[0].priority, ok)

    def test_invalid_status_rejected(self):
        for bad in ("PAUSED", "", None, 1):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(status=bad)])

    def test_unknown_predicate_rejected(self):
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                self._cond("does_not_exist", "item", item_id="x"),
            )),))])

    def test_subject_mismatch_rejected(self):
        # item_status_is requires subject "item"
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                self._cond("item_status_is", "task", item_id="x", status="ACTIVE"),
            )),))])

    def test_missing_required_param_rejected(self):
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                self._cond("item_status_is", "item", item_id="x"),  # status fehlt
            )),))])

    def test_extra_param_rejected(self):
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                self._cond("item_status_is", "item", item_id="x", status="ACTIVE", bogus=1),
            )),))])

    def test_bad_enum_param_rejected(self):
        item = self._item("i-enum")
        self._refresh()
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                self._cond("item_status_is", "item", item_id=item["item_id"], status="NOT_A_STATUS"),
            )),))])

    def test_params_json_invariant(self):
        # Zyklus
        cyc = {}
        cyc["self"] = cyc
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                PolicyCondition(predicate="task_status_is", subject="task", params={"status": "ACTIVE", "x": cyc}),
            )),))])
        # set-Wert
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                PolicyCondition(predicate="task_status_is", subject="task", params={"status": "ACTIVE", "x": {1}}),
            )),))])
        # NaN
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                PolicyCondition(predicate="task_status_is", subject="task", params={"status": "ACTIVE", "x": float("nan")}),
            )),))])
        # nicht-str Key
        with self.assertRaises(ValidationError):
            self._eval([self._policy(rules=(self._rule(conditions=(
                PolicyCondition(predicate="task_status_is", subject="task", params={"status": "ACTIVE", 1: "x"}),
            )),))])

    def test_params_normalization_tuple_to_list(self):
        item = self._item("i-norm")
        rel = self._depends_on(item, self._item("i-norm2"))
        self._refresh()
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond(
                "impact_candidate_exists", "analysis",
                analysis_ref="a1",
                relation_types=("DEPENDS_ON", "DEPENDS_ON"),
            ),
        )),))
        # binding fehlt -> NOT_EVALUABLE, aber params müssen in Record normalisiert sein
        report = self._eval([policy])
        cs = report.evaluations[0].condition_states[0]
        self.assertIsInstance(cs.params["relation_types"], list)
        self.assertEqual(cs.params["relation_types"], ["DEPENDS_ON"])

    def test_retired_policy_skipped(self):
        policy = self._policy(status="RETIRED")
        report = self._eval([policy])
        self.assertEqual(report.evaluations, ())
        self.assertEqual(report.policy_outcomes, ())
        self.assertEqual(len(report.skipped_policies), 1)
        sp = report.skipped_policies[0]
        self.assertEqual(sp.policy_id, "p1")
        self.assertEqual(sp.status, "RETIRED")
        self.assertEqual(sp.reason, "status=RETIRED")
        self.assertEqual(report.policy_set, (("p1", 1, "RETIRED"),))

    def test_retired_policy_fully_validated(self):
        bad = self._policy(status="RETIRED", rules=(self._rule(outcome="BOGUS"),))
        with self.assertRaises(ValidationError):
            self._eval([bad])

    def test_empty_policies_valid_report(self):
        report = self._eval([])
        self.assertEqual(report.evaluations, ())
        self.assertEqual(report.policy_outcomes, ())
        self.assertEqual(report.matched_outcomes, ())
        self.assertEqual(report.ambiguities, ())
        self.assertEqual(report.policy_set, ())
        self.assertTrue(report.report_id)

    def test_only_retired_policies(self):
        report = self._eval([
            self._policy(pid="a", status="RETIRED"),
            self._policy(pid="b", status="RETIRED", pver=2),
        ])
        self.assertEqual(len(report.skipped_policies), 2)
        self.assertEqual(report.evaluations, ())
        self.assertEqual(report.policy_set, (("a", 1, "RETIRED"), ("b", 2, "RETIRED")))

    # ================================================================
    # Predicate-Sicht: einzelne Prädikate
    # ================================================================

    def test_item_status_is(self):
        item = self._item("i-st")
        self._refresh()
        yes = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
        )),))])
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")
        no = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="CONFIRMED"),
        )),))])
        self.assertEqual(no.evaluations[0].rule_result, "NOT_SATISFIED")
        missing = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id="nope", status="ACTIVE"),
        )),))])
        self.assertEqual(missing.evaluations[0].rule_result, "NOT_EVALUABLE")

    def test_item_type_is(self):
        item = self._item("i-ty", item_type="HYPOTHESIS")
        self._refresh()
        yes = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_type_is", "item", item_id=item["item_id"], item_type="HYPOTHESIS"),
        )),))])
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")
        no = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_type_is", "item", item_id=item["item_id"], item_type="FACT"),
        )),))])
        self.assertEqual(no.evaluations[0].rule_result, "NOT_SATISFIED")

    def test_item_has_relation_directions(self):
        a = self._item("i-rel-a")
        b = self._item("i-rel-b")
        rel = self._depends_on(a, b)
        self._refresh()
        for direction, iid, ok in (("source", a["item_id"], True), ("target", b["item_id"], True),
                                   ("source", b["item_id"], False), ("any", b["item_id"], True)):
            report = self._eval([self._policy(rules=(self._rule(conditions=(
                self._cond("item_has_relation", "item", item_id=iid,
                           relation_type="DEPENDS_ON", direction=direction),
            )),))])
            expected = "SATISFIED" if ok else "NOT_SATISFIED"
            self.assertEqual(report.evaluations[0].rule_result, expected, (direction, iid))
        # falscher relation_type
        report = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_has_relation", "item", item_id=a["item_id"],
                       relation_type="REQUIRES", direction="any"),
        )),))])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_SATISFIED")
        # unbekanntes item
        report = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_has_relation", "item", item_id="ghost",
                       relation_type="DEPENDS_ON", direction="any"),
        )),))])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")

    def test_item_has_evidence_relation(self):
        item = self._item("i-ev")
        ev = self.rsm.add_evidence(idempotency_key="ev1", task_id=self.task_id, kind="doc", content="x")
        self.rsm.link_evidence(idempotency_key="link1", item_id=item["item_id"],
                               evidence_id=ev["evidence_id"], relation="SUPPORTS")
        self._refresh()
        yes = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_has_evidence_relation", "item", item_id=item["item_id"], relation="SUPPORTS"),
        )),))])
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")
        no = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("item_has_evidence_relation", "item", item_id=item["item_id"], relation="CONTRADICTS"),
        )),))])
        self.assertEqual(no.evaluations[0].rule_result, "NOT_SATISFIED")

    def test_relationship_status_is(self):
        a = self._item("i-rs-a")
        b = self._item("i-rs-b")
        rel = self._depends_on(a, b)
        self._refresh()
        yes = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("relationship_status_is", "relationship",
                       relationship_id=rel["relationship_id"], status="ACTIVE"),
        )),))])
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")
        no = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("relationship_status_is", "relationship",
                       relationship_id=rel["relationship_id"], status="REVOKED"),
        )),))])
        self.assertEqual(no.evaluations[0].rule_result, "NOT_SATISFIED")
        missing = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("relationship_status_is", "relationship",
                       relationship_id="ghost", status="ACTIVE"),
        )),))])
        self.assertEqual(missing.evaluations[0].rule_result, "NOT_EVALUABLE")

    def test_task_status_is(self):
        yes = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("task_status_is", "task", status="ACTIVE"),
        )),))])
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")

    # ================================================================
    # Vierwertige Logik & Aggregation
    # ================================================================

    def test_aggregate_condition_states_precedence(self):
        S, N, E, C = "SATISFIED", "NOT_SATISFIED", "NOT_EVALUABLE", "CONFLICTING"
        # exhaustive over pairs/triples of interest
        self.assertEqual(aggregate_condition_states((S, S)), "SATISFIED")
        self.assertEqual(aggregate_condition_states((S, N)), "NOT_SATISFIED")
        self.assertEqual(aggregate_condition_states((N, E)), "NOT_SATISFIED")
        self.assertEqual(aggregate_condition_states((S, E)), "NOT_EVALUABLE")
        self.assertEqual(aggregate_condition_states((E, C)), "CONFLICTING")
        self.assertEqual(aggregate_condition_states((N, C)), "CONFLICTING")
        self.assertEqual(aggregate_condition_states((S, N, E, C)), "CONFLICTING")

    def test_rule_with_mixed_conditions(self):
        item = self._item("i-mix")
        self._refresh()
        # eine SATISFIED + eine NOT_SATISFIED -> NOT_SATISFIED
        rule = self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
            self._cond("item_status_is", "item", item_id=item["item_id"], status="CONFIRMED"),
        ))
        report = self._eval([self._policy(rules=(rule,))])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_SATISFIED")
        self.assertEqual(report.evaluations[0].outcome, None)
        self.assertEqual(len(report.evaluations[0].condition_states), 2)

    def test_condition_states_declared_order(self):
        item = self._item("i-order")
        self._refresh()
        rule = self._rule(conditions=(
            self._cond("item_type_is", "item", item_id=item["item_id"], item_type="FACT"),
            _task_cond(),
        ))
        report = self._eval([self._policy(rules=(rule,))])
        states = report.evaluations[0].condition_states
        self.assertEqual([s.predicate for s in states], ["item_type_is", "task_status_is"])
        self.assertEqual([s.state for s in states], ["SATISFIED", "SATISFIED"])

    def test_not_satisfied_rule_no_outcome(self):
        item = self._item("i-ns")
        self._refresh()
        rule = self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="REJECTED"),
        ))
        report = self._eval([self._policy(rules=(rule,))])
        po = report.policy_outcomes[0]
        self.assertEqual(po.policy_outcome, "NO_MATCHING_RULE")
        self.assertEqual(po.satisfied_rule_ids, ())
        self.assertEqual(po.matched_rule_refs, ())
        self.assertEqual(report.matched_outcomes, ())

    # ================================================================
    # Outcome-Aggregation, Ambiguität, Report
    # ================================================================

    def test_same_outcome_multiple_rules(self):
        item = self._item("i-so")
        self._refresh()
        cond = self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE")
        policy = self._policy(rules=(
            self._rule(rid="r1", conditions=(cond,)),
            self._rule(rid="r2", conditions=(cond,)),
        ))
        report = self._eval([policy])
        po = report.policy_outcomes[0]
        self.assertEqual(po.policy_outcome, "REVIEW_SUGGESTED")
        self.assertEqual(po.satisfied_rule_ids, (("r1", 1), ("r2", 1)))
        self.assertEqual(
            [(r.rule_id, r.rule_version) for r in po.matched_rule_refs],
            [("r1", 1), ("r2", 1)],
        )
        self.assertEqual(len(report.matched_outcomes), 2)
        # matched_rule_refs ↔ satisfied_rule_ids: exakte Projektion
        self.assertEqual(
            tuple((r.rule_id, r.rule_version) for r in po.matched_rule_refs),
            po.satisfied_rule_ids,
        )
        self.assertEqual(report.ambiguities, ())

    def test_ambiguous_rule_set_within_policy(self):
        item = self._item("i-amb")
        self._refresh()
        cond = self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE")
        policy = self._policy(rules=(
            self._rule(rid="r1", conditions=(cond,), outcome="REVIEW_SUGGESTED"),
            self._rule(rid="r2", conditions=(cond,), outcome="CONFIRM_SUGGESTED"),
            self._rule(rid="r3", conditions=(cond,), outcome="REVIEW_SUGGESTED"),
        ))
        report = self._eval([policy])
        po = report.policy_outcomes[0]
        self.assertEqual(po.policy_outcome, "AMBIGUOUS_RULE_SET")
        # matched_outcomes: alle drei Provenenzen erhalten (A,A,B-Beispiel)
        self.assertEqual(len(report.matched_outcomes), 3)
        outcomes = sorted(o.outcome for o in report.matched_outcomes)
        self.assertEqual(outcomes, ["CONFIRM_SUGGESTED", "REVIEW_SUGGESTED", "REVIEW_SUGGESTED"])
        pol_amb = [a for a in report.ambiguities if a.scope == "POLICY"]
        rep_amb = [a for a in report.ambiguities if a.scope == "REPORT"]
        self.assertEqual(len(pol_amb), 1)
        self.assertEqual(pol_amb[0].policy_id, "p1")
        self.assertEqual(len(pol_amb[0].candidates), 3)
        self.assertEqual(len(rep_amb), 1)
        self.assertIsNone(rep_amb[0].policy_id)
        self.assertEqual(len(rep_amb[0].candidates), 3)
        # priority löst nicht auf
        policy2 = self._policy(rules=(
            self._rule(rid="r1", conditions=(cond,), outcome="REVIEW_SUGGESTED", priority=1),
            self._rule(rid="r2", conditions=(cond,), outcome="CONFIRM_SUGGESTED", priority=99),
        ))
        report2 = self._eval([policy2])
        self.assertEqual(report2.policy_outcomes[0].policy_outcome, "AMBIGUOUS_RULE_SET")

    def test_multi_policy_same_outcome(self):
        item = self._item("i-mp")
        self._refresh()
        cond = self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE")
        report = self._eval([
            self._policy(pid="p1", rules=(self._rule(rid="r1", conditions=(cond,)),)),
            self._policy(pid="p2", rules=(self._rule(rid="r9", conditions=(cond,)),)),
        ])
        self.assertEqual(report.policy_outcomes[0].policy_outcome, "REVIEW_SUGGESTED")
        self.assertEqual(report.policy_outcomes[1].policy_outcome, "REVIEW_SUGGESTED")
        self.assertEqual(len(report.matched_outcomes), 2)
        self.assertEqual(report.ambiguities, ())

    def test_multi_policy_different_outcomes(self):
        item = self._item("i-mpd")
        self._refresh()
        cond = self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE")
        report = self._eval([
            self._policy(pid="p1", rules=(self._rule(rid="r1", conditions=(cond,), outcome="REVIEW_SUGGESTED"),)),
            self._policy(pid="p2", rules=(self._rule(rid="r2", conditions=(cond,), outcome="REJECT_SUGGESTED"),)),
        ])
        self.assertEqual(len(report.ambiguities), 1)
        self.assertEqual(report.ambiguities[0].scope, "REPORT")
        self.assertEqual(len(report.ambiguities[0].candidates), 2)
        # kein POLICY-Record: jede Policy intern eindeutig
        self.assertFalse(any(a.scope == "POLICY" for a in report.ambiguities))

    def test_no_action_plus_action_is_ambiguous(self):
        item = self._item("i-na")
        self._refresh()
        cond = self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE")
        report = self._eval([
            self._policy(pid="p1", rules=(self._rule(rid="r1", conditions=(cond,), outcome="NO_ACTION"),)),
            self._policy(pid="p2", rules=(self._rule(rid="r2", conditions=(cond,), outcome="REVIEW_SUGGESTED"),)),
        ])
        self.assertEqual(report.ambiguities[0].scope, "REPORT")

    def test_report_record_fields_and_sorting(self):
        report = self._eval([
            self._policy(pid="p2", pver=1),
            self._policy(pid="p1", pver=2),
            self._policy(pid="p1", pver=1, status="RETIRED"),
        ])
        self.assertEqual(
            report.policy_set,
            (("p1", 1, "RETIRED"), ("p1", 2, "ACTIVE"), ("p2", 1, "ACTIVE")),
        )
        self.assertEqual(report.limitations, (
            "keine automatische Konfliktauflösung",
            "keine aktionsvorschlagende Komponente in 7.1",
        ))
        # evaluations sortiert nach (policy_id, policy_version, rule_id, rule_version)
        keys = [(e.policy_id, e.policy_version, e.rule_id, e.rule_version) for e in report.evaluations]
        self.assertEqual(keys, sorted(keys))

    # ================================================================
    # AnalysisBinding
    # ================================================================

    def _binding(self, result: AnalysisResult, ref="a1", **overrides) -> AnalysisBinding:
        params = dict(
            analysis_ref=ref,
            analysis_id=result.analysis_id,
            start_item_id=result.start_item_id,
            task_id=self.task_id,
            snapshot_source="projection",
            snapshot_sequence=self.snapshot.task["last_event_seq"],
            result=result,
        )
        params.update(overrides)
        return AnalysisBinding(**params)

    def test_analysis_binding_valid_evaluation(self):
        a = self._item("i-ab-a")
        b = self._item("i-ab-b")
        self._depends_on(a, b)
        self._refresh()
        result = self.rsm.get_transitive_dependencies(task_id=self.task_id, item_id=a["item_id"])
        binding = self._binding(result)
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("dependency_distance_lte", "analysis", analysis_ref="a1", max_depth=1),
        )),))
        report = self._eval([policy], analysis_bindings=[binding])
        self.assertEqual(report.evaluations[0].rule_result, "SATISFIED")

    def test_duplicate_analysis_ref_rejected(self):
        a = self._item("i-dup-a")
        self._item("i-dup-b")
        self._refresh()
        result = self.rsm.get_transitive_dependencies(task_id=self.task_id, item_id=a["item_id"])
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(result, "x"), self._binding(result, "x")])

    def test_binding_field_mismatch_rejected(self):
        a = self._item("i-bm-a")
        self._item("i-bm-b")
        self._refresh()
        result = self.rsm.get_transitive_dependencies(task_id=self.task_id, item_id=a["item_id"])
        for overrides in (
            {"analysis_id": "impact"},
            {"start_item_id": "other"},
            {"task_id": "other-task"},
            {"snapshot_source": "event_log"},
            {"snapshot_sequence": self.snapshot.task["last_event_seq"] + 1},
        ):
            with self.assertRaises(ValidationError, msg=repr(overrides)):
                self._eval([self._policy()], analysis_bindings=[self._binding(result, **overrides)])

    def test_binding_path_validation(self):
        a = self._item("i-pv-a")
        b = self._item("i-pv-b")
        rel = self._depends_on(a, b)
        self._refresh()
        good = DependencyResult(
            item_id=b["item_id"], distance=1,
            path_item_ids=(a["item_id"], b["item_id"]),
            path_relationship_ids=(rel["relationship_id"],),
        )
        base = AnalysisResult("dependencies", a["item_id"], (good,), True)
        # list statt tuple
        bad_list = DependencyResult(
            item_id=b["item_id"], distance=1,
            path_item_ids=[a["item_id"], b["item_id"]],
            path_relationship_ids=[rel["relationship_id"]],
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_list,), True))])
        # distance=True
        bad_bool = DependencyResult(
            item_id=b["item_id"], distance=True,
            path_item_ids=(a["item_id"], b["item_id"]),
            path_relationship_ids=(rel["relationship_id"],),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_bool,), True))])
        # falsche Länge
        bad_len = DependencyResult(
            item_id=b["item_id"], distance=2,
            path_item_ids=(a["item_id"], b["item_id"]),
            path_relationship_ids=(rel["relationship_id"],),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_len,), True))])
        # Startpunkt falsch
        bad_start = DependencyResult(
            item_id=b["item_id"], distance=1,
            path_item_ids=(b["item_id"], a["item_id"]),
            path_relationship_ids=(rel["relationship_id"],),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_start,), True))])
        # Endpoint falsch
        bad_end = DependencyResult(
            item_id="ghost", distance=1,
            path_item_ids=(a["item_id"], "ghost"),
            path_relationship_ids=(rel["relationship_id"],),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_end,), True))])
        # unbekannte relationship
        bad_rel = DependencyResult(
            item_id=b["item_id"], distance=1,
            path_item_ids=(a["item_id"], b["item_id"]),
            path_relationship_ids=("ghost-rel",),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_rel,), True))])
        # falscher Dataclass-Typ (ImpactResult in dependencies)
        bad_type = ImpactResult(
            affected_item_id=b["item_id"], distance=1,
            path_item_ids=(a["item_id"], b["item_id"]),
            path_relationship_ids=(rel["relationship_id"],),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", a["item_id"], (bad_type,), True))])
        # korrekter Fall zur Kontrolle
        report = self._eval([self._policy()], analysis_bindings=[self._binding(base)])
        self.assertIsInstance(report, type(report))

    def test_binding_direction_table(self):
        a = self._item("i-dir-a")
        b = self._item("i-dir-b")
        rel = self._depends_on(a, b)  # a -> b DEPENDS_ON
        self._refresh()
        # dependencies: Quelle->Ziel (a->b) korrekt
        fwd = DependencyResult(b["item_id"], 1, (a["item_id"], b["item_id"]), (rel["relationship_id"],))
        self._eval([self._policy()], analysis_bindings=[self._binding(
            AnalysisResult("dependencies", a["item_id"], (fwd,), True))])
        # dependencies: revers (b->a) -> ValidationError
        rev = DependencyResult(a["item_id"], 1, (b["item_id"], a["item_id"]), (rel["relationship_id"],))
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("dependencies", b["item_id"], (rev,), True))])
        # impact: invertiert (b->a nutzt Kante a->b) korrekt
        imp = ImpactResult(a["item_id"], 1, (b["item_id"], a["item_id"]), (rel["relationship_id"],))
        self._eval([self._policy()], analysis_bindings=[self._binding(
            AnalysisResult("impact", b["item_id"], (imp,), True))])
        # impact: vorwärts (a->b) -> ValidationError
        imp_bad = ImpactResult(b["item_id"], 1, (a["item_id"], b["item_id"]), (rel["relationship_id"],))
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], analysis_bindings=[self._binding(
                AnalysisResult("impact", a["item_id"], (imp_bad,), True))])

    def test_analysis_predicates_fall_b_and_c(self):
        a = self._item("i-fbc-a")
        b = self._item("i-fbc-b")
        self._depends_on(a, b)
        self._refresh()
        dep_result = self.rsm.get_transitive_dependencies(task_id=self.task_id, item_id=a["item_id"])
        imp_result = self.rsm.get_transitive_impact(task_id=self.task_id, item_id=b["item_id"])
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("impact_candidate_exists", "analysis", analysis_ref="x"),
        )),))
        # Fall C: ref ohne Binding
        report = self._eval([policy])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")
        # Fall B: dependencies-Binding für impact-Prädikat
        report = self._eval([policy], analysis_bindings=[self._binding(dep_result, "x")])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")
        # korrekter impact-Binding
        report = self._eval([policy], analysis_bindings=[self._binding(imp_result, "x")])
        self.assertEqual(report.evaluations[0].rule_result, "SATISFIED")

    def test_dependency_distance_lte(self):
        a = self._item("i-dl-a")
        b = self._item("i-dl-b")
        c = self._item("i-dl-c")
        self._depends_on(a, b, "r1")
        self._depends_on(b, c, "r2")
        self._refresh()
        result = self.rsm.get_transitive_dependencies(task_id=self.task_id, item_id=a["item_id"])
        binding = self._binding(result)
        for depth, expected in ((1, "SATISFIED"), (2, "SATISFIED"), (0, "NOT_SATISFIED")):
            policy = self._policy(rules=(self._rule(conditions=(
                self._cond("dependency_distance_lte", "analysis", analysis_ref="a1", max_depth=depth),
            )),))
            report = self._eval([policy], analysis_bindings=[binding])
            self.assertEqual(report.evaluations[0].rule_result, expected, depth)
        # complete=False ohne Treffer -> NOT_EVALUABLE
        partial = AnalysisResult("dependencies", a["item_id"], (), False)
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("dependency_distance_lte", "analysis", analysis_ref="a1", max_depth=5),
        )),))
        report = self._eval([policy], analysis_bindings=[self._binding(partial)])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")

    def test_impact_candidate_relation_types(self):
        a = self._item("i-ict-a")
        b = self._item("i-ict-b")
        self._depends_on(a, b)
        self._refresh()
        result = self.rsm.get_transitive_impact(task_id=self.task_id, item_id=b["item_id"])
        binding = self._binding(result)
        yes = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("impact_candidate_exists", "analysis", analysis_ref="a1",
                       relation_types=["DEPENDS_ON"]),
        )),))], analysis_bindings=[binding])
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")
        no = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("impact_candidate_exists", "analysis", analysis_ref="a1",
                       relation_types=["REQUIRES"]),
        )),))], analysis_bindings=[binding])
        self.assertEqual(no.evaluations[0].rule_result, "NOT_SATISFIED")

    # ================================================================
    # ConflictReport
    # ================================================================

    def _conflict_report(self, rules=()) -> ConflictReport:
        return self.rsm.analyze_conflicts(task_id=self.task_id, rules=rules)

    def test_conflict_finding_exists(self):
        a = self._item("i-cf-a")
        b = self._item("i-cf-b")
        self.rsm.create_relationship(
            idempotency_key="rel-c", source_item_id=a["item_id"], target_item_id=b["item_id"],
            relation_type="CONTRADICTS", reason="c", actor="t",
        )
        self._refresh()
        report_in = self._conflict_report()
        self.assertTrue(report_in.findings)
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("conflict_finding_exists", "conflict",
                       conflict_kind="EXPLICIT_CONTRADICTION_MARKER"),
        )),))
        yes = self._eval([policy], conflict_report=report_in)
        self.assertEqual(yes.evaluations[0].rule_result, "SATISFIED")
        no = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("conflict_finding_exists", "conflict", conflict_kind="NOPE"),
        )),))], conflict_report=report_in)
        self.assertEqual(no.evaluations[0].rule_result, "NOT_SATISFIED")
        # ohne Report -> NOT_EVALUABLE
        missing = self._eval([policy])
        self.assertEqual(missing.evaluations[0].rule_result, "NOT_EVALUABLE")
        # mit item_id-Filter
        fid_item = report_in.findings[0].item_ids[0]
        other = b["item_id"] if fid_item == a["item_id"] else a["item_id"]
        hit = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("conflict_finding_exists", "conflict",
                       conflict_kind="EXPLICIT_CONTRADICTION_MARKER", item_id=fid_item),
        )),))], conflict_report=report_in)
        self.assertEqual(hit.evaluations[0].rule_result, "SATISFIED")
        miss = self._eval([self._policy(rules=(self._rule(conditions=(
            self._cond("conflict_finding_exists", "conflict",
                       conflict_kind="EXPLICIT_CONTRADICTION_MARKER", item_id="ghost"),
        )),))], conflict_report=report_in)
        self.assertEqual(miss.evaluations[0].rule_result, "NOT_SATISFIED")

    def test_conflict_report_provenance_mismatch(self):
        self._item("i-cr")
        self._refresh()
        report_in = self._conflict_report()
        policy = self._policy()
        for overrides in (
            {"task_id": "other"},
            {"snapshot_sequence": report_in.snapshot_sequence + 1},
            {"snapshot_source": "event_log"},
        ):
            bad = ConflictReport(
                task_id=overrides.get("task_id", report_in.task_id),
                snapshot_source=overrides.get("snapshot_source", report_in.snapshot_source),
                snapshot_sequence=overrides.get("snapshot_sequence", report_in.snapshot_sequence),
                findings=report_in.findings,
            )
            with self.assertRaises(ValidationError, msg=repr(overrides)):
                self._eval([policy], conflict_report=bad)

    def _finding(self, **kw) -> ConflictFinding:
        base = dict(
            conflict_kind="EXPLICIT_CONTRADICTION_MARKER",
            detection_basis="CONTRADICTS_RELATIONSHIP",
            item_ids=("i1",),
            relationship_ids=(),
            evidence_ids=(),
            context_evidence_ids=(),
            rule_id=None,
            rule_version=None,
            explanation="x",
        )
        base.update(kw)
        return ConflictFinding(**base)

    def test_conflict_finding_field_validation(self):
        self._item("i1", content="i1-content")
        self._refresh()
        item_id = self.snapshot.items[0]["item_id"]
        report_in = self._conflict_report()
        policy = self._policy()

        def report_with(finding):
            return ConflictReport(
                task_id=self.task_id,
                snapshot_source="projection",
                snapshot_sequence=self.snapshot.task["last_event_seq"],
                findings=(finding,),
            )

        valid = self._finding(item_ids=(item_id,))
        # Kontrolle: gültig
        self._eval([policy], conflict_report=report_with(valid))
        # conflict_kind außerhalb Vokabular
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=(item_id,), conflict_kind="BOGUS")))
        # basis/kind Kopplung: EXTERNAL_RULE mit Marker-kind
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=(item_id,), detection_basis="EXTERNAL_RULE",
                              rule_id="r", rule_version=1)))
        # EXTERNAL_RULE ohne Regel-Felder
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=(item_id,), conflict_kind="RULE_BASED_INCOMPATIBILITY",
                              detection_basis="EXTERNAL_RULE")))
        # Marker-Basis mit Regel-Feldern
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=(item_id,), rule_id="r", rule_version=1)))
        # nicht-kanonische item_ids
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=(item_id, item_id))))
        # leere item_ids
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=())))
        # unbekanntes item
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=("ghost",))))
        # rule_version bool
        with self.assertRaises(ValidationError):
            self._eval([policy], conflict_report=report_with(
                self._finding(item_ids=(item_id,), conflict_kind="RULE_BASED_INCOMPATIBILITY",
                              detection_basis="EXTERNAL_RULE", rule_id="r", rule_version=True)))

    def test_conflict_finding_reference_integrity(self):
        a = self._item("i-ref-a")
        b = self._item("i-ref-b")
        rel = self._depends_on(a, b)
        self._refresh()
        # gültige Referenzen: rel endpoints in item_ids
        finding = self._finding(
            item_ids=tuple(sorted((a["item_id"], b["item_id"]))),
            relationship_ids=(rel["relationship_id"],),
        )
        report_in = ConflictReport(self.task_id, "projection",
                                   self.snapshot.task["last_event_seq"], (finding,))
        self._eval([self._policy()], conflict_report=report_in)
        # relationship endpoint nicht in item_ids
        bad = self._finding(
            item_ids=(a["item_id"],),
            relationship_ids=(rel["relationship_id"],),
        )
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], conflict_report=ConflictReport(
                self.task_id, "projection", self.snapshot.task["last_event_seq"], (bad,)))
        # context_evidence_ids muss existieren (Phase-7-Regel)
        ev = self.rsm.add_evidence(idempotency_key="evx", task_id=self.task_id, kind="k", content="c")
        self._refresh()
        ok = self._finding(item_ids=(a["item_id"],), context_evidence_ids=(ev["evidence_id"],))
        self._eval([self._policy()], conflict_report=ConflictReport(
            self.task_id, "projection", self.snapshot.task["last_event_seq"], (ok,)))
        bad_ctx = self._finding(item_ids=(a["item_id"],), context_evidence_ids=("ghost-ev",))
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], conflict_report=ConflictReport(
                self.task_id, "projection", self.snapshot.task["last_event_seq"], (bad_ctx,)))

    # ================================================================
    # Snapshot-Quellen: Snapshot / ContextObject / Historical
    # ================================================================

    def test_context_object_provenance(self):
        item = self._item("i-ctx")
        self._refresh()
        context = self.rsm.reconstruct_context(task_id=self.task_id)
        assert isinstance(context, ContextObject)
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
        )),))
        report = evaluate_policy(task_id=self.task_id, snapshot=context, policies=[policy])
        self.assertEqual(report.snapshot_source, "projection")
        self.assertEqual(report.snapshot_sequence, context.snapshot.last_event_seq)

    def test_historical_context_provenance(self):
        self._item("i-hist")
        self._refresh()
        seq = self.snapshot.task["last_event_seq"]
        context = self.rsm.reconstruct_historical_context(task_id=self.task_id, as_of_sequence=seq)
        assert isinstance(context, HistoricalContextObject)
        report = evaluate_policy(task_id=self.task_id, snapshot=context, policies=[self._policy()])
        self.assertEqual(report.snapshot_source, "event_log")
        self.assertEqual(report.snapshot_sequence, seq)

    def test_task_id_mismatch_rejected(self):
        with self.assertRaises(ValidationError):
            evaluate_policy(task_id="other-task", snapshot=self.snapshot, policies=[])

    def test_wrong_snapshot_type_rejected(self):
        with self.assertRaises(ValidationError):
            evaluate_policy(task_id=self.task_id, snapshot={"task": {}}, policies=[])

    def test_damaged_snapshot_integrity_violation(self):
        bad = replace(self.snapshot, task={"task_id": self.task_id})
        with self.assertRaises(IntegrityViolation):
            self._eval([], snapshot=bad)

    def test_input_not_mutated(self):
        item = self._item("i-iso")
        self._refresh()
        before = copy.deepcopy(dict(self.snapshot.task))
        items_before = copy.deepcopy([dict(i) for i in self.snapshot.items])
        policy = self._policy()
        self._eval([policy])
        self.assertEqual(dict(self.snapshot.task), before)
        self.assertEqual([dict(i) for i in self.snapshot.items], items_before)

    def test_policy_params_mutation_no_stale_state(self):
        item = self._item("i-mut")
        self._refresh()
        cond = self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE")
        rule = self._rule(conditions=(cond,))
        policy = self._policy(rules=(rule,))
        report1 = self._eval([policy])
        self.assertEqual(report1.evaluations[0].rule_result, "SATISFIED")
        # Aufrufer mutiert params nach dem Aufruf -> kein Cache, Neu-Registrierung
        cond.params["status"] = "CONFIRMED"
        report2 = self._eval([policy])
        self.assertEqual(report2.evaluations[0].rule_result, "NOT_SATISFIED")
        self.assertNotEqual(report1.report_id, report2.report_id)

    # ================================================================
    # report_id
    # ================================================================

    def test_report_id_deterministic(self):
        item = self._item("i-rid")
        self._refresh()
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
        )),))
        r1 = self._eval([policy])
        r2 = self._eval([policy])
        self.assertEqual(r1.report_id, r2.report_id)
        r3 = self._eval([self._policy(pver=2, rules=policy.rules)])
        self.assertNotEqual(r1.report_id, r3.report_id)

    def test_report_id_ignores_non_decisive_metadata(self):
        item = self._item("i-meta", content="mc")
        self._refresh()
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=item["item_id"], status="ACTIVE"),
        )),))
        r1 = self._eval([policy])
        # Snapshot mit geänderten metadata, sonst identisch
        new_items = []
        for it in self.snapshot.items:
            d = dict(it)
            if d["item_id"] == item["item_id"]:
                d["metadata"] = {"src": "changed"}
            new_items.append(d)
        snap2 = replace(self.snapshot, items=tuple(new_items))
        r2 = self._eval([policy], snapshot=snap2)
        self.assertEqual(r1.report_id, r2.report_id)

    def test_report_id_sensitive_to_conflict_and_analysis(self):
        self._item("i-cri")
        self._refresh()
        policy = self._policy()
        r_plain = self._eval([policy])
        # conflict_report vorhanden (leer) -> andere ID
        cr = self._conflict_report()
        r_cr = self._eval([policy], conflict_report=cr)
        self.assertNotEqual(r_plain.report_id, r_cr.report_id)

    # ================================================================
    # Fehlerpriorität & Module-Eigenschaften
    # ================================================================

    def test_invalid_policy_beats_damaged_snapshot(self):
        bad_policy = self._policy(status="BOGUS")
        bad_snap = replace(self.snapshot, task={"task_id": self.task_id})
        with self.assertRaises(ValidationError):
            self._eval([bad_policy], snapshot=bad_snap)

    def test_policy_evaluation_error_wrapper(self):
        # predicate, das intern fehlschlägt -> PolicyEvaluationError
        # simuliert durch manipulierten Predicate-Sicht-Zustand ist nicht nötig:
        # der Wrapper wird bei unerwarteten Exceptions in der Regel-Auswertung aktiv.
        # Hier: PolicyEvaluationError-Typ und Attribute prüfen.
        err = PolicyEvaluationError("p", 1, "r", 2)
        self.assertEqual((err.policy_id, err.policy_version, err.rule_id, err.rule_version),
                         ("p", 1, "r", 2))

    def test_module_has_no_storage_dependency(self):
        import inspect
        import rsm.policy as policy_module
        src = inspect.getsource(policy_module)
        self.assertNotIn("sqlite3", src)
        self.assertNotIn("SQLiteStore", src)
        self.assertNotIn("store.transaction", src)

    # ================================================================
    # Korrektur-Audit: B-1 beschädigte Snapshots, B-2 ID-Feldverträge,
    # B-3 results-Container, A-1 Importgraph, T-1 Testlücken
    # ================================================================

    # -- B-1: beschädigte Snapshot-/Context-Daten -> IntegrityViolation --

    def test_damaged_snapshot_non_dict_entries_integrity_violation(self):
        for field, value in (
            ("task", "ab"),
            ("items", ("ab",)),
            ("relationships", ("ab",)),
            ("item_evidence", ("ab",)),
            ("evidence", ("ab",)),
        ):
            bad = replace(self.snapshot, **{field: value})
            with self.assertRaises(IntegrityViolation, msg=field):
                self._eval([], snapshot=bad)

    def test_damaged_context_wrapper_integrity_violation(self):
        context = self.rsm.reconstruct_context(task_id=self.task_id)
        bad_ctx = replace(
            context, snapshot=replace(context.snapshot, items=("ab",))
        )
        with self.assertRaises(IntegrityViolation):
            evaluate_policy(task_id=self.task_id, snapshot=bad_ctx, policies=[])

    # -- B-2: ID-Feldverträge (streng vs. nicht-leer) -------------------

    def test_id_params_accept_padding_and_stay_not_evaluable(self):
        # Spec: ID-Parameter sind "type is str" + strip() nicht leer.
        # Padding ist zulässig; die ID matcht dann einfach keine Entität.
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item", item_id=" ghost ", status="ACTIVE"),
        )),))
        report = self._eval([policy])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")

    def test_strict_identity_fields_reject_whitespace_padding(self):
        # Spec 4.2: policy_id/rule_id "kein Whitespace-Rand" -> ValidationError
        for bad in (" p", "p "):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(pid=bad)])
        for bad in (" r", "r "):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(self._rule(rid=bad),))])

    def test_id_params_reject_non_string_subclass_and_empty(self):
        class StrSub(str):
            pass

        class HasStr:
            def __str__(self):
                return "x"

        for bad in (123, None, b"x", 1.5, StrSub("x"), HasStr(), "", "   "):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy(rules=(self._rule(conditions=(
                    self._cond("item_status_is", "item", item_id=bad, status="ACTIVE"),
                )),))])

    def test_padded_analysis_ref_roundtrip(self):
        # Spec 8.2: analysis_ref "type is str", strip() nicht leer — Padding ok
        a = self._item("i-pad-a")
        b = self._item("i-pad-b")
        self._depends_on(a, b)
        self._refresh()
        result = self.rsm.get_transitive_dependencies(
            task_id=self.task_id, item_id=a["item_id"]
        )
        binding = self._binding(result, " padded ")
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("dependency_distance_lte", "analysis",
                       analysis_ref=" padded ", max_depth=1),
        )),))
        report = self._eval([policy], analysis_bindings=[binding])
        self.assertEqual(report.evaluations[0].rule_result, "SATISFIED")

    def test_binding_id_fields_strict_typing(self):
        class HasStr:
            def __str__(self):
                return "a1"

        a = self._item("i-bf-a")
        self._refresh()
        result = self.rsm.get_transitive_dependencies(
            task_id=self.task_id, item_id=a["item_id"]
        )
        for field, bad in (
            ("analysis_ref", 123),
            ("analysis_ref", None),
            ("analysis_ref", HasStr()),
            ("start_item_id", 5),
            ("task_id", b"x"),
        ):
            with self.assertRaises(ValidationError, msg=(field, repr(bad))):
                self._eval(
                    [self._policy()],
                    analysis_bindings=[self._binding(result, **{field: bad})],
                )

    def test_finding_rule_id_padding_contract(self):
        # Spec: finding.rule_id "None oder nicht-leerer str (strip() nicht leer)"
        item = self._item("i-frp")
        self._refresh()
        iid = item["item_id"]

        def report_with(rule_id):
            finding = self._finding(
                item_ids=(iid,),
                conflict_kind="RULE_BASED_INCOMPATIBILITY",
                detection_basis="EXTERNAL_RULE",
                rule_id=rule_id,
                rule_version=1,
            )
            return ConflictReport(
                self.task_id, "projection",
                self.snapshot.task["last_event_seq"], (finding,),
            )

        self._eval([self._policy()], conflict_report=report_with(" padded-rule "))
        for bad in ("", "   ", 5, b"r"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy()], conflict_report=report_with(bad))

    # -- B-3: AnalysisResult.results-Container --------------------------

    def test_binding_results_container_must_be_tuple(self):
        # Phase-5-Vertrag: results: tuple[...] — andere Container -> ValidationError
        a = self._item("i-b3-a")
        self._refresh()
        for bad_results in ([], 42, "abc", {1: 2}):
            result = AnalysisResult("dependencies", a["item_id"], bad_results, True)
            with self.assertRaises(ValidationError, msg=repr(bad_results)):
                self._eval(
                    [self._policy()], analysis_bindings=[self._binding(result)]
                )
        result = AnalysisResult("dependencies", a["item_id"], (), True)
        self._eval([self._policy()], analysis_bindings=[self._binding(result)])

    # -- T-1.A: Task-Isolation ------------------------------------------

    def test_task_isolation_foreign_task_references(self):
        other = self.rsm.create_task(idempotency_key="t-other", title="other")
        other_id = other["task_id"]
        foreign = self.rsm.add_item(
            idempotency_key="fi", task_id=other_id,
            item_type="FACT", content="foreign",
        )
        a = self._item("i-iso-a")
        self._refresh()
        # task-fremdes Item ist für die Engine nicht sichtbar -> NOT_EVALUABLE
        policy = self._policy(rules=(self._rule(conditions=(
            self._cond("item_status_is", "item",
                       item_id=foreign["item_id"], status="ACTIVE"),
        )),))
        report = self._eval([policy])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")
        # Binding mit task_id der fremden Task -> ValidationError
        result = self.rsm.get_transitive_dependencies(
            task_id=self.task_id, item_id=a["item_id"]
        )
        with self.assertRaises(ValidationError):
            self._eval(
                [self._policy()],
                analysis_bindings=[self._binding(result, task_id=other_id)],
            )
        # ConflictReport der fremden Task -> ValidationError
        other_report = self.rsm.analyze_conflicts(task_id=other_id, rules=())
        with self.assertRaises(ValidationError):
            self._eval([self._policy()], conflict_report=other_report)

    # -- T-1.B: AnalysisBinding-Zusatzfälle ------------------------------

    def test_binding_revoked_relationship_rejected(self):
        a = self._item("i-rvr-a")
        b = self._item("i-rvr-b")
        rel = self._depends_on(a, b)
        self._refresh()
        row = next(
            r for r in self.snapshot.relationships
            if r["relationship_id"] == rel["relationship_id"]
        )
        self.rsm.revoke_relationship(
            idempotency_key="rv1",
            relationship_id=rel["relationship_id"],
            expected_version=row["relationship_version"],
            reason="r",
            actor="t",
        )
        self._refresh()
        entry = DependencyResult(
            b["item_id"], 1,
            (a["item_id"], b["item_id"]),
            (rel["relationship_id"],),
        )
        result = AnalysisResult("dependencies", a["item_id"], (entry,), True)
        with self.assertRaises(ValidationError):
            self._eval(
                [self._policy()], analysis_bindings=[self._binding(result)]
            )

    def test_binding_symmetric_relation_type_paths(self):
        a = self._item("i-sym-a")
        b = self._item("i-sym-b")
        rel = self.rsm.create_relationship(
            idempotency_key="sym1",
            source_item_id=a["item_id"],
            target_item_id=b["item_id"],
            relation_type="RELATES_TO",
            reason="r",
            actor="t",
        )
        self._refresh()
        # RELATES_TO/CONTRADICTS sind symmetrisch: beide Pfadrichtungen gültig
        for start_item, end_item in ((a, b), (b, a)):
            entry = DependencyResult(
                end_item["item_id"], 1,
                (start_item["item_id"], end_item["item_id"]),
                (rel["relationship_id"],),
            )
            result = AnalysisResult(
                "dependencies", start_item["item_id"], (entry,), True
            )
            self._eval(
                [self._policy()], analysis_bindings=[self._binding(result)]
            )

    def test_binding_field_strict_types_enum_str_object(self):
        import enum

        class AnalysisId(enum.Enum):
            DEPENDENCIES = "dependencies"

        class HasStr:
            def __str__(self):
                return "dependencies"

        a = self._item("i-en-a")
        self._refresh()
        result = self.rsm.get_transitive_dependencies(
            task_id=self.task_id, item_id=a["item_id"]
        )
        for bad in (AnalysisId.DEPENDENCIES, HasStr(), 123, b"dependencies"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval(
                    [self._policy()],
                    analysis_bindings=[self._binding(result, analysis_id=bad)],
                )

    # -- T-1.C: Prädikate complete/results-Flagsemantik ------------------

    def test_analysis_predicates_empty_and_incomplete_results(self):
        a = self._item("i-ce-a")
        b = self._item("i-ce-b")
        self._depends_on(a, b)
        self._refresh()
        impact_pol = self._policy(rules=(self._rule(conditions=(
            self._cond("impact_candidate_exists", "analysis", analysis_ref="a1"),
        )),))
        dep_pol = self._policy(rules=(self._rule(conditions=(
            self._cond("dependency_distance_lte", "analysis",
                       analysis_ref="a1", max_depth=1),
        )),))
        # leere results + complete=True -> NOT_SATISFIED
        empty_imp = AnalysisResult("impact", b["item_id"], (), True)
        report = self._eval([impact_pol], analysis_bindings=[self._binding(empty_imp)])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_SATISFIED")
        empty_dep = AnalysisResult("dependencies", a["item_id"], (), True)
        report = self._eval([dep_pol], analysis_bindings=[self._binding(empty_dep)])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_SATISFIED")
        # complete=False ohne Treffer -> NOT_EVALUABLE
        partial_imp = AnalysisResult("impact", b["item_id"], (), False)
        report = self._eval([impact_pol], analysis_bindings=[self._binding(partial_imp)])
        self.assertEqual(report.evaluations[0].rule_result, "NOT_EVALUABLE")

    # -- T-1.D: ConflictReport-Zusatzfälle -------------------------------

    def test_conflict_finding_unknown_evidence_and_empty_explanation(self):
        item = self._item("i-cev")
        self._refresh()
        iid = item["item_id"]

        def report_with(finding):
            return ConflictReport(
                self.task_id, "projection",
                self.snapshot.task["last_event_seq"], (finding,),
            )

        with self.assertRaises(ValidationError):
            self._eval([self._policy()], conflict_report=report_with(
                self._finding(item_ids=(iid,), evidence_ids=("ghost-ev",))))
        for bad in ("", "   "):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._eval([self._policy()], conflict_report=report_with(
                    self._finding(item_ids=(iid,), explanation=bad)))

    # -- T-1.E: DecisionReport-Record-Verträge ----------------------------

    def test_unevaluable_record_literals_and_predicate_dedup(self):
        self._item("i-urd")
        self._refresh()
        rule = self._rule(conditions=(
            self._cond("item_status_is", "item", item_id="ghost-1", status="ACTIVE"),
            self._cond("item_status_is", "item", item_id="ghost-2", status="CONFIRMED"),
            _task_cond(),
        ))
        report = self._eval([self._policy(rules=(rule,))])
        ev = report.evaluations[0]
        self.assertEqual(ev.rule_result, "NOT_EVALUABLE")
        rec = report.unevaluable[0]
        self.assertEqual(rec.detail, "rule_result=NOT_EVALUABLE")
        # gleicher Prädikatname mehrfach -> nur erste Occurrence (1.17)
        self.assertEqual(rec.not_evaluable_predicates, ("item_status_is",))
        # params-Unterschiede bleiben in condition_states vollständig sichtbar
        self.assertEqual(len(ev.condition_states), 3)
        self.assertEqual(
            [c.params["item_id"] for c in ev.condition_states[:2]],
            ["ghost-1", "ghost-2"],
        )

    def test_conflicting_predicate_dedup_contract(self):
        # CONFLICTING ist in 7.1 durch keine Prädikat-Sicht erreichbar;
        # der Dedup-Vertrag (1.17) wird direkt an der Record-Bildung geprüft.
        from rsm.policy import _first_occurrence_predicates

        evaluation = RuleEvaluation(
            policy_id="p", policy_version=1, rule_id="r", rule_version=1,
            condition_states=(
                ConditionStateRecord("item_status_is", "item", {"a": 1},
                                     "CONFLICTING", ""),
                ConditionStateRecord("item_status_is", "item", {"b": 2},
                                     "CONFLICTING", ""),
                ConditionStateRecord("task_status_is", "task", {},
                                     "CONFLICTING", ""),
                ConditionStateRecord("item_status_is", "item", {"a": 1},
                                     "SATISFIED", ""),
            ),
            rule_result="CONFLICTING", outcome=None, priority=None,
        )
        self.assertEqual(
            _first_occurrence_predicates(evaluation, "CONFLICTING"),
            ("item_status_is", "task_status_is"),
        )

    # -- T-1.F: report_id-Sensitivität -----------------------------------

    def test_report_id_sensitive_to_finding_content(self):
        item = self._item("i-rfc")
        self._refresh()
        iid = item["item_id"]

        def mk_report(explanation):
            finding = self._finding(item_ids=(iid,), explanation=explanation)
            return ConflictReport(
                self.task_id, "projection",
                self.snapshot.task["last_event_seq"], (finding,),
            )

        r1 = self._eval([self._policy()], conflict_report=mk_report("first"))
        r2 = self._eval([self._policy()], conflict_report=mk_report("second"))
        self.assertNotEqual(r1.report_id, r2.report_id)

    def test_report_id_sensitive_to_binding_result_content(self):
        a = self._item("i-rbc-a")
        b = self._item("i-rbc-b")
        rel = self._depends_on(a, b)
        self._refresh()
        entry = DependencyResult(
            b["item_id"], 1,
            (a["item_id"], b["item_id"]),
            (rel["relationship_id"],),
        )
        pol = self._policy(rules=(self._rule(conditions=(
            self._cond("dependency_distance_lte", "analysis",
                       analysis_ref="a1", max_depth=1),
        )),))
        res_full = AnalysisResult("dependencies", a["item_id"], (entry,), True)
        res_empty = AnalysisResult("dependencies", a["item_id"], (), True)
        r1 = self._eval([pol], analysis_bindings=[self._binding(res_full)])
        r2 = self._eval([pol], analysis_bindings=[self._binding(res_empty)])
        self.assertNotEqual(r1.report_id, r2.report_id)

    # -- T-1.G: Replay bleibt unberührt -----------------------------------

    def test_evaluation_does_not_affect_replay(self):
        self._item("i-rpl")
        self._refresh()
        before = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(before.consistent)
        self._eval([self._policy()])
        after = self.rsm.verify_replay(task_id=self.task_id)
        self.assertTrue(after.consistent)
        self.assertEqual(before.event_count, after.event_count)

    # -- A-1: Importgraph und gemeinsame Hash-Implementierung -------------

    def test_policy_module_has_no_core_or_storage_imports(self):
        import ast
        import inspect
        import rsm.policy as policy_module

        tree = ast.parse(inspect.getsource(policy_module))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add("." * node.level + (node.module or ""))
        forbidden = {
            ".core", "core", ".storage", "storage", "sqlite3",
            "rsm.core", "rsm.storage",
        }
        self.assertFalse(imported & forbidden, f"verbotene Imports: {imported & forbidden}")

    def test_canonical_json_request_hash_shared_implementation(self):
        import hashlib
        import json
        from rsm.canonical import canonical_json, request_hash
        from rsm.core import _json as core_json, _request_hash as core_hash

        sample = {"b": [1, "x", {"z": None, "y": True}, 2.5], "a": "unicode-üö"}
        expected_json = json.dumps(
            sample, sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )
        expected_hash = hashlib.sha256(expected_json.encode("utf-8")).hexdigest()
        self.assertEqual(canonical_json(sample), expected_json)
        self.assertEqual(request_hash(sample), expected_hash)
        # Phase-1–6-Aufrufer nutzen dieselbe Implementierung (kein Duplikat)
        self.assertIs(core_json, canonical_json)
        self.assertIs(core_hash, request_hash)

    def test_systemclock_public_export(self):
        # MINOR-1: SystemClock muss in __all__ verbleiben (Phase-1–6-Vertrag)
        import rsm
        from rsm.clock import SystemClock

        self.assertIs(rsm.SystemClock, SystemClock)
        self.assertIn("SystemClock", rsm.__all__)
        namespace: dict = {}
        exec("from rsm import *", namespace)
        self.assertIs(namespace["SystemClock"], SystemClock)


if __name__ == "__main__":
    unittest.main()
