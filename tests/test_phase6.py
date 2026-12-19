from __future__ import annotations

import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

from rsm import ReasoningStateManager, SQLiteStore
from rsm.errors import (
    IntegrityViolation,
    ItemNotFound,
    RuleEvaluationError,
    TaskNotFound,
    ValidationError,
)
from rsm.models import (
    ConflictFinding,
    ConflictReport,
    ConflictAnalysisInput,
    RuleFinding,
)


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


class StrSub(str):
    pass


class SubRuleFinding(RuleFinding):
    pass


class RecordingRule:
    """Rule that records the inputs it saw and returns a fixed finding list."""

    def __init__(self, rule_id: str, findings, version: int = 1, mutate=None):
        self.rule_id = rule_id
        self.rule_version = version
        self._findings = findings
        self._mutate = mutate
        self.seen_inputs: list[ConflictAnalysisInput] = []

    def evaluate(self, snapshot: ConflictAnalysisInput):
        self.seen_inputs.append(snapshot)
        if self._mutate is not None:
            self._mutate(snapshot)
        return iter(self._findings)


class ExplodingRule:
    def __init__(self, rule_id: str = "boom", version: int = 1):
        self.rule_id = rule_id
        self.rule_version = version

    def evaluate(self, snapshot):
        raise RuntimeError("rule exploded")


class NonIterableRule:
    rule_id = "noniter"
    rule_version = 1

    def evaluate(self, snapshot):
        return 42


class LazyExplodeRule:
    rule_id = "lazy"
    rule_version = 1

    def evaluate(self, snapshot):
        def gen():
            yield RuleFinding(
                conflict_kind="POTENTIAL_INCOMPATIBILITY",
                item_ids=("x",),
                explanation="first",
            )
            raise RuntimeError("mid-iteration failure")
        return gen()


class CtorExplodeRule:
    rule_id = "ctor"
    rule_version = 1

    def evaluate(self, snapshot):
        # Missing required positional 'explanation' -> TypeError inside evaluate
        return [RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=("x",))]


class CountingPropertyRule:
    """Jeder Property-Zugriff liefert neue Werte und zählt sich.

    rule_id/rule_version/evaluate dürfen während eines Analyseaufrufs jeweils
    genau einmal gelesen werden (Registrierung); Sortierung, Provenienz und
    Ausführung müssen die registrierten Werte verwenden.
    """

    def __init__(self, item_content: str = "A"):
        self._item_content = item_content
        self.id_calls = 0
        self.version_calls = 0
        self.evaluate_calls = 0

    @property
    def rule_id(self):
        self.id_calls += 1
        return f"prop-{self.id_calls}"

    @property
    def rule_version(self):
        self.version_calls += 1
        return self.version_calls

    @property
    def evaluate(self):
        self.evaluate_calls += 1
        n = self.evaluate_calls

        def _eval(snapshot):
            item_id = next(
                i["item_id"] for i in snapshot.items
                if i["content"] == self._item_content
            )
            return iter([
                RuleFinding(
                    conflict_kind="POTENTIAL_INCOMPATIBILITY",
                    item_ids=(item_id,),
                    explanation=f"eval-{n}",
                )
            ])

        return _eval


class ContentItemsRule:
    """Löst Item-IDs über den Content auf und emittiert ein Finding."""

    rule_id = "content-items"
    rule_version = 1

    def __init__(self, contents):
        self._contents = contents

    def evaluate(self, snapshot):
        by_content = {i["content"]: i["item_id"] for i in snapshot.items}
        return iter([
            RuleFinding(
                conflict_kind="POTENTIAL_INCOMPATIBILITY",
                item_ids=tuple(by_content[c] for c in self._contents),
                explanation="content-based finding",
            )
        ])


class RaisingPropertyRule:
    @property
    def rule_id(self):
        raise RuntimeError("registration failed")

    rule_version = 1

    def evaluate(self, snapshot):
        return iter(())


class WhitespaceRule:
    rule_id = "  padded  "
    rule_version = 1

    def evaluate(self, snapshot):
        return iter(())


class NonCallableEvaluateRule:
    rule_id = "nocall"
    rule_version = 1
    evaluate = "not-callable"


class AfterTaskSelectConnection:
    """Proxy, das nach dem ersten Task-SELECT einen Callback ausführt.

    Gleiches Muster wie in test_phase5.py: simuliert einen parallelen Commit
        mitten in der Read-Transaction.
    """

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


