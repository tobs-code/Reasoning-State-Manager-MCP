# RSM Phase 6 – Implementierungsbericht: Conflict Detection

**Status:** Implementiert und auditiert. Specification: `docs/rsm-phase-6-draft.md`, Revision 8.2 (Status: *Designentwurf, nicht freigegeben* — die Implementierung ersetzt keine formale Spezifikationsfreigabe).

## 1. Ziel und implementierter Umfang

Phase 6 stellt read-only Konfliktanalysen auf einem konsistenten RSM-Zustand bereit. Sie erkennen strukturelle Unvereinbarkeiten und explizite Konflikthinweise zwischen Items, Relationships und Evidence-Referenzen und geben sie als deterministischen, nachvollziehbaren Bericht aus. Der Core übernimmt Snapshot-Bildung, Integritätsvalidierung, Marker-Extraktion, Regel-Orchestrierung, Finding-Validierung, Evidenz-Aggregation, Sortierung, Deduplizierung und Provenienz. Die fachliche Konfliktbewertung liegt bei externen, vom Aufrufer bereitgestellten Regeln.

## 2. Öffentliche APIs

```python
analyze_conflicts(*, task_id: str, rules: Iterable[ConflictRule]) -> ConflictReport
analyze_historical_conflicts(*, context: HistoricalContextObject, rules: Iterable[ConflictRule]) -> ConflictReport
```

Beide sind Methoden auf `ReasoningStateManager` (`rsm/core.py`) und in `rsm/__init__.py` exportiert, ebenso die Modelle `ConflictAnalysisInput`, `RuleFinding`, `ConflictFinding`, `ConflictReport`, `ConflictRule` (Protocol) und die Fehlerklasse `RuleEvaluationError`.

## 3. Zentrale technische Eigenschaften

- **Marker A** (`CONTRADICTS_RELATIONSHIP`): aktive `CONTRADICTS`-Relationships; Deduplizierung pro kanonischem Item-Paar mit Aggregation aller `relationship_ids`; `evidence_ids` leer; `context_evidence_ids` über beide Items aggregiert; `detection_basis`/`conflict_kind` core-fest gesetzt.
- **Marker B** (`CONTRADICTS_EVIDENCE_LINK`): vorhandene `CONTRADICTS`-`item_evidence`-Verknüpfungen (kein Lifecycle); Deduplizierung pro `(item_id, evidence_id)`; `evidence_ids` = auslösende Evidence; `context_evidence_ids` über das eine Item.
- **Externe Regeln:** `rules` wird vollständig und genau einmal materialisiert (`tuple(rules)`), danach werden `rule_id`/`rule_version`/`evaluate` je einmalig in `_RegisteredRule` registriert und validiert (Eindeutigkeit von `rule_id` unabhängig von `rule_version`, `type(rule_version) is int`, `rule_id` ohne Whitespace). Sortierte Ausführung nach `(rule_id, rule_version)`; jede Regel erhält pro Aufruf eine eigene `deepcopy` der `ConflictAnalysisInput` (Isolationsmodell: kanonische Grundlage und nachfolgende Regeln bleiben unberührt).
- **Canonical Snapshot / Rule Input:** aktuelle und historische Analysen normalisieren über dieselbe Schicht auf `_CanonicalSnapshot`. `ConflictAnalysisInput` ist eine explizite Fachprojektion mit Feld-Whitelists; Audit-Felder und `ContextProvenance` erreichen die Regeln nicht, `evidence.provenance` schon.
- **Fehlerklassifikation:** `ValidationError` für Parameter-, Regelvertrags- und Finding-Referenzverletzungen; `IntegrityViolation` für korrupten Snapshot-/Context-Inhalt inkl. JSON-Invariante (exakte Builtin-Typen, endliche floats, `str`-Dict-Keys, pfadbasierte Zykluserkennung, geteilte Referenzen zulässig) — geprüft vor der ersten Regelausführung; `RuleEvaluationError` für Exceptions während `evaluate()`/Iterator-Next mit registrierter `rule_id`/`rule_version` und `raise ... from exc`. Fehlerpriorität: Regel-Registrierung vor Snapshot-Load (`ValidationError` vor `TaskNotFound`).
- **Deterministische Findings:** kanonische Sortierung/Deduplizierung der ID-Tupel, `context_evidence_ids` deterministisch aus `item_ids` abgeleitet, regelinterne Deduplizierung über den kanonisierten Schlüssel, globale Sortierung nach dem §9-Schlüssel; Marker und Regel werden nie verschmolzen; `evidence_ids` (Ursache) und `context_evidence_ids` (Kontext) bleiben getrennt.
- **Current-/Historical-Analyse:** `analyze_conflicts` liest Task, Items, Evidence, `item_evidence` und Relationships in genau einer Read-Transaction; `analyze_historical_conflicts` verwendet ausschließlich das übergebene `HistoricalContextObject` (kein DB-Fallback) inkl. Cursor-Invarianten aus §8.1. Beide Pfade teilen Validierung und Analyse; nur `snapshot_source`/`snapshot_sequence` unterscheiden sich.
- **Read-only:** keine Events, keine Statusänderungen, keine persistierten Conflict-Objekte, keine Caches; nachgewiesen über unveränderte Event-/Idempotency-Zähler und bestandene `verify_replay` nach Analysen.

