# RSM Phase 7.5 – T2: Hypothetical Conflict Recalculation

**Status:** `IMPLEMENTED / AUDITED / FROZEN` (technischer Freeze; Master Rev 1.25 §11.8, Mini-Audit AUD-01/AUD-02 PASS, Regression 499 Tests + 277 Subtests) · **Revision 1.7**

**Normative Grundlage (ausschließlich):** `docs/rsm-phase-7-draft.md` — Master Rev 1.25, insbesondere §11.5–§11.8, §13.1, §16.2, §17, §18, §19 (D43–D45, O-7.5-1 bis O-7.5-9). Bei Widersprüchen gilt der Master.

**Umfang:** Design und Spezifikation ausschließlich. Keine Code-, Test- oder Master-Änderung. Keine Implementierungsfreigabe.

---

## 1. Ziel und Abgrenzung

Phase 7.5-T2 erweitert die beiden Simulationsfacaden (`simulate_changes`, `simulate_proposals`) um eine **optionale, caller-gesteuerte, hypothetische Conflict Detection** auf dem finalen hypothetischen Zustand. Die Rekalculation verwendet ausschließlich die bestehenden Phase-6-Funktionen `prepare_rules`, `validate_conflict_snapshot` und `run_conflict_analysis` aus `rsm/conflicts.py`. Der Rekalculationspfad führt **keine Datenbankoperationen** aus und führt **keine neue Modulabhängigkeit** zu `sqlite3` oder `rsm.storage` ein; die bestehende Core-Abhängigkeit über den lazy Relationship-Validator bleibt bestehen (siehe §13).

**Nicht Bestandteil (verbindlich, Master §11.8/§16.2):** neue Core-Operationen, `CREATE_RELATIONSHIP`/`REVOKE_RELATIONSHIP`/`LINK_EVIDENCE`/`ADD_ITEM`/`ADD_EVIDENCE`, Dependency-/Impact-Rekalculation, Multi-Policy-Auflösung, Konfliktauflösung, Inter-Change-Dependencies, maschinelle Preconditions, Approval-Erweiterungen, automatische Policy-Reevaluation, automatische Ausführung, persistente Analyseergebnisse oder Caches. T1, T3, T4, T5 bleiben reservierte Kandidaten.

## 2. Normative Grundlagen

- **Master Rev 1.25 §11.8** — T2-Vertrag: Umfang, `conflicts.py`-Bindung, Eingabesemantik, Wrapper-Pflichtinhalt, `analysis_id`-Domain, Limitations, Fehlerfortpflanzung.
- **Master Rev 1.25 §11.5/§11.6** — `SimulationReport`-Feld `hypothetical_analysis`; bedingte `simulation_id`-v1/v2-Domain.
- **Master Rev 1.25 §13.1** — Fehler-Mapping für den Rekalculationspfad.
- **Phase-6-Vertrag** (`rsm/conflicts.py`, `rsm/models.py::ConflictReport`/`ConflictFinding`) — bleibt unverändert; `run_conflict_analysis` ist die alleinige Konfliktlogik.
- **Phase-7.3-Vertrag** (`rsm/simulation.py`, Master §11.1–§11.7) — Simulationsmaschinerie, `_result_doc`-Kanonik, `SIMULATION_CHECKS_VERSION` bleiben unverändert.

**Verifizierte Code-Basis (lesend, Revision 1.7):**

| Fakt | Quelle |
|---|---|
| `prepare_rules(rules)` materialisiert, validiert und sortiert nach `(rule_id, rule_version)`; **doppelte `rule_id` → `ValidationError` unabhängig von `rule_version`** (`seen_ids` nur auf `rule_id`) | `conflicts.py:100-134` |
| `_CanonicalSnapshot` = NamedTuple `(task, items, relationships, item_evidence, evidence)` aus reinen Dicts | `conflicts.py:78-83` |
| `validate_conflict_snapshot` prüft exakte Feldmengen (`_TASK_FIELDS`/`_ITEM_FIELDS`/`_EVIDENCE_FIELDS`/`_LINK_FIELDS`), JSON-Invariante, Referenzen, Task-Isolation; `_ITEM_FIELDS` verlangt `content_revision == 1`, `version` int ≥ 1 | `conflicts.py:264-366` |
| `validate_conflict_snapshot` importiert `core._validate_analysis_relationships` **lazy innerhalb der Funktion**; `core.py` importiert `sqlite3`/`rsm.storage` nur unter `TYPE_CHECKING` bzw. als lokalen Funktionsimport (`link_evidence`) — der Analysepfad führt daher **keine neue Modulabhängigkeit** zu `sqlite3`/`rsm.storage` ein und keine DB-Operation aus. Zu beachten: `rsm/__init__.py` lädt `core`, `storage` und `sqlite3` bereits beim normalen Package-Import; die Aussage betrifft ausschließlich die *zusätzlichen* Abhängigkeiten des Analysepfads | `conflicts.py:364-366`, `core.py:38-40,254-258`, `rsm/__init__.py:4,66` |
| `run_conflict_analysis(canonical, rules, source, seq)` emittiert Marker-Findings unabhängig von Regeln, sortiert Findings via `_finding_sort_key`, liefert `ConflictReport` ohne eigene ID | `conflicts.py:622-639` |
| `_run_simulation` hält `hyp_task`, `hyp_items` (Dict + `hyp_order`), `hyp_relationships`, `hyp_item_evidence`, `hyp_evidence` als Deepcopy-Dicts; `post_evaluation` läuft bereits auf äquivalentem `Snapshot` | `simulation.py:262-295` |
| `canonical_from_current`/`canonical_from_historical` sortieren kanonisch; `_canonical_from_snapshot`/`_canonical_from_context_object` übernehmen dagegen die Caller-Reihenfolge ohne Sortierung | `conflicts.py:142-160,219-235`, `policy.py:430-487` |
| `simulation_id` hasht `{domain: "rsm.phase7.simulation_id.v1", task_id, snapshot_source, snapshot_sequence, simulation_checks_version, results, post_evaluation_report_id, limitations}`; `results` = `[_result_doc(r) ...]` | `simulation.py:50, 306-319, 430-461` |
| `_result_doc` ist die vollständige kanonische Ergebnisrepräsentation (alle `SimulatedChangeResult`-Felder inkl. `not_verified` und optionalem `proposal`-Record) | `simulation.py:430-461` |
| `ConflictReport` = NamedTuple `(task_id, snapshot_source, snapshot_sequence, findings)`; `ConflictFinding` = frozenset-Dataclass mit `conflict_kind`, `detection_basis`, `item_ids`, `relationship_ids`, `evidence_ids`, `context_evidence_ids`, `rule_id`, `rule_version`, `explanation` | `models.py:241-262` |
| `canonical_json`/`request_hash` = `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)` + SHA-256/UTF-8 | `canonical.py:16-23` |
| `SimulationReport` ist `frozen dataclass`; neues Feld am Ende mit Default erhält Kompatibilität | `models.py:543-555` |

**Bekannte Einschränkung (Rev 1.2):** Die unter `TYPE_CHECKING` deklarierten Typabhängigkeiten in `core.py` (`sqlite3.Connection`, `SQLiteStore`) sind bei externem `typing.get_type_hints()` ohne zusätzliche Laufzeitauflösung nicht auflösbar (`NameError`); im aktuellen Repository existiert kein entsprechender Aufruf. Keine technische Korrektur vorgesehen.

## 3. Datenmodelle

### 3.1 Neuer Wrapper-Record (verbindlich)

```python
@dataclass(frozen=True)
class HypotheticalAnalysisReport:
    """Wrapper für eine hypothetische Analyse im SimulationReport (Master §11.8)."""

    analysis_kind: Literal["conflict_detection"]
    conflict_report: ConflictReport
    hypothetical: Literal[True]
    analysis_id: str
```

- **Name:** `HypotheticalAnalysisReport` (aus Master-Delegation; generisch über `analysis_kind` für spätere Analysen, ohne jetzt implementiert zu werden).
- **`hypothetical: Literal[True]`** — typisierte Kennzeichnung; der Record existiert nur für hypothetische Analysen, daher ist `True` der einzige zulässige Wert (kein `bool`-Spielraum, kein `False`-Pfad).
- **`conflict_report`** — unveränderlicher Phase-6-Typ; `snapshot_source`/`snapshot_sequence` tragen die **reale** Provenienz des Ausgangs-Snapshots.
- **`analysis_id`** — deterministische ID (§8); enthält **keine** `simulation_id`.
- Record wird in `models.py` definiert und in `rsm/__init__.py` exportiert (analog `SimulationReport`).

### 3.2 `SimulationReport`-Erweiterung (verbindlich)

Verbindliche Dataclass-Signatur — nur eine normative Form:

```python
@dataclass(frozen=True)
class SimulationReport:
    simulation_id: str
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    simulation_checks_version: int
    results: tuple[SimulatedChangeResult, ...]
    post_evaluation: DecisionReport | None
    limitations: tuple[str, ...]
    hypothetical_analysis: HypotheticalAnalysisReport | None = None
```