class Phase6Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="Conflicts")
        self.task_id = self.task["task_id"]

    def tearDown(self):
        self.store.close()

    # ---------- helpers ----------

    def _item(self, key: str, content: str = "content") -> dict:
        return self.rsm.add_item(
            idempotency_key=key,
            task_id=self.task_id,
            item_type="FACT",
            content=content,
        )

    def _evidence(self, key: str, content: str = "evidence") -> dict:
        return self.rsm.add_evidence(
            idempotency_key=key,
            task_id=self.task_id,
            kind="document",
            content=content,
        )

    def _link(self, item: dict, evidence: dict, relation: str, key: str) -> dict:
        return self.rsm.link_evidence(
            idempotency_key=key,
            item_id=item["item_id"],
            evidence_id=evidence["evidence_id"],
            relation=relation,
        )

    def _rel(self, a: dict, b: dict, relation_type: str, key: str) -> dict:
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=a["item_id"],
            target_item_id=b["item_id"],
            relation_type=relation_type,
            reason="test",
            actor="tester",
        )

    def _finding(self, kind="POTENTIAL_INCOMPATIBILITY", item_ids=("i",), **kw):
        return RuleFinding(
            conflict_kind=kind,
            item_ids=item_ids,
            explanation=kw.pop("explanation", "rule says so"),
            **kw,
        )

    def _context(self, as_of_sequence=None):
        if as_of_sequence is None:
            as_of_sequence = self.rsm.get_snapshot(self.task_id).task["last_event_seq"]
        return self.rsm.reconstruct_historical_context(
            task_id=self.task_id, as_of_sequence=as_of_sequence
        )

    # ---------- Marker A ----------

    def test_marker_a_active_contradicts_relationship(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        rel = self._rel(a, b, "CONTRADICTS", "rel-ab")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())

        self.assertIsInstance(report, ConflictReport)
        self.assertEqual(report.task_id, self.task_id)
        self.assertEqual(report.snapshot_source, "projection")
        self.assertEqual(
            report.snapshot_sequence,
            self.rsm.get_snapshot(self.task_id).task["last_event_seq"],
        )
        self.assertEqual(len(report.findings), 1)
        f = report.findings[0]
        self.assertIsInstance(f, ConflictFinding)
        self.assertEqual(f.conflict_kind, "EXPLICIT_CONTRADICTION_MARKER")
        self.assertEqual(f.detection_basis, "CONTRADICTS_RELATIONSHIP")
        self.assertEqual(f.item_ids, tuple(sorted((a["item_id"], b["item_id"]))))
        self.assertEqual(f.relationship_ids, (rel["relationship_id"],))
        self.assertEqual(f.evidence_ids, ())
        self.assertEqual(f.rule_id, None)
        self.assertEqual(f.rule_version, None)
        self.assertIn(a["item_id"], f.explanation)
        self.assertIn(b["item_id"], f.explanation)
        self.assertIn(rel["relationship_id"], f.explanation)

    def test_marker_a_revoked_relationship_no_finding(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        rel = self._rel(a, b, "CONTRADICTS", "rel-ab")
        self.rsm.revoke_relationship(
            idempotency_key="revoke",
            relationship_id=rel["relationship_id"],
            expected_version=1,
            reason="no longer contradicts",
            actor="tester",
        )

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())

        self.assertEqual(report.findings, ())

    def test_marker_a_multiple_relationships_same_pair_single_finding(self):
        # The SQLite unique index forbids two ACTIVE CONTRADICTS rels on the same
        # canonical pair, but a historical ContextObject can legally contain them
        # (structural validation does not enforce the write-side unique index).
        # Marker dedup must still collapse them into ONE finding with all IDs.
        ctx, a, b, ev = self._historical_fixture()
        rels = [e for e in ctx.snapshot.relationships
                if e.data.get("relation_type") == "CONTRADICTS" and e.data.get("status") == "ACTIVE"]
        self.assertEqual(len(rels), 1)
        original = rels[0].data
        twin = dict(original)
        twin["relationship_id"] = "rel-twin-999"
        twin_entry = replace(rels[0], data=twin)
        new_relationships = ctx.snapshot.relationships + (twin_entry,)
        tampered = replace(ctx, snapshot=replace(ctx.snapshot, relationships=new_relationships))

        report = self.rsm.analyze_historical_conflicts(context=tampered, rules=[])

        marker_a = [f for f in report.findings if f.detection_basis == "CONTRADICTS_RELATIONSHIP"]
        self.assertEqual(len(marker_a), 1)
        self.assertEqual(
            marker_a[0].relationship_ids,
            tuple(sorted((original["relationship_id"], "rel-twin-999"))),
        )

    def test_marker_a_other_relation_types_no_finding(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        for i, rt in enumerate(("RELATES_TO", "DEPENDS_ON", "REQUIRES")):
            self._rel(a, b, rt, f"rel-{rt}")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())

        self.assertEqual(report.findings, ())

    # ---------- Marker B ----------

    def test_marker_b_contradicts_evidence_link(self):
        item = self._item("i", "claim")
        ev = self._evidence("e", "contradicting doc")
        self._link(item, ev, "CONTRADICTS", "link-1")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())

        self.assertEqual(len(report.findings), 1)
        f = report.findings[0]
        self.assertEqual(f.conflict_kind, "EXPLICIT_CONTRADICTION_MARKER")
        self.assertEqual(f.detection_basis, "CONTRADICTS_EVIDENCE_LINK")
        self.assertEqual(f.item_ids, (item["item_id"],))
        self.assertEqual(f.evidence_ids, (ev["evidence_id"],))
        self.assertEqual(f.relationship_ids, ())
        self.assertIn(ev["evidence_id"], f.context_evidence_ids)
        self.assertEqual(f.explanation,
                         f"CONTRADICTS evidence link between item {item['item_id']} and evidence {ev['evidence_id']}")

    def test_marker_b_supports_context_links_no_finding(self):
        item = self._item("i", "claim")
        ev1 = self._evidence("e1")
        ev2 = self._evidence("e2")
        self._link(item, ev1, "SUPPORTS", "link-s")
        self._link(item, ev2, "CONTEXT", "link-c")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())

        self.assertEqual(report.findings, ())

    def test_marker_a_and_b_on_same_item_stay_separate(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        ev = self._evidence("e")
        self._rel(a, b, "CONTRADICTS", "rel-ab")
        self._link(a, ev, "CONTRADICTS", "link-ae")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())

        self.assertEqual(len(report.findings), 2)
        bases = {f.detection_basis for f in report.findings}
        self.assertEqual(bases, {"CONTRADICTS_RELATIONSHIP", "CONTRADICTS_EVIDENCE_LINK"})
        rel_finding = next(f for f in report.findings if f.detection_basis == "CONTRADICTS_RELATIONSHIP")
        link_finding = next(f for f in report.findings if f.detection_basis == "CONTRADICTS_EVIDENCE_LINK")
        self.assertEqual(rel_finding.item_ids, tuple(sorted((a["item_id"], b["item_id"]))))
        self.assertEqual(link_finding.item_ids, (a["item_id"],))
        self.assertEqual(link_finding.evidence_ids, (ev["evidence_id"],))

    # ---------- Rules: basic ----------

    def test_rule_finding_produces_external_rule_report_entry(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        rule = RecordingRule(
            "my-rule",
            [self._finding(item_ids=(c["item_id"], a["item_id"], b["item_id"]))],
            version=3,
        )

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(len(report.findings), 1)
        f = report.findings[0]
        self.assertEqual(f.conflict_kind, "POTENTIAL_INCOMPATIBILITY")
        self.assertEqual(f.detection_basis, "EXTERNAL_RULE")
        self.assertEqual(f.rule_id, "my-rule")
        self.assertEqual(f.rule_version, 3)
        self.assertEqual(f.item_ids, tuple(sorted((a["item_id"], b["item_id"], c["item_id"]))))
        self.assertEqual(f.explanation, "rule says so")

    def test_rule_without_hits_yields_no_findings(self):
        self._item("a", "A")
        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[RecordingRule("r", [])])
        self.assertEqual(report.findings, ())

    def test_rule_with_multiple_findings_sorted(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        rule = RecordingRule(
            "multi",
            [
                self._finding(kind="RULE_BASED_INCOMPATIBILITY", item_ids=(b["item_id"],), explanation="second"),
                self._finding(kind="STRUCTURAL_INCONSISTENCY", item_ids=(a["item_id"],), explanation="first"),
            ],
        )

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(len(report.findings), 2)
        # STRUCTURAL_INCONSISTENCY < RULE_BASED_INCOMPATIBILITY < POTENTIAL_INCOMPATIBILITY alphabetically? sort by conflict_kind string
        self.assertEqual(report.findings[0].conflict_kind, "RULE_BASED_INCOMPATIBILITY")
        self.assertEqual(report.findings[1].conflict_kind, "STRUCTURAL_INCONSISTENCY")

    def test_rule_unsorted_duplicate_ids_canonicalized(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        rule = RecordingRule(
            "canon",
            [self._finding(item_ids=(b["item_id"], a["item_id"], b["item_id"]),
                           relationship_ids=(), evidence_ids=())],
        )

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        f = report.findings[0]
        self.assertEqual(f.item_ids, tuple(sorted((a["item_id"], b["item_id"]))))

    def test_two_rules_identical_content_both_remain(self):
        a = self._item("a", "A")
        finding = self._finding(item_ids=(a["item_id"],))
        r1 = RecordingRule("rule-a", [finding])
        r2 = RecordingRule("rule-b", [finding])

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[r1, r2])

        self.assertEqual(len(report.findings), 2)
        self.assertEqual({f.rule_id for f in report.findings}, {"rule-a", "rule-b"})

    def test_same_rule_duplicate_finding_deduplicated(self):
        a = self._item("a", "A")
        f1 = self._finding(item_ids=(a["item_id"],))
        f2 = self._finding(item_ids=(a["item_id"],))
        rule = RecordingRule("dup", [f1, f2])

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(len(report.findings), 1)

    def test_same_rule_duplicate_with_reordered_ids_deduplicated(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        f1 = self._finding(item_ids=(a["item_id"], b["item_id"]))
        f2 = self._finding(item_ids=(b["item_id"], a["item_id"]))
        rule = RecordingRule("dup2", [f1, f2])

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(len(report.findings), 1)

    def test_findings_differing_only_in_explanation_both_remain(self):
        a = self._item("a", "A")
        f1 = self._finding(item_ids=(a["item_id"],), explanation="alpha")
        f2 = self._finding(item_ids=(a["item_id"],), explanation="beta")
        rule = RecordingRule("expl", [f2, f1])  # reversed delivery order

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(len(report.findings), 2)
        self.assertEqual([f.explanation for f in report.findings], ["alpha", "beta"])

    def test_rule_and_marker_on_same_items_stay_distinguishable(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._rel(a, b, "CONTRADICTS", "rel-ab")
        rule = RecordingRule("r", [self._finding(item_ids=(a["item_id"], b["item_id"]))])

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(len(report.findings), 2)
        self.assertEqual({f.detection_basis for f in report.findings},
                         {"CONTRADICTS_RELATIONSHIP", "EXTERNAL_RULE"})

    # ---------- Rule contract violations ----------

    def test_rule_marker_conflict_kind_rejected(self):
        a = self._item("a", "A")
        rule = RecordingRule("bad", [self._finding(
            kind="EXPLICIT_CONTRADICTION_MARKER", item_ids=(a["item_id"],))])
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_rule_version_bool_and_str_rejected(self):
        self._item("a", "A")
        for version in (True, "1", 0, -1, 1.5):
            with self.subTest(version=version):
                rule = RecordingRule("rv", [], version=version)
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_rule_finding_empty_explanation_rejected(self):
        a = self._item("a", "A")
        for explanation in ("", "   "):
            with self.subTest(explanation=explanation):
                rule = RecordingRule("expl-empty", [
                    RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY",
                                item_ids=(a["item_id"],), explanation=explanation)])
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_rule_finding_type_violations_rejected(self):
        a = self._item("a", "A")
        cases = [
            SimpleNamespace(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=(a["item_id"],), explanation="x"),
            SubRuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=(a["item_id"],), explanation="x"),
            RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=[a["item_id"]], explanation="x"),
            RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=(a["item_id"],), explanation="x", evidence_ids=["e"]),
            RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=(StrSub("x"),), explanation="x"),
            RuleFinding(conflict_kind=123, item_ids=(a["item_id"],), explanation="x"),
            RuleFinding(conflict_kind="NOPE", item_ids=(a["item_id"],), explanation="x"),
            RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=(), explanation="x"),
            RuleFinding(conflict_kind="POTENTIAL_INCOMPATIBILITY", item_ids=(a["item_id"],), explanation=42),
        ]
        for i, finding in enumerate(cases):
            with self.subTest(case=i):
                rule = RecordingRule(f"bad-{i}", [finding])
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_rule_duplicate_rule_id_rejected_regardless_of_version(self):
        self._item("a", "A")
        r1 = RecordingRule("same", [], version=1)
        r2 = RecordingRule("same", [], version=2)
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[r1, r2])

    def test_rule_registration_errors(self):
        self._item("a", "A")
        cases = [
            RaisingPropertyRule(),          # property raises on access
            NonCallableEvaluateRule(),       # evaluate not callable
            WhitespaceRule(),                # whitespace-padded rule_id
            SimpleNamespace(),               # no attributes at all
            42,                              # not an object
        ]
        for i, rule in enumerate(cases):
            with self.subTest(case=i):
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_rule_registration_reads_attributes_exactly_once(self):
        # M4: rule_id/rule_version/evaluate are properties returning new values
        # per access; the core must capture each exactly once at registration.
        a = self._item("a", "A")
        rule = CountingPropertyRule(item_content="A")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        self.assertEqual(rule.id_calls, 1)
        self.assertEqual(rule.version_calls, 1)
        self.assertEqual(rule.evaluate_calls, 1)
        self.assertEqual(len(report.findings), 1)
        f = report.findings[0]
        # provenance and execution used the FIRST (registered) values
        self.assertEqual(f.rule_id, "prop-1")
        self.assertEqual(f.rule_version, 1)
        self.assertEqual(f.explanation, "eval-1")
        self.assertEqual(f.item_ids, (a["item_id"],))

    def test_rule_materialization_errors(self):
        self._item("a", "A")
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=42)

        def bad_gen():
            yield RecordingRule("ok", [])
            raise RuntimeError("iterator failure")

        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=bad_gen())

    def test_rules_materialized_once_and_validated_before_any_execution(self):
        # M1: the rules iterable is consumed exactly once and completely
        # BEFORE any rule is validated or executed.
        self._item("a", "A")

        # success path: generator yields each rule exactly once
        g1, g2 = RecordingRule("g1", []), RecordingRule("g2", [])
        yields = []

        def good_gen():
            for rule in (g1, g2):
                yields.append(rule.rule_id)
                yield rule

        self.rsm.analyze_conflicts(task_id=self.task_id, rules=good_gen())
        self.assertEqual(yields, ["g1", "g2"])
        self.assertEqual(len(g1.seen_inputs), 1)
        self.assertEqual(len(g2.seen_inputs), 1)

        # failure path: materialization still completes fully even though a
        # later rule is invalid; NO rule may execute before validation ends
        h = RecordingRule("ok-before-invalid", [])
        yields2 = []

        def bad_gen():
            for rule in (
                h,
                SimpleNamespace(rule_id="bad", rule_version="x",
                                evaluate=lambda s: iter(())),
                RecordingRule("never-reached", []),
            ):
                yields2.append(rule)
                yield rule

        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=bad_gen())
        self.assertEqual(len(yields2), 3)
        self.assertEqual(h.seen_inputs, [])

    def test_rule_evaluation_errors(self):
        a = self._item("a", "A")
        finding = self._finding(item_ids=(a["item_id"],))

        with self.assertRaises(RuleEvaluationError) as ctx:
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[ExplodingRule("boom", 9)])
        self.assertEqual(ctx.exception.rule_id, "boom")
        self.assertEqual(ctx.exception.rule_version, 9)
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

        with self.assertRaises(RuleEvaluationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[NonIterableRule()])

        with self.assertRaises(RuleEvaluationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[LazyExplodeRule()])

        with self.assertRaises(RuleEvaluationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[CtorExplodeRule()])

    def test_error_priority_invalid_rule_before_unknown_task(self):
        # invalid rule objects -> ValidationError even though task is unknown
        # (registration happens before any snapshot/database access)
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id="no-such-task", rules=[42])
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(
                task_id="no-such-task",
                rules=[RecordingRule("dup", []), RecordingRule("dup", [], version=2)],
            )
        # structurally valid rules + unknown task -> TaskNotFound
        with self.assertRaises(TaskNotFound):
            self.rsm.analyze_conflicts(task_id="no-such-task", rules=[])
        with self.assertRaises(TaskNotFound):
            self.rsm.analyze_conflicts(task_id="no-such-task", rules=[ExplodingRule()])

    def test_task_id_parameter_validation(self):
        for bad in (42, "", "   ", None, b"x"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_conflicts(task_id=bad, rules=[])

    # ---------- Finding reference validation ----------

    def test_finding_ghost_references_rejected(self):
        a = self._item("a", "A")
        ev = self._evidence("e")
        b = self._item("b", "B")
        rel = self._rel(a, b, "DEPENDS_ON", "rel-ab")
        cases = [
            self._finding(item_ids=("ghost-item",)),
            self._finding(item_ids=(a["item_id"],), relationship_ids=("ghost-rel",)),
            self._finding(item_ids=(a["item_id"],), evidence_ids=("ghost-ev",)),
        ]
        for i, finding in enumerate(cases):
            with self.subTest(case=i):
                rule = RecordingRule(f"ref-{i}", [finding])
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_finding_revoked_relationship_rejected(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        rel = self._rel(a, b, "DEPENDS_ON", "rel-ab")
        self.rsm.revoke_relationship(
            idempotency_key="rev", relationship_id=rel["relationship_id"],
            expected_version=1, reason="done", actor="tester")
        rule = RecordingRule("rev-ref", [self._finding(
            item_ids=(a["item_id"], b["item_id"]), relationship_ids=(rel["relationship_id"],))])
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

    def test_finding_relationship_endpoint_must_be_in_item_ids(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        rel = self._rel(a, b, "DEPENDS_ON", "rel-ab")
        # relationship a-b referenced, but item_ids only contains a -> violation
        rule = RecordingRule("endpoint", [self._finding(
            item_ids=(a["item_id"],), relationship_ids=(rel["relationship_id"],))])
        with self.assertRaises(ValidationError):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])
        # with both endpoints -> ok
        rule2 = RecordingRule("endpoint-ok", [self._finding(
            item_ids=(a["item_id"], b["item_id"]), relationship_ids=(rel["relationship_id"],))])
        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule2])
        self.assertEqual(len(report.findings), 1)

    def test_finding_unlinked_evidence_allowed(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        ev = self._evidence("e")  # evidence exists but is NOT linked to a or b
        rule = RecordingRule("unlinked", [self._finding(
            item_ids=(a["item_id"],), evidence_ids=(ev["evidence_id"],))])
        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])
        self.assertEqual(len(report.findings), 1)
        self.assertEqual(report.findings[0].evidence_ids, (ev["evidence_id"],))
        self.assertNotIn(ev["evidence_id"], report.findings[0].context_evidence_ids)

    # ---------- evidence_ids vs context_evidence_ids ----------

    def test_evidence_ids_cause_vs_context_evidence_ids(self):
        item = self._item("i", "claim")
        other = self._item("other", "other")
        ev_support = self._evidence("es")
        ev_contra = self._evidence("ec")
        ev_other = self._evidence("eo")
        self._link(item, ev_support, "SUPPORTS", "l1")
        self._link(item, ev_contra, "CONTRADICTS", "l2")   # also a Marker B finding
        self._link(other, ev_other, "SUPPORTS", "l3")

        rule = RecordingRule("ev", [self._finding(
            item_ids=(item["item_id"], other["item_id"]),
            evidence_ids=(ev_other["evidence_id"],))])  # cites evidence of 'other' item

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        rule_finding = next(f for f in report.findings if f.detection_basis == "EXTERNAL_RULE")
        self.assertEqual(rule_finding.evidence_ids, (ev_other["evidence_id"],))
        # context = all evidence linked to either item
        self.assertEqual(
            set(rule_finding.context_evidence_ids),
            {ev_support["evidence_id"], ev_contra["evidence_id"], ev_other["evidence_id"]},
        )
        # marker B finding also present
        marker_b = next(f for f in report.findings if f.detection_basis == "CONTRADICTS_EVIDENCE_LINK")
        self.assertEqual(marker_b.evidence_ids, (ev_contra["evidence_id"],))

    # ---------- Isolation / deepcopy ----------

    def test_rule_mutation_does_not_affect_canonical_or_other_rules(self):
        a = self.rsm.add_item(
            idempotency_key="a-meta", task_id=self.task_id, item_type="FACT",
            content="A", metadata={"nested": {"deep": [1, 2, {"x": "y"}]}})
        b = self._item("b", "B")
        ev = self._evidence("e")
        self._link(a, ev, "SUPPORTS", "l1")

        def mutate(snapshot):
            target = next(i for i in snapshot.items if i["item_id"] == a["item_id"])
            target["metadata"]["nested"]["deep"].append("MUTATED")
            target["content"] = "HACKED"
            link = snapshot.item_evidence[0]
            link["relation"] = "CONTEXT"  # mutate link dict inside the copy

        r1 = RecordingRule("mutator", [], mutate=mutate)
        r2 = RecordingRule("observer", [])

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[r1, r2])

        # observer must see pristine data (sorted by item_id; find by id)
        seen = r2.seen_inputs[0]
        item_a = next(i for i in seen.items if i["item_id"] == a["item_id"])
        self.assertNotEqual(item_a["content"], "HACKED")
        self.assertNotIn("MUTATED", str(item_a["metadata"]))
        self.assertEqual(seen.item_evidence[0]["relation"], "SUPPORTS")
        # canonical validation still against original: finding referencing item a is valid
        rule3 = RecordingRule("checker", [self._finding(item_ids=(a["item_id"], b["item_id"]))])
        report2 = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[r1, rule3])
        self.assertEqual(len(report2.findings), 1)

    def test_rule_input_whitelist_excludes_audit_fields(self):
        a = self._item("a", "A")
        ev = self._evidence("e")
        self._link(a, ev, "SUPPORTS", "l1")
        self._rel(a, self._item("b", "B"), "DEPENDS_ON", "rel")
        rule = RecordingRule("whitelist", [])

        self.rsm.analyze_conflicts(task_id=self.task_id, rules=[rule])

        seen = rule.seen_inputs[0]
        item = seen.items[0]
        self.assertEqual(set(item), {"item_id", "task_id", "item_type", "status", "content", "metadata"})
        ev_dict = seen.evidence[0]
        self.assertEqual(set(ev_dict), {"evidence_id", "task_id", "kind", "locator", "content", "provenance", "metadata"})
        link = seen.item_evidence[0]
        self.assertEqual(set(link), {"item_id", "item_task_id", "evidence_id", "evidence_task_id", "relation"})
        rel = seen.relationships[0]
        self.assertEqual(set(rel), {"relationship_id", "task_id", "source_item_id", "target_item_id", "relation_type", "status"})
        self.assertEqual(rel["status"], "ACTIVE")
        # task_id present, no last_event_seq anywhere in rule input
        self.assertEqual(seen.task_id, self.task_id)
        self.assertNotIn("last_event_seq", item)

    # ---------- Determinism ----------

    def test_deterministic_report_regardless_of_rule_order(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._rel(a, b, "CONTRADICTS", "rel-ab")
        r1 = RecordingRule("r1", [self._finding(item_ids=(a["item_id"],), explanation="one")])
        r2 = RecordingRule("r2", [self._finding(item_ids=(b["item_id"],), explanation="two")])

        report1 = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[r1, r2])
        report2 = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[r2, r1])

        self.assertEqual(report1, report2)

    def test_deterministic_report_regardless_of_entity_insertion_order(self):
        # M3: two logically identical states whose entities were inserted in
        # different order must produce identical canonical reports. IDs are
        # random per task, so findings are compared after mapping every ID to
        # its content-based label; all other fields are compared verbatim.
        def build(reversed_order: bool):
            store = SQLiteStore(":memory:")
            rsm = ReasoningStateManager(store, FixedClock())
            task = rsm.create_task(idempotency_key="det-task", title="Determinism")
            tid = task["task_id"]

            item_contents = ["C", "B", "A"] if reversed_order else ["A", "B", "C"]
            items = {
                c: rsm.add_item(idempotency_key=f"item-{c}", task_id=tid,
                                item_type="FACT", content=c)
                for c in item_contents
            }
            ev_contents = ["E2", "E1"] if reversed_order else ["E1", "E2"]
            evidence = {
                c: rsm.add_evidence(idempotency_key=f"ev-{c}", task_id=tid,
                                    kind="doc", content=c)
                for c in ev_contents
            }
            link_specs = [("A", "E1", "SUPPORTS"), ("A", "E2", "CONTRADICTS")]
            if reversed_order:
                link_specs = list(reversed(link_specs))
            for i, (ic, ec, relation) in enumerate(link_specs):
                rsm.link_evidence(
                    idempotency_key=f"link-{i}", item_id=items[ic]["item_id"],
                    evidence_id=evidence[ec]["evidence_id"], relation=relation)

            def add_rel(key, s_content, t_content, rel_type):
                src, tgt = items[s_content]["item_id"], items[t_content]["item_id"]
                if rel_type in ("RELATES_TO", "CONTRADICTS") and src > tgt:
                    src, tgt = tgt, src
                return rsm.create_relationship(
                    idempotency_key=key, source_item_id=src, target_item_id=tgt,
                    relation_type=rel_type, reason="test", actor="tester")

            rel_specs = [("A", "B", "CONTRADICTS"), ("B", "C", "DEPENDS_ON")]
            if reversed_order:
                rel_specs = list(reversed(rel_specs))
            rels = [add_rel(f"rel-{i}", *spec) for i, spec in enumerate(rel_specs)]

            report = rsm.analyze_conflicts(
                task_id=tid, rules=[ContentItemsRule(["A", "C"])])
            return store, items, evidence, rels, report

        def normalized(report, items, evidence, rels):
            item_label = {v["item_id"]: f"item:{k}" for k, v in items.items()}
            ev_label = {v["evidence_id"]: f"ev:{k}" for k, v in evidence.items()}
            content_of = {v["item_id"]: k for k, v in items.items()}
            rel_label = {}
            for rel in rels:
                c1 = content_of[rel["source_item_id"]]
                c2 = content_of[rel["target_item_id"]]
                rt = rel["relation_type"]
                if rt in ("RELATES_TO", "CONTRADICTS"):
                    # symmetric endpoints are stored in raw-ID order, which is
                    # renaming-dependent; the label must be direction-free
                    pair = "-".join(sorted((c1, c2)))
                    rel_label[rel["relationship_id"]] = f"rel:{pair}:{rt}"
                else:
                    rel_label[rel["relationship_id"]] = f"rel:{c1}->{c2}:{rt}"
            labels = {**item_label, **ev_label, **rel_label}

            def mapped(ids, table):
                # canonical sort order is defined on the raw IDs, which differ
                # across tasks; equivalence is therefore checked on the mapped
                # label SETS (sorted), not on position
                return tuple(sorted(table[i] for i in ids))

            findings = []
            for f in report.findings:
                explanation = f.explanation
                for raw, label in labels.items():
                    explanation = explanation.replace(raw, label)
                # template skeleton: explanation with all ID labels removed —
                # verifies the fixed marker/rule template independent of the
                # (renaming-dependent) order of IDs inside the text
                skeleton = explanation
                for label in labels.values():
                    skeleton = skeleton.replace(label, "")
                found_labels = frozenset(
                    label for label in labels.values() if label in explanation)
                findings.append((
                    f.conflict_kind, f.detection_basis,
                    mapped(f.item_ids, item_label),
                    mapped(f.relationship_ids, rel_label),
                    mapped(f.evidence_ids, ev_label),
                    mapped(f.context_evidence_ids, ev_label),
                    f.rule_id, f.rule_version, skeleton, found_labels))
            return (report.snapshot_source, report.snapshot_sequence,
                    tuple(findings))

        store1, items1, ev1, rels1, report1 = build(False)
        store2, items2, ev2, rels2, report2 = build(True)
        try:
            # sanity: different tasks, but the analysis is not vacuous
            self.assertNotEqual(report1.task_id, report2.task_id)
            self.assertEqual(len(report1.findings), 3)
            self.assertEqual(report1.snapshot_sequence, report2.snapshot_sequence)
            self.assertEqual(
                normalized(report1, items1, ev1, rels1),
                normalized(report2, items2, ev2, rels2))
        finally:
            store1.close()
            store2.close()

    def test_marker_explanation_sorted_ids(self):
        a = self._item("zz-item", "A")
        b = self._item("aa-item", "B")
        rel = self._rel(a, b, "CONTRADICTS", "rel")

        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=())
        f = report.findings[0]
        # explanation must contain item ids in sorted order
        lo, hi = sorted((a["item_id"], b["item_id"]))
        self.assertIn(f"items {lo}, {hi}", f.explanation)

    # ---------- Read-only ----------

    def test_analysis_is_read_only(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        ev = self._evidence("e")
        self._rel(a, b, "CONTRADICTS", "rel")
        self._link(a, ev, "CONTRADICTS", "link")
        events_before = self.store.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        idem_before = self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records").fetchone()[0]

        self.rsm.analyze_conflicts(task_id=self.task_id, rules=[RecordingRule("r", [self._finding(item_ids=(a["item_id"],))])])
        ctx = self._context()
        self.rsm.analyze_historical_conflicts(context=ctx, rules=[])
        self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])
        self.rsm.analyze_historical_conflicts(context=ctx, rules=[])

        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0], events_before)
        self.assertEqual(self.store.connection.execute("SELECT COUNT(*) FROM idempotency_records").fetchone()[0], idem_before)
        self.assertTrue(self.rsm.verify_replay(self.task_id).consistent)

    def test_current_analysis_uses_one_consistent_snapshot(self):
        # M2: a parallel commit during analyze_conflicts must not produce a
        # mixed state; the report reflects exactly the read snapshot.
        with tempfile.TemporaryDirectory() as directory:
            path = f"{directory}/conflict-snapshot.sqlite"
            writer_store = SQLiteStore(path)
            writer = ReasoningStateManager(writer_store, FixedClock())
            task = writer.create_task(idempotency_key="snap-task", title="Snapshot")
            a = writer.add_item(
                idempotency_key="snap-a", task_id=task["task_id"],
                item_type="FACT", content="A")
            b = writer.add_item(
                idempotency_key="snap-b", task_id=task["task_id"],
                item_type="FACT", content="B")
            seq_before = writer.get_snapshot(task["task_id"]).task["last_event_seq"]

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
                    src, tgt = sorted((a["item_id"], b["item_id"]))
                    ReasoningStateManager(change_store, FixedClock()).create_relationship(
                        idempotency_key="snap-rel",
                        source_item_id=src,
                        target_item_id=tgt,
                        relation_type="CONTRADICTS",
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

            reader_store.connection = AfterTaskSelectConnection(
                reader_store.connection, after_snapshot)
            report = reader.analyze_conflicts(task_id=task["task_id"], rules=[])
            thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])

            # the read snapshot predates the commit: no marker, old sequence
            self.assertEqual(report.findings, ())
            self.assertEqual(report.snapshot_sequence, seq_before)

            # after the commit the same analysis sees the new marker
            report_after = reader.analyze_conflicts(task_id=task["task_id"], rules=[])
            self.assertEqual(len(report_after.findings), 1)
            self.assertEqual(
                report_after.findings[0].detection_basis, "CONTRADICTS_RELATIONSHIP")
            self.assertGreater(report_after.snapshot_sequence, seq_before)

            reader_store.close()
            writer_store.close()

    # ---------- Historical ----------

    def _historical_fixture(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        ev = self._evidence("e")
        self._link(a, ev, "CONTRADICTS", "link")
        self._rel(a, b, "CONTRADICTS", "rel")
        ctx = self._context()
        return ctx, a, b, ev

    def test_historical_analysis_matches_current(self):
        ctx, a, b, ev = self._historical_fixture()
        rule = RecordingRule("hr", [self._finding(item_ids=(a["item_id"], b["item_id"]))])

        current = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[RecordingRule("hr", [self._finding(item_ids=(a["item_id"], b["item_id"]))])])
        hist = self.rsm.analyze_historical_conflicts(context=ctx, rules=[rule])

        self.assertEqual(hist.snapshot_source, "event_log")
        self.assertEqual(hist.snapshot_sequence, ctx.as_of_sequence)
        self.assertEqual(len(hist.findings), len(current.findings))
        # findings identical except nothing provenance-wise differs per-finding
        self.assertEqual(
            [(f.conflict_kind, f.detection_basis, f.item_ids, f.relationship_ids, f.evidence_ids, f.context_evidence_ids, f.rule_id, f.explanation) for f in hist.findings],
            [(f.conflict_kind, f.detection_basis, f.item_ids, f.relationship_ids, f.evidence_ids, f.context_evidence_ids, f.rule_id, f.explanation) for f in current.findings],
        )

    def test_historical_uses_only_context_no_db_fallback(self):
        ctx, a, b, ev = self._historical_fixture()
        # mutate DB after context creation: revoke rel, add item
        rels = self.rsm.list_relationships(task_id=self.task_id)
        rel = next(r for r in rels if r["relation_type"] == "CONTRADICTS")
        self.rsm.revoke_relationship(
            idempotency_key="rev", relationship_id=rel["relationship_id"],
            expected_version=1, reason="later", actor="tester")
        self._item("new", "NEW")

        hist = self.rsm.analyze_historical_conflicts(context=ctx, rules=[])
        # historical still sees the ACTIVE CONTRADICTS rel and CONTRADICTS link
        bases = {f.detection_basis for f in hist.findings}
        self.assertEqual(bases, {"CONTRADICTS_RELATIONSHIP", "CONTRADICTS_EVIDENCE_LINK"})

        current = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])
        self.assertEqual({f.detection_basis for f in current.findings}, {"CONTRADICTS_EVIDENCE_LINK"})

    def test_historical_context_parameter_validation(self):
        for bad in (None, 42, "x", object()):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    self.rsm.analyze_historical_conflicts(context=bad, rules=[])

    def test_historical_cursor_invariants(self):
        ctx, a, b, ev = self._historical_fixture()
        cases = [
            replace(ctx, as_of_sequence="x"),
            replace(ctx, as_of_sequence=0),
            replace(ctx, as_of_sequence=ctx.as_of_sequence + 1),  # != snapshot.last_event_seq
            replace(ctx, current_watermark=ctx.as_of_sequence - 1),
            replace(ctx, current_watermark="x"),
            replace(ctx, task=replace(ctx.task, data={**ctx.task.data, "last_event_seq": ctx.as_of_sequence + 5})),
            replace(ctx, task=replace(ctx.task, data={k: v for k, v in ctx.task.data.items() if k != "last_event_seq"})),
            replace(ctx, snapshot=replace(ctx.snapshot, last_event_seq=ctx.as_of_sequence + 1)),
        ]
        for i, tampered in enumerate(cases):
            with self.subTest(case=i):
                with self.assertRaises(IntegrityViolation):
                    self.rsm.analyze_historical_conflicts(context=tampered, rules=[])

    def test_historical_missing_attributes_controlled_integrity_violation(self):
        ctx, a, b, ev = self._historical_fixture()
        wrong_task = replace(ctx, task=SimpleNamespace(data={"task_id": ctx.task.data["task_id"]}))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_conflicts(context=wrong_task, rules=[])

        wrong_inner = SimpleNamespace(
            items=(), evidence=(), item_evidence=(), relationships=(),
            last_event_seq=ctx.as_of_sequence)
        # context stays a HistoricalContextObject; only the inner snapshot is
        # structurally wrong -> IntegrityViolation, not ValidationError
        wrong_snapshot = replace(ctx, snapshot=wrong_inner)
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_conflicts(context=wrong_snapshot, rules=[])

    def test_historical_damaged_data_fields_controlled_integrity_violation(self):
        # BLOCKER-1 regression: damaged .data payloads must produce
        # IntegrityViolation, never raw KeyError/TypeError from the public API.
        ctx, a, b, ev = self._historical_fixture()

        def damaged(field, key):
            entries = list(getattr(ctx.snapshot, field))
            entries[0] = replace(
                entries[0],
                data={k: v for k, v in entries[0].data.items() if k != key})
            return tuple(entries)

        for field, key in (
            ("items", "item_id"),
            ("relationships", "relationship_id"),
            ("item_evidence", "relation"),
            ("evidence", "evidence_id"),
        ):
            with self.subTest(field=field):
                tampered = replace(
                    ctx,
                    snapshot=replace(
                        ctx.snapshot, **{field: damaged(field, key)}))
                with self.assertRaises(IntegrityViolation):
                    self.rsm.analyze_historical_conflicts(context=tampered, rules=[])

        # a non-string sort key would previously raise TypeError while sorting
        items = list(ctx.snapshot.items)
        items[0] = replace(items[0], data={**items[0].data, "item_id": 123})
        tampered = replace(ctx, snapshot=replace(ctx.snapshot, items=tuple(items)))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_historical_conflicts(context=tampered, rules=[])

    # ---------- Snapshot integrity ----------

    def _corrupt_current_projection(self, sql, params):
        self.store.connection.execute("PRAGMA foreign_keys = OFF")
        self.store.connection.execute(sql, params)
        self.store.connection.execute("PRAGMA foreign_keys = ON")

    def test_corrupted_projection_raises_integrity_violation(self):
        a = self._item("a", "A")
        # empty updated_at stays visible in the snapshot but violates the contract
        self._corrupt_current_projection(
            "UPDATE items SET updated_at = '' WHERE item_id = ?", (a["item_id"],))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])

    def test_corrupted_relationship_raises_integrity_violation(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._rel(a, b, "CONTRADICTS", "rel")
        # ghost endpoint -> endpoint-existence check fails
        self._corrupt_current_projection(
            "UPDATE relationships SET target_item_id = 'ghost-item' WHERE task_id = ?", (self.task_id,))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])

    def test_corrupted_link_raises_integrity_violation(self):
        a = self._item("a", "A")
        ev = self._evidence("e")
        self._link(a, ev, "CONTRADICTS", "link")
        # ghost evidence endpoint -> endpoint-existence check fails
        self._corrupt_current_projection(
            "UPDATE item_evidence SET evidence_id = 'ghost-ev' WHERE item_id = ?", (a["item_id"],))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])

    def test_corrupted_link_field_raises_integrity_violation(self):
        a = self._item("a", "A")
        ev = self._evidence("e")
        self._link(a, ev, "CONTRADICTS", "link")
        # created_by must be NULL or a non-empty string; a blob violates the contract
        self._corrupt_current_projection(
            "UPDATE item_evidence SET created_by = x'00' WHERE item_id = ?", (a["item_id"],))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])

    def test_corrupted_evidence_raises_integrity_violation(self):
        a = self._item("a", "A")
        ev = self._evidence("e")
        self._link(a, ev, "CONTRADICTS", "link")
        self._corrupt_current_projection(
            "UPDATE evidence SET task_id = 'foreign-task' WHERE evidence_id = ?", (ev["evidence_id"],))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])

    def test_json_compatibility_violations(self):
        ctx, a, b, ev = self._historical_fixture()

        def with_item_metadata(metadata):
            def transform(data):
                return {**data, "metadata": metadata}
            items = tuple(
                replace(entry, data=transform(entry.data))
                if entry.data.get("item_id") == a["item_id"] else entry
                for entry in ctx.snapshot.items)
            return replace(ctx, snapshot=replace(ctx.snapshot, items=items))

        bad_cases = [
            {"x": float("nan")},
            {"x": float("inf")},
            {"x": float("-inf")},
            {1: "non-str key"},
            {"fn": lambda: None},
            {"cls": StrSub("subclass-str")},
        ]
        # cycle cases need object identity -> build manually
        cyc_list = []
        cyc_list.append(cyc_list)
        bad_cases.append({"cycle": cyc_list})
        cyc_dict = {}
        cyc_dict["self"] = cyc_dict
        bad_cases.append({"cycle": cyc_dict})

        for i, metadata in enumerate(bad_cases):
            with self.subTest(case=i):
                tampered = with_item_metadata(metadata)
                with self.assertRaises(IntegrityViolation):
                    self.rsm.analyze_historical_conflicts(context=tampered, rules=[])

    def test_shared_non_cyclic_reference_allowed(self):
        ctx, a, b, ev = self._historical_fixture()
        shared = [1, 2, 3]
        metadata = {"p": shared, "q": shared}

        items = tuple(
            replace(entry, data={**entry.data, "metadata": metadata})
            if entry.data.get("item_id") == a["item_id"] else entry
            for entry in ctx.snapshot.items)
        tampered = replace(ctx, snapshot=replace(ctx.snapshot, items=items))

        report = self.rsm.analyze_historical_conflicts(context=tampered, rules=[])
        self.assertEqual(len(report.findings), 2)  # marker A + marker B still work

    def test_nested_metadata_json_violation_in_current_projection(self):
        a = self._item("a", "A")
        self._corrupt_current_projection(
            "UPDATE items SET metadata_json = ? WHERE item_id = ?",
            ('{"x": NaN}', a["item_id"]))
        with self.assertRaises(IntegrityViolation):
            self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])

    # ---------- False positives / empty ----------

    def test_empty_task_empty_findings(self):
        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])
        self.assertEqual(report.findings, ())
        self.assertEqual(report.snapshot_source, "projection")

    def test_only_supports_context_links_empty_findings(self):
        a = self._item("a", "A")
        ev = self._evidence("e")
        self._link(a, ev, "SUPPORTS", "l1")
        self._link(a, ev, "CONTEXT", "l2")
        report = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])
        self.assertEqual(report.findings, ())

    # ---------- Provenance ----------

    def test_report_provenance_fields(self):
        ctx, a, b, ev = self._historical_fixture()
        current = self.rsm.analyze_conflicts(task_id=self.task_id, rules=[])
        hist = self.rsm.analyze_historical_conflicts(context=ctx, rules=[])
        self.assertEqual(current.snapshot_source, "projection")
        self.assertEqual(hist.snapshot_source, "event_log")
        self.assertEqual(hist.snapshot_sequence, ctx.as_of_sequence)
        self.assertEqual(current.snapshot_sequence, ctx.snapshot.last_event_seq)


if __name__ == "__main__":
    unittest.main()