## 4. Testergebnisse

Vollständige Suite: **187 passed, 251 subtests passed** (`pytest tests/`). Phase-6-Suite: 57 Tests + 53 Subtests. Phasen 1–5 unverändert grün; keine API-Signaturen oder Rückgabeverträge geändert.

## 5. Audit-Ergebnis

Unabhängiger Implementierungsaudit gegen Revision 8.2: zunächst **FAIL** (ein BLOCKER), nach Korrekturdurchgang Re-Audit **PASS_WITH_WARNINGS**.

## 6. Behobene Befunde

- **BLOCKER-1:** `canonical_from_historical()` griff beim Sortieren ungeprüft auf `.data[...]` zu → rohe `KeyError`/`TypeError` statt `IntegrityViolation`. Behoben durch `_require_str_data_fields()` (Existenz + exakter `str`-Typ aller Sortierschlüssel vor dem Sortieren); kein pauschaler Wrapper, vollständige Validierung bleibt `validate_conflict_snapshot()`.
- **M1:** `test_rules_materialized_once_and_validated_before_any_execution` — Einmal-Materialisierung und vollständige Vorabvalidierung bewiesen.
- **M2:** `test_current_analysis_uses_one_consistent_snapshot` — echter paralleler Commit während der Read-Transaction; Snapshot vor/nach Commit sauber getrennt.
- **M3:** `test_deterministic_report_regardless_of_entity_insertion_order` — Einfügereihenfolge-Unabhängigkeit (Einschränkung siehe §7).
- **M4:** `test_rule_registration_reads_attributes_exactly_once` — `rule_id`/`rule_version`/`evaluate` werden je genau einmal registriert und die Erstwerte verwendet.

## 7. M3-Warnung (methodische Einschränkung)

`test_deterministic_report_regardless_of_entity_insertion_order` vergleicht zwei fachlich isomorphe Zustände mit **unterschiedlichen** IDs. Die kanonische Sortierung verwendet die realen IDs; ihre Reihenfolge kann zwischen umbenannten Zuständen legitim abweichen. Der Vergleich erfolgt daher modulo ID-Umbenennung: ID-Tupel werden auf sortierte Content-Labels abgebildet, Explanation-Texte auf Template-Skeleton plus Label-Mengen. Die Finding-Reihenfolge bleibt im normalisierten Vergleich erhalten; die Sortierung/Kanonisierung von IDs wird ergänzend durch separate Tests geprüft. Der Test belegt Einfügereihenfolge-Unabhängigkeit unter dieser Äquivalenznormalisierung — nicht unmittelbar vollständige Report-Gleichheit bei identischen IDs.

## 8. Abgrenzung

Phase 6 enthält **keine** automatische Konfliktauflösung, **keine** Wahrheitsbewertung von Aussagen oder Evidence und **keine** LLM-/Agenten-/Provider-Integration. `CONTRADICTS`-Marker und `POTENTIAL_INCOMPATIBILITY`-Befunde behaupten keine tatsächliche Unvereinbarkeit; der Report enthält keine Wertung.