- `limitations` bleibt ein Pflichtfeld ohne Default und steht weiterhin vor dem neuen Feld; dadurch bleiben alle bestehenden positionsbasierten und keyword-basierten Konstruktionsaufrufe gültig.
- `hypothetical_analysis` ist das letzte Feld mit Default `None`; es ist `None` genau dann, wenn die Rekalculation deaktiviert ist (`conflict_rules=None`).
- **Feldreihenfolge vs. Master-Listing (dokumentierte Abweichung, Rev 1.2):** Der Master §11.5 listet `hypothetical_analysis` vor `limitations`. Die Implementierung muss `hypothetical_analysis` als **letztes** Feld mit Default `None` ergänzen — die Python-Dataclass-Regel erlaubt kein Feld mit Default vor einem Feld ohne Default. Die gewählte Reihenfolge erhält die Rückwärtskompatibilität aller bestehenden positions- und keyword-basierten Konstruktionsaufrufe; der Master bleibt unverändert.
- Es gibt keine zweite Signatur-Variante und kein konkurrierendes Feldlayout.

### 3.3 Interne Konstanten (implementierungsverbindlich)

```python
_SIMULATION_ID_DOMAIN_V2 = "rsm.phase7.simulation_id.v2"
_ANALYSIS_ID_DOMAIN = "rsm.phase7.hypothetical_analysis.v1"
_ANALYSIS_KIND_CONFLICT = "conflict_detection"
_HYPOTHETICAL_STATE_FINGERPRINT_DOMAIN = "rsm.phase7.hypothetical_state.v1"
_LIMITATION_ANALYSES_RECOMPUTED = "hypothetical conflict analysis recomputed"
```

`_SIMULATION_ID_DOMAIN` (`v1`), `_LIMITATION_ANALYSES`, `_LIMITATION_NO_GUARANTEE`, `_LIMITATION_PROPOSAL_BASIS`, `SIMULATION_CHECKS_VERSION` bleiben unverändert.

## 4. Öffentliche API-Signaturen (verbindlich)

```python
def simulate_changes(
    *,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    changes: Iterable[SimulatedChange],
    policies: Iterable[Policy] = (),
    conflict_rules: Iterable[Any] | None = None,
) -> SimulationReport: ...

def simulate_proposals(
    *,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    proposals: Iterable[SimulatedProposal],
    policies: Iterable[Policy] = (),
    conflict_rules: Iterable[Any] | None = None,
) -> SimulationReport: ...
```

- `conflict_rules` ist **keyword-only**, Default `None`, ans Ende der Signatur — bestehende Aufrufe sind unverändert gültig.
- `Iterable[Any]` spiegelt den `analyze_conflicts`-Vertrag (Phase 6): die konkrete Regeltyp-Prüfung obliegt `prepare_rules` (`rule_id`/`rule_version`/`evaluate`-Attributvertrag).
- Beide Facaden leiten an dieselbe `_run_simulation`-Maschinerie weiter — **keine** zweite Ergebnissemantik.

## 5. Eingabevalidierung und Regelvertrag

### 5.1 `conflict_rules`-Semantik (Identität, nie Truthiness)

| Eingabe | Prüfung | Ergebnis |
|---|---|---|
| `conflict_rules is None` | Identitätsprüfung | Rekalculation **deaktiviert**: `registered_rules = None`; keine `prepare_rules`-Materialisierung |
| `conflict_rules` ist beliebiges Iterable (inkl. `()`) | `prepare_rules(conflict_rules)` **vor Simulationsbeginn** | `registered_rules: tuple[_RegisteredRule, ...]` (möglichst leer) |
| `conflict_rules` nicht `None`, nicht iterierbar | `prepare_rules` → `tuple(rules)` wirft | `ValidationError` (vor Snapshot-Ladung, vor Simulation) |
| Regel mit Vertragsverletzung (`rule_id`/`rule_version`/`evaluate`, Duplikat-`rule_id`, nicht iterierbar) | `prepare_rules` | `ValidationError` — vollständige Materialisierung und Validierung **aller** Regeln vor jeder Analyse |

- **`None` vs. `()` sind fachlich verschieden:** `None` → kein Analyse-Artefakt, v1-ID, negatives Literal; `()` → Analyse-Artefakt mit Marker-only-Möglichkeit, v2-ID, positives Literal.
- **Doppelte `rule_id`:** `prepare_rules` lehnt Duplikate ab — **unabhängig von `rule_version`**. Mehrere Versionen derselben `rule_id` in einem Aufruf sind unzulässig (`ValidationError`); die Regelidentität `(rule_id, rule_version)` ist innerhalb eines Aufrufs damit faktisch eine Einelement-Beziehung. Das ist der bestehende Phase-6-Vertrag — **keine** neue T2-Regelvalidierung.
- **Sortierung:** `prepare_rules` sortiert deterministisch nach `(rule_id, rule_version)` — die kanonische Regelidentität erbt diese Reihenfolge.
- **Callable-Objekte** werden nie serialisiert oder gehasht — nur `(rule_id, rule_version)`-Paare.

### 5.2 Validierungsreihenfolge (verbindlich, deterministisch)

In **jeder** Facade, vor `_load_snapshot`:

1. `changes`/`proposals` materialisieren → `ValidationError` (bestehend).
2. `policies` materialisieren → `ValidationError` (bestehend).
3. `conflict_rules is not None` → `registered_rules = prepare_rules(conflict_rules)` → `ValidationError` (NEU, Schritt 3).
4. `_load_snapshot(snapshot)` → `ValidationError`/`IntegrityViolation` (bestehend).
5. `_validate_changes` bzw. Proposal-Mapping + `_validate_changes` → `ValidationError` (bestehend).
6. `_run_simulation(..., registered_rules)`.

Begründung für Schritt 3 **vor** Snapshot-Ladung: `conflict_rules` ist ein reiner Eingabevertrag ohne Snapshot-Abhängigkeit; Validierung gehört in die Eingangsvertragsphase (fail-fast, konsistent mit `policies`-Materialisierung). Alle Fehler in den Schritten 1–3 sind `ValidationError` — die relative Reihenfolge untereinander ist deterministisch, aber typlich nicht beobachtbar (gleicher Fehlertyp).

## 6. Rekalculation-Pipeline (verbindlich)

Innerhalb `_run_simulation`, **nach** Fertigstellung von `results` und `post_evaluation`, **vor** Limitations- und ID-Berechnung:

```
1. results[] vollständig berechnet (unverändert)
2. post_evaluation (unverändert, optional)
3. wenn registered_rules is not None:                    # Aktivierung per Identität
   a. hyp_canonical = _CanonicalSnapshot(                # Montage, kein Snapshot-Objekt
          task=hyp_task,
          items=tuple(hyp_items[iid] for iid in sorted(hyp_order)),
          relationships=tuple(sorted(hyp_relationships, key=lambda rel: (
              rel["relationship_id"], canonical_json(rel)))),   # Tie-Breaker §6 (Rev 1.6)
          item_evidence=tuple(sorted(hyp_item_evidence, key=lambda link: (link["item_id"], link["evidence_id"], link["relation"]))),
          evidence=tuple(sorted(hyp_evidence, key=lambda ev: ev["evidence_id"])))
   b. validate_conflict_snapshot(hyp_canonical)          # IntegrityViolation bei Inkonsistenz
   c. conflict_report = run_conflict_analysis(
          hyp_canonical, registered_rules, source, sequence)   # source/seq = ECHTE Provenienz
   d. results_fingerprint = request_hash({               # §9 (Rev 1.5/1.6: vollständiger Zustand)
          "domain": _HYPOTHETICAL_STATE_FINGERPRINT_DOMAIN,
          "task": hyp_canonical.task,
          "items": list(hyp_canonical.items),
          "relationships": list(hyp_canonical.relationships),
          "item_evidence": list(hyp_canonical.item_evidence),
          "evidence": list(hyp_canonical.evidence),
          "results": [_result_doc(r) for r in results]})
   e. analysis_id = "hypothetical_analysis:" + request_hash({ ... })   # §8
   f. hypothetical_analysis = HypotheticalAnalysisReport(
          analysis_kind="conflict_detection",
          conflict_report=conflict_report,
          hypothetical=True,
          analysis_id=analysis_id)
4. limitations berechnen (§11)
5. simulation_id berechnen (§10)
6. SimulationReport zurückgeben
```

**Reihenfolgebegründung:** Die Analyse läuft auf dem **finalen** Zustand (nach allen `state_advanced`-Fortschreibungen); `results` ist dann abgeschlossen, und `hyp_canonical` enthält den finalen Zustand, sodass `results_fingerprint` den vollständigen analysierten hypothetischen Zustand hasht (Rev 1.5/1.6). `analysis_id` wird **vor** `simulation_id` berechnet; `simulation_id` nimmt `analysis_id` als Feld auf — der Identitätsfluss ist streng gerichtet `analysis_id → simulation_id`, niemals umgekehrt (§8.3).

