"""Phase 7.5-T2 — Hypothetical Conflict Recalculation
(Master Rev 1.25 §11.8, T2-Draft Rev 1.7).

Testmatrix gemäß T2-Draft §15: Eingabesemantik, Analyse,
Identität, Fehler, Read-only, Regression.
"""

from __future__ import annotations

import copy
import dataclasses
import unittest
from datetime import datetime, timezone
from unittest import mock

from rsm import ReasoningStateManager, SQLiteStore
from rsm.canonical import canonical_json, request_hash
from rsm.errors import (
    IntegrityViolation,
    RuleEvaluationError,
    SimulationError,
    ValidationError,
)
from rsm.models import (
    ConflictAnalysisInput,
    HypotheticalAnalysisReport,
    RuleFinding,
    SimulatedChange,
    SimulationReport,
    Snapshot,
)
from rsm.simulation import simulate_changes, simulate_proposals


class FixedClock:
    def now(self) -> datetime:
        return datetime(2026, 12, 19, tzinfo=timezone.utc)


def _change(
    item_id: str,
    *,
    sequence: int = 1,
    target_status: str = "UNDER_REVIEW",
    reason: str = "review needed",
    evidence_refs: tuple = (),
) -> SimulatedChange:
    return SimulatedChange(
        sequence=sequence,
        operation="TRANSITION_ITEM",
        item_id=item_id,
        target_status=target_status,
        reason=reason,
        evidence_refs=evidence_refs,
    )


class RecordingRule:
    """Regel mit festem Ergebnis; zeichnet und Aufrufe auf."""

    def __init__(self, rule_id: str, findings=(), version: int = 1, mutate=None):
        self.rule_id = rule_id
        self.rule_version = version
        self._findings = tuple(findings)
        self._mutate = mutate
        self.seen_inputs: list[ConflictAnalysisInput] = []
        self.evaluate_calls = 0

    def evaluate(self, snapshot: ConflictAnalysisInput):
        self.evaluate_calls += 1
        self.seen_inputs.append(snapshot)
        if self._mutate is not None:
            self._mutate(snapshot)
        return iter(self._findings)


class ExplodingRule:
    rule_id = "boom"
    rule_version = 1

    def evaluate(self, snapshot):
        raise RuntimeError("rule exploded")


class StatusFindingRule:
    """Findet genau dann, wenn ein Item den Status UNDER_REVIEW hat."""

    rule_id = "status-rule"
    rule_version = 1

    def evaluate(self, snapshot: ConflictAnalysisInput):
        hits = [
            i["item_id"] for i in snapshot.items if i["status"] == "UNDER_REVIEW"
        ]
        if hits:
            return iter([
                RuleFinding(
                    conflict_kind="POTENTIAL_INCOMPATIBILITY",
                    item_ids=tuple(hits),
                    explanation="under review items",
                )
            ])
        return iter(())