**Hypothetischer kanonischer Zustand — Vollständigkeit:**

| Kanonische Komponente | Quelle im hypothetischen Zustand | Verändert durch TRANSITION_ITEM? |
|---|---|---|
| `task` | `hyp_task` (Deepcopy von `canonical.task`, unverändert) | nein — `last_event_seq` bleibt echter Wert |
| `items` | `hyp_items[iid] for iid in sorted(hyp_order)` — Sortierung explizit nach `item_id`; `status`/`version` fortgeschrieben wo `state_advanced` | **ja** — genau der Analysegegenstand |
| `relationships` | `hyp_relationships` (Deepcopy, unverändert) | nein — Sortierung mit `canonical_json`-Tie-Breaker (§6) |
| `item_evidence` | `hyp_item_evidence` (Deepcopy, unverändert) | nein |
| `evidence` | `hyp_evidence` (Deepcopy, unverändert) | nein |

- **Keine weggelassenen Daten:** alle fünf `_CanonicalSnapshot`-Komponenten werden übergeben; die Feldmengen der Item-/Evidence-/Link-Dicts sind identisch zu den validierten Snapshot-Dicts (`TRANSITION_ITEM` mutiert nur `status` und `version`, beides zulässige `_ITEM_FIELDS`-Werte: `status ∈ _ITEM_STATUSES`, `version` int ≥ 1).
- **Sortierung (AUD-02, verbindlich; Tie-Breaker ergänzt in Rev 1.6):** Der hypothetische `_CanonicalSnapshot` wird vor `validate_conflict_snapshot` explizit kanonisch sortiert — `items` nach `item_id`, `relationships` nach `(relationship_id, canonical_json(rel))`, `item_evidence` nach `(item_id, evidence_id, relation)`, `evidence` nach `evidence_id`; `task` bleibt unverändert. `relationship_id` bleibt der primäre Schlüssel; `canonical_json(rel)` (`rsm/canonical.py:16-18`, deterministisch: `sort_keys`, kompakte Separatoren, UTF-8) dient ausschließlich als deterministischer Tie-Breaker bei identischen `relationship_id`-Werten — es wird keine neue fachliche Relationship-Validierung eingeführt, keine Datensätze werden dedupliziert oder zusammengeführt, und Relationships mit identischer vollständiger kanonischer Darstellung dürfen gleichrangig bleiben, weil sie für die kanonische Zustandsrepräsentation identisch sind. Diese Schlüssel sind identisch zu `canonical_from_current`/`canonical_from_historical` (Phase-6-Pendant für `relationship_id`-Eindeutigkeit bleibt die DB-PK-Annahme); `_canonical_from_snapshot`/`_canonical_from_context_object` sortieren nicht und dürfen daher nicht als Sortiergarantie gelten. Eindeutigkeit: `item_id`/`evidence_id`/Link-Tripel werden von `validate_conflict_snapshot` erzwungen; `relationship_id`-Eindeutigkeit ist eine bestehende Phase-5/6-Annahme (DB-PK/Replay), keine neue T2-Validierung — der Tie-Breaker garantiert dennoch deterministische Kanonisierung auch für caller-fabrizierte Snapshots mit doppelten `relationship_id`-Werten, da das Sortierkriterel dann auf die vollständige kanonische Dict-Darstellung zurückgreift. **Verbleibende fachliche Einschränkung:** T2 führt weiterhin keine Prüfung der `relationship_id`-Eindeutigkeit ein; die bestehende Phase-5/6-Semantik bleibt unverändert.
- **`task["last_event_seq"]`:** bleibt die reale Sequenz des Ausgangs-Snapshots — sie ist Provenienz, keine Erfindung (kein Events werden simuliert).
- **Read-only:** die Montage liest ausschließlich Deepcopy-Dicts im Speicher; es finden keine Storage-, SQLite- oder DB-Operationen statt. `validate_conflict_snapshot` darf `rsm.core` lazy für den reinen Relationship-Validator laden; dieser Pfad führt keine neue `sqlite3`/`rsm.storage`-Modulabhängigkeit ein (Modul- vs. Funktions- vs. Package-Import-Ebene siehe §13) und öffnet keine Connection.

## 7. Hypothetical Analysis Wrapper

- Record: `HypotheticalAnalysisReport` (§3.1), `frozen dataclass`, Feld `hypothetical_analysis` in `SimulationReport`.
- **Drei-Zustände-Unterscheidung (verbindlich):**
  1. `hypothetical_analysis is None` → Rekalculation deaktiviert (`conflict_rules=None`), v1-ID, `"downstream analyses not recomputed"` in `limitations`.
  2. `hypothetical_analysis` ist `HypotheticalAnalysisReport` → Rekalculation erfolgreich — **auch bei `conflict_report.findings == ()`**; Unterscheidung über Feldpräsenz, nicht Findings-Anzahl.
  3. Rekalculation fehlgeschlagen → **kein** `SimulationReport`; Exception propagiert (§12).
- Der Wrapper wird **genau einmal** pro Aufruf erzeugt (finaler Zustand), nicht pro Change.

## 8. Analyse-ID `analysis_id` (verbindlich)

```
analysis_id = "hypothetical_analysis:" + request_hash(DOC)
```

**Kanonisches ID-Dokument (vollständig):**

```python
DOC = {
    "domain": "rsm.phase7.hypothetical_analysis.v1",
    "analysis_kind": "conflict_detection",
    "task_id": task_id,                          # Task des Ausgangs-Snapshots
    "snapshot_source": source,                   # "projection" | "event_log" — ECHTE Provenienz
    "snapshot_sequence": sequence,               # reale Sequenz des Ausgangs-Snapshots
    "results_fingerprint": results_fingerprint,  # §9
    "conflict_rules_identity": [
        {"rule_id": rid, "rule_version": rver}
        for rid, rver in sorted_rule_pairs        # aus prepare_rules-Reihenfolge
    ],
    "conflict_report": {
        "task_id": conflict_report.task_id,
        "snapshot_source": conflict_report.snapshot_source,
        "snapshot_sequence": conflict_report.snapshot_sequence,
        "findings": [
            {
                "conflict_kind": f.conflict_kind,
                "detection_basis": f.detection_basis,
                "item_ids": list(f.item_ids),
                "relationship_ids": list(f.relationship_ids),
                "evidence_ids": list(f.evidence_ids),
                "context_evidence_ids": list(f.context_evidence_ids),
                "rule_id": f.rule_id,            # str | None → null
                "rule_version": f.rule_version,  # int | None → null
                "explanation": f.explanation,
            }
            for f in conflict_report.findings    # bereits _finding_sort_key-sortiert
        ],
    },
}
```

### 8.1 Regelidentität

- Quelle: `registered_rules` ist die Ausgabe von `prepare_rules`, bereits nach `(rule_id, rule_version)` sortiert. Die Eindeutigkeit von `rule_id` wurde zuvor validiert; doppelte `rule_id` führen zu `ValidationError` und werden nicht dedupliziert.
- Kanonische Form: Liste von `{"rule_id": str, "rule_version": int}`-Objekten in dieser Reihenfolge; `()` → `[]`.
- **Versionsunveränderlichkeit (deklarierte Invariante des T2-Regelvertrags, Rev 1.4):** `(rule_id, rule_version)` bezeichnet innerhalb des T2-Vertrags eine **unveränderliche fachliche Regeldefinition**; eine Änderung des fachlichen Regelverhaltens erfordert eine neue `rule_version`. Diese Invariante ist eine **Voraussetzung für die Reproduzierbarkeit deklarierter Regelidentitäten** — ihre Einhaltung ist eine Verantwortung der Regelbereitstellung und **keine** durch T2 technisch erzwungene Eigenschaft (`prepare_rules` prüft nur den Strukturvertrag, nicht semantische Codegleichheit). Die Python-Callable wird nicht serialisiert oder gehasht; die ID identifiziert die **deklarierte Regelversion**, nicht den Python-Code der Callable.
- `conflict_rules=()` → `conflict_rules_identity: []` — von `None` (kein DOC, keine ID) unterscheidbar.

### 8.2 `conflict_report`-Kanonik

- Vollständiger Report-Inhalt: `task_id`, `snapshot_source`, `snapshot_sequence` (= reale Ausgangs-Provenienz), alle `findings`-Felder.
- Tuple→List-Konversion für kanonisches JSON; `rule_id`/`rule_version` `None` → `null` (nur bei Marker-Findings).
- Findings-Reihenfolge = `_finding_sort_key`-Sortierung aus `run_conflict_analysis` — deterministisch, nicht erneut sortiert.
- Der Report-Inhalt bildet das Ergebnis der ausgeführten Konfliktanalyse ab. Die Findings repräsentieren die erkannten Konflikthinweise, nicht den vollständigen hypothetischen Snapshot-Zustand. Die Zustandsidentität wird über `results_fingerprint` hergestellt (§9); unterschiedliche hypothetische Zustände mit identischen Findings erhalten daher unterschiedliche `analysis_id`-Werte.

### 8.3 Zirkularitätsbeweis

```
finaler hypothetischer Zustand ──┐
                                 ├──► results_fingerprint ──┐
results ────────────────────────┘                        ├──► DOC ──► analysis_id ──► v2-simulation_id
snapshot-Provenienz ──────────────┤
rule identity ────────────────────┤
conflict_report ──────────────────┘
```

- `DOC` enthält **kein** `simulation_id` und kein von ihr abgeleitetes Feld → `analysis_id` ist unabhängig berechenbar.
- `simulation_id` (v2) enthält `hypothetical_analysis_id` → Einbahnstraße `analysis_id → simulation_id`.
- **Kein zyklischer Hash:** die Berechnung von `analysis_id` benötigt weder `simulation_id` noch das finale `SimulationReport`-Objekt; die Berechnung von `simulation_id` benötigt `analysis_id` (bereits berechnet).
- Die Bindung Analyse→Simulation erfolgt strukturell (Wrapper ist Feld des `SimulationReport`, der `simulation_id` trägt); Analyse→Ausgangs-Snapshot über `snapshot_source`/`snapshot_sequence`/`task_id` im DOC.

## 9. Results-Fingerprint (verbindlich)

Der `results_fingerprint` hasht den **vollständigen finalen hypothetischen Zustand** — alle fünf `_CanonicalSnapshot`-Komponenten in ihrer kanonisch sortierten Form (identisch zur Montage in §6.3a) — plus die kanonischen Simulationsergebnisse als zusätzliche Ergebnisprovenienz:

```python
results_fingerprint = request_hash({
    "domain": "rsm.phase7.hypothetical_state.v1",
    "task": hyp_canonical.task,
    "items": list(hyp_canonical.items),
    "relationships": list(hyp_canonical.relationships),
    "item_evidence": list(hyp_canonical.item_evidence),
    "evidence": list(hyp_canonical.evidence),
    "results": [_result_doc(result) for result in results],
})
```

| Anforderung | Erfüllung |
|---|---|
| Vollständigkeit | alle fünf `_CanonicalSnapshot`-Komponenten vollständig eingebettet — `task`, `items` (inkl. unveränderter Items), `relationships`, `item_evidence`, `evidence`; jede Dict-Struktur wird vollständig serialisiert, es gibt keine Feldauswahl oder -projektion |
| Kanonische Sortierung | identisch zur §6-Montage: `items` nach `item_id`, `relationships` nach `(relationship_id, canonical_json(rel))` (Tie-Breaker, Rev 1.6), `item_evidence` nach `(item_id, evidence_id, relation)`, `evidence` nach `evidence_id`; `task` als Einzel-Dict |
| JSON-Invariante | `validate_conflict_snapshot` (Schritt 3b) garantiert JSON-kompatible Dicts vor der Hash-Bildung; `canonical_json` (`sort_keys`, kompakte Separatoren) macht die Serialisierung deterministisch |
| Zusatz-Provenienz | `results` über `_result_doc` (unveränderte Phase-7.3-Funktion) — deckt jedes `SimulatedChangeResult`-Feld ab (12 Felder inkl. `not_verified`-Records und optionalem `proposal`-Record mit 6 Feldern) |
| Serialisierungsverbote | kein `repr()`, keine Zeitstempel als künstliches Salt, kein Zufall, keine Objektidentität, kein `PYTHONHASHSEED`-Einfluss — ausschließlich kanonisches JSON + SHA-256 (`request_hash`, `canonical.py:16-23`) |
| Read-only | die Hash-Bildung liest ausschließlich die Deepcopy-Dicts; sie verändert keine hypothetischen Zustandsdaten |
| Hash-Domain | `"rsm.phase7.hypothetical_state.v1"` — eigener Domain-String, keine Kollision mit `simulation_id`-v1/v2 oder `hypothetical_analysis`-Domains |
| Abgrenzung | `task_id` und Snapshot-Provenienz werden nicht als zusätzliche, separate Fingerprint-Felder aufgenommen — `task_id` ist bereits Bestandteil der vollständig gehashten `task`-Komponente; die Snapshot-Provenienz wird separat als Identitätsachse im `analysis_id`-Dokument geführt. Ebenfalls nicht enthalten: `post_evaluation` (separater Report mit eigener `report_id`), `limitations`, `simulation_id`. **Kein** neues Identitätsfeld; `_result_doc` wird unverändert wiederverwendet |

**Vollständigkeitsargument (Rev 1.5, präzisiert 1.6):** Master §11.8 verlangt, dass der Fingerabdruck „den analysierten hypothetischen Zustand eindeutig identifizieren". Die fünf `_CanonicalSnapshot`-Komponenten enthalten vollständig und ausschließlich den Zustand, auf dem `validate_conflict_snapshot` und `run_conflict_analysis` tatsächlich arbeiten — es ist keine feldbasierte Projektion, sondern die vollständige Dict-Struktur. Damit gilt: **`results_fingerprint` identifiziert den vollständigen finalen hypothetischen Zustand**. Die Eindeutigkeit der kanonischen Zustandsrepräsentation wird durch vollständige Feldaufnahme und deterministische Kanonisierung sichergestellt; unterschiedliche kanonische Zustandsdokumente ergeben unterschiedliche Fingerprints unter der kryptografischen Kollisionsannahme von SHA-256 (eine Kollision ist theoretisch nicht mathematisch ausgeschlossen). `analysis_id` enthält den Fingerprint als Achse und identifiziert damit das Analyseartefakt **einschließlich** der Identität des analysierten Zustands — die D45-Struktur bleibt unverändert.

**Identitätsvertrag (Rev 1.5, verbindlich):**

- `results_fingerprint` → Identität des vollständigen finalen hypothetischen Zustands (unter der SHA-256-Kollisionsannahme, siehe Vollständigkeitsargument).
- Unterschiedliche finale hypothetische Zustände → unterschiedliche kanonische Zustandsdokumente → (unter der SHA-256-Kollisionsannahme) unterschiedliche Fingerprints → (bei sonst identischen Achsen) unterschiedliche `analysis_id`.
- `analysis_id` bleibt die Identität des Analyseartefakts gemäß D45 (Provenienz, Regelidentität, `results_fingerprint`, `ConflictReport`), enthält aber über den Fingerprint die Identität des analysierten Zustands.
- Die `ConflictReport`-Findings allein sind **keine** vollständige Zustandsrepräsentation — sie bleiben ein eigenes DOC-Feld.
- Verbleibende Identitätsgrenze: die `analysis_id` identifiziert weder den Python-Code der Regel-Callables (nur deklarierte `(rule_id, rule_version)`, §8.1) noch Eingaben außerhalb der DOC-Achsen (`policies`/`post_evaluation`, die ursprünglichen `changes`/`proposals`-Objekte — ihre Wirkung ist über `results` und den Zustand erfasst).

## 10. Simulation-ID v1/v2 (verbindlich)

### 10.1 v1 — `conflict_rules=None` (unverändert)

```python
DOC_V1 = {
    "domain": "rsm.phase7.simulation_id.v1",
    "task_id": ...,
    "snapshot_source": ...,
    "snapshot_sequence": ...,
    "simulation_checks_version": ...,
    "results": [...],
    "post_evaluation_report_id": ...,
    "limitations": [...],
}
```

- Exakt das bestehende Dokument — **kein** `hypothetical_analysis_id`-Feld, auch nicht mit `null`.
- `limitations` enthält `"downstream analyses not recomputed"` (recalc deaktiviert).
- `simulation_id = "simulation:" + request_hash(DOC_V1)` — byte-identisch zum Rev-1.24-Verhalten.

### 10.2 v2 — `conflict_rules=()` oder `(…)`

```python
DOC_V2 = {
    "domain": "rsm.phase7.simulation_id.v2",
    "task_id": ...,
    "snapshot_source": ...,
    "snapshot_sequence": ...,
    "simulation_checks_version": ...,
    "results": [...],
    "post_evaluation_report_id": ...,
    "limitations": [...],
    "hypothetical_analysis_id": analysis_id,   # analysis_id des Wrappers
}
```

- `hypothetical_analysis_id` ist der vollständige `analysis_id`-String (inkl. `"hypothetical_analysis:"`-Präfix).
- `limitations` enthält `"hypothetical conflict analysis recomputed"` statt `"downstream analyses not recomputed"` (§11).
- Die v2-ID deckt den hypothetischen Analyseinhalt **indirekt vollständig** ab: `analysis_id` hasht Report-Inhalt + Regelidentität + Zustands-/Ergebnis-Fingerprint + Provenienz.

### 10.3 v1/v2-Gegenüberstellung