class Phase75Tests(unittest.TestCase):
    def setUp(self):
        self.store = SQLiteStore(":memory:")
        self.rsm = ReasoningStateManager(self.store, FixedClock())
        self.task = self.rsm.create_task(idempotency_key="task", title="T2")
        self.task_id = self.task["task_id"]
        self.snapshot = self.rsm.get_snapshot(self.task_id)

    def tearDown(self):
        self.store.close()

    # -- helpers ---------------------------------------------------------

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

    def _link(self, item, evidence, relation, key):
        return self.rsm.link_evidence(
            idempotency_key=key,
            item_id=item["item_id"],
            evidence_id=evidence["evidence_id"],
            relation=relation,
        )

    def _rel(self, a, b, relation_type, key):
        return self.rsm.create_relationship(
            idempotency_key=key,
            source_item_id=a["item_id"],
            target_item_id=b["item_id"],
            relation_type=relation_type,
            reason="test",
            actor="tester",
        )

    def _refresh(self) -> Snapshot:
        self.snapshot = self.rsm.get_snapshot(self.task_id)
        return self.snapshot

    def _sim(self, changes=(), snapshot=None, policies=(), conflict_rules=None):
        kwargs = {}
        if conflict_rules is not None:
            kwargs["conflict_rules"] = conflict_rules
        return simulate_changes(
            snapshot=snapshot if snapshot is not None else self.snapshot,
            changes=changes,
            policies=policies,
            **kwargs,
        )

    def _captured_hashes(self, fn):
        """Führt fn() aus und liefert (result, [hash_docs])."""
        docs = []
        real = request_hash

        def spy(value):
            docs.append(value)
            return real(value)

        with mock.patch("rsm.simulation.request_hash", side_effect=spy):
            result = fn()
        return result, docs

    @staticmethod
    def _doc_by_domain(docs, domain):
        return [d for d in docs if d.get("domain") == domain]

    # ================================================================
    # Slice A — Modell und API
    # ================================================================

    def test_hypothetical_analysis_report_frozen(self):
        report = HypotheticalAnalysisReport(
            analysis_kind="conflict_detection",
            conflict_report=None,  # type: ignore[arg-type]
            hypothetical=True,
            analysis_id="hypothetical_analysis:x",
        )
        with self.assertRaises(dataclasses.FrozenInstanceError):
            report.analysis_id = "other"
        self.assertEqual(report.analysis_kind, "conflict_detection")
        self.assertIs(report.hypothetical, True)

    def test_simulation_report_default_none(self):
        report = SimulationReport(
            simulation_id="s",
            task_id="t",
            snapshot_source="projection",
            snapshot_sequence=1,
            simulation_checks_version=1,
            results=(),
            post_evaluation=None,
            limitations=(),
        )
        self.assertIsNone(report.hypothetical_analysis)

    def test_facade_signatures_keyword_only(self):
        import inspect

        for fn in (simulate_changes, simulate_proposals):
            params = inspect.signature(fn).parameters
            self.assertIn("conflict_rules", params)
            p = params["conflict_rules"]
            self.assertEqual(p.default, None)
            self.assertEqual(p.kind, inspect.Parameter.KEYWORD_ONLY)
            self.assertEqual(
                list(params)[-1], "conflict_rules",
                "conflict_rules muss letzter Parameter sein",
            )

    # ================================================================
    # Slice B — Eingabesemantik (T2-E)
    # ================================================================

    def test_e01_none_deactivates(self):
        item = self._item("i1")
        self._refresh()
        explicit = self._sim(
            [_change(item["item_id"])], conflict_rules=None
        )
        implicit = simulate_changes(
            snapshot=self.snapshot,
            changes=[_change(item["item_id"])],
        )
        self.assertIsNone(explicit.hypothetical_analysis)
        self.assertEqual(explicit.simulation_id, implicit.simulation_id)
        self.assertIn(
            "downstream analyses not recomputed", explicit.limitations
        )
        self.assertNotIn(
            "hypothetical conflict analysis recomputed", explicit.limitations
        )

    def test_e02_empty_tuple_activates_marker_capable(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [_change(item["item_id"])], conflict_rules=()
        )
        wrapper = report.hypothetical_analysis
        self.assertIsInstance(wrapper, HypotheticalAnalysisReport)
        self.assertEqual(wrapper.analysis_kind, "conflict_detection")
        self.assertIs(wrapper.hypothetical, True)
        self.assertTrue(wrapper.analysis_id.startswith("hypothetical_analysis:"))
        self.assertEqual(wrapper.conflict_report.findings, ())
        self.assertIn(
            "hypothetical conflict analysis recomputed", report.limitations
        )
        self.assertNotIn(
            "downstream analyses not recomputed", report.limitations
        )
        self.assertNotEqual(
            report.simulation_id,
            self._sim([_change(item["item_id"])]).simulation_id,
        )

    def test_e03_rules_produce_findings(self):
        item = self._item("i1")
        self._refresh()
        rule = RecordingRule(
            "r1",
            [
                RuleFinding(
                    conflict_kind="POTENTIAL_INCOMPATIBILITY",
                    item_ids=(item["item_id"],),
                    explanation="rule finding",
                )
            ],
        )
        report = self._sim(
            [_change(item["item_id"])], conflict_rules=(rule,)
        )
        findings = report.hypothetical_analysis.conflict_report.findings
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.conflict_kind, "POTENTIAL_INCOMPATIBILITY")
        self.assertEqual(f.detection_basis, "EXTERNAL_RULE")
        self.assertEqual(f.rule_id, "r1")
        self.assertEqual(f.rule_version, 1)

    def test_e04_non_iterable_rules_rejected(self):
        self._item("i1")
        self._refresh()
        for bad in (42, object(), "x"):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                self._sim([], conflict_rules=bad)

    def test_e05_invalid_rule_rejected(self):
        self._item("i1")
        self._refresh()

        class NoEval:
            rule_id = "noeval"
            rule_version = 1

        class BadVersion:
            rule_id = "bv"
            rule_version = 0

            def evaluate(self, snapshot):
                return iter(())

        class DupA:
            rule_id = "dup"
            rule_version = 1

            def evaluate(self, snapshot):
                return iter(())

        class DupB:
            rule_id = "dup"
            rule_version = 2

            def evaluate(self, snapshot):
                return iter(())

        for rules in (
            (NoEval(),),
            (BadVersion(),),
            (DupA(), DupB()),
        ):
            with self.assertRaises(ValidationError, msg=repr(rules)):
                self._sim([], conflict_rules=rules)

    def test_e07_generator_rules(self):
        item = self._item("i1")
        self._refresh()

        def gen():
            yield RecordingRule("g1")

        report = self._sim([_change(item["item_id"])], conflict_rules=gen())
        self.assertIsInstance(report.hypothetical_analysis, HypotheticalAnalysisReport)

    def test_e08_rule_order_irrelevant(self):
        item = self._item("i1")
        self._refresh()
        r1 = RecordingRule("a-rule")
        r2 = RecordingRule("b-rule")
        fwd = self._sim(
            [_change(item["item_id"])], conflict_rules=(r1, r2)
        )
        rev = self._sim(
            [_change(item["item_id"])], conflict_rules=(r2, r1)
        )
        self.assertEqual(
            fwd.hypothetical_analysis.analysis_id,
            rev.hypothetical_analysis.analysis_id,
        )

    def test_prepare_rules_error_precedes_snapshot_load(self):
        """T2-F-06: fehlerhafte Regeln + fehlerhafter Snapshot →
        Validierungsfehler aus prepare_rules (Phase A vor _load_snapshot)."""
        class Bad:
            rule_id = ""
            rule_version = 1

            def evaluate(self, snapshot):
                return iter(())

        with mock.patch(
            "rsm.simulation._load_snapshot",
            side_effect=IntegrityViolation("snapshot boom"),
        ) as load_mock:
            with self.assertRaises(ValidationError):
                simulate_changes(
                    snapshot=object(),  # type: ignore[arg-type]
                    changes=(),
                    conflict_rules=(Bad(),),
                )
            load_mock.assert_not_called()

    # ================================================================
    # Slice D — Analyse auf finalem Zustand (T2-A)
    # ================================================================

    def test_a01_empty_findings_wrapper_present(self):
        self._item("i1")
        self._refresh()
        report = self._sim([], conflict_rules=())
        self.assertIsInstance(report.hypothetical_analysis, HypotheticalAnalysisReport)
        self.assertEqual(
            report.hypothetical_analysis.conflict_report.findings, ()
        )

    def test_a02_marker_relationship_finding(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        rel = self._rel(a, b, "CONTRADICTS", "rel-ab")
        self._refresh()
        report = self._sim([], conflict_rules=())
        findings = report.hypothetical_analysis.conflict_report.findings
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.conflict_kind, "EXPLICIT_CONTRADICTION_MARKER")
        self.assertEqual(f.detection_basis, "CONTRADICTS_RELATIONSHIP")
        self.assertEqual(f.rule_id, None)
        self.assertEqual(f.relationship_ids, (rel["relationship_id"],))

    def test_a02b_marker_evidence_link_finding(self):
        item = self._item("i1")
        ev = self._evidence("ev1")
        self._link(item, ev, "CONTRADICTS", "link1")
        self._refresh()
        report = self._sim([], conflict_rules=())
        findings = report.hypothetical_analysis.conflict_report.findings
        self.assertEqual(len(findings), 1)
        f = findings[0]
        self.assertEqual(f.conflict_kind, "EXPLICIT_CONTRADICTION_MARKER")
        self.assertEqual(f.detection_basis, "CONTRADICTS_EVIDENCE_LINK")
        self.assertEqual(f.evidence_ids, (ev["evidence_id"],))

    def test_a03_rule_finding_fields(self):
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [_change(item["item_id"])],
            conflict_rules=(StatusFindingRule(),),
        )
        findings = report.hypothetical_analysis.conflict_report.findings
        rule_findings = [
            f for f in findings if f.detection_basis == "EXTERNAL_RULE"
        ]
        self.assertEqual(len(rule_findings), 1)
        self.assertEqual(rule_findings[0].rule_id, "status-rule")

    def test_a04_status_change_visible_to_rule(self):
        """Analyse läuft auf dem finalen Zustand: die Transition
        ACTIVE -> UNDER_REVIEW ist für die Regel sichtbar."""
        item = self._item("i1")
        self._refresh()
        report = self._sim(
            [_change(item["item_id"])], conflict_rules=(StatusFindingRule(),)
        )
        findings = report.hypothetical_analysis.conflict_report.findings
        self.assertTrue(
            any(f.detection_basis == "EXTERNAL_RULE" for f in findings)
        )

    def test_a05_non_advancing_change_same_findings(self):
        """T2-A-05: state_advanced=False → hypothetischer Zustand
        unverändert → identisches Konfliktergebnis."""
        item = self._item("i1")
        self._refresh()
        base = self._sim([], conflict_rules=(StatusFindingRule(),))
        # reason="" → PRECONDITION_VIOLATION → state_advanced=False
        non_adv = self._sim(
            [_change(item["item_id"], reason="")],
            conflict_rules=(StatusFindingRule(),),
        )
        self.assertFalse(non_adv.results[0].state_advanced)
        self.assertEqual(
            base.hypothetical_analysis.conflict_report.findings,
            non_adv.hypothetical_analysis.conflict_report.findings,
        )
        # Ergebnisse unterscheiden sich (result-Doc) → andere analysis_id
        self.assertNotEqual(
            base.hypothetical_analysis.analysis_id,
            non_adv.hypothetical_analysis.analysis_id,
        )

    def test_a05_analysis_runs_exactly_once(self):
        item = self._item("i1")
        self._refresh()
        rule = RecordingRule("once")
        self._sim(
            [_change(item["item_id"], sequence=1),
             _change(item["item_id"], sequence=2, target_status="CONFIRMED")],
            conflict_rules=(rule,),
        )
        self.assertEqual(rule.evaluate_calls, 1)

    def test_real_provenance_preserved(self):
        item = self._item("i1")
        self._refresh()
        seq = self.snapshot.task["last_event_seq"]
        report = self._sim([_change(item["item_id"])], conflict_rules=())
        cr = report.hypothetical_analysis.conflict_report
        self.assertEqual(cr.task_id, self.task_id)
        self.assertEqual(cr.snapshot_source, "projection")
        self.assertEqual(cr.snapshot_sequence, seq)
        self.assertEqual(report.snapshot_sequence, seq)

    # ================================================================
    # Slice E — Fingerprint und analysis_id (T2-I)
    # ================================================================

    def test_i01_deterministic_ids(self):
        item = self._item("i1")
        self._refresh()
        rules = (StatusFindingRule(),)
        r1 = self._sim([_change(item["item_id"])], conflict_rules=rules)
        r2 = self._sim([_change(item["item_id"])], conflict_rules=rules)
        self.assertEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )
        self.assertEqual(r1.simulation_id, r2.simulation_id)

    def test_i02_none_vs_empty_different_ids(self):
        item = self._item("i1")
        self._refresh()
        none_report = self._sim([_change(item["item_id"])])
        empty_report = self._sim([_change(item["item_id"])], conflict_rules=())
        self.assertNotEqual(none_report.simulation_id, empty_report.simulation_id)

    def test_i03_analysis_doc_axes(self):
        item = self._item("i1")
        self._refresh()

        def call():
            return simulate_changes(
                snapshot=self.snapshot,
                changes=[_change(item["item_id"])],
                conflict_rules=(StatusFindingRule(),),
            )

        report, docs = self._captured_hashes(call)
        analysis_docs = self._doc_by_domain(
            docs, "rsm.phase7.hypothetical_analysis.v1"
        )
        self.assertEqual(len(analysis_docs), 1)
        doc = analysis_docs[0]
        for key in (
            "domain", "analysis_kind", "task_id", "snapshot_source",
            "snapshot_sequence", "results_fingerprint",
            "conflict_rules_identity", "conflict_report",
        ):
            self.assertIn(key, doc)
        self.assertNotIn("simulation_id", doc)
        self.assertEqual(doc["analysis_kind"], "conflict_detection")
        self.assertEqual(doc["task_id"], self.task_id)
        self.assertEqual(
            doc["conflict_rules_identity"],
            [{"rule_id": "status-rule", "rule_version": 1}],
        )
        cr = doc["conflict_report"]
        self.assertEqual(cr["task_id"], self.task_id)
        self.assertEqual(cr["snapshot_source"], "projection")
        self.assertEqual(
            cr["snapshot_sequence"], self.snapshot.task["last_event_seq"]
        )
        self.assertTrue(cr["findings"])

    def test_i04_fingerprint_doc_full_state(self):
        item = self._item("i1")
        self._refresh()

        def call():
            return simulate_changes(
                snapshot=self.snapshot,
                changes=[_change(item["item_id"])],
                conflict_rules=(),
            )

        report, docs = self._captured_hashes(call)
        fp_docs = self._doc_by_domain(
            docs, "rsm.phase7.hypothetical_state.v1"
        )
        self.assertEqual(len(fp_docs), 1)
        doc = fp_docs[0]
        for key in (
            "domain", "task", "items", "relationships",
            "item_evidence", "evidence", "results",
        ):
            self.assertIn(key, doc)
        # alle fünf Komponenten + Ergebnisliste
        self.assertEqual(len(doc["items"]), 1)
        self.assertEqual(len(doc["results"]), 1)
        # task_id steckt in der task-Komponente (Rev 1.7 Abgrenzung)
        self.assertEqual(doc["task"]["task_id"], self.task_id)
        # status-Fortschreibung sichtbar (UNDER_REVIEW)
        self.assertEqual(doc["items"][0]["status"], "UNDER_REVIEW")
        self.assertEqual(doc["items"][0]["version"], 2)

    def test_i04_rule_version_changes_identity(self):
        """Gleiche rule_id, andere rule_version → andere analysis_id."""
        item = self._item("i1")
        self._refresh()
        r_v1 = self._sim(
            [_change(item["item_id"])],
            conflict_rules=(RecordingRule("rv", version=1),),
        )
        r_v2 = self._sim(
            [_change(item["item_id"])],
            conflict_rules=(RecordingRule("rv", version=2),),
        )
        self.assertNotEqual(
            r_v1.hypothetical_analysis.analysis_id,
            r_v2.hypothetical_analysis.analysis_id,
        )

    def test_i05_state_difference_changes_ids(self):
        """T2-I-11: identische Provenienz/Changes/Regeln, unterschiedlicher
        Item-Content (nicht in _result_doc) → gleiche Findings, andere IDs."""
        item = self._item("i1", content="alpha")
        self._refresh()
        snap_a = self.snapshot
        snap_b = dataclasses.replace(
            snap_a,
            items=tuple(
                dict(i, content="beta") if i["item_id"] == item["item_id"] else dict(i)
                for i in snap_a.items
            ),
        )
        rules = ()
        ra = simulate_changes(
            snapshot=snap_a,
            changes=[_change(item["item_id"])],
            conflict_rules=rules,
        )
        rb = simulate_changes(
            snapshot=snap_b,
            changes=[_change(item["item_id"])],
            conflict_rules=rules,
        )
        # identische Ergebnisse und Findings
        self.assertEqual(
            [r.sequence for r in ra.results],
            [r.sequence for r in rb.results],
        )
        self.assertEqual(
            ra.hypothetical_analysis.conflict_report.findings,
            rb.hypothetical_analysis.conflict_report.findings,
        )
        # unterschiedliche Zustände → unterschiedliche Fingerprints/IDs
        self.assertNotEqual(
            ra.hypothetical_analysis.analysis_id,
            rb.hypothetical_analysis.analysis_id,
        )
        self.assertNotEqual(ra.simulation_id, rb.simulation_id)

    def test_i08_input_permutation_invariant(self):
        """Permutierte Snapshot-Reihenfolgen → identische kanonische IDs."""
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        ev = self._evidence("ev1")
        self._link(a, ev, "SUPPORTS", "l1")
        self._rel(a, b, "RELATES_TO", "r1")
        self._refresh()
        snap = self.snapshot
        perm = dataclasses.replace(
            snap,
            items=tuple(reversed(snap.items)),
            evidence=tuple(reversed(snap.evidence)),
            item_evidence=tuple(reversed(snap.item_evidence)),
            relationships=tuple(reversed(snap.relationships)),
        )
        rules = (StatusFindingRule(),)
        r1 = simulate_changes(
            snapshot=snap, changes=[_change(a["item_id"])],
            conflict_rules=rules,
        )
        r2 = simulate_changes(
            snapshot=perm, changes=[_change(a["item_id"])],
            conflict_rules=rules,
        )
        self.assertEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )
        self.assertEqual(r1.simulation_id, r2.simulation_id)

    def _crafted_relationship(self, rel_id, src, dst, relation_type="RELATES_TO",
                              **over):
        rel = {
            "relationship_id": rel_id,
            "task_id": self.task_id,
            "source_item_id": src,
            "source_item_task_id": self.task_id,
            "target_item_id": dst,
            "target_item_task_id": self.task_id,
            "relation_type": relation_type,
            "status": "ACTIVE",
            "relationship_version": 1,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
            "created_by": "tester",
            "revoked_at": None,
            "revoked_reason": None,
        }
        rel.update(over)
        return rel

    def _snapshot_with_rels(self, rels):
        return dataclasses.replace(self.snapshot, relationships=tuple(rels))

    def _context_object(self, snapshot: Snapshot):
        """Baut ein ContextObject aus einem Snapshot (Wrapper-Reihenfolge
        frei wählbar)."""
        from rsm.models import (
            ContextEvidence,
            ContextHistory,
            ContextItem,
            ContextItemEvidence,
            ContextObject,
            ContextProvenance,
            ContextRelationship,
            ContextSnapshot,
            ContextTask,
        )

        prov = ContextProvenance(
            source="projection",
            task_id=self.task_id,
            event_seq=None,
        )
        return ContextObject(
            schema_version=1,
            task=ContextTask(data=dict(snapshot.task), provenance=prov),
            snapshot=ContextSnapshot(
                last_event_seq=snapshot.task["last_event_seq"],
                items=tuple(
                    ContextItem(data=dict(i), provenance=prov)
                    for i in snapshot.items
                ),
                evidence=tuple(
                    ContextEvidence(data=dict(e), provenance=prov)
                    for e in snapshot.evidence
                ),
                item_evidence=tuple(
                    ContextItemEvidence(data=dict(l), provenance=prov)
                    for l in snapshot.item_evidence
                ),
                relationships=tuple(
                    ContextRelationship(data=dict(r), provenance=prov)
                    for r in snapshot.relationships
                ),
            ),
            history=ContextHistory(
                included=False,
                complete=True,
                after_sequence=0,
                first_event_seq=None,
                last_event_seq=snapshot.task["last_event_seq"],
                events=(),
            ),
        )

    def _permuted_context_object(self, snapshot: Snapshot):
        """ContextObject mit permutierten Wrapper-Reihenfolgen."""
        ctx = self._context_object(snapshot)
        return dataclasses.replace(
            ctx,
            snapshot=dataclasses.replace(
                ctx.snapshot,
                items=tuple(reversed(ctx.snapshot.items)),
                evidence=tuple(reversed(ctx.snapshot.evidence)),
                item_evidence=tuple(
                    reversed(ctx.snapshot.item_evidence)
                ),
                relationships=tuple(
                    reversed(ctx.snapshot.relationships)
                ),
            ),
        )

    def test_i09_context_object_permutation_invariant(self):
        """T2-I-09: ContextObject-Pfad — permutierte Wrapper-Reihenfolge
        → identische kanonische Analysegrundlage und IDs."""
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._refresh()
        ctx = self._context_object(self.snapshot)
        ctx_perm = self._permuted_context_object(self.snapshot)
        rules = (StatusFindingRule(),)
        r1 = simulate_changes(
            snapshot=ctx, changes=[_change(a["item_id"])],
            conflict_rules=rules,
        )
        r2 = simulate_changes(
            snapshot=ctx_perm, changes=[_change(a["item_id"])],
            conflict_rules=rules,
        )
        self.assertEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )
        self.assertEqual(r1.simulation_id, r2.simulation_id)
        self.assertEqual(r1.snapshot_source, "projection")

    def test_i10_historical_context_permutation_invariant(self):
        """T2-I-10: HistoricalContextObject-Pfad — permutierte
        Wrapper-Reihenfolge → identische kanonische IDs."""
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._refresh()
        seq = self.snapshot.task["last_event_seq"]
        hist = self.rsm.reconstruct_historical_context(
            task_id=self.task_id, as_of_sequence=seq
        )
        hist_perm = dataclasses.replace(
            hist,
            snapshot=dataclasses.replace(
                hist.snapshot,
                items=tuple(reversed(hist.snapshot.items)),
                evidence=tuple(reversed(hist.snapshot.evidence)),
                item_evidence=tuple(
                    reversed(hist.snapshot.item_evidence)
                ),
                relationships=tuple(
                    reversed(hist.snapshot.relationships)
                ),
            ),
        )
        rules = (StatusFindingRule(),)
        r1 = simulate_changes(
            snapshot=hist, changes=[_change(a["item_id"])],
            conflict_rules=rules,
        )
        r2 = simulate_changes(
            snapshot=hist_perm, changes=[_change(a["item_id"])],
            conflict_rules=rules,
        )
        self.assertEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )
        self.assertEqual(r1.simulation_id, r2.simulation_id)
        self.assertEqual(r1.snapshot_source, "event_log")

    def test_i15_duplicate_relationship_id_tiebreaker(self):
        """Zwei Relationships mit gleicher relationship_id, unterschiedlichem
        Inhalt; permutierte Reihenfolge → identische kanonische IDs."""
        a = self._item("a", "A")
        b = self._item("b", "B")
        c = self._item("c", "C")
        self._refresh()
        ids = sorted([a["item_id"], b["item_id"]])
        rel1 = self._crafted_relationship(
            "dup-rel", ids[0], ids[1], created_by="alice"
        )
        pair_bc = tuple(sorted([b["item_id"], c["item_id"]]))
        rel2 = self._crafted_relationship(
            "dup-rel", pair_bc[0], pair_bc[1], created_by="bob"
        )
        snap_fwd = self._snapshot_with_rels([rel1, rel2])
        snap_rev = self._snapshot_with_rels([rel2, rel1])
        r1 = simulate_changes(
            snapshot=snap_fwd, changes=[_change(a["item_id"])],
            conflict_rules=(),
        )
        r2 = simulate_changes(
            snapshot=snap_rev, changes=[_change(a["item_id"])],
            conflict_rules=(),
        )
        self.assertEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )
        self.assertEqual(r1.simulation_id, r2.simulation_id)

    def test_i16_relationship_field_change_changes_ids(self):
        a = self._item("a", "A")
        b = self._item("b", "B")
        self._refresh()
        ids = sorted([a["item_id"], b["item_id"]])
        rel_base = self._crafted_relationship("rel-x", ids[0], ids[1])
        rel_mod = self._crafted_relationship(
            "rel-x", ids[0], ids[1], created_by="changed"
        )
        r1 = simulate_changes(
            snapshot=self._snapshot_with_rels([rel_base]),
            changes=[_change(a["item_id"])],
            conflict_rules=(),
        )
        r2 = simulate_changes(
            snapshot=self._snapshot_with_rels([rel_mod]),
            changes=[_change(a["item_id"])],
            conflict_rules=(),
        )
        self.assertNotEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )

    def test_i13_component_differences(self):
        """Abweichung in jeweils einer Komponente → andere analysis_id."""
        a = self._item("a", "A")
        b = self._item("b", "B")
        ev = self._evidence("ev1")
        link = self._link(a, ev, "SUPPORTS", "l1")
        rel = self._rel(a, b, "RELATES_TO", "r1")
        self._refresh()
        snap = self.snapshot
        base = simulate_changes(
            snapshot=snap, changes=[_change(a["item_id"])],
            conflict_rules=(),
        )
        base_id = base.hypothetical_analysis.analysis_id

        variants = {
            "task": dataclasses.replace(
                snap, task=dict(snap.task, title="other")
            ),
            "item": dataclasses.replace(
                snap,
                items=tuple(
                    dict(i, content="changed") if i["item_id"] == a["item_id"] else dict(i)
                    for i in snap.items
                ),
            ),
            "evidence": dataclasses.replace(
                snap,
                evidence=tuple(
                    dict(e, content="changed") if e["evidence_id"] == ev["evidence_id"] else dict(e)
                    for e in snap.evidence
                ),
            ),
            "item_evidence": dataclasses.replace(
                snap,
                item_evidence=tuple(
                    dict(l, created_by="other")
                    if (l["item_id"], l["evidence_id"], l["relation"])
                    == (link["item_id"], link["evidence_id"], link["relation"])
                    else dict(l)
                    for l in snap.item_evidence
                ),
            ),
            "relationships": dataclasses.replace(
                snap,
                relationships=tuple(
                    dict(r, created_by="other") if r["relationship_id"] == rel["relationship_id"] else dict(r)
                    for r in snap.relationships
                ),
            ),
        }
        for name, variant in variants.items():
            with self.subTest(component=name):
                rep = simulate_changes(
                    snapshot=variant, changes=[_change(a["item_id"])],
                    conflict_rules=(),
                )
                self.assertNotEqual(
                    rep.hypothetical_analysis.analysis_id, base_id
                )

    def test_i12_nondeterministic_rule(self):
        """Identische deklarierte Identität, rotierende Findings →
        unterschiedliche analysis_id genau bei abweichendem Report."""
        item = self._item("i1")
        self._refresh()
        state = {"n": 0}

        class Rotating:
            rule_id = "rot"
            rule_version = 1

            def evaluate(self, snapshot):
                state["n"] += 1
                return iter([
                    RuleFinding(
                        conflict_kind="POTENTIAL_INCOMPATIBILITY",
                        item_ids=(item["item_id"],),
                        explanation=f"run-{state['n']}",
                    )
                ])

        r1 = self._sim([_change(item["item_id"])], conflict_rules=(Rotating(),))
        r2 = self._sim([_change(item["item_id"])], conflict_rules=(Rotating(),))
        self.assertNotEqual(
            r1.hypothetical_analysis.analysis_id,
            r2.hypothetical_analysis.analysis_id,
        )

    # ================================================================
    # Slice F — simulation_id v1/v2 (T2-I-02/03, T2-G)
    # ================================================================

    def test_f_v1_doc_unchanged(self):
        item = self._item("i1")
        self._refresh()

        def call():
            return simulate_changes(
                snapshot=self.snapshot, changes=[_change(item["item_id"])]
            )

        report, docs = self._captured_hashes(call)
        v1 = self._doc_by_domain(docs, "rsm.phase7.simulation_id.v1")
        self.assertEqual(len(v1), 1)
        self.assertEqual(
            set(v1[0]),
            {
                "domain", "task_id", "snapshot_source", "snapshot_sequence",
                "simulation_checks_version", "results",
                "post_evaluation_report_id", "limitations",
            },
        )
        self.assertNotIn("hypothetical_analysis_id", v1[0])
        self.assertTrue(report.simulation_id.startswith("simulation:"))

    def test_f_v2_doc_contains_analysis_id(self):
        item = self._item("i1")
        self._refresh()

        def call():
            return simulate_changes(
                snapshot=self.snapshot,
                changes=[_change(item["item_id"])],
                conflict_rules=(),
            )

        report, docs = self._captured_hashes(call)
        v2 = self._doc_by_domain(docs, "rsm.phase7.simulation_id.v2")
        self.assertEqual(len(v2), 1)
        self.assertEqual(
            v2[0]["hypothetical_analysis_id"],
            report.hypothetical_analysis.analysis_id,
        )
        self.assertIn(
            "hypothetical conflict analysis recomputed", v2[0]["limitations"]
        )
        self.assertNotIn(
            "downstream analyses not recomputed", v2[0]["limitations"]
        )

    def test_f_v2_changes_with_analysis(self):
        item = self._item("i1")
        self._refresh()
        r_empty = self._sim([_change(item["item_id"])], conflict_rules=())
        r_rule = self._sim(
            [_change(item["item_id"])], conflict_rules=(StatusFindingRule(),)
        )
        self.assertNotEqual(r_empty.simulation_id, r_rule.simulation_id)

    def test_v1_simulation_id_bit_identical_to_legacy(self):
        """AUD-01: simulation_id bei conflict_rules=None bit-identisch zum
        Phase-7.4-v1-Vertrag (Master D42). Die Legacy-Referenz wird im Test
        unabhängig berechnet: v1-Dokument als Literal + eigenes SHA256 über
        canonical_json-Semantik — ohne Aufruf der Produktionsfunktion."""
        import hashlib
        import json

        item = self._item("i1")
        self._refresh()
        report = simulate_changes(
            snapshot=self.snapshot,
            changes=[_change(item["item_id"])],
        )
        result = report.results[0]
        # Erwartete Ergebnis-Semantik (Phase-7.3-Vertrag, Pinning)
        self.assertEqual(result.matrix_result, "MATRIX_VALID")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertTrue(result.state_advanced)
        self.assertEqual(
            report.limitations,
            (
                "downstream analyses not recomputed",
                "keine ausführbarkeits- oder freigabegarantie",
            ),
        )

        checks = sorted(
            {"version_freshness", "idempotency_collision",
             "concurrent_transaction"}
        )
        legacy_doc = {
            "domain": "rsm.phase7.simulation_id.v1",
            "task_id": self.task_id,
            "snapshot_source": "projection",
            "snapshot_sequence": self.snapshot.task["last_event_seq"],
            "simulation_checks_version": 1,
            "results": [
                {
                    "sequence": 1,
                    "operation": "TRANSITION_ITEM",
                    "item_id": item["item_id"],
                    "target_status": "UNDER_REVIEW",
                    "reason": "review needed",
                    "evidence_refs": [],
                    "matrix_result": "MATRIX_VALID",
                    "precondition_result": "PRECONDITIONS_MET",
                    "matrix_detail": "",
                    "precondition_detail": "",
                    "state_advanced": True,
                    "not_verified": [
                        {"check": c, "detail": ""} for c in checks
                    ],
                    "proposal": None,
                }
            ],
            "post_evaluation_report_id": None,
            "limitations": [
                "downstream analyses not recomputed",
                "keine ausführbarkeits- oder freigabegarantie",
            ],
        }
        payload = json.dumps(
            legacy_doc,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        legacy_id = (
            "simulation:"
            + hashlib.sha256(payload.encode("utf-8")).hexdigest()
        )
        self.assertEqual(report.simulation_id, legacy_id)
        self.assertEqual(report.snapshot_source, "projection")
        self.assertEqual(
            report.snapshot_sequence, self.snapshot.task["last_event_seq"]
        )

    # ================================================================
    # Slice G — Fehlervertrag und Read-only (T2-F, T2-R)
    # ================================================================

    def test_f01_validation_error_rules_and_changes(self):
        item = self._item("i1")
        self._refresh()

        class Bad:
            rule_id = ""
            rule_version = 1

            def evaluate(self, snapshot):
                return iter(())

        # ungültige changes-Sequenz + fehlerhafte Regel → ValidationError
        bad_change = SimulatedChange(
            sequence=5, operation="TRANSITION_ITEM",
            item_id=item["item_id"], target_status="UNDER_REVIEW",
            reason="r", evidence_refs=(),
        )
        with self.assertRaises(ValidationError):
            simulate_changes(
                snapshot=self.snapshot,
                changes=[bad_change],
                conflict_rules=(Bad(),),
            )

    def test_f02_rule_evaluation_error(self):
        item = self._item("i1")
        self._refresh()
        with self.assertRaises(RuleEvaluationError):
            self._sim([_change(item["item_id"])], conflict_rules=(ExplodingRule(),))

    def test_f03_snapshot_validation_error(self):
        """Test-Injektion: validate_conflict_snapshot wirft → propagiert."""
        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation.validate_conflict_snapshot",
            side_effect=IntegrityViolation("injected"),
        ):
            with self.assertRaises(IntegrityViolation):
                self._sim([_change(item["item_id"])], conflict_rules=())

    def test_f04_simulation_error_before_recalc(self):
        """Simulationsfehler → keine Rekalculation."""
        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation._process_change",
            side_effect=RuntimeError("boom"),
        ), mock.patch(
            "rsm.simulation.run_conflict_analysis"
        ) as analysis_mock:
            with self.assertRaises(SimulationError):
                self._sim([_change(item["item_id"])], conflict_rules=())
            analysis_mock.assert_not_called()

    def test_f05_hash_error_wrapped(self):
        """Unerwarteter Fehler in der ID-Berechnung → SimulationError."""
        item = self._item("i1")
        self._refresh()
        real = request_hash
        calls = {"n": 0}

        def flaky(value):
            calls["n"] += 1
            if calls["n"] == 2:  # zweiter Hash = results_fingerprint
                raise RuntimeError("hash boom")
            return real(value)

        with mock.patch("rsm.simulation.request_hash", side_effect=flaky):
            with self.assertRaises(SimulationError):
                self._sim([_change(item["item_id"])], conflict_rules=())

    def test_f07_post_evaluation_error_before_recalc(self):
        """T2-F-07: post_evaluation-Fehler → keine Rekalculation, kein Report."""
        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation.run_conflict_analysis"
        ) as analysis_mock:
            with self.assertRaises(ValidationError):
                simulate_changes(
                    snapshot=self.snapshot,
                    changes=[_change(item["item_id"])],
                    policies=[object()],  # type: ignore[list-item]
                    conflict_rules=(StatusFindingRule(),),
                )
            analysis_mock.assert_not_called()

    def test_f_unexpected_analysis_error_wrapped(self):
        """Unerwartete Nicht-RSMError im Analysepfad → SimulationError."""
        item = self._item("i1")
        self._refresh()
        with mock.patch(
            "rsm.simulation.run_conflict_analysis",
            side_effect=RuntimeError("analysis boom"),
        ):
            with self.assertRaises(SimulationError):
                self._sim([_change(item["item_id"])], conflict_rules=())

    # ================================================================
    # Slice G — Read-only (T2-R)
    # ================================================================

    def test_r01_input_snapshot_unchanged(self):
        item = self._item("i1")
        self._refresh()
        before = {
            "task": copy.deepcopy(dict(self.snapshot.task)),
            "items": copy.deepcopy([dict(i) for i in self.snapshot.items]),
            "evidence": copy.deepcopy([dict(e) for e in self.snapshot.evidence]),
            "item_evidence": copy.deepcopy(
                [dict(l) for l in self.snapshot.item_evidence]
            ),
            "relationships": copy.deepcopy(
                [dict(r) for r in self.snapshot.relationships]
            ),
        }
        self._sim([_change(item["item_id"])], conflict_rules=(StatusFindingRule(),))
        after = self._snapshot_state()
        self.assertEqual(before, after)

    def _snapshot_state(self) -> dict:
        return {
            "task": copy.deepcopy(dict(self.snapshot.task)),
            "items": copy.deepcopy([dict(i) for i in self.snapshot.items]),
            "evidence": copy.deepcopy([dict(e) for e in self.snapshot.evidence]),
            "item_evidence": copy.deepcopy(
                [dict(l) for l in self.snapshot.item_evidence]
            ),
            "relationships": copy.deepcopy(
                [dict(r) for r in self.snapshot.relationships]
            ),
        }

    def test_r02_no_events_no_writes(self):
        item = self._item("i1")
        self._refresh()
        events_before = self.rsm.get_events(task_id=self.task_id)
        self._sim([_change(item["item_id"])], conflict_rules=(StatusFindingRule(),))
        events_after = self.rsm.get_events(task_id=self.task_id)
        self.assertEqual(events_before, events_after)
        # snapshot-Inhalt unverändert (nur Lesung)
        self.assertEqual(
            self.snapshot.items[0]["status"]
            if self.snapshot.items
            else None,
            "ACTIVE",
        )

    def test_r04_rule_cannot_mutate_hypothetical_state(self):
        """Regel-Mutation am Analyse-Input darf hyp_* nicht verändern."""
        item = self._item("i1")
        self._refresh()

        def mutate(snapshot: ConflictAnalysisInput):
            snapshot.items[0]["status"] = "REJECTED"
            snapshot.items[0]["content"] = "hacked"

        rule = RecordingRule("mut", mutate=mutate)
        report = self._sim([_change(item["item_id"])], conflict_rules=(rule,))
        # Die Analyse ist abgeschlossen; ein zweiter Aufruf muss identisch sein
        # (keine persistierte Mutation durch die Regel)
        report2 = self._sim([_change(item["item_id"])], conflict_rules=(rule,))
        self.assertEqual(
            report.hypothetical_analysis.analysis_id,
            report2.hypothetical_analysis.analysis_id,
        )
        # EingabSnapshot unverändert
        self.assertEqual(self.snapshot.items[0]["status"], "ACTIVE")

    def test_r05_no_new_module_dependencies(self):
        """simulation.py importiert weder core noch storage auf Modulebene;
        conflicts bleibt lazy-core-gebunden."""
        import rsm.conflicts as conflicts_mod
        import rsm.simulation as sim_mod

        self.assertFalse(hasattr(sim_mod, "core"))
        self.assertFalse(hasattr(sim_mod, "storage"))
        self.assertFalse(hasattr(sim_mod, "sqlite3"))
        self.assertFalse(hasattr(conflicts_mod, "sqlite3"))
        self.assertFalse(hasattr(conflicts_mod, "storage"))

    # ================================================================
    # simulate_proposals-Pfad
    # ================================================================

    def test_proposals_facade_recalc(self):
        """simulate_proposals mit conflict_rules funktioniert analog."""
        from rsm.models import ActionProposal, SimulatedProposal

        item = self._item("i1")
        self._refresh()
        # Valides ActionProposal bauen: benutzerdefiniert ist komplex;
        # stattdessen Proposal-Facade mit manueller SimulatedProposal prüfen
        # -> Hier nur Signatur-/Smoke-Test mit leerem proposals-Iterable.
        report = simulate_proposals(
            snapshot=self.snapshot,
            proposals=(),
            conflict_rules=(),
        )
        self.assertIsInstance(report.hypothetical_analysis, HypotheticalAnalysisReport)
        self.assertEqual(report.hypothetical_analysis.conflict_report.findings, ())

    def test_proposals_facade_full_recalc_path(self):
        """AUD-02: echter SimulatedProposal-Pfad — Proposal wird aus
        evaluate_policy gewonnen (gültiger Fingerprint/ID), über
        simulate_proposals verarbeitet und die Rekalculation läuft auf dem
        finalen hypothetischen Zustand (Status UNDER_REVIEW sichtbar)."""
        from rsm.models import (
            ActionTemplate,
            Policy,
            PolicyCondition,
            PolicyRule,
            ProposalSimulationRecord,
            SimulatedProposal,
        )
        from rsm.policy import evaluate_policy

        item = self._item("i1")
        self._refresh()

        policy = Policy(
            policy_id="p1",
            policy_version=1,
            status="ACTIVE",
            rules=(
                PolicyRule(
                    rule_id="r1",
                    rule_version=1,
                    description="d",
                    conditions=(
                        PolicyCondition(
                            predicate="item_status_is",
                            subject="item",
                            params={
                                "item_id": item["item_id"],
                                "status": "ACTIVE",
                            },
                        ),
                    ),
                    outcome="REVIEW_SUGGESTED",
                    action_template=ActionTemplate(
                        operation="TRANSITION_ITEM",
                        item_id=item["item_id"],
                        requires_evidence=False,
                        requires_reason=True,
                    ),
                ),
            ),
        )
        eval_report = evaluate_policy(
            task_id=self.task_id,
            snapshot=self.snapshot,
            policies=[policy],
        )
        self.assertEqual(len(eval_report.proposals), 1)
        proposal = eval_report.proposals[0]

        events_before = self.rsm.get_events(task_id=self.task_id)
        state_before = self._snapshot_state()

        class CapturingRule:
            """Zählt Aufrufe und liest den Item-Status aus dem
            Analyse-Input — beweist den hypothetischen Endzustand."""

            rule_id = "capture"
            rule_version = 1

            def __init__(self):
                self.calls = 0
                self.seen_status = None

            def evaluate(self, snapshot: ConflictAnalysisInput):
                self.calls += 1
                self.seen_status = next(
                    i["status"]
                    for i in snapshot.items
                    if i["item_id"] == item["item_id"]
                )
                return iter(())

        rule = CapturingRule()
        sim_proposal = SimulatedProposal(
            proposal=proposal, reason="sim reason", evidence_refs=()
        )
        report = simulate_proposals(
            snapshot=self.snapshot,
            proposals=[sim_proposal],
            conflict_rules=(rule,),
        )

        # Verarbeitungskette: Proposal → SimulatedChange → Ergebnisrecord
        result = report.results[0]
        self.assertIsInstance(result.proposal, ProposalSimulationRecord)
        self.assertEqual(result.proposal.proposal_id, proposal.proposal_id)
        self.assertEqual(
            result.proposal.proposal_fingerprint,
            proposal.proposal_fingerprint,
        )
        self.assertEqual(result.matrix_result, "MATRIX_VALID")
        self.assertEqual(result.precondition_result, "PRECONDITIONS_MET")
        self.assertTrue(result.state_advanced)

        # Conflict Detection: genau einmal, auf finalem Zustand
        # (Item ACTIVE → hypothetisch UNDER_REVIEW)
        self.assertEqual(rule.calls, 1)
        self.assertEqual(rule.seen_status, "UNDER_REVIEW")
        self.assertEqual(self.snapshot.items[0]["status"], "ACTIVE")

        # Wrapper mit realer Provenienz
        wrapper = report.hypothetical_analysis
        self.assertIsInstance(wrapper, HypotheticalAnalysisReport)
        self.assertEqual(wrapper.analysis_kind, "conflict_detection")
        self.assertIs(wrapper.hypothetical, True)
        cr = wrapper.conflict_report
        self.assertEqual(cr.task_id, self.task_id)
        self.assertEqual(cr.snapshot_source, "projection")
        self.assertEqual(
            cr.snapshot_sequence, self.snapshot.task["last_event_seq"]
        )
        self.assertEqual(cr.findings, ())

        # simulation_id: v2-Pfad ≠ v1-Pfad
        none_report = simulate_proposals(
            snapshot=self.snapshot, proposals=[sim_proposal]
        )
        self.assertIsNone(none_report.hypothetical_analysis)
        self.assertNotEqual(report.simulation_id, none_report.simulation_id)
        self.assertIn(
            "hypothetical conflict analysis recomputed", report.limitations
        )
        self.assertIn(
            "vorschlagsbasis ist keine freigabe", report.limitations
        )

        # Determinismus: identischer Aufruf → identische IDs
        rule2 = CapturingRule()
        report2 = simulate_proposals(
            snapshot=self.snapshot,
            proposals=[
                SimulatedProposal(
                    proposal=proposal, reason="sim reason", evidence_refs=()
                )
            ],
            conflict_rules=(rule2,),
        )
        self.assertEqual(
            report.hypothetical_analysis.analysis_id,
            report2.hypothetical_analysis.analysis_id,
        )
        self.assertEqual(report.simulation_id, report2.simulation_id)

        # Read-only: Snapshot, Events, Persistenz unverändert
        self.assertEqual(self._snapshot_state(), state_before)
        self.assertEqual(
            self.rsm.get_events(task_id=self.task_id), events_before
        )


if __name__ == "__main__":
    unittest.main()