| Aspekt | v1 (`None`) | v2 (Recalc) |
|---|---|---|
| Domain | `rsm.phase7.simulation_id.v1` | `rsm.phase7.simulation_id.v2` |
| Felder | 8 Felder (unverändert) | 9 Felder = v1 + `hypothetical_analysis_id` |
| `limitations`-Inhalt | enthält negatives Literal | enthält positives Literal |
| Report-Feld `hypothetical_analysis` | `None` | `HypotheticalAnalysisReport` |
| Warum getrennt? | v1-Dokument darf nicht um ein `null`-Feld wachsen (Master); ID-Raum bleibt stabil | v2 deckt neues Report-Feld ab, ohne v1-Semantik zu verändern |
| Warum v2 den Inhalt abdeckt? | — | `hypothetical_analysis_id` → `analysis_id` → kompletter Analyse-DOC (findings, Regeln, hypothetischer Zustand, Ergebnisliste, Provenienz) |

## 11. Limitations (verbindlich)

```python
limitations = {_LIMITATION_NO_GUARANTEE}
if hypothetical_analysis is None:
    limitations.add(_LIMITATION_ANALYSES)                    # "downstream analyses not recomputed"
else:
    limitations.add(_LIMITATION_ANALYSES_RECOMPUTED)         # "hypothetical conflict analysis recomputed"
if any(result.proposal is not None for result in results):
    limitations.add(_LIMITATION_PROPOSAL_BASIS)
```

| Zustand | `limitations` | Begründung |
|---|---|---|
| `conflict_rules=None` | `downstream analyses not recomputed` + `keine ausführbarkeits- oder freigabegarantie` (+ optional `vorschlagsbasis…`) | Rekalc deaktiviert — ehrlich |
| Rekalc erfolgreich (`()` oder Regeln) | `hypothetical conflict analysis recomputed` + `keine ausführbarkeits- oder freigabegarantie` (+ optional `vorschlagsbasis…`) | Rekalc lief — positives Literal statt negativem; **unabhängig von Findings-Anzahl** |
| Rekalc fehlgeschlagen | — | kein Report |

**Entscheidung positives Literal:** `_LIMITATION_ANALYSES_RECOMPUTED = "hypothetical conflict analysis recomputed"` wird **aufgenommen** — es ist deterministisch, inhaltsbasiert (kein Findings-Bezug), Teil des v2-Kanondokuments über `limitations`, und macht den Ausführungszustand für reine `limitations`-Leser eindeutig. Kein Literal bei `findings == ()`-Sonderfall — die Limitations beschreiben den **Ausführungszustand**, nicht das Ergebnis.

## 12. Fehlervertrag und Fehlerpriorität (verbindlich)

### 12.1 Fehler-Mapping

| Pfad | Fehler | Verhalten |
|---|---|---|
| `prepare_rules(conflict_rules)` | `ValidationError` (nicht iterierbar, Vertragsverletzung, Duplikat-`rule_id`) | vor Simulationsbeginn; kein Report |
| `validate_conflict_snapshot(hyp_canonical)` | `IntegrityViolation` (Feldmengen, JSON-Invariante, Referenzen, Task-Isolation) | propagiert; kein Report |
| `run_conflict_analysis` — Regel-`evaluate` wirft | `RuleEvaluationError` (mit `rule_id`/`rule_version`/`raise from exc`) | propagiert; kein Report |
| `run_conflict_analysis` — Finding-/Referenzverstoß | `ValidationError` | propagiert; kein Report |
| Unerwartete interne Fehler in der Analyse-Pipeline (Montage, ID-Berechnung) | `SimulationError(None, None)` | analog `simulation_id`-Block (`simulation.py:320-321`) |
| Simulationsfehler (`_process_change`) | `SimulationError`/`IntegrityViolation`/`ValidationError` (bestehend) | **propagieren vor** jeder Rekalculation — Analyse läuft nie auf unvollständigem Zustand |
| `post_evaluation`-Fehler | `ValidationError`/`IntegrityViolation`/`PolicyEvaluationError` (unverändert) | propagieren vor Rekalculation |

**Keine** pauschale Fehlerumwandlung: `RSMError`-Subklassen propagieren unverändert; nur unerwartete Nicht-`RSMError`-Exceptions im Analysepfad werden in `SimulationError` gekapselt (`raise ... from exc` erhält Ursache). **Kein** Report mit `hypothetical_analysis=None` nach fehlgeschlagener Rekalculation — der gesamte Aufruf scheitert atomar (Report wird nicht konstruiert).

### 12.2 Fehlerpriorität (deterministisch)

```
Phase A — Eingangsvertrag (vor Snapshot-Ladung):
  1. changes/proposals-Materialisierung   → ValidationError
  2. policies-Materialisierung             → ValidationError
  3. conflict_rules → prepare_rules        → ValidationError   (neu)
Phase B — Snapshot & Änderungskontrakt:
  4. _load_snapshot                        → ValidationError/IntegrityViolation
  5. Proposal-Mapping/_validate_changes    → ValidationError
Phase C — Simulation:
  6. _process_change je Change             → SimulationError/IntegrityViolation/...
Phase D — Post-Evaluation (optional):
  7. evaluate_policy                       → ValidationError/IntegrityViolation/PolicyEvaluationError
Phase E — Rekalculation (nur wenn registered_rules is not None):
  8. _CanonicalSnapshot-Montage            → (unerwartet → SimulationError)
  9. validate_conflict_snapshot            → IntegrityViolation
 10. run_conflict_analysis                 → RuleEvaluationError/ValidationError
 11. results_fingerprint/analysis_id       → (unerwartet → SimulationError)
 12. simulation_id/Report-Montage          → (unerwartet → SimulationError)
```

- **Regelvalidierung vor Simulationsbeginn** (Phase A, Schritt 3): fehlerhafte Regeln werden erkannt, bevor irgendetwas simuliert wird — auch wenn die Analyse erst am Ende läuft.
- **Simulationsfehler vor Rekalculation** (Phase C vor E): eine fehlgeschlagene Simulation erzeugt nie einen Analyseversuch.
- **Integrität vor Detection** (Schritt 9 vor 10): `validate_conflict_snapshot` ist Pflicht-Gate — analog `core.analyze_conflicts`/`analyze_historical_conflicts`, die `validate_conflict_snapshot` ebenfalls vor `run_conflict_analysis` aufrufen.
- **Bei mehreren fehlerhaften Eingaben:** der früheste Fehler der Phasen A→E gewinnt; innerhalb einer Phase gilt die Aufzählungsreihenfolge. Alle Phasen-A-Fehler sind `ValidationError` — die Priorität ist deterministisch, aber vom Fehlertyp her nicht immer unterscheidbar (bewusst: keine stillen Defaults, sondern Vertragsverletzung).

## 13. Read-only und Sicherheitsgrenzen (verbindlich)

- Die Rekalculation liest ausschließlich die Deepcopy-Dicts `hyp_*` im Speicher — **keine** Datenbankoperation, kein Storage-Adapter-Aufruf, keine neue Modulabhängigkeit zu `sqlite3`/`rsm.storage`.
- `simulation.py` importiert `conflicts`; `conflicts.validate_conflict_snapshot` importiert `core._validate_analysis_relationships` lazy (Phase-6-Bestehensdetail) — die **bestehende Core-Abhängigkeit bleibt bestehen**. `core.py` deklariert `sqlite3`/`SQLiteStore` ausschließlich unter `TYPE_CHECKING` bzw. als lokalen Funktionsimport in `link_evidence()`; dadurch führt der Analysepfad keine *zusätzliche* Storage-/SQLite-Modulabhängigkeit ein und keine DB-Operation aus. Zu beachten: `rsm/__init__.py` lädt `core`, `storage` und `sqlite3` bereits beim normalen Package-Import — das ist unabhängig vom Analysepfad und keine T2-Änderung. Der lokale `sqlite3`-Import in `link_evidence()` bleibt unverändert. Es gibt keine neue Analyseimplementierung und keinen Storage-Adapter-Aufruf.
- Keine Events, keine Persistenz, kein Replay, kein Snapshot-Write, keine Core-Mutation, keine Approval-Änderung.
- Keine automatische Konfliktauflösung — `run_conflict_analysis` detektiert nur; `findings` sind Daten, keine Aktionen.
- Keine automatische Policy-Reevaluation — `post_evaluation` bleibt separater, optionaler Schritt.
- `TRANSITION_ITEM`-Fortschreibung bleibt die einzige Zustandsänderung (hypothetisch); die Rekalculation mutiert **nichts** — weder `hyp_*` noch Irgendwas.
- Core-Ausführungsautorität (`apply_transition` & Co.) bleibt unangetastet.

## 14. Determinismusvertrag

| Garantie | Mechanismus |
|---|---|
| Identische definierte Eingaben → identische `analysis_id` | kanonisches JSON + SHA-256 über vollständiges DOC — präzisiert (Rev 1.4/1.5): identische Ausgangsprovenienz, identischer finaler hypothetischer Zustand, identische Simulationsresultate, identische deklarierte Regelidentitäten und identische `ConflictReport`-Inhalte |
| Identische Eingaben → identische `simulation_id` | v1/v2-Dokumente vollständig deterministisch |
| Unterschiedliche Eingabereihenfolge der `conflict_rules` → identische `conflict_rules_identity` | `prepare_rules`-Sortierung `(rule_id, rule_version)` |
| Identische Regeln, unterschiedliche Findings → unterschiedliche `analysis_id` | `conflict_report.findings` im DOC |
| Unterschiedliche finale Ergebnisse **oder hypothetische Zustände** → unterschiedliche `analysis_id` | `results_fingerprint` hasht vollständigen Zustand + Ergebnisse; Eindeutigkeit unter der SHA-256-Kollisionsannahme (Rev 1.5/1.6) |
| `conflict_rules=None` → unveränderte v1-Identität | v1-Dokument byte-identisch |
| `findings == ()` → deterministische `analysis_id` | leeres `findings`-Array ist kanonisch |
| Reproduzierbarkeit der Analyseergebnisse (Rev 1.4) | **Voraussetzung:** die verwendeten Regel-Callables arbeiten für identische Eingaben deterministisch. Nicht deklarierte externe Einflüsse (Zufall, Uhrzeit, externe Zustände, nichtdeterministische Berechnungen) können unterschiedliche Findings und damit unterschiedliche `analysis_id` erzeugen — die ID identifiziert das tatsächlich erzeugte Artefakt, nicht den Callable-Code oder die Ausführungsumgebung |
| Prozessübergreifende Reproduzierbarkeit | nur innerhalb der deterministischen Annahmen: keine Uhrzeit, kein Zufall, kein `repr()`, keine Dict-Reihenfolge, keine Objektidentität, kein `PYTHONHASHSEED`-Einfluss (nur kanonisches JSON) — **zusätzlich** deterministische Regel-Callables erforderlich (siehe Zeile „Reproduzierbarkeit der Analyseergebnisse") |

**Identitätsgrenze (Rev 1.5, verbindlich):** `results_fingerprint` identifiziert den vollständigen finalen hypothetischen Zustand; `analysis_id` identifiziert das Analyseartefakt einschließlich der Identität des analysierten Zustands (siehe §9). Es bleibt bei der Artefaktidentität: die ID repräsentiert weder den Python-Code der Regel-Callables (nur deklarierte `(rule_id, rule_version)`, §8.1) noch Eingaben außerhalb der DOC-Achsen (`policies`/`post_evaluation`, die ursprünglichen `changes`/`proposals`-Objekte).

## 15. Vollständige Testmatrix

### 15.1 Eingabesemantik

| # | Szenario | Erwartung |
|---|---|---|
| T2-E-01 | `conflict_rules` weggelassen / `None` | `hypothetical_analysis is None`; `limitations` enthält negatives Literal; `simulation_id` = v1-Wert (Referenz: Aufruf ohne Parameter gegen 1.24-Verhalten) |
| T2-E-02 | `conflict_rules=()` | Wrapper present, `analysis_kind="conflict_detection"`, `hypothetical=True`; `conflict_rules_identity == []`; `limitations` enthält positives Literal; `simulation_id` v2 |
| T2-E-03 | `conflict_rules=(gültige Regel,)` | Wrapper present; Findings = Marker + Regel-Findings sortiert |
| T2-E-04 | `conflict_rules=42` (nicht iterierbar) | `ValidationError` vor Snapshot-Ladung |
| T2-E-05 | Regel ohne `evaluate` / `rule_id` leer / `rule_version=0` | `ValidationError` via `prepare_rules` |
| T2-E-06 | Zwei Regeln mit gleicher `rule_id`, unterschiedlicher `rule_version` | `ValidationError` (Duplikat-`rule_id`) |
| T2-E-07 | `conflict_rules` als Generator | `prepare_rules` materialisiert einmal; identisches Ergebnis wie Liste |
| T2-E-08 | Regelreihenfolge vertauscht (zwei gültige Regeln) | identische `conflict_rules_identity`, identische `analysis_id` |

### 15.2 Analyse

| # | Szenario | Erwartung |
|---|---|---|
| T2-A-01 | Snapshot ohne Marker, `conflict_rules=()` | `findings == ()`; Wrapper trotzdem present |
| T2-A-02 | Snapshot mit CONTRADICTS-Relationship, `conflict_rules=()` | Marker-Finding `EXPLICIT_CONTRADICTION_MARKER`/`CONTRADICTS_RELATIONSHIP` ohne `rule_id` |
| T2-A-03 | Regel liefert `RuleFinding` | `RULE_BASED_INCOMPATIBILITY` o. ä. mit `rule_id`/`rule_version`, `detection_basis="EXTERNAL_RULE"` |
| T2-A-04 | TRANSITION_ITEM ändert `status` → Regel-Finding ändert sich | `analysis_id` unterscheidet sich vom Aufruf ohne Statusänderung (gleiche Regeln) |
| T2-A-05 | `state_advanced=False`-Change | hypothetischer Zustand unverändert → identisches Konfliktergebnis |
| T2-A-06 | `validate_conflict_snapshot` auf hyp-Zustand | bei manipuliertem `hyp_items`-Eintrag (z. B. `version` nicht int) → `IntegrityViolation` — nur per Test-Injektion erreichbar, Pipeline selbst konsistent |

### 15.3 Identität

| # | Szenario | Erwartung |
|---|---|---|
| T2-I-01 | identischer Aufruf zweimal | identische `analysis_id`, `simulation_id`, `conflict_report`-Inhalte |
| T2-I-02 | `conflict_rules=None` vs. `()` | verschiedene `simulation_id` (v1 vs. v2); `None`-Aufruf byte-identisch zum 1.24-Verhalten |
| T2-I-03 | DOC-Inhalt prüfen | `analysis_id`-DOC enthält **kein** `simulation_id`-Feld; v2-DOC enthält `hypothetical_analysis_id` |
| T2-I-04 | Regel `rule_version` 1→2 (neue Rule-Definition) | andere `conflict_rules_identity` → andere `analysis_id` |
| T2-I-05 | gleiche Regeln, anderes `changes`-Ergebnis | anderer `results_fingerprint` → andere `analysis_id` |
| T2-I-06 | leere `changes=()` + `conflict_rules=()` | deterministische `analysis_id` (`results: []`) |
| T2-I-07 | Sortierung der Findings im `ConflictReport` (ausschließlich bestehender Phase-6-Vertrag) | mehrere Findings mit unterschiedlichen `_finding_sort_key`-Schlüsseln erzeugen und `run_conflict_analysis` ausführen; `ConflictReport.findings` entspricht exakt der `_finding_sort_key`-Reihenfolge; Wiederholung mit äquivalenter Eingabe in anderer Reihenfolge (soweit die Phase-6-Regelverträge dies zulassen) ergibt identische Finding-Reihenfolge und identischen Report-Inhalt — keine neue Sortierlogik, geprüft wird nur der bestehende Vertrag |
| T2-I-08 | `Snapshot` mit permutierter Eingabereihenfolge (gleiche Items/Relationships/Evidence/Links) | identische kanonische Analysegrundlage, Findings, `results_fingerprint`, `analysis_id`, `simulation_id` v2 |
| T2-I-09 | `ContextObject` mit permutierter Wrapper-Reihenfolge (gleicher Inhalt) | identisch zu T2-I-08; deckt `_canonical_from_context_object`-Pfad ab |
| T2-I-10 | `HistoricalContextObject` mit permutierter/in äquivalenter Darstellung (gleicher Inhalt) | identische kanonische Analysegrundlage, Findings, `results_fingerprint`, `analysis_id`, `simulation_id` v2; deckt `canonical_from_historical`-Pfad ab |
| T2-I-11 | Identitätsvertrag (Rev 1.5): zwei Snapshots A/B mit identischer Ausgangsprovenienz, identischen Änderungen und identischen deklarierten Konfliktregeln; die finalen hypothetischen Zustände unterscheiden sich ausschließlich in einem nicht durch `_result_doc` erfassten Feld (z. B. `content`-Wert eines Items) | nachweislich unterschiedliche hypothetische Zustände; **identische** `SimulatedChangeResult`-Listen; **identische** `ConflictReport`-Inhalte; **unterschiedliche** `results_fingerprint`-Werte; **unterschiedliche** `analysis_id`-Werte — prüft die vollständige Zustandsidentität gemäß Master §11.8. Vollständiger Testvertrag siehe unten |
| T2-I-12 | Regel mit identischer deklarierter `(rule_id, rule_version)`, aber nichtdeterministischem `evaluate` (z. B. rotierende Findings) | unterschiedliche `analysis_id` genau dann, wenn der `conflict_report`-Inhalt abweicht; identische Findings → identische ID (abhängig vom tatsächlichen Analyseergebnis, nicht vom Callable-Code) |
| T2-I-13 | Zustandsdifferenz in genau einer der fünf `_CanonicalSnapshot`-Komponenten (jeweils separat: unverändertes Item-Feld, Relationship, Item-Evidence-Link, Evidence-Datensatz, Task-Feld) | jede Einzelabweichung erzeugt einen anderen `results_fingerprint` und damit eine andere `analysis_id` (bei sonst identischen Achsen) |
| T2-I-14 | Permutation der Eingabe-Reihenfolgen (Snapshot/ContextObject-Historie, soweit kanonisch äquivalent) | identische kanonisch sortierten Komponenten → identischer `results_fingerprint`, identische `analysis_id` — die Sortierung beseitigt Reihenfolgeeinflüsse (inkl. `canonical_json`-Tie-Breaker für `relationship_id`-Duplikate, Rev 1.6) |
| T2-I-15 | Zwei Relationships mit identischer `relationship_id`, aber unterschiedlichem weiteren Feld; zwei Eingaben enthalten dieselben Datensätze in unterschiedlicher Reihenfolge (Rev 1.6) | beide Eingaben bestehen die bestehende Snapshot-Validierung; kanonisch sortierte Relationship-Listen identisch; vollständiger hypothetischer Zustand, `results_fingerprint` und (bei identischen übrigen Achsen) `analysis_id` identisch — der `canonical_json`-Tie-Breaker macht die Sortierung auch bei `relationship_id`-Duplikaten deterministisch |
| T2-I-16 | Gegenfall zu T2-I-15: bei identischer Ausgangsprovenienz wird genau ein Feld eines Relationship-Datensatzes verändert (Rev 1.6) | kanonische Zustandsrepräsentation unterscheidet sich; `results_fingerprint` und (bei ansonsten identischen Achsen) `analysis_id` unterscheiden sich |

**T2-I-11 Testvertrag (verbindlich):**

1. Zwei Ausgangssituationen A und B mit identischer Ausgangsprovenienz erzeugen.
2. Identische Änderungen und identische deklarierte Konfliktregeln verwenden.
3. Die finalen hypothetischen Zustände müssen sich nachweislich in mindestens einem Feld unterscheiden, das `_result_doc` nicht erfasst (geeignetes Differenzbeispiel: `content`-Wert eines Items).
4. Die `SimulatedChangeResult`-Listen müssen identisch sein.
5. Die `ConflictReport`-Inhalte müssen identisch sein.
6. Die `results_fingerprint`-Werte müssen sich **unterscheiden**.
7. Die `analysis_id`-Werte müssen sich **unterscheiden**.
8. Die unterschiedliche Natur der hypothetischen Zustände muss im Test explizit nachgewiesen werden — ein bloßer Vergleich künstlich veränderter Hash-Dokumente genügt nicht.

**Erwartung:** unterschiedliche `analysis_id` bei identischem Ergebnis- und Befund-Inhalt, aber nachweislich unterschiedlichem hypothetischem Zustand — der Test prüft die vollständige Zustandsidentität des Fingerabdrucks gemäß Master §11.8.

### 15.4 Fehler

| # | Szenario | Erwartung |
|---|---|---|
| T2-F-01 | `conflict_rules` mit verletzender Regel **und** ungültiger `changes`-Sequenz | `ValidationError` (beide Phase A; Reihenfolge deterministisch: `changes` zuerst) — ein Fehler, kein Report |
| T2-F-02 | Regel-`evaluate` wirft Exception | `RuleEvaluationError` propagiert; **kein** `SimulationReport` |
| T2-F-03 | `hyp_canonical` strukturell inkonsistent (Test-Injektion) | `IntegrityViolation`; kein Report |
| T2-F-04 | Simulation schlägt fehl (`MATRIX_INVALID` reicht nicht — das ist Report-Daten; echter `SimulationError`-Pfad) | Fehler vor Phase E; keine Analyse |
| T2-F-05 | `request_hash` wirft (monkeypatch, Test) | `SimulationError`; `raise ... from exc` |
| T2-F-06 | Fehlerhafte `conflict_rules` **und** strukturell beschädigter Snapshot | `ValidationError` aus `prepare_rules` (Phase A vor `_load_snapshot`) — die Validierungspräzedenz wird geprüft, nicht nur der Fehlertyp |
| T2-F-07 | `post_evaluation` (`evaluate_policy`) löst während der Simulation eine Exception aus, bevor die hypothetische Conflict Detection ausgeführt wird (Rev 1.7) | kein erfolgreicher `SimulationReport`; die Rekalculation wird nicht aufgerufen; kein `HypotheticalAnalysisReport`; die Exception propagiert gemäß bestehendem Vertrag (`RSMError`-Subklassen wie `ValidationError`/`IntegrityViolation`/`PolicyEvaluationError` unverändert, unerwartete Nicht-`RSMError` → `SimulationError`, §12.1/§12.2 Phase D vor E); keine persistenten Änderungen, kein stiller Fallback, kein Teilbericht. Propagationsbasis: bestehender Test `test_post_evaluation_error_propagates` (`tests/test_phase7_3.py:717-724`); T2-spezifisch wird nur ergänzt, dass die Phase-E-Rekalculation nicht erreicht wird |

### 15.5 Read-only

| # | Szenario | Erwartung |
|---|---|---|
| T2-R-01 | Snapshot-Objekt nach Aufruf vergleichen (deepcopy-vorher/nachher) | unverändert |
| T2-R-02 | Event-Log/Storage-Zustand | keine neuen Events, keine Writes (analog 7.4-Read-only-Audit) |
| T2-R-03 | `hyp_*`-Dicts nach Rekalc | keine Mutation durch Analyse (Findings sind neue Objekte) |
| T2-R-04 | `conflict_rules`-Regel-`evaluate` mit `ConflictAnalysisInput` | erhält eigene Deepcopy (Phase-6-Vertrag) — Mutation durch Regel betrifft nicht `hyp_*` |
| T2-R-05 | Importentkopplung des Rekalculationspfads | keine neue Modulabhängigkeit zu `sqlite3`/`rsm.storage` auf Modulebene des Analysepfads (`simulation`→`policy`→`conflicts`→lazy `core`) und keine DB-Operation. Der Test muss drei Ebenen unterscheiden: (a) Modul-Imports auf Modulebene, (b) funktionale lokale Imports innerhalb von Funktionen (`link_evidence` enthält `import sqlite3` — kein Moduldependency-Nachweis), (c) der normale Package-Import über `rsm/__init__.py`, der `core`/`storage`/`sqlite3` bereits laden darf. Ein pauschaler AST-Walk über **alle** Imports von `core.py` ist ungeeignet, weil er den Funktionsimport fälschlich als Modulabhängigkeit behandelt |

### 15.6 Regression

| # | Szenario | Erwartung |
|---|---|---|
| T2-G-01 | vollständige bestehende Suite | alle bisherigen Tests unverändert grün; bekannte Basis: 450 Tests + 272 Subtests (vor Ausführung gegen Repo-Stand verifizieren) |
| T2-G-02 | `simulate_changes`/`simulate_proposals` ohne `conflict_rules` | Reports byte-identisch zum 1.24-Verhalten inkl. `simulation_id` |
| T2-G-03 | `evaluate_policy`/`validate_approved_proposal` | unverändert |

## 16. Offene Entscheidungen

Keine blockierenden offenen Entscheidungen — der Master delegierte die Details, dieser Draft legt sie fest:

| ID | Frage | Entscheidung |
|---|---|---|
| T2-D-1 | Wrapper-Name | `HypotheticalAnalysisReport` (§3.1) |
| T2-D-2 | `hypothetical`-Feldtyp | `Literal[True]` — nur hypothetische Analysen sind Wrapper-Gegenstand |
| T2-D-3 | Positives Limitations-Literal | ja: `"hypothetical conflict analysis recomputed"` (§11) |
| T2-D-4 | `results_fingerprint`-Domain | `"rsm.phase7.hypothetical_state.v1"`, Inhalt = vollständiger finaler hypothetischer Zustand (alle fünf `_CanonicalSnapshot`-Komponenten) + `_result_doc`-Liste als Ergebnisprovenienz (§9, Master §11.8) |
| T2-D-5 | `conflict_rules`-Validierungszeitpunkt | Phase A Schritt 3, vor `_load_snapshot` (§5.2) |
| T2-D-6 | v2-Domain | `"rsm.phase7.simulation_id.v2"` (Master-vorgegeben, hier bestätigt) |
| T2-D-7 | Fehler-Kapselung Analysepfad | unerwartete Nicht-`RSMError` → `SimulationError(None, None)` (§12.1) |
| T2-D-8 | `SimulationReport`-Feldposition | `limitations` bleibt Pflichtfeld; `hypothetical_analysis` ist letztes Feld mit `= None` (§3.2) — dokumentierte Abweichung zum Master-Listing (§11.5), begründet durch die Dataclass-Default-Regel |
| T2-D-9 | Hypothetische Snapshot-Sortierung | explizit vor `validate_conflict_snapshot` mit Phase-6-Schlüsseln; `relationships` mit `canonical_json`-Tie-Breaker bei `relationship_id`-Duplikaten (Rev 1.6); keine geerbte Sortierannahme, keine neue ID-Eindeutigkeitsprüfung (§6) |
| T2-D-10 | Identitätsgrenze | `results_fingerprint` = Identität des vollständigen finalen hypothetischen Zustands; `analysis_id` = Artefaktidentität über D45-Achsen inklusive Zustandsidentität; Callable-Code und nicht-DOC-Eingaben bleiben außerhalb (§9, §14, Master §11.8) |

**Bewusst nicht entschieden (Master-Vorgabe, nicht revidiert):** T1/T3/T4/T5; Dep/Impact-Recalc; `rsm/analysis.py`-Extraktion (nur falls später nötig); Änderungen an `ConflictReport`/`validate_transition`/Approval-Modell.

**Interpretationsvermerk (Rev 1.5, zu Master §11.8 „eindeutig identifizieren"):** Master §11.8 verlangt ausdrücklich, dass der Fingerabdruck „den analysierten hypothetischen Zustand eindeutig identifizieren". Rev 1.5 setzt diese Anforderung direkt um: `results_fingerprint` hasht den vollständigen finalen hypothetischen Zustand (alle fünf `_CanonicalSnapshot`-Komponenten in kanonischer Sortierung) und erfüllt damit die Master-Formulierung ohne interpretative Abschwächung. Die in Rev 1.2–1.4 dokumentierte Artefaktidentitäts-Auslegung (unterschiedliche hypothetische Zustände können dieselbe `analysis_id` erzeugen) ist damit **verworfen** — sie war mit dem Masterwortlaut nicht vereinbar. Die verbleibende Identitätsgrenze ist ausschließlich die in §9/T2-D-10 dokumentierte: Callable-Code-Identität und Eingaben außerhalb der DOC-Achsen sind nicht Teil der `analysis_id`.

## 17. Abnahmekriterien

1. `conflict_rules=None` → `SimulationReport`-Inhalt und `simulation_id` byte-identisch zum Rev-1.24-Verhalten.
2. `conflict_rules=()` → Wrapper present, `findings` = nur Marker; `simulation_id` v2; positives Literal.
3. `conflict_rules=(…)` → Marker + Regel-Findings in `_finding_sort_key`-Reihenfolge; deterministisch.
4. `analysis_id`-DOC enthält alle Pflichtfelder, kein `simulation_id`; `results_fingerprint` deckt den vollständigen finalen hypothetischen Zustand ab, kanonisch sortiert inkl. `relationship_id`-Tie-Breaker (T2-I-11/T2-I-13/T2-I-14/T2-I-15/T2-I-16); zirkularitätsfreier Identitätsfluss bewiesen.
5. `simulation_id` v1/v2-Dokumente exakt wie §10 spezifiziert; v1 ohne Zusatzfeld.
6. Die in §12.1 definierten Fehlerverträge der drei `conflicts.py`-Funktionen bleiben erhalten. Bekannte `RSMError`-Subklassen propagieren unverändert. Unerwartete Nicht-`RSMError`-Exceptions werden gemäß §12.1 in `SimulationError` gekapselt (`raise ... from exc`). Kein Maskerade-Report — einschließlich des `post_evaluation`-Fehlerfalls vor Rekalculation (T2-F-07).
7. `validate_conflict_snapshot` läuft vor `run_conflict_analysis` auf dem montierten `_CanonicalSnapshot`.
8. Read-only: keine Storage-/SQLite-/DB-Operationen, keine Events, keine Mutationen; der Rekalculationspfad führt **keine neue Modulabhängigkeit** zu `sqlite3`/`rsm.storage` ein und führt keine DB-Operation aus — Modul-, Funktions- und Package-Import-Ebene werden dabei unterschieden (`rsm/__init__.py` darf `core`/`storage`/`sqlite3` bereits laden); die bestehende Core-Abhängigkeit über den lazy Validator bleibt bestehen — per Audit-Test (T2-R-05) belegt.
9. Volle Regression: alle bestehenden Tests unverändert grün + neue T2-Matrix grün.
10. Keine neue transitive Storage-/SQLite-Modulabhängigkeit und keine DB-Operation auf T2-Pipeline-Ebene; `simulation.py` importiert weder `core` noch `storage`; `conflicts.py` nur wiederverwendet; keine neue Analyseimplementierung.

## 18. Änderungs- und Revisionshistorie

| Revision | Änderung |
|---|---|
| 1.0 | Erstentwurf: vollständige T2-Spezifikation gemäß Master Rev 1.25 §11.8 und delegierten Details; Status `DESIGN DRAFT – NOT APPROVED`. |
| 1.1 | Audit-Korrektur AUD-01..04: `core.py` von Modulebene-`sqlite3`/`storage`-Imports befreit (Variante C), explizite Sortierung des hypothetischen `_CanonicalSnapshot`, eindeutige `SimulationReport`-Signatur, Artefaktidentitäts-Klarstellung; Master Rev 1.25 unverändert. |
| 1.2 | Audit-Korrektur D-1..D-6: Importentkopplung präzisiert (keine neue Modulabhängigkeit, kein DB-Zugriff; Package-`__init__`-Ladung dokumentiert, Testmethode in T2-R-05 definiert), Identitätsgrenze in §9 korrigiert und Interpretationsvermerk zu Master §11.8 „eindeutig identifizieren" in §16 ergänzt, `SimulationReport`-Feldreihenfolge-Abweichung dokumentiert (§3.2, T2-D-8), Testmatrix um fünf Fälle ergänzt (T2-I-10..12, T2-F-06, T2-R-05), `relationship_id`-Duplikat-Einschränkung in §6, `get_type_hints`-Hinweis in §2; Master Rev 1.25 unverändert. |
| 1.3 | Gezielte Korrektur zweier Spezifikationswidersprüche: §8.2 — Report-Inhalt als Analyseergebnis, nicht als Zustandsabbildung (Konsistenz mit §9-Artefaktidentität); §17.6 — Fehlervertrag an §12.1 angeglichen (`RSMError`-Propagierung vs. `SimulationError`-Kapselung von Nicht-`RSMError`); Master Rev 1.25 unverändert. |
| 1.4 | Präzisierungen: §14 — Determinismusgarantie auf deklarierte Achsen und deterministische Regel-Callables eingeschränkt (keine uneingeschränkte Reproduzierbarkeit); §8.1 — Versionsunveränderlichkeit als deklarierte Invariante des T2-Regelvertrags statt „Master-Festlegung, rekonstruiert"; T2-I-07 — `n/a`-Eintrag durch ausführbaren Sortiervertrag ersetzt; T2-I-11 — Identitätsgrenze als konkreter Testvertrag mit Zustandsdifferenz-Nachweis; Master Rev 1.25 unverändert. |
| 1.5 | Normative Korrektur der Zustandsidentität gemäß Master §11.8/D45: `results_fingerprint` hasht nun den vollständigen finalen hypothetischen Zustand (alle fünf `_CanonicalSnapshot`-Komponenten, kanonisch sortiert) plus `_result_doc`-Liste als Ergebnisprovenienz — neue Hash-Domain `"rsm.phase7.hypothetical_state.v1"`; §9/§14 neu formuliert (unterschiedliche Zustände → unterschiedliche Fingerprints/`analysis_id`), §8.2/§8.3/§16/§17 abgeglichen, §8.1 Deduplizierungs-Formulierung korrigiert; T2-I-11 umgeschrieben, T2-I-13/T2-I-14 ergänzt; D45-Struktur, `analysis_id`/`simulation_id` v1/v2-Domains und alle übrigen Vertragsentscheidungen unverändert; Master Rev 1.25 unverändert. |
| 1.6 | Relationship-Kanonisierung deterministisch geschlossen: Sortierschlüssel für `relationships` um `canonical_json(rel)`-Tie-Breaker ergänzt (§6, Tabelle, §9) — Aufhebung der Rev-1.2-Einschränkung „vollständige Kanonisierung nicht garantiert" bei doppelten `relationship_id`; SHA-256-Garantie in §9/§14 präzisiert (Eindeutigkeit der kanonischen Zustandsrepräsentation vs. kryptografische Kollisionsannahme); Testmatrix um T2-I-15 (Duplikat-Permutation) und T2-I-16 (Feldänderungs-Gegenfall) ergänzt; §16 T2-D-9 und §17.4 abgeglichen; keine neue Relationship-Validierung, keine Deduplizierung; Master Rev 1.25 unverändert. |
| 1.7 | Audit-Nachkorrektur (PASS_WITH_WARNINGS, Befunde W-1..W-3): §9-Abgrenzung präzisiert (`task_id` ist Teil der gehashten `task`-Komponente; keine separaten Fingerprint-Felder für Provenienz/`task_id`); §6-Revisions-Tags aktualisiert; T2-F-07 ergänzt (`post_evaluation`-Fehler vor Rekalculation, mit Referenz auf Bestands-Test `test_post_evaluation_error_propagates`); §17.6 abgeglichen; keine Vertragsänderung; Master Rev 1.25 unverändert. |
