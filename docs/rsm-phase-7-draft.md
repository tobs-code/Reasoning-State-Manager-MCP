# RSM Phase 7 – Explicit Policy & Decision Layer

## 1. Ziel und Abgrenzung

Phase 7 führt eine eigenständige, deterministische Policy- und Decision-Ebene ein. Sie interpretiert vorhandene RSM-Zustände anhand explizit definierter, versionierter Policies und erzeugt nachvollziehbare Bewertungen, hypothetische Simulationsergebnisse und Action Proposals. Vorschlag, Freigabe und Ausführung bleiben drei getrennte Vorgänge; jede tatsächliche Zustandsänderung erfolgt ausschließlich über die bestehenden Core-Operationen.

**Status:** Designentwurf, nicht freigegeben. **Revision 1.25** (Änderungsnachweis: Abschnitt 21).

**BELEGT:** Der Core besitzt eine zentrale Transition-Matrix (`rsm/transitions.py::TRANSITIONS` + `validate_transition`), Evidence-/Reason-Prüfung (`core.py::_validate_transition`, `_validate_refs`), Idempotenz und atomare Schreibtransaktionen (`apply_transition`, `store.transaction`). Phase 3/4 liefern `ContextObject`/`HistoricalContextObject` mit kanonischen Snapshot-Strukturen. Phase 5 liefert `AnalysisResult` (`analysis_id ∈ {"dependencies","impact"}`, `start_item_id`, `results`, `complete` — **kein** `task_id`, **keine** `snapshot_sequence`, **kein** Datensatz der verwendeten `max_depth`/`max_nodes`-Grenzen, verifiziert in `rsm/models.py` und `rsm/traversal.py`). `DependencyResult`/`ImpactResult` tragen `distance` (= Anzahl der Pfadkanten, ≥ 1, Startitem wird nie ausgegeben), `path_item_ids`, `path_relationship_ids` — **kein** `relation_type`-Einzelfeld. Phase 6 liefert `ConflictReport` (`task_id`, `snapshot_source`, `snapshot_sequence`, `findings`, verifiziert in `rsm/models.py`); `ConflictFinding` trägt `conflict_kind`, `detection_basis`, `item_ids`, `relationship_ids`, `evidence_ids`, `context_evidence_ids`, `rule_id`, `rule_version`, `explanation`. Die Phase-6-Kanonisierung enthält `version` in Item-Dicts (`rsm/conflicts.py`, Feldliste der kanonischen Items). Der kanonische Serialisierungsbaustein der Phasen 5/6 ist `json.dumps(..., sort_keys=True, separators=(",",":"), ensure_ascii=False)` + SHA-256 über UTF-8 (`rsm/core.py::_json`/`_request_hash`, verifiziert).

**ABLEITUNG:** Eine Policy-Schicht, die Zustände bewertet und Handlungen vorschlägt, aber niemals selbst schreibt, verstößt gegen kein bestehendes Principle — sofern sie (a) keine Core-Invarianten dupliziert oder umgeht, (b) alle Ergebnisse auf explizite, versionierte Regeln zurückführt und (c) Ausführung strikt über `apply_transition` & Co. laufen lässt. Der kritische Designpunkt ist die **Trennung von Vorschlag, technischer Zulässigkeit, Freigabe und Ausführung** — sie darf an keiner Stelle zu einem impliziten Schreibpfad werden.

### 1.1 Explizit nicht Bestandteil

- automatische Core-Transitions, Statuskaskaden oder Konfliktauflösung;
- Wahrheitseinschätzung von Items oder Evidence;
- LLM-, Agenten-, Provider- oder Plugin-Integration;
- freie Ausführung von Python- oder sonstigem Regelcode (keine DSL-Interpreter, keine Sandbox-Illusion);
- persistente Policy- oder Decision-Events im Core-Event-Log;
- eigene parallele Zustandsverwaltung oder versteckte Datenbankzugriffe;
- automatische Freigabe oder automatische Ausführung;
- Änderungen an Phase-1–6-Verträgen.

## 2. Begriffe und Grundprinzipien

### 2.1 Verantwortungsgrenzen (verbindlich)

| Ebene | Verantwortung | Darf nicht |
|---|---|---|
| **RSM Core** | persistenter Zustand, Invarianten, Transitionen, Versionsprüfung, atomare Änderungen, Event Log/Projektionen | — |
| **Analysis Layer** (Phase 5/6) | Dependency/Impact, Conflict Detection — read-only Ableitungen | schreiben, bewerten |
| **Policy Engine** (Phase 7) | explizite Policies, Evaluation, Vorschläge, Simulation, Decision Reports | in die Core-DB schreiben, Core-Operationen ausführen, Wahrheit beurteilen |
| **Externer Aufrufer** | Ergebnisse prüfen, explizit freigeben oder ablehnen, freigegebenen Vorschlag an den Core übergeben | — |
| **Core-Ausführung** | erneute technische Validierung, Versions-/Snapshot-Prüfung, reguläre Operationen, atomare Persistierung | Policy-Ergebnisse als Autorität missverstehen |

### 2.2 Die vier Zustände einer vorgeschlagenen Aktion (nie vermischen)

1. **Empfohlen** — eine Policy/Regel hat den Vorschlag erzeugt.
2. **Technisch zulässig** — der Core-Vertrag (Transition-Matrix, Versions-, Evidenzregeln) lässt die Operation zu.
3. **Freigegeben** — der Aufrufer hat den konkreten Vorschlag explizit genehmigt.
4. **Ausgeführt** — eine reguläre Core-Operation hat atomar persistiert.

Ein Vorschlag löst durch seine Existenz niemals eine Core-Änderung aus. Ein Approval ist keine Ausführungsgarantie. Ein technischer Validierungserfolg ist keine Policy-Empfehlung.

## 3. Architektur und Verantwortlichkeiten

```text
┌──────────────────────────────────────────────────────────┐
│ Externer Aufrufer                                          │
│  evaluate_policy(..., snapshot=...) → DecisionReport          │
│  simulate_changes(..., snapshot=...) → SimulationReport       │
│  approve(proposal) → Approval (explizit, datengebunden)       │
│  snapshot = core.get_snapshot(task_id)  (Aufrufer-Beschaffung)│
│  validate_approved_proposal(..., snapshot) → Handoff          │
│  (Aufrufer führt apply_transition & Co. selbst aus)           │
└──────────────────────────────────────────────────────────┘
                          │ reads (reguläre Read-APIs)
                          ▼
┌──────────────────────────────────────────────────────────┐
│ Policy Engine (policy.py, intern, SQLite-unabhängig)      │
│  1. Policy-Registrierung (versioniert, deterministisch)    │
│  2. Evaluation über PolicyAnalysisInput (Prädikat-Sicht)   │
│  3. Action-Proposal-Erzeugung (ab 7.2)                     │
│  4. Read-only-Simulation (Transition-Matrix, kein DB)      │
│  5. Decision-Report-Montage                                │
└──────────────────────────────────────────────────────────┘
                          │ konsumiert (kein Schreibpfad)
                          ▼
┌──────────────────────────────────────────────────────────┐
│ RSM Core (core.py, storage.py, transitions.py)            │
│  Snapshot/Context, Analysis (P5), Conflicts (P6),          │
│  propose/apply_transition, Idempotenz, Events, Replay      │
└──────────────────────────────────────────────────────────┘
```

- Die **Policy Engine** ist ein internes, SQLite-unabhängiges Modul (analog `traversal.py`/`conflicts.py`) — keine öffentliche Persistenz, kein direkter DB-Zugriff.
- Sie konsumiert ausschließlich kanonische Eingaben: `Snapshot`/`ContextObject`/`HistoricalContextObject`, `AnalysisResult` (Phase 5), `ConflictReport` (Phase 6) sowie explizite Policy-Definitionen.
- **Freigabe und Ausführung** sind Aufrufer-Akte: Die Engine liefert datierte, versionierte Objekte (`ActionProposal`, `Approval`); geschrieben wird ausschließlich über bestehende Core-Fassaden (`apply_transition`, `create_relationship`, `revoke_relationship`, `change_relationship`, `link_evidence` — jeweils mit `idempotency_key`).

### 3.1 Wiederverwendung bestehender Bausteine

| Vorhanden | Verwendung in Phase 7 |
|---|---|
| `validate_transition(item_type, current, target)` (`transitions.py`) | **nur** Matrix-Ebene hypothetischer Transitionen in der Simulation — unverändert, keine Duplikation |
| `_validate_transition`-Regeln (`core.py`: reason-Pflicht, `FINAL_REQUIRING_SUPPORT`) | von der Simulation **nicht** dupliziert; als `simulated_precondition`-Befunde gegen den Snapshots-Datenstand gemeldet (Abschnitt 11) |
| `propose_transition`/`apply_transition` (`core.py`) | Handoff-Ziel; `expected_version`, `evidence_refs`, `reason`, `idempotency_key` sind der Ausführungsvertrag |
| `get_snapshot`/`reconstruct_context`/`reconstruct_historical_context`/`verify_replay` | Eingabequellen und Reproduzierbarkeit |
| `AnalysisResult` (Phase 5), `ConflictReport`/`ConflictFinding` (Phase 6) | Optionale Analyse-Eingaben der Evaluation (Abschnitt 8) |
| Fehlerklassen (`errors.py`) | `ValidationError`, `IntegrityViolation`, `TaskNotFound`, `ItemNotFound`, `InvalidTransition`, `VersionConflict`, `IdempotencyConflict` — **keine neue Fehlerklasse für Core-Vertragsverletzungen**; `PolicyEvaluationError` nur für Fehler innerhalb der Policy-Auswertung selbst (Abschnitt 13) |
| Kanonisierung/Validierungsmuster (Phase 5/6) | Snapshot-Strukturprüfung, exakte Typen, JSON-Invariante, deterministische Sortierung, Deepcopy-Isolation |
| `prepare_rules`/`validate_conflict_snapshot`/`run_conflict_analysis` (`conflicts.py`, Phase 6) | hypothetische Conflict-Rekalculation auf dem finalen Simulationszustand (7.5-T2, 11.8) — direkte Wiederverwendung, keine Extraktion, keine neue Analyseimplementierung |

### 3.2 Fehlende Schnittstellen (identifizierte Lücken)

- **Keine Policy-Persistenz im Core** — gewollt; Policies werden je Aufruf übergeben (wie `rules` in Phase 6). Entscheidung D2.
- **Keine Approval-Persistenz** — Approval ist ein datiertes Objekt des Aufrufers; die Gültigkeitsprüfung erfolgt bei Übergabe gegen den aktuellen Zustand. Entscheidung D5.
- **Keine Simulations-API im Core** — Simulation ist eine reine Funktion der Policy Engine über kanonischen Daten; sie dupliziert keine Transition-Regeln.
- **Kein Multi-Entity-Apply** — `apply_transition` ist Item-bezogen; Mehrfachausführung ist eine explizite, geordnete Aufrufer-Schleife mit Teilfehler-Semantik (Abschnitt 12.2).
- **`AnalysisResult` ohne Provenienzfelder** — verifiziert: `AnalysisResult` enthält weder `task_id` noch `snapshot_sequence` (`rsm/models.py`). Die Bindung an Task und Snapshot muss daher vom Aufrufer deklariert und von der Engine auf Konsistenz geprüft werden (Abschnitt 8.2).

## 4. Policy Definition und Versionierung [Teilphase 7.1]

### 4.1 Datenmodell (verbindlich, kein DSL)

```python
@dataclass(frozen=True)
class PolicyCondition:
    """Deklarative, evaluierbare Bedingung — festes Prädikaten-Vokabular."""
    predicate: str            # aus dem versionierten Prädikatenkatalog (4.3)
    subject: str              # Subjekt-Typ; muss zur Prädikat-Signatur passen (Abschnitt 5)
    params: dict[str, Any]    # nur JSON-kompatible Werte, parameterspezifikation je Prädikat

@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    rule_version: int
    description: str          # nicht leer, Pflicht
    conditions: tuple[PolicyCondition, ...]   # nicht leer (4.4); Konjunktion
    outcome: str              # Outcome-Vokabular (4.4)
    priority: int | None      # optional, explizites Datenfeld; nie Sortierkriterium

@dataclass(frozen=True)
class Policy:
    policy_id: str
    policy_version: int
    rules: tuple[PolicyRule, ...]
    status: Literal["ACTIVE", "RETIRED"]
```

**Hinweis zur Phasengrenze:** `PolicyRule` enthält in **7.1 kein** `action_template`-Feld. Die Felder `ActionTemplate`/`ActionProposal` und die Proposal-Erzeugung sind vollständig **Teilphase 7.2** (Abschnitt 10). In 7.1 ist das maximal erreichbare Ergebnis eines `SATISFIED`-Outcomes ein `RuleEvaluation`-Eintrag im `DecisionReport`; es entstehen **keine** ActionProposals.

**Kritische Designentscheidung (D1, entschieden):** Es gibt **kein** freies Regelcode-Modell, keine DSL, keinen Interpreter. Bedingungen sind deklarative Prädikate aus einem **versionierten Kernkatalog** (Abschnitt 4.3); `params` sind JSON-Daten, keine Ausdrücke. Damit ist die Evaluierung vollständig deterministisch, prüfbar und frei von Sandbox-Anforderungen.

### 4.2 Identität, Eindeutigkeit, Unveränderlichkeit

- `policy_id`: nicht-leerer `str`, exakt (`type is str`, kein Whitespace-Rand).
- `policy_version`/`rule_version`: `type is int`, ≥ 1 (kein `bool`).
- Eindeutigkeit: `(policy_id, policy_version)` eindeutig pro Aufruf; innerhalb einer Policy `(rule_id, rule_version)` eindeutig. Ein `rule_id` darf in **verschiedenen Versionen derselben Policy** wiederverwendet werden, nicht aber doppelt innerhalb derselben `policy_version`.
- **Unveränderlichkeit veröffentlichter Versionen:** Eine übergebene `Policy`-Instanz wird als unveränderlich behandelt; eine Änderung erzeugt eine neue `policy_version`. `frozen=True` allein schützt nicht vor Mutation verschachtelter `params`-Dicts — die geforderten Schutzmaßnahmen stehen in Abschnitt 15.
- **Deaktivierte Policies (verbindlich, 1.12):** `status="RETIRED"` ⇒ das Policy-Objekt wird bei Registrierung **vollständig strukturell validiert** (identische Regeln wie für `ACTIVE`: unbekannte Prädikate, `subject`-Mismatches, Parameterverträge, doppelte IDs, leere `description`, ungültige `outcome`, leere `conditions` → jeweils `ValidationError`) — es wird **nur von der Evaluation ausgeschlossen** und erscheint im Report als `skipped_policies`-Eintrag mit `policy_id`, `policy_version`, `status="RETIRED"` und Begründung. Begründung: Die Registry aufnimmt nur vertraglich gültige Objekte; ein „ungültiger, aber eh ignorierter" Zustand würde Registrierungsintegrität und Determinismus schwächen — der Statuswert steuert ausschließlich die Evaluations-Teilnahme, nicht die Strukturprüfung.
- **Ungültige/unvollständige Regeln:** jeder Vertragsverstoß (unbekanntes Prädikat, `subject`-Mismatch, fehlende/falsche Parameter, doppelte IDs, leere `description`, ungültiger `outcome`, leere `conditions` — siehe 4.4) → `ValidationError` **vor** jeder Evaluation. Kein stilles Überspringen.

### 4.3 Prädikatenkatalog (versionierter Kern, `POLICY_PREDICATES_VERSION = 1`)

Bedingungen werten ausschließlich Felder der **Predicate-Sicht** aus (Abschnitt 6.1); sie lesen keine Inhalte interpretierend (`content`/`metadata` sind für Prädikate **nicht** adressierbar). Startkatalog (vollständig, keine Erweiterung in Phase 7):

| Prädikat | `subject` | Signatur (`params`) | Bedeutung |
|---|---|---|---|
| `item_status_is` | `item` | `item_id`, `status` | Item hat exakt diesen Status |
| `item_type_is` | `item` | `item_id`, `item_type` | Item hat diesen Typ |
| `item_has_relation` | `item` | `item_id`, `relation_type`, `direction ∈ {source,target,any}` | Item ist Endpunkt einer **aktiven** Relationship dieses Typs |
| `item_has_evidence_relation` | `item` | `item_id`, `relation` | Item hat `item_evidence`-Verknüpfung dieser Relation (SUPPORTS/CONTRADICTS/CONTEXT) |
| `relationship_status_is` | `relationship` | `relationship_id`, `status` | Relationship hat diesen Status (ACTIVE/REVOKED) |
| `task_status_is` | `task` | `status` | Task-Status |
| `conflict_finding_exists` | `conflict` | `conflict_kind`, optional `item_id` | `ConflictReport` enthält einen Befund dieser Art (optional auf Item bezogen) |
| `impact_candidate_exists` | `analysis` | `analysis_ref`, optional `relation_types` | übergebener `AnalysisResult` (`analysis_id="impact"`) enthält mindestens einen Impact-Kandidaten — Semantik vollständig in 8.4 |
| `dependency_distance_lte` | `analysis` | `analysis_ref`, `max_depth` | übergebener `AnalysisResult` (`analysis_id="dependencies"`) enthält mindestens einen Dependency-Pfad mit `distance ≤ max_depth` — Semantik vollständig in 8.4 |

Jedes Prädikat hat eine **exakte Parameterspezifikation** (Pflichtfelder, Typen, erlaubte Werte, erlaubte `subject`-Werte). Unbekannte Prädikate, `subject`-Mismatches oder Parameterverträge → `ValidationError` bei Registrierung. Prädikate sind reine Funktionen über der Predicate-Sicht — keine I/O, keine Zeit, kein Zustand.

**Parameter-Wertebereiche (verbindlich, 1.12):** Die erlaubten Werte der Status-/Typ-Parameter werden den **verifizierten Phase-0–6-Vokabularen** (`rsm/models.py`) entnommen — es werden keine neuen Enum-Werte erfunden:

| Parameter | Erlaubte Werte | Quelle |
|---|---|---|
| `item_status_is.status` | `ItemStatus`-Werte: `ACTIVE`, `UNDER_REVIEW`, `CONFIRMED`, `REJECTED`, `INVALIDATED`, `RESOLVED` | `models.py::ItemStatus` |
| `item_type_is.item_type` | `ItemType`-Werte: `FACT`, `HYPOTHESIS`, `DECISION`, `CONSTRAINT`, `OPEN` | `models.py::ItemType` |
| `item_has_evidence_relation.relation` | `EvidenceRelation`-Werte: `SUPPORTS`, `CONTRADICTS`, `CONTEXT` | `models.py::EvidenceRelation` |
| `relationship_status_is.status` | `ACTIVE`, `REVOKED` | Relationship-Vertrag (`core.py::_relationship`-Validierung) |
| `item_has_relation.relation_type` | `RelationshipType`-Werte: `RELATES_TO`, `DEPENDS_ON`, `REQUIRES`, `CONTRADICTS` | `models.py::RelationshipType` |
| `impact_candidate_exists.relation_types` | nicht-leere Menge von `RelationshipType`-Werten (siehe 8.4) | `models.py::RelationshipType` |
| `task_status_is.status` | Task-Status-Vokabular — aktuell faktisch nur `"ACTIVE"` (Tasks werden ausschließlich damit erzeugt; keine Task-Status-Transition in Phase 1–6); der Parameter ist `type is str` und muss aus dem Task-Status-Vokabular stammen, das ausschließlich der Core erweitert | `core.py` Task-Erzeugung; keine Spec-erfundenen Werte |
| `conflict_finding_exists.conflict_kind` | nicht-leerer `str`; **offenes** Vokabular — `conflict_kind` wird durch die registrierten Phase-6-Regeln (`rule_id`/`rule_version` im Finding) definiert, es gibt kein geschlossenes Kern-Enum; der Parameter matcht exakt gegen `finding.conflict_kind` | Phase-6-Regelvertrag (`ConflictFinding.conflict_kind: str`) |

**Feldnamen-Mapping (verbindlich, 1.12):** Zwischen kanonischem Modell und Predicate-Sicht gibt es **keine** Umbenennung: die Relationship-Whitelist führt den kanonischen Feldnamen `relation_type` (`core.py::_relationship`, DB-Spalte `relation_type`); der Prädikat-Parameter `item_has_relation.relation_type` und das `relation_types`-Parameter von `impact_candidate_exists` bezeichnen **Werte** aus demselben Vokabular, keine Feldnamen. `item_has_relation.direction ∈ {"source","target","any"}` bezieht sich auf `source_item_id`/`target_item_id` der Relationship.

`analysis_ref` ist ein **symbolischer Bezeichner innerhalb der Policy** (z. B. `"dep1"`), der beim Aufruf der Evaluation einem konkreten übergebenen `AnalysisResult` zugeordnet wird (Abschnitt 8.3). Er ist keine ID aus der Datenbank.

### 4.4 Outcome-Vokabular und Regelidentität

`outcome` ∈ `{"REVIEW_SUGGESTED", "CONFIRM_SUGGESTED", "REJECT_SUGGESTED", "INVALIDATE_SUGGESTED", "RESOLVE_SUGGESTED", "NO_ACTION"}` — reine Bewertungssemantik; kein Outcome ist eine Anweisung. Die einzige autoritative Abbildung Outcome→Aktion steht in Abschnitt 10.3 (7.2).

- **Leere `conditions`:** verboten — `ValidationError` bei Registrierung. Begründung: Eine bedingungslose Regel würde bei jedem Task-Zustand feuern; das ist ein zu leichtgewichtiger impliziter Default. Wer eine immer geltende Regel benötigt, muss dies über eine explizite, immer wahre Bedingung (z. B. `task_status_is` auf einen vorhandenen Status) ausdrücken. *Entschieden, nicht offen.*
- **`priority`:** optionales Datenfeld; die Prüfung ist `type(priority) is int` (und `priority ≥ 1`), sodass `bool`-Werte (`type(True) is bool`) sowie `float`/`str` explizit `ValidationError` sind. `priority` wird im Report offengelegt, ist **kein** Sortier- und **kein** Auswahlkriterium (Abschnitt 7.4, 9). Es dokumentiert eine fachliche Einschätzung des Policy-Autors; die Engine trifft keine Rangfolge-Entscheidung daraus.

## 5. Subject-Semantik [verbindlich, Teilphase 7.1]

Diese Festlegung löst die zentrale konzeptionelle Lücke der Revision 1.0.

### 5.1 Definitionen

- **`subject`** bezeichnet den *Entitätstyp*, auf den sich die Bedingung bezieht. Erlaubte Werte (exakt): `"task"`, `"item"`, `"relationship"`, `"conflict"`, `"analysis"`. Der Wert muss zur deklarierten `subject`-Signatur des Prädikats passen — sonst `ValidationError` bei Registrierung.
- **Evaluationsdomäne:** Eine Policy-Evaluation läuft **genau einmal pro Task**. Es gibt **keine** implizite Iteration über Items, Relationships oder sonstige Entitäten.
- **Konkrete Referenzen:** Jedes Prädikat, das einen Entitätsbezug benötigt, referenziert die Entität über **explizite, konkrete IDs in `params`** (z. B. `item_id`, `relationship_id`, `analysis_ref`). Optionale ID-Parameter (`item_id` bei `conflict_finding_exists`) sind entweder vorhanden oder fehlen — es gibt keine implizite „irgendein Item"-Semantik; fehlt ein Pflichtparameter → `ValidationError` bei Registrierung, nicht zur Laufzeit.
- **Keine Variablenbindung:** Es gibt keine implizite Bindung von Variablen zwischen Bedingungen, keine automatische Itemsuche („das Item mit Status X"), keine versteckte Aggregation („irgendein Item erfüllt …") und keinen impliziten Quantor.
- **Kein Entity-Vergleich innerhalb einer Regel:** Mehrere Bedingungen einer Regel dürfen **unabhängig** jeweils eigene konkrete Entitäten referenzieren (z. B. Bedingung 1 auf `item-A`, Bedingung 2 auf `item-B`). Ein direkter Vergleich von Attributen zweier Entitäten innerhalb eines Prädikats (z. B. „Status von A == Status von B") ist in Phase 7.1 **nicht** möglich — kein Prädikat des Katalogs 4.3 unterstützt das. Generische per-Item-Auswertung und Entity-Relationen zwischen Variablen bleiben späteren Phasen vorbehalten.
- **Referenzierte Entitäten müssen existieren:** Wenn `params` eine `item_id`/`relationship_id` nennt, die im Snapshot nicht existiert, ist die Bedingung **`NOT_EVALUABLE`** (nicht `False` — die Aussage „Item X hat Status Y" ist nicht als falsch bewiesen, wenn Item X gar nicht existiert; siehe 7.2).
- **Task-Isolation der Referenzen (verbindlich, 1.2):** Die Predicate-Sicht enthält **ausschließlich** Entitäten der evaluierten Task (Single-Task-Snapshot, durch die Phase-5/6-Snapshot-Validierung abgesichert). Die Policy Engine lädt **keine** fremden Task-Zustände nach — es gibt keinen Pfad, der `item_id`/`relationship_id`/`evidence_id` außerhalb des übergebenen Snapshots auflöst. Damit gilt für **jedes** Prädikat mit Entitätsreferenz einheitlich:

  | Referenzsituation | Condition-Zustand |
  |---|---|
  | referenzierte Entität existiert nicht im übergebenen Snapshot (unbekannte ID **oder** ID einer anderen Task — beides ist für die Engine nicht unterscheidbar, da nur der eigene Task-Snapshot sichtbar ist) | `NOT_EVALUABLE` |
  | referenzierte Entität gehört zum evaluierten Task, erfüllt die Bedingung nicht | `NOT_SATISFIED` |
  | referenzierte Entität gehört zum evaluierten Task und erfüllt die Bedingung | `SATISFIED` |

  Eine Task-fremde Referenz ist damit **immer** `NOT_EVALUABLE`, niemals `NOT_SATISFIED` und niemals `SATISFIED` — auch wenn die ID anderswo im System existiert, ist das für die Evaluation nicht relevant und nicht feststellbar. Diese Regel gilt für alle Prädikate mit `item_id`-, `relationship_id`-, `evidence_id`- oder `analysis_ref`-Referenzen (Abschnitt 4.3).

### 5.2 Kollisionsprüfung mit Revision 1.0

Revision 1.0 enthielt in `PolicyRule.action_template` ein `item_id`-Feld und in 5.4 die Formulierung „`action_template.subject` (optional `item_id`-Bezug oder `task`) bestimmt, worauf ein Vorschlag zielt". Diese implizite Subjektbindung ist mit der Task-einmal-Semantik nicht vereinbar und wurde entfernt: Vorschlagsziele werden in 7.2 ausschließlich über explizite `ActionTemplate`-Felder mit konkreten IDs gebildet (Abschnitt 10), nicht über implizite Regel-Subjekte.

## 6. Zwei Datenebenen: Predicate-Sicht und interne technische Sicht [verbindlich]

### 6.1 Predicate-Sicht (`PolicyAnalysisInput`)

Die Predicate-Sicht ist die **einzige** Datenebene, die Prädikate und die Bedingungsevaluation sehen. Sie ist eine Whitelist-Projektion; Felder außerhalb der Whitelist sind für die Policy **nicht erreichbar** — auch nicht über `params`.

```python
@dataclass(frozen=True)
class PolicyAnalysisInput:
    """Predicate-Sicht: nur die für Prädikate freigegebenen Felder."""
    task_id: str
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int
    task: dict[str, Any]            # nur: task_id, title, status
    items: tuple[dict[str, Any], ...]
    #   item-Whitelist: item_id, task_id, item_type, status
    relationships: tuple[dict[str, Any], ...]
    #   relationship-Whitelist: relationship_id, task_id,
    #     source_item_id, target_item_id, relation_type, status
    #   (Feldname `relation_type` = kanonischer Phase-2-Name, keine Umbenennung; 1.12)
    item_evidence: tuple[dict[str, Any], ...]
    #   link-Whitelist: item_id, evidence_id, relation
    evidence: tuple[dict[str, Any], ...]
    #   evidence-Whitelist: evidence_id, task_id, kind
    conflict_report: ConflictReport | None
    analysis_bindings: tuple[AnalysisBinding, ...]   # Abschnitt 8.3
```

**Explizit ausgeschlossen** aus der Predicate-Sicht: `version`, `content_revision`, `created_at`, `updated_at`, `content`, `metadata`, `provenance`, `locator`, `content_hash`, alle Audit-/Technikfelder. Damit kann kein Prädikat und kein `params`-Wert versehentlich auf Versions- oder Inhaltsdaten zugreifen. Die Whitelist ist Teil des versionierten Katalogvertrags; eine Erweiterung erfordert einen `POLICY_PREDICATES_VERSION`-Sprung.

### 6.2 Interne technische Sicht (`_TechnicalView`, nicht public)

Parallel zur Predicate-Sicht wird **aus demselben kanonischen, vom Aufrufer übergebenen Snapshot-Objekt** (das aus genau einer `get_snapshot`-Read-Transaktion oder einer Kontext-Rekonstruktion stammt, 1.12) eine interne technische Sicht abgeleitet. Sie enthält die vollständigen kanonischen Projektionen **einschließlich** `version` (Items), Relationship-Versionen und `last_event_seq` — also genau die Daten, die 7.2 für `expected_version` und die Approval-Bindung benötigt.

- Die technische Sicht ist **kein** Parameter der Evaluationsfunktionen und für Prädikate **nicht erreichbar**.
- Predicate-Parameter können nur Werte aus der Predicate-Sicht adressieren; es gibt keinen Pfad von `params` in die technische Sicht.
- Beide Sichten stammen aus **demselben** vom Aufrufer übergebenen kanonischen Snapshot-Objekt (das seinerseits aus genau einer `get_snapshot`-Read-Transaktion oder einer Kontext-Rekonstruktion stammt, 1.12/D30). Die Engine führt keine weitere Beschaffung durch; es kann keinen Zustand geben, in dem Predicate-Sicht und technische Sicht unterschiedliche `snapshot_sequence` haben.
- In **7.1** wird die technische Sicht aufgebaut und auf Konsistenz geprüft, aber nicht weiterverwendet — sie existiert, damit 7.2 keine nachträgliche Snapshot-Interpretation erfinden muss.

**Snapshot-Immutabilität (verbindlich, 1.9; Code-verifiziert 1.17):** Zwischen **äußerer** und **tiefer** Unveränderlichkeit ist zu unterscheiden. `Snapshot`/`ContextObject`/`HistoricalContextObject` sind `frozen`-Dataclass-Container — eine Mutation der Containerattribute ist ausgeschlossen, die verschachtelten `dict`s (`task`, `items[*]`, `relationships[*]`, `item_evidence[*]`, `evidence[*]` sowie die `.data`-Dicts der Kontext-Wrapper) sind jedoch **veränderlich** (verifiziert: `rsm/models.py` — alle Container `frozen=True`, Inhaltstypen `dict[str, Any]`; `core.py::_snapshot` liefert frische Dicts). **Tiefe Unveränderlichkeit ist damit nicht gegeben.** Die Engine verwendet daher **zwingend** eine **defensive, isolierte und kanonisch normalisierte Kopie** des übergebenen Objekts vor Evaluation bzw. Validierung (Deepcopy + Whitelist-Kanonisierung, analog dem Policy-Isolationsmechanismus in 15). Diese Kopie ist die alleinige Grundlage der internen Predicate-/technischen Sicht und des Validierungskontexts; die Engine darf **keine Referenzen auf die veränderlichen Eingabestrukturen** des Aufrufer-/Core-Objekts übernehmen, und nachträgliche Mutation der ursprünglichen Objekte darf die interne Evaluations-/Validierungsgrundlage nicht verändern. Die konkrete technische Umsetzung bleibt der 7.1/7.2-Implementierung vorbehalten; es wird keine neue Core-API eingeführt und Phase 1–6 bleiben unverändert.

### 6.3 Historischer Pfad

Beim `HistoricalContextObject`-Pfad werden beide Sichten aus dem rekonstruierten kanonischen Kontext abgeleitet; `snapshot_source="event_log"`, `snapshot_sequence=as_of_sequence`. Die technischen Versionsfelder stammen aus den revidierten Projektionen des Kontexts — die fachliche Aussagekraft historischer `version`-Werte entspricht der Replay-Semantik der Phasen 3/4 (keine neue Zusicherung).

**`ContextObject`-Pfad (verbindlich, 1.12):** `reconstruct_context` liefert ein kontextbasiertes Objekt, dessen Task-/Snapshot-Entitäten die Provenienz `"projection"` tragen und dessen `snapshot.last_event_seq` dem Task-Wasserstand (`task["last_event_seq"]`) entspricht (verifiziert: `core.py::reconstruct_context`, `ContextProvenance("projection", ...)`, `ContextSnapshot.last_event_seq = watermark`). Daher gilt für den `ContextObject`-Pfad: `snapshot_source="projection"`, `snapshot_sequence = context.snapshot.last_event_seq`. Die `ConflictReport`-Gleichheitsprüfung (8.1) verwendet damit dieselbe Sequenzbasis wie im Live-Pfad; die Unterscheidung zur Historie erfolgt weiterhin über `proposal_basis` (10.5), nicht über die Sequenz. `HistoricalContextObject` bleibt wie gehabt: `snapshot_source="event_log"`, `snapshot_sequence=as_of_sequence` — `as_of_sequence` und `current_watermark` sind verschiedene Achsen und werden nicht vermischt.

**Ausführbarkeitsgrenze (verbindlich, 1.2):** Eine Evaluation auf diesem Pfad ist zulässig und liefert einen vollständigen `DecisionReport` samt (in 7.2) `ActionProposal`-Einträgen — aber alle dort erzeugten Vorschläge sind **ausschließlich historische Bewertungen**. Sie sind nicht ausführbar (Abschnitt 10.5, 12.2). Dasselbe gilt für den `ContextObject`-Pfad: Nur die direkte Auswertung des aktuellen `Snapshot`-Pfads (`snapshot_source="projection"` auf dem Live-Pfad) erzeugt ausführbare Vorschläge. Die Unterscheidung erfolgt über das explizite `proposal_basis`-Feld (10.1), nicht über `snapshot_sequence`-Gleichheit — ein historischer Kontext mit `as_of_sequence == current_watermark` liefert fachlich identische Daten, bleibt aber Provenienz-seitig ein historisches Ergebnis.

### 6.4 Ableitung der Sichten aus den drei Eingabetypen (verbindlich, 1.17)

Predicate-Sicht (§6.1) und technische Sicht (§6.2) werden **ausschließlich** aus dem jeweils übergebenen Eingabeobjekt abgeleitet — keine DB-Abfrage, keine nachträgliche Beschaffung, keine impliziten Fallbacks. Die Abbildung je Typ (Feldnamen verifiziert gegen `rsm/models.py`):

| Eingabetyp | Task-Zugriff | Entitäts-Zugriff | `task_id` | `snapshot_source` | `snapshot_sequence` |
|---|---|---|---|---|---|
| `Snapshot` | `snapshot.task` ist `dict` → `snapshot.task["task_id"]`, `snapshot.task["last_event_seq"]` | `snapshot.items`/`relationships`/`item_evidence`/`evidence` sind `tuple` von `dict`s — Felder direkt | `snapshot.task["task_id"]` | `"projection"` | `snapshot.task["last_event_seq"]` |
| `ContextObject` | `context.task` ist `ContextTask` → `.data`-Dict für Felder, `.provenance` für Herkunft | `context.snapshot.items`/`relationships`/`item_evidence`/`evidence` sind `tuple` von Wrappern (`ContextItem`/`ContextRelationship`/`ContextItemEvidence`/`ContextEvidence`) → `.data`-Dict je Entität; `.provenance` ist **kein** Teil beider Sichten; `context.history` geht in **keine** der beiden Sichten ein | `context.task.data["task_id"]` | `"projection"` (6.3) | `context.snapshot.last_event_seq` (= Task-Wasserstand) |
| `HistoricalContextObject` | wie `ContextObject` (`task` = `ContextTask`) | wie `ContextObject` — Wrapper-Entpackung identisch; Entitäts-Provenienz ist `"event_log"` (Event-Seq/ID in `.provenance`), fließt nicht in die Sichten ein | `context.task.data["task_id"]` | `"event_log"` | `as_of_sequence` |

- Die Predicate-Sicht-Whitelist (§6.1) projiziert aus den `.data`-Dicts (Snapshot: den Entitäts-Dicts) **unverändert** — die Wrapper-Schicht ist eine Transporthülle, keine semantische Ebene.
- Die technische Sicht nutzt die **vollständigen** `.data`-Inhalte (Snapshot: vollständige Entitäts-Dicts) einschließlich `version` und `last_event_seq`-bezogener Felder, soweit das jeweilige Kontextmodell sie führt (6.3).
- `task_id`-Konsistenzprüfung (§7.1, §17): der `task_id`-Parameter muss dem Wert der `task_id`-Spalte entsprechen → sonst `ValidationError`.
- Die Abbildung ist deterministisch und rein; sie verändert das übergebene Objekt nicht.

## 7. Policy Evaluation [Teilphase 7.1]

### 7.1 Evaluationsablauf (verbindliche Reihenfolge)

**Funktionsvertrag (verbindlich, 1.12):**

```python
def evaluate_policy(
    *,
    task_id: str,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    policies: Iterable[Policy],
    conflict_report: ConflictReport | None = None,
    analysis_bindings: Iterable[AnalysisBinding] = (),
) -> DecisionReport: ...
```

- **Snapshot-Beschaffung liegt beim Aufrufer (1.12, D30):** Die Policy Engine ist SQLite-unabhängig, öffnet keine Transaktion und greift nicht auf Storage zu. Der Aufrufer beschafft den Evaluations-Snapshot ausschließlich über die Core-Read-Fassaden (`get_snapshot` für den Live-Pfad, `reconstruct_context`/`reconstruct_historical_context` für die Kontext-Pfade) und übergibt das resultinge Datenobjekt. Die Engine validiert das übergebene Objekt (Typ, `task_id`-Konsistenz, Provenienz-Mapping aus 6.3) — sie führt **keine** zweite Snapshot-Beschaffung durch und kann die Frische der Beschaffung nicht garantieren (dies ist eine dokumentierte Aufrufer-Verantwortung, analog zur `AnalysisBinding`-Caller-Deklaration in 8.2).
- `snapshot_source`/`snapshot_sequence` werden aus dem Typ und Inhalt des übergebenen Objekts abgeleitet (6.3) — nicht als freie Parameter entgegengenommen.
- `task_id` muss mit der Task des Snapshots übereinstimmen → sonst `ValidationError`.

Ablauf:

1. `policies` vollständig materialisieren (`tuple(policies)`) — Fehler → `ValidationError`.
2. Sämtliche Policies/Regeln validieren und registrieren (einmaliges Lesen aller Felder; Abschnitt 15).
3. Den übergebenen Snapshot/Context validieren und in Predicate-Sicht + technische Sicht normalisieren (Abschnitt 6).
4. Optionale Analyse-Inputs validieren (Abschnitt 8).
5. Evaluationsreihenfolge: Policies sortiert nach `(policy_id, policy_version)`; innerhalb: Regeln sortiert nach `(rule_id, rule_version)`. **`priority` ist kein Sortierkriterium.**
6. Je Regel: Bedingungen in deklarierter Reihenfolge evaluieren → Condition-Zustände → Regel-Ergebnis (7.2–7.4) → `RuleEvaluation`-Eintrag.
7. `DecisionReport` montieren (Abschnitt 9).

### 7.2 Condition-Zustände und Vierwertige Logik

Jede `PolicyCondition` evaluiert zu genau einem Zustand:

| Zustand | Bedeutung |
|---|---|
| `SATISFIED` | Prädikat trifft nachweislich zu |
| `NOT_SATISFIED` | Prädikat trifft nachweislich nicht zu |
| `NOT_EVALUABLE` | benötigte Daten fehlen (Analyse-Input nicht übergeben, referenzierte Entität existiert nicht im Snapshot, referenzierter `analysis_ref` nicht gebunden) |
| `CONFLICTING` | widersprüchliche Eingabedaten machen eine Entscheidung unmöglich |

### 7.3 Regel-Aggregation (vollständige Wahrheitstabelle)

Die Aggregation ist eine **separat spezifizierte, eigenständig testbare pure Funktion** `aggregate_condition_states(condition_states: tuple[ConditionState, ...]) -> Literal["SATISFIED","NOT_SATISFIED","NOT_EVALUABLE","CONFLICTING"]` — sie ist die einzige Stelle, an der Condition-Zustände zu einem Regel-Ergebnis zusammengefasst werden, und wird in der Testmatrix (Abschnitt 17) unabhängig von der Evaluationspipeline über **allen** Kombinationen der Zustandsmenge geprüft. Für die Konjunktion der Condition-Zustände einer Regel gilt die **Vorrangregel** (höchste Priorität zuerst):

```
CONFLICTING  >  NOT_SATISFIED  >  NOT_EVALUABLE  >  SATISFIED
```

D. h. das Regel-Ergebnis ist:

| Condition-Zustände (Menge) | Regel-Ergebnis | Begründung |
|---|---|---|
| enthält `CONFLICTING` | `CONFLICTING` | Integritätsproblem dominiert alles |
| sonst enthält `NOT_SATISFIED` | `NOT_SATISFIED` | Konjunktion ist nachweislich falsch — unbekannte andere Bedingungen ändern daran nichts (Known-False dominiert Unknown) |
| sonst enthält `NOT_EVALUABLE` | `NOT_EVALUABLE` | keine nachweisliche Falschheit, aber mindestens eine Bedingung unbestimmt |
| sonst (nur `SATISFIED`) | `SATISFIED` | alle Bedingungen erfüllt |

- **Einzelne Condition:** trivial — ihr Zustand ist das Regel-Ergebnis.
- **Mehrere Conditions:** obenstehende Tabelle; die Reihenfolge der Conditions in der Regel ist für das Ergebnis **irrelevant** (Reihenfolge beeinflusst nur die Reihenfolge der `condition_states`-Einträge im Report, nicht das Ergebnis).
- **Leere Condition-Liste:** durch `ValidationError` bei Registrierung ausgeschlossen (4.4) — der Fall ist nicht erreichbar.
- **`CONFLICTING`-Erzeugung:** In **7.1 gibt es keinen regulären Erzeugungspfad**. `CONFLICTING` ist ein **reservierter defensiver Zustand**: Er kann nur entstehen, wenn eine künftige Katalog-Erweiterung oder ein Integritätskonflikt innerhalb der Predicate-Sicht (der durch die Snapshot-Validierung eigentlich ausgeschlossen ist) einen Widerspruch meldet. Das Regel-Ergebnis `CONFLICTING` wird wie `NOT_EVALUABLE` behandelt: kein Outcome, `CONFLICTING`-Eintrag im Report.

### 7.4 Outcome-Matrix und Multi-Policy-Auflösung (7.1: Bewertung ohne Vorschläge)

Die Bewertung erfolgt in drei klar getrennten Ebenen: **Regel-Evaluation** (Condition-Zustände → Regel-Ergebnis), **Policy-Level-Ergebnis** (welche Regeln einer Policy `SATISFIED` sind) und **Outcome-Auflösung** (über alle Policies hinweg). Keine Ebene darf mit einer anderen vermischt werden.

#### Regel- und Policy-Ebene

- **Policy-Level-Ergebnis `NO_MATCHING_RULE`:** Für jede evaluierte `ACTIVE`-Policy wird ein expliziter Policy-Level-Eintrag (`PolicyOutcomeRecord`, Abschnitt 9) erzeugt. Er gilt genau dann, wenn **keine** Regel der Policy `SATISFIED` ist — unabhängig davon, ob Regeln `NOT_SATISFIED`, `NOT_EVALUABLE` oder `CONFLICTING` sind. Der Eintrag dokumentiert `policy_id`, `policy_version`, `status` und die leere `satisfied_rule_ids`-Menge und hält fest: kein Default-Outcome, kein Proposal. `NO_MATCHING_RULE` ist ein **Policy-Level-Befund und niemals ein Regel-Ergebnis**: Eine einzelne Regel mit `NOT_SATISFIED` ist **kein** `NO_MATCHING_RULE`-Fall; umgekehrt kann eine Policy `NO_MATCHING_RULE` sein, obwohl einzelne Regeln `NOT_EVALUABLE`/`CONFLICTING` sind (diese werden zusätzlich in `unevaluable`/`conflicting` reported).
- **Genau eine passende Regel in einer Policy:** ihr `outcome` wird als Policy-Level-Outcome reported.
- **Mehrere passende Regeln innerhalb einer Policy, gleiches `outcome`:** ein Outcome; `matched_rule_refs` enthält die vollständige Provenienz **aller** unterstützenden Regeln (jeweils mit `outcome`/`priority`), `satisfied_rule_ids` die abgeleitete, sortierte `(rule_id, rule_version)`-Projektion — beide enthalten alle Regeln, nichts wird zusammengefasst (9).
- **Mehrere passende Regeln innerhalb einer Policy, verschiedene `outcome`s:** `AMBIGUOUS_RULE_SET` auf Policy-Ebene — kein Outcome wird implizit gewählt; alle Kandidaten + `priority`-Werte werden reported.
- **`NOT_EVALUABLE`/`CONFLICTING`-Regeln:** kein Outcome; Einträge in `unevaluable`/`conflicting`-Sektionen des Reports.
- **`NO_ACTION`-Outcome:** gilt als befriedigende Evaluation ohne Aktionsempfehlung; wird als Outcome reported, erzeugt in 7.2 kein Proposal.

#### Outcome-Auflösung über mehrere Policies (entschieden für 7.1, O5 geschlossen)

- **Alle `ACTIVE`-Policies werden gemeinsam ausgewertet** und ihre Policy-Level-Ergebnisse gemeinsam in der Outcome-Auflösung berücksichtigt. `RETIRED`-Policies sind bereits als `skipped_policies` ausgeschlossen und nehmen an der Outcome-Auflösung **nicht** teil.
- **Gleiche Outcomes über mehrere Policies:** werden gemeinsam als ein Outcome dokumentiert; `matched_outcomes` enthält die aggregierten `(policy_id, policy_version, rule_id, rule_version, outcome, priority)`-Provenenzen — die Policy-/Rule-Herkunft bleibt vollständig erhalten, nichts wird zusammengefasst oder verworfen.
- **Unterschiedliche Outcomes über mehrere Policies (oder innerhalb einer Policy):** `AMBIGUOUS_RULE_SET` auf Report-Ebene — es gibt **keine** automatische Gewinnerregel und **kein** implizites Ranking. `priority` ist ein Datenfeld und **löst keine** Mehrdeitigkeit auf. Alle konkurrierenden Kandidaten werden mit Provenienz reported; der Aufrufer entscheidet.
- **`NO_ACTION` vs. Aktions-Outcome:** Ein `NO_ACTION`-Outcome gilt als Outcome-Kandidat wie jeder andere; die Kombination aus `NO_ACTION` und einem Aktions-Outcome ist ein `AMBIGUOUS_RULE_SET`-Fall (keine stille Dominanzregel).
- **Alle Policies `NO_MATCHING_RULE`:** `matched_outcomes` bleibt leer; der Report dokumentiert dies ausschließlich über die `policy_outcomes`-Einträge — es gibt kein report-weites `NO_MATCHING_RULE`-Ergebnis ohne Policy-Bezug.
- Erweiterte Multi-Policy-Kombinationssemantik und explizite Konfliktauflösungsstrategien bleiben **Phase 7.5** vorbehalten.

### 7.5 Evaluationssubjekt

Die Evaluation läuft **task-weit, genau einmal** (Abschnitt 5). Es gibt in 7.1 **kein** prot-Item-Iterieren, keine implizite Subjektauflösung, keine Vorschlagsziele. Reports sind task-bezogen.

## 8. Provenienz und Validierung der Analyse-Inputs [verbindlich]

### 8.1 `ConflictReport`-Eingabe

`ConflictReport` (verifizierte Felder, `rsm/models.py`): `task_id`, `snapshot_source ∈ {"projection","event_log"}`, `snapshot_sequence`, `findings`. Anforderungen bei Übergabe an die Evaluation:

- `task_id` muss der evaluierte Task sein → sonst `ValidationError`.
- `snapshot_sequence` muss **gleich** der `snapshot_sequence` der PolicyAnalysisInput sein → sonst `ValidationError` („Analyse stammt aus anderem Snapshot").
- `snapshot_source` muss mit der Quelle der PolicyAnalysisInput übereinstimmen → sonst `ValidationError`.
- `findings` werden auf vollständige Typ-, Werte- und Referenzkonformität geprüft (verbindlich, 1.14). Die **verifizierten** `ConflictFinding`-Felder (`rsm/models.py`) und ihr Vertrag — abgeglichen mit dem tatsächlichen Phase-6-Code (`rsm/conflicts.py` Konstanten `_KIND_MARKER`/`_KIND_RULE`/`_BASIS_*`, `_validate_rule_finding`, `_validate_finding_references`, `_finding_sort_key`):

  | Feld | Typ | Wertebereich / Regeln |
  |---|---|---|
  | `conflict_kind` | `str`, `type is str` | geschlossenes Vokabular: `"EXPLICIT_CONTRADICTION_MARKER"` **oder** eines aus `{"STRUCTURAL_INCONSISTENCY","RULE_BASED_INCOMPATIBILITY","POTENTIAL_INCOMPATIBILITY"}` — keine anderen Werte, keine Phase-7-Erfindungen |
  | `detection_basis` | `str`, `type is str` | geschlossenes Vokabular: `"CONTRADICTS_RELATIONSHIP"`, `"CONTRADICTS_EVIDENCE_LINK"` oder `"EXTERNAL_RULE"` |
  | `item_ids` | `tuple[str, ...]` | **nicht leer**; jedes Element `type is str` und nach `strip()` nicht leer; kanonisch sortiert und dedupliziert (`tuple(sorted(set(...)))` — Phase-6-`_canonicalize_ids`) |
  | `relationship_ids` | `tuple[str, ...]` | darf leer sein; gleiche Element-/Sortier-/Deduplizierungsregeln |
  | `evidence_ids` | `tuple[str, ...]` | darf leer sein; gleiche Regeln |
  | `context_evidence_ids` | `tuple[str, ...]` | darf leer sein; gleiche Regeln |
  | `rule_id` | `str \| None` | `None` **oder** nicht-leerer `str` (`type is str`, `strip()` nicht leer) |
  | `rule_version` | `int \| None` | `None` **oder** `type is int` ≥ 1 (**kein** `bool`) |
  | `explanation` | `str` | `type is str`, nach `strip()` nicht leer |

  **Feldkopplungs-Invarianten (aus Phase-6-Verhalten abgeleitet, verifiziert `conflicts.py:36–40, 440–600`):** `detection_basis="EXTERNAL_RULE"` genau dann, wenn `rule_id`/`rule_version` gesetzt sind — Marker-Befunde tragen `rule_id=None` und `rule_version=None`; ein `EXTERNAL_RULE`-Befund trägt zwingend beide Regel-Identitätsfelder. Die normative Zuordnung `detection_basis` → `conflict_kind` (jede Kombination außerhalb → `ValidationError` bei caller-deklarierten Eingaben):

  | `detection_basis` | zulässige `conflict_kind` |
  |---|---|
  | `CONTRADICTS_RELATIONSHIP` | nur `"EXPLICIT_CONTRADICTION_MARKER"` |
  | `CONTRADICTS_EVIDENCE_LINK` | nur `"EXPLICIT_CONTRADICTION_MARKER"` |
  | `EXTERNAL_RULE` | `"STRUCTURAL_INCONSISTENCY"`, `"RULE_BASED_INCOMPATIBILITY"` oder `"POTENTIAL_INCOMPATIBILITY"` — alle drei zulässig, die Wahl ist regeldefiniert (`_validate_rule_finding` verlangt `conflict_kind ∈ _KIND_RULE`; `"EXPLICIT_CONTRADICTION_MARKER"` ist für Regel-Befunde **ausgeschlossen**) |

  Die Umkehrung gilt ebenso: `"EXPLICIT_CONTRADICTION_MARKER"` ist nur mit `CONTRADICTS_RELATIONSHIP`/`CONTRADICTS_EVIDENCE_LINK` zulässig, nie mit `EXTERNAL_RULE`.

  **Laufzeit-Typregeln (verbindlich, 1.15):** alle String-Felder werden mit `type(value) is str` geprüft — **keine** implizite Konvertierung fremder Typen (z. B. `bytes`, `enum`, `int`, eigene Objekte mit `__str__` werden abgewiesen); `None` ist nur dort zulässig, wo das Feld ausdrücklich nullable ist (`rule_id`, `rule_version` — dort `None` **oder** der typisierte Wert); Integer-Felder (`rule_version`, `snapshot_sequence`) verlangen `type(value) is int` — `bool` ist ausgeschlossen; Nicht-Leerheit wird per `strip()` geprüft (`conflict_kind`, `detection_basis`, `explanation`, `rule_id`, jedes ID-Element); ID-Listen sind `tuple` mit Elementen `type is str`. Report-Ebene: `task_id` (`type is str`, nicht leer), `snapshot_source` (`type is str`, nur `"projection"`/`"event_log"`), `snapshot_sequence` (`type is int`, kein `bool`). **Referenzintegrität:** referenzierte `item_id`s, `relationship_id`s und `evidence_id`s müssen im übergebenen Snapshot existieren; referenzierte Relationships müssen `status="ACTIVE"` sein und ihre Endpunkte in `item_ids` enthalten sein — das ist die Phase-6-`_validate_finding_references`-Semantik. **Zusätzlich (Phase-7-eigene, verschärfte Eingangsregel — Phase 6 validiert `context_evidence_ids` nicht, da es das Feld intern ableitet):** auch alle `context_evidence_ids`-Referenzen müssen im Snapshot existieren → sonst `ValidationError`. `findings` selbst liegen in der kanonischen Phase-6-Sortierreihenfolge (`_finding_sort_key`). `conflict_finding_exists` matcht ausschließlich auf `conflict_kind` (Pflichtparameter) und optional `item_id` (Element von `finding.item_ids`). **Fehlergrenze (verbindlich):** fehlerhafte caller-deklarierte `ConflictReport`-/`ConflictFinding`-Daten → `ValidationError`; ein beschädigter übergebener Snapshot selbst → `IntegrityViolation` (Snapshot-Validierung). Verstoß → `ValidationError`.
- Fehlt `conflict_report`, sind `conflict_finding_exists`-Prädikate `NOT_EVALUABLE`.

### 8.2 `AnalysisResult`-Eingabe — Provenienzproblem und Lösung

**Verifizierter Befund:** `AnalysisResult` enthält **kein** `task_id` und **keine** `snapshot_sequence` (`rsm/models.py`: Felder `analysis_id`, `start_item_id`, `results`, `complete`). Eine automatische Provenienzprüfung gegen den Evaluations-Snapshot ist damit **nicht möglich**.

**Lösung (kein Eingriff in Phase-5-Vertrag):** Der Aufrufer übergibt Analyseergebnisse ausschließlich über `AnalysisBinding`:

```python
@dataclass(frozen=True)
class AnalysisBinding:
    """Caller-deklarierte Provenienz eines AnalysisResult."""
    analysis_ref: str            # symbolischer Name, referenziert von analysis_ref-Parametern
    analysis_id: Literal["dependencies", "impact"]
    start_item_id: str           # muss mit analysis_result.start_item_id übereinstimmen
    task_id: str                 # vom Aufrufer deklariert
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int       # vom Aufrufer deklariert
    result: AnalysisResult       # das Phase-5-Objekt, unverändert
```

- **Verifizierbar:** `analysis_ref`-Eindeutigkeit innerhalb des Aufrufs; `result.analysis_id == analysis_id`; `result.start_item_id == start_item_id`; `task_id`/`snapshot_sequence`/`snapshot_source` konsistent mit der PolicyAnalysisInput → sonst `ValidationError`. Zusätzlich (1.2, erweitert 1.14) werden die **Inhalte** von `result.results` vollständig gegen den Phase-5-Vertrag geprüft — für jeden `DependencyResult`/`ImpactResult`-Eintrag gelten die Längeninvarianten, die Referenzintegrität und die Pfadstruktur:

  **Längeninvarianten (je Ergebnis, Container-Typen verbindlich 1.16):** `distance` ist `type is int` und ≥ 1 (**kein** `bool`); `len(path_relationship_ids) == distance`; `len(path_item_ids) == distance + 1`; `path_item_ids` und `path_relationship_ids` müssen jeweils `type(value) is tuple` sein — **Listen und andere iterierbare Container sind unzulässig** (Phase-5-`DependencyResult`/`ImpactResult` deklarieren `tuple[str, ...]`); die Elementvalidierung erfolgt anschließend mit `type(element) is str` und `element.strip()` nicht leer — keine implizite Konvertierung.

  **Referenzintegrität:** jedes `path_item_id` muss ein Item des übergebenen Snapshots referenzieren; jede `path_relationship_id` muss eine Relationship des übergebenen Snapshots referenzieren → sonst `ValidationError`.

  **Pfadstruktur (Phase-5-Semantik, verifiziert `core.py::_analysis_adjacency`/`traversal.py::traverse`):** `path_item_ids[0]` muss `result.start_item_id` entsprechen; `path_item_ids[-1]` muss dem Ergebnis-Item entsprechen (`item_id` bei `DependencyResult`, `affected_item_id` bei `ImpactResult`); für jedes aufeinanderfolgende Paar `(path_item_ids[i], path_item_ids[i+1])` muss die referenzierte Relationship `path_relationship_ids[i]` **tatsächlich genau diese beiden Items verbinden** und `status="ACTIVE"` haben (nur ACTIVE-Edges sind Phase-5-Adjazenz, `core.py:80`). Die zulässige Richtung hängt von `analysis_id` und `relation_type` ab — exakt die Phase-5-Regeln, keine neue Richtungsssemantik:

  | `analysis_id` | `relation_type` | Erlaubte Verbindung `(path_item_ids[i] → path_item_ids[i+1])` |
  |---|---|---|
  | `dependencies` | `DEPENDS_ON`, `REQUIRES` | `source_item_id == path_item_ids[i]` **und** `target_item_id == path_item_ids[i+1]` (Phase-5 folgt gerichteten Kanten vorwärts) |
  | `dependencies` | `RELATES_TO`, `CONTRADICTS` | unsortiertes Paar: `{source_item_id, target_item_id} == {path_item_ids[i], path_item_ids[i+1]}` (symmetrisch, beide Richtungen) |
  | `impact` | `DEPENDS_ON`, `REQUIRES` | `target_item_id == path_item_ids[i]` **und** `source_item_id == path_item_ids[i+1]` (Phase-5 invertiert gerichtete Kanten) |
  | `impact` | `RELATES_TO`, `CONTRADICTS` | unsortiertes Paar (symmetrisch, beide Richtungen) |

  Ein `relation_type` außerhalb von `RelationshipType` kann in einem gültigen Snapshot nicht auftreten (Phase-5-`_validate_analysis_relationships`/`_relationship`-Vertrag); ein solcher Fall ist `IntegrityViolation` des Snapshots, nicht `ValidationError` der Binding. **Fehlergrenze (verbindlich):** strukturell inkonsistente caller-deklarierte `AnalysisBinding`-/`AnalysisResult`-Daten → `ValidationError`; ein beschädigter übergebener Snapshot selbst → `IntegrityViolation` (Snapshot-Validierung).
- **Laufzeit-Typregeln (verbindlich, 1.15):** `analysis_ref`, `start_item_id`, `task_id` sind `type is str` und nach `strip()` nicht leer; `analysis_id` verlangt `type(analysis_id) is str` mit ausschließlich den Werten `"dependencies"`/`"impact"` — keine implizite Konvertierung von Enum-, Integer- oder anderen Objekttypen (konsistent mit `AnalysisResult.analysis_id: Literal["dependencies","impact"]`, Phase-5-Vertrag); `snapshot_source` nur `"projection"`/`"event_log"` (`type is str`, Literal-Vokabular); `snapshot_sequence` `type is int` (kein `bool`); `result.start_item_id`, `item_id`/`affected_item_id` sowie alle `path_item_ids`/`path_relationship_ids`-Einträge: `type is str`, `strip()` nicht leer — keine implizite Konvertierung fremder Typen; `distance` `type is int` ≥ 1 (kein `bool`); `result.complete` `type is bool`. `None` ist in keinem Binding-Feld zulässig (alle Felder sind Pflicht, nicht nullable). Verstoß → `ValidationError`.
- **Nicht verifizierbar (ehrlich dokumentiert):** Ob `result` tatsächlich aus dem Snapshot mit `snapshot_sequence` berechnet wurde, kann die Engine **nicht** prüfen — `AnalysisResult` trägt keine Provenienz. Die Binding ist eine **caller-deklarierte Aussage**. Wer falsche Bindungen liefert, erhält formale konsistente, aber fachlich falsche Ergebnisse. Diese Grenze ist eine dokumentierte Einschränkung, kein stiller Fallback; eine spätere Phase-5-Erweiterung um Provenienzfelder könnte sie beheben, ist aber nicht Teil von Phase 7.
- `analysis_ref` in `params` muss eine **existierende** Binding referenzieren → sonst `NOT_EVALUABLE` der Condition (nicht `ValidationError` — die Regel ist gültig, die Datenlage nicht).
- Fehlen Bindings, sind `impact_candidate_exists`/`dependency_distance_lte`-Prädikate `NOT_EVALUABLE`.

### 8.3 Kanonische Serialisierung und JSON-Invarianten

- Alle Snapshot-Daten und `AnalysisBinding`-Inhalte unterliegen der **JSON-Invarianten** aus den Phasen 5/6 (exakte Typen, keine `bool`-als-`int`, endliche floats, `str`-Keys, keine Zyklen) — Verstoß → `IntegrityViolation` (Snapshot-Daten) bzw. `ValidationError` (Policy-/Binding-Eingaben).
- Kanonische Serialisierung für Report-/Proposal-IDs folgt dem **etablierten kanonischen JSON-Ansatz** der Phasen 5/6 — verifiziert: `json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=False)` gefolgt von SHA-256 über UTF-8 (`rsm/core.py::_json`, `::_request_hash`). Die zu serialisierende Struktur ist je Operation in 9.3/10.4 festgelegt.

### 8.4 Prädikat-Semantik für `AnalysisResult`-basierte Prädikate (verifiziert gegen Phase-5-Strukturen)

Grundlage sind **ausschließlich** die verifizierten Felder: `AnalysisResult.analysis_id ∈ {"dependencies","impact"}`, `start_item_id`, `results` (`tuple[DependencyResult | ImpactResult, ...]`), `complete: bool`; `DependencyResult`/`ImpactResult` tragen `distance: int` (≥ 1; die Distanz ist die Anzahl der Relationship-Kanten des kanonischen Pfads, `len(path_relationship_ids)`), `path_item_ids`, `path_relationship_ids` (jeweils `tuple[str, ...]`). **Es gibt kein `relation_type`-Feld in den Ergebnissen** und **kein** Feld für die bei der Analyse verwendeten `max_depth`/`max_nodes`-Grenzen. Es werden keine neuen Felder erfunden und keine alternativen Strukturen eingeführt.

**Drei getrennte Fälle (verbindlich, 1.3) — Inkonsistenz und Nicht-Auswertbarkeit werden nicht vermischt:**

| Fall | Situation | Ergebnis |
|---|---|---|
| **A. Strukturell inkonsistentes Binding** | Binding behauptet `analysis_id`, das vom `result.analysis_id` abweicht; `start_item_id`-Mismatch; `results`-Einträge verletzen den Phase-5-Vertrag (falscher Dataclass-Typ, `distance` kein `int ≥ 1`); `path_relationship_ids` referenzieren Relationships, die im zugehörigen Snapshot nicht existieren; `task_id`/`snapshot_source`/`snapshot_sequence` widersprechen dem Evaluationskontext; doppelte `analysis_ref` | `ValidationError` — ungültige **Eingabedaten**, keine legitime Nicht-Auswertbarkeit |
| **B. Strukturell gültiges Binding, ungeeigneter Analyse-Typ** | Binding ist konsistent (Fall A liegt nicht vor), aber `result.analysis_id` passt nicht zur Prädikat-Art (`impact_candidate_exists` benötigt `"impact"`, `dependency_distance_lte` benötigt `"dependencies"`) | `NOT_EVALUABLE` — die Eingabe ist gültig, liefert aber nicht die benötigte Analyseart; die Regel bleibt gültig, die Datenlage nicht |
| **C. Fehlende optionale Analyse** | `analysis_ref` ist nicht an eine Binding gebunden, oder die optionale Analyse wurde gar nicht übergeben | `NOT_EVALUABLE` — keine Datenlage für dieses Prädikat |

Vorbedingung für beide Prädikate: `params.analysis_ref` muss eine existierende `AnalysisBinding` referenzieren (Fall C → `NOT_EVALUABLE`, 8.2). Bindet die referenzierte Binding ein `AnalysisResult` mit nicht passendem `analysis_id` (Fall B), ist die Condition **`NOT_EVALUABLE`** — die Datenlage erlaubt die fachliche Aussage nicht; das ist kein `ValidationError`, weil die Policy und die Binding einzeln gültig sind (Fall A wurde bereits ausgeschlossen).

#### `impact_candidate_exists` (`params`: `analysis_ref`, optional `relation_types`)

- **Ergebnisfelder:** ausgewertet wird ausschließlich `result.results` — die `ImpactResult`-Einträge. Ein Eintrag ist ein **Impact-Kandidat**, wenn das Prädikat auf ihn zutrifft.
- **Ohne `relation_types`:** jeder `ImpactResult`-Eintrag ist ein Kandidat.
- **`relation_types` vorhanden** (`params.relation_types`: `tuple[str, ...]` oder `list`, Werte aus dem Relationship-Typ-Vokabular `{"RELATES_TO","DEPENDS_ON","REQUIRES","CONTRADICTS"}`; Duplikate werden bei Registrierung normalisiert; leer → `ValidationError` bei Registrierung): Ein `ImpactResult` ist nur dann ein passender Kandidat, wenn **mindestens eine** Relationship in seinem `path_relationship_ids` den Typ `relation_type` trägt. Die Relationship-Typen werden über die Predicate-Sicht `relationships`-Whitelist (`relationship_id` → `relation_type`, kanonischer Feldname) aufgelöst — nicht über eventuelle Felder im Ergebnis (die nicht existieren). Ein `path_relationship_ids`-Eintrag ohne auflösbare Relationship wurde bereits bei der Binding-Validierung (8.2) als `ValidationError` ausgeschlossen.
- **Leeres `results`:** kein Kandidat → bei `complete=True` `NOT_SATISFIED`, bei `complete=False` `NOT_EVALUABLE` (siehe unten).
- **`complete=False`-Behandlung (verbindlich):** `complete=False` bedeutet, dass die Analyse ein unvollständiges Teilgraph-Ergebnis liefert (Phase-5-Semantik: `max_nodes`-Ausschluss oder Grenzprüfung). Damit gilt:
  - Existiert **mindestens ein** passender Kandidat → `SATISFIED` (die Existenz ist nachgewiesen; Unvollständigkeit kann sie nicht widerlegen).
  - Existiert **kein** passender Kandidat → `NOT_EVALUABLE` (Abwesenheit ist bei unvollständigem Ergebnis **nicht** beweisbar — kein `NOT_SATISFIED`-Default).
- **`complete=True`:** Kandidat vorhanden → `SATISFIED`; keiner → `NOT_SATISFIED`.

#### `dependency_distance_lte` (`params`: `analysis_ref`, `max_depth`)

- **Ergebnisfelder:** ausgewertet wird ausschließlich das `distance`-Feld der `DependencyResult`-Einträge in `result.results`.
- **`max_depth` (Pflichtparameter):** `type is int`, `≥ 0` (bool ausgeschlossen). Die Condition ist `SATISFIED`, wenn **mindestens ein** `DependencyResult` mit `distance ≤ max_depth` existiert. Die Semantik ist „es existiert ein Dependency-Pfad mit Distanz ≤ `max_depth`" — sie behauptet nicht, dass *alle* Dependencies innerhalb der Tiefe liegen. `max_depth=0` ist formal gültig und kann nie `SATISFIED` werden (kein Ergebnis hat `distance ≤ 0`); es ist kein impliziter Fehler. **Begründung (Phase-5-Vertrag, verifiziert):** `distance` ist die Anzahl der Relationship-Kanten des kanonischen Pfads und per Phase-5-Vertrag ≥ 1 — das Startitem wird nie ausgegeben (`docs/rsm-phase-5-draft.md` §6/§9; `distance`-Feld ist `int ≥ 1`-validiert). Damit ist `distance ≤ 0` für jedes Ergebnis ausgeschlossen; `NOT_SATISFIED` bei `complete=True` folgt direkt aus der Phase-5-Invariante, nicht aus einer eigenen 7.1-Semantik. Hinweis: `max_depth` ist hier der **Prädikat-Schwellenparameter** der Policy, nicht der `max_depth`-API-Parameter der Phase-5-Analyse — beide sind verschiedene Verträge, auch wenn der Name gleich ist.
- **Fehlende Tiefeninformation:** `distance` ist ein Pflichtfeld jedes `DependencyResult` und wurde bei der Binding-Validierung als `int ≥ 1` geprüft. Fehlende oder ungültige Tiefeninformation ist damit **nicht erreichbar** — ein `AnalysisResult` ohne gültige `distance`-Felder scheitert bereits als `ValidationError` in 8.2. Es gibt kein `NOT_EVALUABLE`-Fallback für „Tiefe unbekannt".
- **Leeres `results`:** bei `complete=True` → `NOT_SATISFIED`; bei `complete=False` → `NOT_EVALUABLE`.
- **`complete=False`-Behandlung:** analog `impact_candidate_exists` — ein Treffer mit `distance ≤ max_depth` ist `SATISFIED` auch bei unvollständigem Ergebnis; ohne Treffer ist es `NOT_EVALUABLE` (keine `NOT_SATISFIED`-Ableitung aus einem abgeschnittenen Graphen).

**Nicht verifizierbar / dokumentierte Einschränkung (unverändert aus 8.2):** Ob das `AnalysisResult` tatsächlich aus dem deklarierten Snapshot stammt, kann die Engine nicht prüfen; die `AnalysisBinding` bleibt caller-deklariert. Die obigen Prädikat-Regeln bewerten ausschließlich die deklarierte Struktur — sie erfinden keine Provenienz.

## 9. Decision Report [Teilphase 7.1]

```python
class DecisionReport(NamedTuple):
    report_id: str                    # deterministisch (9.3)
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    policy_set: tuple[tuple[str, int, str], ...]   # sortierte (policy_id, policy_version, status)
                                                  # aller REGISTRIERTEN Policies — ACTIVE und RETIRED (1.17)
    predicate_catalog_version: int    # POLICY_PREDICATES_VERSION
    evaluations: tuple[RuleEvaluation, ...]   # sortiert, ALLE tatsächlich evaluierten Regeln —
                                             # ausschließlich ACTIVE-Policies; RETIRED-Regeln
                                             # erzeugen KEINE RuleEvaluation-Einträge (1.17, D32)
    policy_outcomes: tuple[PolicyOutcomeRecord, ...]  # sortiert, ALLE evaluierten ACTIVE-Policies (7.4)
    matched_outcomes: tuple[OutcomeRecord, ...]
    ambiguities: tuple[AmbiguityRecord, ...]
    unevaluable: tuple[UnevaluableRecord, ...]
    conflicting: tuple[ConflictingRecord, ...]     # CONFLICTING-Regelergebnisse (7.3)
    skipped_policies: tuple[SkippedPolicy, ...]
    limitations: tuple[str, ...]
    proposals: tuple[ActionProposal, ...] = ()     # 7.2-Erweiterung (10); sortiert nach
                                                  # Aktionsparameter-Menge; leer ohne Proposal-Erzeugung
```

**Report-Record-Modelle (verbindlich, vollständig, 1.12):** Alle Record-Typen sind `frozen`-Dataclasses; kanonische Serialisierung für `report_id` erfolgt über die in 8.3/9.3 festgelegte JSON-Mechanik mit exakt diesen Feldlisten — keine impliziten oder implementierungsspezifischen Felder:

```python
@dataclass(frozen=True)
class ConditionStateRecord:
    predicate: str                 # Katalogname (4.3)
    subject: str                   # deklarierter subject-Wert
    params: dict[str, Any]         # VOLLSTÄNDIGE kanonisch normalisierte Parameter
                                    # (Deepcopy + JSON-Invariante); keine Referenz,
                                    # keine Abkürzung — reproduzierbar (1.12)
    state: Literal["SATISFIED","NOT_SATISFIED","NOT_EVALUABLE","CONFLICTING"]
    detail: str                    # Pflichtfeld; in Katalog-Version 1 STETS "" — kein Prädikat
                                    # liefert Detailinformation; Belegung nur über
                                    # POLICY_PREDICATES_VERSION-Sprung (1.17)

@dataclass(frozen=True)
class RuleEvaluation:
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    condition_states: tuple[ConditionStateRecord, ...]  # deklarierte Condition-Reihenfolge
    rule_result: Literal["SATISFIED","NOT_SATISFIED","NOT_EVALUABLE","CONFLICTING"]
    outcome: str | None            # deklariertes Rule-Outcome; None bei nicht-SATISFIED
    priority: int | None           # offengelegt, nie Auswahlkriterium

@dataclass(frozen=True)
class OutcomeRecord:
    """Eine einzelne Outcome-Provenienz (matched_outcomes, AmbiguityRecord.candidates)."""
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    outcome: str                   # Outcome-Vokabularwert (4.4)
    priority: int | None

@dataclass(frozen=True)
class AmbiguityRecord:
    scope: Literal["POLICY", "REPORT"]
    policy_id: str | None          # gesetzt genau bei scope="POLICY"
    policy_version: int | None     # gesetzt genau bei scope="POLICY"
    candidates: tuple[OutcomeRecord, ...]   # ≥ 2 Datensätze; der Scope enthält ≥ 2
                                            # verschiedene outcome-Werte (1.17); sortiert

@dataclass(frozen=True)
class MatchedRuleRef:
    """Einzelne satisfied-Regel-Provenienz innerhalb PolicyOutcomeRecord.matched_rule_refs."""
    rule_id: str                 # Pflicht; nicht-leer, type is str (PolicyRule-Identität, 4.2)
    rule_version: int            # Pflicht; type is int, ≥ 1 (kein bool)
    outcome: str                 # Pflicht; Outcome-Vokabularwert (4.4)
    priority: int | None         # optional; type is int ≥ 1 oder None

@dataclass(frozen=True)
class PolicyOutcomeRecord:
    policy_id: str               # Pflicht; nicht-leer str
    policy_version: int          # Pflicht; type is int ≥ 1
    status: Literal["ACTIVE"]    # nur ACTIVE Policies erscheinen hier
    satisfied_rule_ids: tuple[tuple[str, int], ...]
                                # Pflicht; sortierte (rule_id, rule_version)-Tuples,
                                # dedupliziert; leer bei NO_MATCHING_RULE
    policy_outcome: str          # Pflicht; outcome-Wert (4.4) | "AMBIGUOUS_RULE_SET" | "NO_MATCHING_RULE"
    matched_rule_refs: tuple[MatchedRuleRef, ...]
                                # Pflicht; sortiert nach (rule_id, rule_version),
                                # dedupliziert (jede satisfied Regel genau einmal)

@dataclass(frozen=True)
class UnevaluableRecord:
    policy_id: str                 # Pflicht; nicht-leer str (Policy-Identität, 4.2)
    policy_version: int            # Pflicht; type is int ≥ 1 (kein bool)
    rule_id: str                   # Pflicht; nicht-leer str
    rule_version: int              # Pflicht; type is int ≥ 1 (kein bool)
    not_evaluable_predicates: tuple[str, ...]
                                 # Pflicht; Katalognamen (4.3) der NOT_EVALUABLE-Conditions
                                 # in deklarierter Condition-Reihenfolge; Duplikat-Regel (1.17):
                                 # derselbe Prädikatname mehrfach → nur ERSTE Occurrence in
                                 # deklarierter Reihenfolge; params-Unterschiede bleiben
                                 # vollständig in evaluations.condition_states sichtbar
    detail: str                    # Pflicht; exaktes Literal "rule_result=NOT_EVALUABLE" (1.17)

@dataclass(frozen=True)
class ConflictingRecord:
    policy_id: str                 # Pflicht; nicht-leer str
    policy_version: int            # Pflicht; type is int ≥ 1
    rule_id: str                   # Pflicht; nicht-leer str
    rule_version: int              # Pflicht; type is int ≥ 1
    conflicting_predicates: tuple[str, ...]
                                 # Pflicht; Katalognamen der CONFLICTING-Conditions in
                                 # deklarierter Reihenfolge; gleiche Duplikat-Regel wie
                                 # not_evaluable_predicates (1.17)
    detail: str                    # Pflicht; exaktes Literal "rule_result=CONFLICTING" (1.17)

@dataclass(frozen=True)
class SkippedPolicy:
    policy_id: str
    policy_version: int
    status: Literal["RETIRED"]     # nur RETIRED Policies erscheinen hier; ACTIVE nie
    reason: str                    # Pflicht; exaktes Literal "status=RETIRED" (1.17)
```

- **`params`-Einbettung (entscheidend für Reproduzierbarkeit, D31):** `ConditionStateRecord.params` enthält die **vollständigen, kanonisch normalisierten** Parameter der Condition — nicht nur einen Verweis. Damit sind die entscheidungsrelevanten Eingaben jeder Condition ohne Rückgriff auf die ursprüngliche Policy reproduzierbar und in `report_id` enthalten.
- **`params`-Wertevertrag (verbindlich, 1.13):** `params` ist nach Registrierungs-Normalisierung (Abschnitt 15) eine kanonische JSON-Struktur: `dict` mit ausschließlich `str`-Keys; erlaubte Werte rekursiv sind `str`, `bool`, `int` (`type is int` — `bool` ist **kein** `int`), `float` (nur endlich, `math.isfinite`), `None`, `list` und `dict` (gleiche Regeln). `tuple`-Werte werden bei der Normalisierung zu `list` kanonisiert; `list`-Reihenfolge bleibt erhalten (Reihenfolge ist Parametersemantik, z. B. `relation_types`). Nicht unterstützte Typen (`set`, `bytes`, `bytearray`, eigene Objekte), `NaN`/`±inf` und zyklische Strukturen sind unzulässig → `ValidationError` bei Registrierung; sie können gar nicht erst in einen `ConditionStateRecord` gelangen. Die Serialisierung erfolgt über die §9.3-Mechanik (`sort_keys`, Tupel→Listen).
- **`PolicyOutcomeRecord`/`MatchedRuleRef` (verbindlich, 1.13):** `matched_rule_refs` ist eine `tuple[MatchedRuleRef, ...]` — jedes Element trägt `rule_id`, `rule_version`, `outcome`, `priority`. Sortiert nach `(rule_id, rule_version)`, dedupliziert (jede `SATISFIED`-Regel genau einmal — `(rule_id, rule_version)` ist innerhalb einer `policy_version` eindeutig, 4.2). **Konsistenz zu `satisfied_rule_ids`:** `satisfied_rule_ids` ist exakt die Projektion von `matched_rule_refs` auf `(rule_id, rule_version)` — dieselbe Menge, dieselbe Sortierung; die beiden Felder können nicht divergieren. **Konsistenz zu `RuleEvaluation`:** jeder `MatchedRuleRef` entspricht einem `RuleEvaluation`-Eintrag mit `rule_result="SATISFIED"` derselben Policy; `NO_MATCHING_RULE` ist ein Wert von `policy_outcome` und **nur** dort — er ist kein `rule_result` und kein globales Ergebnis ohne Policy-Bezug.
- **Sortierung und Deduplizierung (verbindlich):** `evaluations` sortiert nach `(policy_id, policy_version, rule_id, rule_version)`; `policy_outcomes` nach `(policy_id, policy_version)`; `matched_outcomes`/`OutcomeRecord`-Listen und `AmbiguityRecord.candidates` nach `(policy_id, policy_version, rule_id, rule_version)`; `unevaluable`/`conflicting`/`skipped_policies` analog; `AmbiguityRecord`-Liste nach `(scope, policy_id, policy_version)` — für den Sortierschlüssel werden `None`-Werte von `policy_id`/`policy_version` als `""`/`0` behandelt; `matched_rule_refs` und `satisfied_rule_ids` innerhalb eines `PolicyOutcomeRecord` nach `(rule_id, rule_version)` sortiert (`outcome`/`priority` sind Datenfelder, keine Sortierschlüssel); `condition_states` in deklarierter Condition-Reihenfolge (nicht umsortiert — Reihenfolge ist Teil der Eingabe, nicht des Ergebnisses); `proposals` (7.2) aufsteigend nach der kanonischen Aktionsparameter-Menge `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)` — die Menge ist pro Proposal eindeutig (Gruppierungsschlüssel, 10.6), also totale Ordnung ohne Zusatzkriterium. Leere Collections bleiben leere Tuples (`[]` in der Kanonisierung).
- **Prädikat-Listen-Duplikate (verbindlich, 1.17):** `not_evaluable_predicates`/`conflicting_predicates` enthalten Katalognamen — ein Prädikatname kann in einer Regel mehrfach vorkommen (unterschiedliche `params` sind erlaubt). Die Listen werden **dedupliziert unter Beibehaltung der ersten Occurrence in deklarierter Condition-Reihenfolge**; die `params`-Unterschiede bleiben vollständig in `evaluations[].condition_states` (vollständige `params`-Einbettung) sichtbar — es findet **keine** stillschweigende Gleichsetzung unterschiedlicher Conditions statt. Deterministisch: gleiche Eingabe → gleiche Liste.
- **`matched_outcomes` vs. `ambiguities` (verbindlich, 1.17):** `matched_outcomes` enthält **immer** die `OutcomeRecord`-Provenienz **aller** `SATISFIED`-Regeln — einschließlich `NO_ACTION`-Outcomes und unabhängig davon, ob das Outcome eindeutig oder ambig ist; sortiert nach `(policy_id, policy_version, rule_id, rule_version)`, dedupliziert über diese Identität. Die Ambiguität wird **ausschließlich** über `ambiguities` ausgedrückt — `matched_outcomes` ist nie „bei Ambiguität leer", solange `SATISFIED`-Regeln mit Outcome existieren.
- **`AmbiguityRecord`-Semantik (verbindlich, 1.17):** `candidates` ist die sortierte, über `(policy_id, policy_version, rule_id, rule_version)` deduplizierte Menge der `OutcomeRecord`s **aller `SATISFIED`-Regeln des jeweiligen Scopes** — für `scope="POLICY"` die Regeln genau dieser Policy, für `scope="REPORT"` die Regeln **aller** `ACTIVE`-Policies. Ein `AmbiguityRecord` wird genau dann erzeugt, wenn die `outcome`-Werte im Scope **mindestens zwei verschiedene** Werte annehmen (≥ 2 verschiedene Outcomes; gleiche Outcomes mehrerer Regeln sind **kein** Ambiguitätsgrund). Es existiert **höchstens ein** `REPORT`-Record; `POLICY`-Records existieren je intern ambiguer Policy. Report-Ambiguität liegt genau dann vor, wenn die globalen `outcome`-Werte über alle `SATISFIED`-Regeln der `ACTIVE`-Policies ≥ 2 verschiedene Werte annehmen — das deckt sowohl Cross-Policy- als auch interne Policy-Mehrdeutigkeit ab (eine intern ambigue Policy trägt bereits ≥ 2 Outcome-Werte bei). `NO_ACTION` + Aktions-Outcome ist ein Ambiguitätsfall wie jeder andere; `priority`/Reihenfolge lösen nichts auf.
- **Kanonisierung:** Dataclass→Dict mit exakt den obenstehenden Feldern; `params`-Dicts mit `sort_keys`-Mechanik; Tuples→Listen. `report_id` hasht damit einen vollständig bestimmten Inhalt — kein implementierungsspezifischer Spielraum.
- **`limitations` (deterministisch, 1.17; 7.2-Regel präzisiert 1.18):** `DecisionReport.limitations` enthält in **7.1 exakt** die zwei Literale `["keine automatische Konfliktauflösung", "keine aktionsvorschlagende Komponente in 7.1"]` in dieser Reihenfolge. **In 7.2** gilt: `DecisionReport.limitations` enthält grundsätzlich genau `["keine automatische Konfliktauflösung"]`; ist mindestens ein `ActionProposal` erzeugt worden, kommt `["vorschläge sind nicht freigegeben"]` als zweites Literal hinzu — das 7.1-Literal `"keine aktionsvorschlagende Komponente in 7.1"` entfällt im 7.2-Report, weil es phasenbezogen falsch wäre. `DecisionReport.limitations` und `ActionProposal.limitations` sind **verschiedene Felder mit verschiedenen Verantwortlichkeiten**: das Report-Feld dokumentiert report-weite Einschränkungen; das Proposal-Feld (10.2) dokumentiert ausschließlich relevante, nicht durchgeführte Prüfungen beziehungsweise Einschränkungen der Evaluation — die Literalregeln werden nicht vermischt. Keine weiteren Einträge; keine freiformulierten Begründungen.
- **7.1-Report enthält kein `proposals`-Feld.** ActionProposals werden in 7.2 als Erweiterung des Reports eingeführt (Abschnitt 10, inkl. `supporting_rules`-Provenienz je Proposal); die 7.1-Schnittstelle bleibt damit frei von jeder impliziten Vorschlagserzeugung.
- Der Report behauptet **keine** Wahrheit und keine objektive Richtigkeit — nur regelbasierte, nachvollziehbare Bewertungen.

### 9.3 Report-ID (deterministisch)

`report_id` = SHA-256 über die **kanonische Serialisierung eines explizit definierten Eingabe-Dokuments** — nicht über eine implizit assemblierte Report-Teilmenge. Serialisierung ist der verifizierte Phase-5/6-Mechanismus: `json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=False)` über eine rein JSON-kompatible Struktur, danach SHA-256 über UTF-8 (`rsm/core.py::_json`/`_request_hash`). Alle Dataclass-/NamedTuple-Werte werden vorher in äquivalente Dicts/Tupel→Listen überführt; die Umwandlung ist selbst Teil des Vertrags.

**Eingabe-Dokument (vollständig und abgeschlossen, keine weiteren entscheidungsrelevanten Felder):**

```python
report_id_input = {
    "decision_report": { ... },   # vollständiger Report-Inhalt OHNE report_id-Feld (9)
    "conflict_report": <kanonisiertes ConflictReport | None>,
    "analysis_bindings": [ <kanonische AnalysisBindings inkl. Resultat-Inhalte> ],
    "predicate_catalog_version": POLICY_PREDICATES_VERSION,
}
```

1. **`decision_report`**: alle Felder des `DecisionReport` aus Abschnitt 9 außer `report_id` — also `task_id`, `snapshot_source`, `snapshot_sequence`, `policy_set`, `predicate_catalog_version`, `evaluations` (inkl. `condition_states` mit kanonischen `params`), `policy_outcomes`, `matched_outcomes`, `ambiguities`, `unevaluable`, `conflicting`, `skipped_policies`, `limitations`, `proposals` (7.2; kanonisch serialisiert wie alle anderen Felder). `predicate_catalog_version` geht zusätzlich explizit auf Dokument-Ebene ein (deckt sich mit dem gleichnamigen Report-Feld; beide stammen aus derselben Quelle).
2. **`conflict_report`**: bei Vorhandensein der **vollständige kanonische Inhalt** des übergebenen `ConflictReport` (`task_id`, `snapshot_source`, `snapshot_sequence`, `findings` mit allen `ConflictFinding`-Feldern aus 8.1); bei Fehlen `null`. Die Report-Effekte allein reichen nicht — das Analyse-Input selbst ist Teil der ID.
3. **`analysis_bindings`**: bei Vorhandensein **alle** übergebenen `AnalysisBinding`-Objekte kanonisch serialisiert, **einschließlich** des vollständigen Inhalts von `result` (`analysis_id`, `start_item_id`, `results` mit allen `DependencyResult`/`ImpactResult`-Feldern, `complete`) — nicht nur `analysis_ref`/Provenienz. Die Reihenfolge ist die sortierte Reihenfolge nach `analysis_ref`. Bei Fehlen leere Liste.
4. **`predicate_catalog_version`**: `POLICY_PREDICATES_VERSION` als Ganzzahl.
5. **Weitere entscheidungsrelevante Eingaben:** es gibt keine weiteren — `task`/Snapshot-Inhalte gehen ausschließlich über ihre Projektion in `evaluations`/`condition_states`/`matched_outcomes` ein; sie werden **nicht** separat in das Dokument aufgenommen (keine Doppelzählung, keine verdeckte Abhängigkeit).

**Explizit ausgeschlossen** von der ID-Eingabe: Laufzeit-Objektidentitäten (`id()`), Speicheradressen, Dict-Einfügereihenfolgen (durch `sort_keys` neutralisiert), Tuple-vs-List-Unterschiede (kanonisch als Listen), Zeitstempel außerhalb der kanonischen Inhalte (`approved_at` o. ä. kommen in 7.1 nicht vor), `report_id` selbst sowie alle nicht entscheidungsrelevanten Metadaten. **Gleiche entscheidungsrelevante Eingaben → gleiche `report_id`.**

## 10. Action Proposals [Teilphase 7.2]

### 10.1 `ActionTemplate` und `ActionProposal`

```python
@dataclass(frozen=True)
class ActionTemplate:      # Teil der Policy-Definition (nur in 7.2 instanziierbar)
    operation: Literal["TRANSITION_ITEM"]   # einzige Operation in Phase 7.2
    item_id: str                            # konkretes Ziel-Item (kein optional, keine Variablen)
    requires_evidence: bool = False
    requires_reason: bool = True

@dataclass(frozen=True)
class SupportingRule:
    """Provenienz einer Regel, die ein Proposal mit trägt (10.6)."""
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    outcome: str                     # Outcome der unterstützenden Regel (immer identisch je Proposal)
    priority: int | None             # offengelegt, nie Auswahlkriterium

@dataclass(frozen=True)
class ActionProposal:
    proposal_id: str                        # deterministisch (10.4)
    proposal_fingerprint: str               # kanonischer Inhalts-Hash (10.4, 12.2)
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    supporting_rules: tuple[SupportingRule, ...]   # sortiert, nicht leer — vollständige Provenienz (10.6)
    operation: str
    item_id: str
    target_status: str                      # aus Outcome-Mapping (10.3) — einzige Quelle
    expected_version: int                   # aus technischer Sicht (6.2), nicht aus Predicate-Sicht
    requires_evidence: bool
    requires_reason: bool
    preconditions: tuple[str, ...]
    limitations: tuple[str, ...]
    explanation: str
    proposal_basis: Literal["CURRENT_SNAPSHOT", "HISTORICAL_CONTEXT"]   # 10.5 — verbindliche Ausführbarkeitsmarke
    proposal_text_version: int               # PROPOSAL_TEXT_VERSION (10.2); type is int ≥ 1 —
                                             # öffentliche Provenienz der Textgenerierung, Teil des
                                             # kanonischen Proposal-Inhalts (10.4, 1.18)
    approval_status: Literal["PENDING"] = "PENDING"
```

- `ActionTemplate` wird in 7.2 an `PolicyRule` angefügt (`action_template: ActionTemplate | None = None`). **Kompatibilitätsvertrag (1.2):** `PolicyRule`-Definitionen, die nach dem 7.1-Vertrag ohne `action_template` instanziiert wurden, bleiben gültig — das Feld ist optional mit Default `None`; `None` bedeutet „reine Bewertung, niemals Proposal". Es gibt kein implizites Template und keine Migration bestehender Regeln; 7.1 erzeugt weiterhin **keine** ActionProposals.
- `item_id` im Template wird **zeitlich getrennt** validiert (Abschnitt 13.2):
  - **Bei Policy-Registrierung (vor Snapshot-Laden):** ausschließlich Struktur — `type(item_id) is str`, nicht-leer nach `strip()`, `operation` im erlaubten Vokabular, Template-Felder und JSON-/Typinvarianten. Eine Existenzprüfung ist hier **nicht** möglich und wird nicht vorgetäuscht.
  - **Nach Snapshot-Laden, vor jeder Proposal-Erzeugung — nur für `ACTIVE`-Policies (1.18):** `item_id` muss im Snapshot existieren, zur evaluierten Task gehören und in der technischen Sicht vorhanden sein. Die Existenzprüfung ist an die **Proposal-Erzeugung** gebunden: `RETIRED`-Policies unterliegen nur der strukturellen Validierung bei Registrierung und erzeugen niemals Proposals; ihre Templates werden hier **nicht** auf Existenz geprüft. Fehlerzuordnung (Präzisierung 1.18, delegiert aus §13.1): Snapshot-Nichtexistenz/Task-Fremdheit → `ValidationError`; im Snapshot vorhanden, aber in der internen technischen Sicht fehlend oder dort ohne gültiges `version` → `IntegrityViolation`. Da der Snapshot Single-Task ist, impliziert Nichtexistenz im Snapshot automatisch Task-Fremdheit; es wird kein fremder Task-Zustand geladen.
- `expected_version` stammt **ausschließlich** aus der internen technischen Sicht (6.2) — es ist in der Predicate-Sicht nicht vorhanden und kann von `params` nicht gelesen werden.
- Ein Proposal ist **ausschließlich eine Beschreibung** — kein Token, keine Berechtigung, kein persistierter Zustand.

### 10.2 Proposal-Erzeugung (nur 7.2)

- **Outcome-Aggregation und Proposal-Erzeugung sind getrennte Schritte (1.4):** Zuerst wird das Outcome nach 7.4 aufgelöst (eine Policy bzw. der Report liefert ein Outcome oder `AMBIGUOUS_RULE_SET`). Erst danach werden für ein **eindeutiges** Outcome (`kein AMBIGUOUS_RULE_SET`) die `SATISFIED`-Regeln mit `action_template` zu Aktionsparametern gruppiert (10.6). `NO_ACTION`-Outcomes erzeugen keine Proposals.
- `preconditions`: **beschreibende, nicht ausführbare** Zeichenketten — aus der Evaluation abgeleitete Voraussetzungen. In Phase 7.2 ist die konkrete Literal-Auswahl entschieden und das Feld ist stets das leere Tupel `()` (1.19, D38/VR-5 — siehe Versionsbindung unten). Sie werden **weder geparst noch maschinell interpretiert oder ausgeführt**; eine spätere Phase darf maschinell auswertbare Vorbedingungen nur mit einem ausdrücklich definierten eigenen Daten- und Aggregationsvertrag einführen (1.10).
- `limitations`: ausschließlich relevante, nicht durchgeführte Prüfungen beziehungsweise Einschränkungen der Evaluation (z. B. `NOT_EVALUABLE`-Bedingungen anderer Regeln, Analyse-Inputs fehlten, „downstream analyses not recomputed").
- **Versionsbindung der Proposal-Generierung (1.18):** Die Generierungsregeln für `preconditions`/`limitations`/`explanation` sind an die Konstante `PROPOSAL_TEXT_VERSION` gebunden — sie ist ein eigenständiger Versionsvertrag neben `POLICY_PREDICATES_VERSION` (fachliche Evaluation) und `SIMULATION_CHECKS_VERSION` (Simulation). `PROPOSAL_TEXT_VERSION` ist ein **öffentliches** Proposal-Feld (`proposal_text_version`), Teil des kanonischen Inhalts (10.4) und damit von `proposal_fingerprint`, `proposal_id` und `report_id`; sie ist keine Implementierungskonvention. Änderungen der Generierungsregeln erfordern einen Versionssprung; die konkrete Literal-Auswahl der `preconditions` ist Teil der 7.2-Spezifikation — dort **entschieden (1.19, D38/VR-5)**: Phase 7.2 erzeugt keine `detection_basis`-Preconditions (`preconditions = ()`); Konfliktbedingungen werden an 7.3/7.4 delegiert. Der Mastervertrag legt sie nicht als bestätigte Ausführungsbedingungen fest.
- `approval_status` ist im Report `PENDING`; Freigabe erzeugt ein separates `Approval`-Objekt (Abschnitt 12).
- Jedes erzeugte Proposal erhält `proposal_basis` gemäß dem tatsächlich verwendeten Evaluationspfad (10.5): `CURRENT_SNAPSHOT` nur auf dem direkten Live-`Snapshot`-Pfad, sonst `HISTORICAL_CONTEXT`.

### 10.3 Outcome→Aktions-Mapping (einzige Autorität)

| `outcome` | `operation` | `target_status` |
|---|---|---|
| `REVIEW_SUGGESTED` | `TRANSITION_ITEM` | `UNDER_REVIEW` |
| `CONFIRM_SUGGESTED` | `TRANSITION_ITEM` | `CONFIRMED` |
| `REJECT_SUGGESTED` | `TRANSITION_ITEM` | `REJECTED` |
| `INVALIDATE_SUGGESTED` | `TRANSITION_ITEM` | `INVALIDATED` |
| `RESOLVE_SUGGESTED` | `TRANSITION_ITEM` | `RESOLVED` |
| `NO_ACTION` | — (kein Proposal) | — |

**Autoritätsregel (verbindlich):** Das `outcome` ist die fachliche Entscheidung. Die Abbildung `outcome → (operation, target_status)` ist die **einzige** Quelle für die resultierende Aktion. `ActionTemplate` enthält **kein** `target_status`-Feld (entfernt in 1.1) und kann damit keine konkurrierende Zielstatus-Autorität bilden. Die Statusgültigkeit wird **nicht** von der Policy entschieden, sondern in der Simulation (11) gegen `validate_transition` geprüft und im Proposal als `limitations`/`preconditions`-Hinweis dokumentiert.

Weitere Operationen (`CREATE_RELATIONSHIP`, `REVOKE_RELATIONSHIP`, `LINK_EVIDENCE`, `ADD_ITEM`, `ADD_EVIDENCE`) sind im `operation`-Vokabular **reserviert**, aber in Phase 7.2 nicht instanziierbar.

### 10.4 Proposal-Identität und Fingerprint (verbindlich, 1.5)

`proposal_id` und `proposal_fingerprint` leiten sich aus **derselben** vollständigen Inhaltsidentität ab — es gibt keine unterschiedliche Inhaltsmenge für die beiden Werte:

1. **Vollständiger kanonischer Inhalt:** Alle Felder des `ActionProposal` **ohne** `proposal_id`, `proposal_fingerprint` und `approval_status` — also `task_id`, `snapshot_source`, `snapshot_sequence`, `supporting_rules` (kanonisch sortierte Menge), `operation`, `item_id`, `target_status`, `expected_version`, `requires_evidence`, `requires_reason`, `preconditions`, `limitations`, `explanation`, `proposal_basis`, **`proposal_text_version`** (1.18). `approval_status` ist Metadaten und fließt in **keine** der beiden Berechnungen ein.
2. **`proposal_fingerprint`** = SHA-256 über die kanonische Serialisierung dieses Inhalts (Mechanismus analog `core.py::_json`/`_request_hash`: `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)` über die kanonische Struktur, UTF-8, Hex-Digest). Er ist die verbindliche Bindungsgrundlage für `Approval` (12.2).
3. **`proposal_id`** = deterministisch **aus dem Fingerprint** abgeleitet: SHA-256 über die kanonische Serialisierung `{"domain": "rsm.phase7.proposal_id.v1", "proposal_fingerprint": <fingerprint>}` (gleicher Serialisierungsmechanismus), dargestellt als `"proposal:" + <Hex-Digest>`. Das Domain-Präfix verhindert Kollisionen mit anderen Hash-Verwendungen.

**Konsequenz (1.5):** identischer vollständiger Proposal-Inhalt → identische `proposal_id` **und** identischer `proposal_fingerprint`; abweichender Inhalt (inkl. `preconditions`/`limitations`/`explanation`/`supporting_rules`-Menge) → abweichender Fingerprint **und** abweichende `proposal_id`. Beide Werte können nicht mehr unterschiedliche Inhaltsidentitäten repräsentieren. Beide sind deterministisch: gleiche entscheidungsrelevante Eingaben → gleiche IDs.

### 10.5 Historische vs. aktuelle Proposals (verbindlich, 1.2)

Historische Policy-Evaluationen und historische DecisionReports sind zulässig; sie dienen der Rekonstruktion und Bewertung eines früheren Zustands. Die Grenze zur Ausführbarkeit ist explizit:

- **Kennzeichnung:** Jedes `ActionProposal` trägt `proposal_basis`:
  - `CURRENT_SNAPSHOT` — ausschließlich wenn die Evaluation auf dem direkten aktuellen `Snapshot`-Pfad (`snapshot_source="projection"`, Live-Auswertung innerhalb des Aufrufs) erfolgte.
  - `HISTORICAL_CONTEXT` — bei `HistoricalContextObject`- **und** bei `ContextObject`-Pfad (caller-übergebener Kontext; die Engine kann dessen Frische nicht gegen den Live-Watermark garantieren, ohne eine neue Abfrage zu starten — was dem reinen Evaluationsvertrag widersprechen würde).
- **`snapshot_sequence`-Gleichheit ist kein Freibrief:** Auch wenn `as_of_sequence` zufällig dem aktuellen `current_watermark` entspricht, bleibt `proposal_basis="HISTORICAL_CONTEXT"` — entscheidend sind Snapshot-Quelle **und** Kontext-Herkunft, nicht nur die Sequenz.
- **Ein historischer Vorschlag ist nicht ausführbar.** `validate_approved_proposal` lehnt ihn ab (12.2), bevor der Aufrufer eine Core-Operation ausführen kann. Eine `Approval` auf einen historischen Vorschlag macht diesen **nicht** ausführbar — sie kann einen historischen Vorschlag nicht in einen aktuellen Ausführungsauftrag umwandeln.
- **Kein stiller Ersatz:** Es gibt keine automatische Aktualisierung, keine Neu-Evaluation im Hintergrund und keine stille Neuerzeugung eines veralteten oder historischen Proposals. Wer einen aktuellen Ausführungsauftrag benötigt, muss die Policy auf einem aktuellen Snapshot erneut evaluieren und den resultierenden Proposal separat freigeben.

### 10.6 Proposal-Gruppierung bei mehreren passenden Regeln (verbindlich, 1.4)

Enthalten mehrere `SATISFIED`-Regeln bei **eindeutigem** Outcome unterschiedliche `ActionTemplate`-Parameter, ist das Outcome eindeutig, die **Aktion** aber nicht. Regeln:

1. Ein `ActionProposal` repräsentiert **genau eine** konkrete Aktion: `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)` — die **Aktionsparameter-Menge**.
2. Unterschiedliche Ziel-Items oder unterschiedliche Aktionsparameter (`requires_evidence`/`requires_reason` aus dem jeweilige `ActionTemplate`) werden **niemals** zu einem Proposal zusammengefasst — sie erzeugen eigenständige Proposals, auch bei gleichem Outcome.
3. Mehrere Regeln mit **identischen** Aktionsparametern unterstützen **dasselbe** Proposal; `supporting_rules` enthält dann die vollständige, sortierte Provenienz aller unterstützenden `(policy_id, policy_version, rule_id, rule_version)`-Tupel samt `outcome` und `priority` (offengelegt). Nichts wird zusammengefasst oder verworfen.
4. Regeln ohne `action_template` oder mit `outcome="NO_ACTION"` nehmen an keiner Aktionsgruppe teil; sie bleiben reine `RuleEvaluation`-Einträge.
5. `AMBIGUOUS_RULE_SET` (unterschiedliche Outcomes) erzeugt **kein** Proposal — die Outcome-Mehrdeutigkeit geht der Aktions-Gruppierung immer vor. `priority` ist ein Datenfeld und **löst weder Outcome- noch Aktionsmehrdeutigkeit** auf; es gibt keine implizite Gewinnerregel.
6. **Deterministische Ordnung und Identität:** Proposals werden nach ihrer kanonischen Aktionsparameter-Menge gruppiert; innerhalb einer Gruppe ist `supporting_rules` nach `(policy_id, policy_version, rule_id, rule_version)` sortiert. `proposal_fingerprint` und `proposal_id` leiten sich beide aus demselben vollständigen kanonischen Proposal-Inhalt ab — einschließlich der kanonisch sortierten `supporting_rules`-Menge (10.4). Zwei Aufrufe mit identischen Aktionsparametern und identischen unterstützenden Regeln liefern identische `proposal_id`s; abweichende Regelmengen sind unterschiedliche Provenienz und werden über `supporting_rules` in Fingerprint und ID abgebildet.
7. **Aggregation der übrigen Proposal-Felder (verbindlich, 1.7, präzisiert 1.9):** Beim Zusammenführen mehrerer unterstützender Regeln zu einem Proposal entstehen die nicht-aktionsspezifischen Felder nach folgenden deterministischen Regeln — die Aggregation ist reihenfolgeunabhängig, es gibt keine implizite Gewinnerregel, und **alle Inhaltsbeiträge** der unterstützenden Regeln bleiben in den aggregierten Feldern enthalten (die **Zuordnung** einzelner Texte zu ihren jeweiligen Regeln kann dabei verloren gehen — die vollständige Regel-Provenienz bleibt über `supporting_rules` erhalten; eine individuelle Text-zu-Regel-Zuordnung ist eine separate spätere Designentscheidung, kein stiller Vertrag):
   - `snapshot_source`, `snapshot_sequence`, `proposal_basis`: evaluations-level Konstanten — alle unterstützenden Regeln stammen aus **derselben** Evaluation auf demselben Snapshot-Pfad; die Felder sind über alle Regeln identisch und werden unverändert übernommen. Ein abweichender Wert innerhalb einer Gruppe ist strukturell ausgeschlossen (anders ließe sich die Gruppe nicht auf einen Snapshot zurückführen).
   - `proposal_text_version` (1.18): **Engine-Konstante** — jeder Proposal erhält den Wert der aktuellen `PROPOSAL_TEXT_VERSION`; er ist über alle Proposals einer Evaluation identisch und kein Aggregationsgegenstand.
   - `preconditions`, `limitations`: **sortierte, deduplizierte Vereinigung** der Beiträge aller unterstützenden Regeln (kanonisch: lexikografisch sortierte eindeutige Strings). Begründung: Die Felder sind beschreibende, nicht ausführbare Bedingungen; die Vereinigung ist die konservative, informationserhaltende Aggregation — unterschiedliche Voraussetzungen oder Einschränkungen verschiedener Regeln bleiben vollständig sichtbar. In 7.2 sind dies reine Dokumentationszeichenketten; falls eine spätere Phase maschinell ausgewertetete Vorbedingungen einführt, ist dort eine eigene Aggregationsregel zu definieren (dann ist die Vereinigung nicht automatisch semantikerhaltend — offener Punkt für 7.5, kein stiller Vertrag).
   - `explanation`: deterministische Verkettung der `explanation`-Beiträge der unterstützenden Regeln in **kanonischer `supporting_rules`-Reihenfolge**, Duplikate entfernt (erste Occurrence in kanonischer Reihenfolge), Separator `" | "`. Da `supporting_rules` kanonisch sortiert ist, ist die Verkettung von der Eingabereihenfolge unabhängig. **Beitragsquelle (entschieden 1.18, schließt VR-1):** der `explanation`-Beitrag jeder unterstützenden Regel ist ihre **`description`** (`PolicyRule.description` — Pflichtfeld, nicht-leer). `explanation` ist damit die **aggregierte, deklarative Beschreibung der Regeln**, die das Proposal tragen — sie kann die Regelbedingung beschreiben und nicht zwingend die abgeleitete Aktion; sie ist **keine** vom Engine geprüfte Begründung der fachlichen Richtigkeit der Aktion und wird nicht maschinell generiert.
   - **Fingerprint-/ID-Einbeziehung:** alle aggregierten Felder sind Teil des vollständigen Proposal-Inhalts und gehen damit in `proposal_fingerprint` und `proposal_id` ein (10.4). Zwei Regelmengen mit identischen Aktionsparametern, aber abweichenden `preconditions`/`limitations`/`explanation`-Beiträgen ergeben **unterschiedliche** Fingerprints und IDs — keine stillschweigende Äquivalenz.
   - **Nicht aggregierbar:** Ein Fall, in dem die Vereinigung/Verkettung nicht eindeutig oder nicht sicher wäre, ist in 7.2 nicht vorhanden — die Felder sind beschreibende Zeichenketten ohne Semantik, die eine Auswahl zwischen Alternativen erfordern würde. Sollte eine Kombination nicht eindeutig aggregierbar sein, ist dies als Vertragsverstoß zu behandeln (kein stilles Auswählen).

## 11. Simulation [Teilphase 7.3]

### 11.1 Umfang und Modell

`simulate_changes(*, snapshot: Snapshot | ContextObject | HistoricalContextObject, changes: Iterable[SimulatedChange], policies: Iterable[Policy] = (), conflict_rules: ... = None) -> SimulationReport` — `changes` wird **genau einmal** vollständig materialisiert (`tuple(changes)`); Materialisierungsfehler (Iterator wirft) → `ValidationError` vor Simulationsbeginn; die Materialisierung ersetzt keine implizite Sortierung (11.3, 1.17). Der optionale `conflict_rules`-Parameter aktiviert die hypothetische Conflict-Recalculation (11.8, 1.25); seine Identitätssemantik (`None` vs. `()` vs. Regelmenge) und sein Typvertrag werden dort verbindlich festgelegt.

```python
@dataclass(frozen=True)
class SimulatedChange:
    sequence: int                  # explizite Positionsnummer (1..n), keine implizite Ordnung
    operation: Literal["TRANSITION_ITEM"]
    item_id: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...] = ()
```

Zusätzlich (1.21) existiert die Proposal-Facade `simulate_proposals` (11.7) mit eigenem Eingabetyp `SimulatedProposal`; beide Funktionen liefern **denselben** `SimulationReport`-Typ (11.5) — es gibt keine parallele Report-Architektur und keine zweite Ergebnissemantik.

### 11.2 Prüfebenen (präzisiert — keine Überbehauptung)

Die Simulation trennt ausdrücklich vier Ebenen und behauptet **nur**, was sie tatsächlich prüft:

| Ebene | Prüfung | Status |
|---|---|---|
| **Matrix-Zulässigkeit** | `validate_transition(item_type, current_status, target_status)` — unveränderte Funktion aus `transitions.py` | `MATRIX_VALID` / `MATRIX_INVALID` |
| **Simulierte Vorbedingungen** | `reason`-Pflicht, `FINAL_REQUIRING_SUPPORT`-Evidenz/Reason-Regel — gegen die **Snapshot-Daten** ausgewertet (Existenz von `evidence_refs` im Snapshot, reason nicht leer) | `PRECONDITIONS_MET` / `PRECONDITION_VIOLATION` / `NOT_VERIFIABLE` |
| **Nicht prüfbare Core-Voraussetzungen** | z. B. konkurrierende Versionsstände zum realen Ausführungszeitpunkt, Idempotenz-Key-Kollisionen, Transaktionskonflikte — die Simulation sieht nur den übergebenen Snapshot | immer `NOT_VERIFIED`, explizit gelistet |
| **Abschließende technische Validierung** | `apply_transition` bei Ausführung: Version, Transition, Refs, Task-Existenz, Idempotenz — **alle** Core-Prüfungen | nicht Teil der Simulation; Core bleibt alleinige Autorität |

**Verbindliche Aussagegrenze:** Ein `MATRIX_VALID` + `PRECONDITIONS_MET`-Ergebnis bedeutet **nicht** „die Operation ist ausführbar". Es bedeutet nur: „gegen den übergebenen Snapshot ist die Transition matrix-konform und die simulierten Vorbedingungen sind erfüllt". Die Simulation behauptet **niemals** vollständige technische Ausführbarkeit, solange sie nicht sämtliche Core-Prüfungen reproduziert — und sie reproduziert sie nicht (Version-Freshness, Idempotenz, konkurrierende Transaktionen sind realzeitabhängig). `NOT_VERIFIED`-Einträge sind Pflichtbestandteil jedes `SimulationReport`-Eintrags.

**Reason-Semantik (präzisiert 1.21, verbindlich):** `reason` wird auf zwei getrennten Ebenen geprüft — als **Eingabevertrag** (`type is str`; alles andere → `ValidationError`, 11.3) und als **simulierte Vorbedingung** (fachlich leer → `PRECONDITION_VIOLATION`). Vier Fälle, eindeutig getrennt:

| `reason`-Fall | Ergebnis |
|---|---|
| `type(reason) is not str` (z. B. `None`, `int`) | `ValidationError` — strukturell ungültige Eingabe, kein Simulationsgegenstand |
| `type is str`, aber `not reason.strip()` (leer oder nur Whitespace) | `PRECONDITION_VIOLATION` + `precondition_detail="REASON_EMPTY"` — fehlende fachliche Voraussetzung, **reguläres negatives Simulationsergebnis, keine Exception** |
| `reason` nicht leer, `target_status ∈ FINAL_REQUIRING_SUPPORT`, keine `evidence_refs` | `PRECONDITIONS_MET` — die Core-Regel `not refs and not reason.strip()` ist durch nicht-leeren `reason` bereits erfüllt |
| `reason` leer **und** `target_status ∈ FINAL_REQUIRING_SUPPORT` **und** keine `evidence_refs` | `PRECONDITION_VIOLATION`; `precondition_detail="REASON_EMPTY"` hat kanonischen Vorrang — das FINAL-Literal wird in 7.3 **nicht** emittiert |

Die Trennung ist eine Zuordnung, keine Umdeutung: Typ-/Vokabular-/Existenzverstöße sind `ValidationError`; fachlich nicht erfüllte Core-Voraussetzungen sind `precondition_result`-Befunde. Ein `PRECONDITION_VIOLATION` wird niemals zu `ValidationError` „hochgestuft", ein `ValidationError` niemals zu einem Report-Befund „heruntergestuft" — die Fehlergrenze ist eine Zuordnung, keine Umdeutung. Andernfalls wäre `PRECONDITION_VIOLATION` faktisch unerreichbar und die Vier-Ebenen-Trennung degeneriert; die Tabelle oben führt „reason-Pflicht" ausdrücklich unter *simulierte Vorbedingungen*, nicht unter Eingabeverträge.

**Exact-Type-Vertrag vs. Core (präzisiert 1.22, Audit-F-1 — verbindlich):** Phase 7.3 verwendet bewusst einen **strengeren** Eingabevertrag als der Core-Pfad `_validate_transition`: Core prüft `isinstance(reason, str)`, die Simulation verlangt `type(reason) is str` und lehnt `str`-Subclasses ab. Für JSON-kanonische Eingaben entsteht dadurch **keine** praktische Abweichung — Subclass-Objekte sind im kanonischen Datenbereich nicht repräsentierbar. Die strengere Prüfung verhindert keine Core-zulässige Simulation im kanonischen Eingabebereich; sie schränkt ausschließlich nicht-kanonische Python-Eingaben ein. Exact-Type-Disziplin ist spec-weit konsistent (`sequence`: `type is int`; `evidence_refs`-Einträge: `type is str`) und entspricht der Core-Konvention an anderen Stellen (Event-Validierung: `type(...) is not str`).

**`NOT_VERIFIABLE` und FINAL-Literal in 7.3 (präzisiert 1.21):** Der `precondition_result`-Wert `NOT_VERIFIABLE` bleibt Teil des Typs, wird aber in Phase 7.3 **nie emittiert** — die simulierten Vorbedingungen (reason-Pflicht, `FINAL_REQUIRING_SUPPORT`-Regel) sind gegen den übergebenen Snapshot vollständig entscheidbar. Ebenso wird das `precondition_detail`-Literal der FINAL-Regel (`"FINAL_TRANSITION_REQUIRES_EVIDENCE_OR_REASON"`) in 7.3 nicht emittiert — es setzt `reason`-Leerheit voraus, für die `REASON_EMPTY` Vorrang hat. Beide Werte bleiben für spätere Erweiterungen reserviert (analog `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE`, D19).

### 11.3 Simulationsregeln

- **Reihenfolge und Sequenztypen (präzisiert, 1.7/1.10):** Vor jeder Sequenzmengenprüfung muss für jedes `change.sequence` gelten: `type(change.sequence) is int` — `bool`, `float`, `str` und alle anderen Typen führen zu `ValidationError`; die Typprüfung erfolgt ausdrücklich **vor** der Mengenprüfung. Die Sequenzmenge der übergebenen `changes` muss **exakt** `{1, 2, ..., n}` sein — also lückenlos und bei 1 beginnend. **Doppelte** Sequenzen, **fehlende** Sequenzen und Sequenzen **außerhalb** des gültigen Bereichs (≤ 0 oder > n) führen jeweils zu `ValidationError`. Es gibt **keine** implizite Sortierung als Ersatz für ungültige Sequenzwerte — eine unkanonische Sequenzmenge ist ein Eingabefehler, kein stiller Reorder. Die **Ausführungsreihenfolge** bleibt aufsteigend nach `sequence`. Zusätzlich werden `changes` vor Simulationsbeginn strukturell validiert: `item_id` muss ein Item des Snapshots referenzieren (existiert, gehört zur Task) → sonst `ValidationError`; `operation`/`target_status`-Vokabular → sonst `ValidationError`; `reason` unterliegt **nur** dem Typvertrag (`type is str` → sonst `ValidationError`) — ein leerer oder nur aus Whitespace bestehender `reason` ist **kein** Eingabefehler, sondern eine simulierte Vorbedingungsverletzung (`PRECONDITION_VIOLATION`, `precondition_detail="REASON_EMPTY"`; 11.2, präzisiert 1.21). Es gibt keine stillen Defaults für unbrauchbare Änderungen.
- **`evidence_refs`-Eingabevertrag (verbindlich, 1.10):** `evidence_refs` muss exakt ein `tuple` sein; jeder Eintrag muss exakt `str` (`type is str`) und nach `strip()` nicht leer sein; doppelte Evidence-IDs sind unzulässig → `ValidationError`. Jede referenzierte Evidence muss im übergebenen Snapshot existieren und zur Task gehören — fehlende oder task-fremde Referenzen → `ValidationError`. Die Prüfung erfolgt **ausschließlich** anhand des übergebenen Snapshot-Zustands; sie trifft keine Aussage über Wahrheit oder Qualität der Evidence und reproduziert nicht sämtliche Core-Prüfungen — die abschließende Core-Validierung bleibt bei der tatsächlichen Ausführung allein maßgeblich.
- **Leere `changes`-Sequenz (verbindlich, 1.10):** `changes=()` ist zulässig. Die Sequenzmengenprüfung akzeptiert den leeren Fall mit `n=0`; es werden keine Change-Einträge erzeugt, der hypothetische Zustand bleibt unverändert, der Report enthält eine leere Änderungsliste, `post_evaluation` wird entsprechend der bestehenden Optionalitätsregel für `policies` behandelt, und es entstehen **keine** `NOT_VERIFIED`-Einträge, da keine Änderung simuliert wurde.
- **Hypothetischer Zustand:** deepcopy des kanonischen Snapshots; keine persistenten Änderungen, keine Events, keine Writes.
- **Deterministische Fortschreibungsregel (verbindlich, 1.3):** Jede `SimulatedChange` wird gegen den **letzten gültigen hypothetischen Zustand** geprüft (Ebene 11.2). Der Zustand wird **nur** fortgeschrieben, wenn **alle** Vorbedingungen erfüllt sind:

  | Änderungsergebnis (11.2) | Hypothetischer Zustandsupdate | Report-Eintrag |
  |---|---|---|
  | `MATRIX_VALID` **und** `PRECONDITIONS_MET` | **ja** — `status → target_status`, `version → version + 1` (analog Core-Vertrag) | `state_advanced=true` |
  | `MATRIX_INVALID` | nein — keine Status-/Versionsänderung | `state_advanced=false` + Matrix-Befund |
  | `PRECONDITION_VIOLATION` | nein | `state_advanced=false` + Vorbedingungs-Befund |
  | `NOT_VERIFIABLE` (simulierte Vorbedingungen nicht prüfbar) | nein — konservativ: ein nicht verifizierter Zustand gilt nicht als erfüllt | `state_advanced=false` + Befund |
  | `MATRIX_VALID` + `PRECONDITIONS_MET` mit `NOT_VERIFIED`-Einträgen | **ja** — `NOT_VERIFIED` blockiert die Fortschreibung **nicht** (sie sind inherent, siehe 11.2); sie werden als Befunde reported | `state_advanced=true` + `NOT_VERIFIED`-Liste |

  - Folgeänderungen prüfen **immer** gegen den letzten gültigen hypothetischen Zustand — eine abgelehnte Änderung hinterlässt keinen partiellen Zustand und kann keine „Geisteränderung" erzeugen.
  - Es gibt **keine** automatische Korrektur, Umdeutung oder stillschweigende Teilfortschreibung einer ungültigen Änderung.
  - **`BLOCKED_BY_PREVIOUS_CHANGE`:** in 7.3 **nicht erreichbar** — `SimulatedChange` hat keine Inter-Change-Dependencies; jede Änderung wird unabhängig gegen den aktuellen hypothetischen Zustand bewertet, sodass eine frühere Ablehnung die Bewertung einer Folgeänderung nicht unmöglich macht (sie wird nur gegen den unveränderten Zustand geprüft). Der Status ist für eine spätere Phase mit expliziten Change-Dependencies (7.5+) reserviert und wird in 7.3 nie emittiert.
  - **`INVALID_SEQUENCE`:** unter der Fortschreibungsregel nicht mehr als eigener Ergebniswert erforderlich — Matrix-/Vorbedingungsbefunde decken die Fälle ab; der Wert bleibt für 7.5 reserviert.
  - Pro-Change-Report-Eintrag enthält `state_advanced: bool` (nach obiger Tabelle), sodass die Fortschreibung aus dem Report rekonstruiert werden kann.
- **Policy-Re-Evaluation (optional):** übergebene `policies` können die hypothetische Folge bewerten (`post_evaluation` im Report). Ohne Policies bleibt die Simulation rein technisch.
- **Dependencies/Conflicts-Rekalculation:** Dependency-/Impact-Rekalculation nicht automatisch (Aufwand) — `limitations`-Eintrag `"downstream analyses not recomputed"` gilt weiterhin für sie. **Conflict-Recalculation ist seit 1.25 (11.8) optional caller-gesteuert** (`conflict_rules`); bei Aktivierung entfällt das Literal und `hypothetical_analysis` trägt den Wrapper. *O2 teilweise geschlossen (19)."
- **Provenienz:** `snapshot_source`, `snapshot_sequence`, Änderungsliste mit `sequence`, je Änderung die vier Ebenen-Ergebnisse (11.2) inkl. `NOT_VERIFIED`-Liste.

#### Simulations-Ergebnisdatentypen und `NOT_VERIFIED`-Katalog (verbindlich, 1.4)

**Zwei disjunkte Kategorien — technisch nicht vermischbar:**

| Kategorie | Datentyp | Bedeutung | Wirkung auf `state_advanced` |
|---|---|---|---|
| **Vorbedingungsstatus** | `precondition_result: Literal["PRECONDITIONS_MET","PRECONDITION_VIOLATION","NOT_VERIFIABLE"]` — eigenständiges Enum-Feld des Change-Ergebnisses, **kein** `NotVerifiedRecord` | `NOT_VERIFIABLE`: eine für die hypothetische Transition erforderliche Vorbedingung kann anhand des übergebenen Snapshots nicht geprüft werden | `PRECONDITION_VIOLATION` **und** `NOT_VERIFIABLE` → `state_advanced=false` |
| **Einschränkungsbefund** | `not_verified: tuple[NotVerifiedRecord, ...]` — eigene Liste, **nie** ein `precondition_result`-Wert | `NOT_VERIFIED`: eine reale Core-Voraussetzung kann durch die Simulation nicht garantiert werden; dokumentierte Einschränkung | blockiert **nicht**; `state_advanced` folgt ausschließlich `matrix_result` + `precondition_result` |

`matrix_result: Literal["MATRIX_VALID","MATRIX_INVALID"]` ist das dritte Statusfeld. Ein `NOT_VERIFIED`-Eintrag kann **technisch nicht** als `NOT_VERIFIABLE`-Vorbedingungsstatus erscheinen — sie sind unterschiedliche Typen und unterschiedliche Report-Felder. `NOT_VERIFIABLE` ist ausschließlich ein `precondition_result`-Wert; `check`-Werte des Katalogs sind ausschließlich `NotVerifiedRecord`-Inhalte.

```python
@dataclass(frozen=True)
class NotVerifiedRecord:
    check: str      # ausschließlich Werte aus SIMULATION_CHECKS_KATALOG (SIMULATION_CHECKS_VERSION = 1)
    detail: str     # Pflichtfeld; leerer String = keine zusätzliche Erläuterung; darf den check-Wert niemals ersetzen
```

**`SIMULATION_CHECKS_KATALOG` (`SIMULATION_CHECKS_VERSION = 1`) — vollständig, keine weiteren Werte in 7.3:**

| `check`-Wert | Bedeutung | Nicht durchführbare Prüfung | Erzeugung |
|---|---|---|---|
| `version_freshness` | die zum Ausführungszeitpunkt aktuelle Item-Version kann von der simulierten (`hypothetical version`/`expected_version`) abweichen — die Simulation kennt nur den Snapshot-Zustand | ob `item.version` zum Commit-Zeitpunkt noch der simulierten Version entspricht (konkurrierende Mutation) | **immer**, je simulierte Änderung |
| `idempotency_collision` | der vom Aufrufer später gewählte `idempotency_key` kann mit einem anderen Request kollidieren oder die Operation bereits gelaufen sein | Idempotenz-Lookup gegen `idempotency_records` (Key unbekannt zur Simulationszeit) | **immer**, je simulierte Änderung |
| `concurrent_transaction` | eine konkurrierende Schreibtransaktion **kann** die Ausführung blockieren oder serialisieren (`StorageBusy`/Wartezeit) — der Eintrag beschreibt eine **nicht verifizierbare Ausführungsbedingung** und behauptet **ausdrücklich nicht**, dass tatsächlich eine konkurrierende Transaktion existiert oder ein Transaktionskonflikt eintreten wird | Transaktions-/Lock-Situation zum Ausführungszeitpunkt | **immer**, je simulierte Änderung; blockiert die hypothetische Fortschreibung **nicht** |

- `check` ist ein **versionsierter Katalogwert** (`SIMULATION_CHECKS_VERSION = 1`); Katalog-Erweiterungen erfordern einen Versionssprung. `detail` ist Freitext und **darf den maschinenlesbaren `check`-Wert niemals ersetzen** — ein `NotVerifiedRecord` ohne Katalog-`check` ist unzulässig.
- Ein `check`-Wert außerhalb des Katalogs ist ein Vertragsverstoß → `IntegrityViolation` (das Report-Datenmodell ist maschinenlesbar und geschlossen).
- **Keine vorsorglichen oder redundanten Einträge:** Es werden genau die drei Katalog-Einträge je simulierter Änderung erzeugt; es gibt keine weiteren `check`-Werte und keine Duplikate.

### 11.4 Simulations- vs. Policy-Semantik

Die Simulation beantwortet **nur** „wäre diese Änderung gegen den Snapshot matrix-konform und vorbedingungen-konform?" — sie ist keine Policy-Empfehlung und erzeugt keine Approval. Ein `MATRIX_VALID`-Ergebnis ist weder Freigabe noch Ausführung.

### 11.5 Ergebnisdatentypen und `SimulationReport` (verbindlich, 1.21/1.25)

```python
@dataclass(frozen=True)
class SimulatedChangeResult:
    sequence: int
    operation: str                          # "TRANSITION_ITEM" (aus SimulatedChange übernommen)
    item_id: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...]
    matrix_result: Literal["MATRIX_VALID", "MATRIX_INVALID"]
    precondition_result: Literal["PRECONDITIONS_MET", "PRECONDITION_VIOLATION", "NOT_VERIFIABLE"]
    matrix_detail: str                      # deterministisches Literal; "" bei MATRIX_VALID
    precondition_detail: str                # deterministisches Literal; "" bei PRECONDITIONS_MET
    state_advanced: bool
    not_verified: tuple[NotVerifiedRecord, ...]
    proposal: ProposalSimulationRecord | None = None
```

- `reason`/`evidence_refs` werden vollständig in das Ergebnis übernommen — sie sind Teil der simulierten Änderung und für die 7.4-Nachvollziehbarkeit erforderlich.
- `matrix_detail`/`precondition_detail` sind **deterministische Literale**, keine Exception-Messages: `matrix_detail ∈ {"", "TRANSITION_NOT_ALLOWED"}`; `precondition_detail ∈ {"", "REASON_EMPTY", "FINAL_TRANSITION_REQUIRES_EVIDENCE_OR_REASON"}` — das FINAL-Literal wird in 7.3 nicht emittiert (11.2). Beide bleiben bei identischen Eingaben byte-identisch.
- `state_advanced` ist das verbindliche Fortschreibungsflag (D19); `proposal` ist `None` für `simulate_changes`-Ergebnisse und trägt bei `simulate_proposals` den Proposal-Record (11.7). **Ein einziges Ergebnis- und Report-Modell für beide Funktionen** — keine parallele Report-Architektur.
- Die vierte Ebene („abschließende technische Validierung") ist **kein** Ergebnisfeld — sie ist nicht Teil der Simulation (11.2) und erscheint als `limitations`-Eintrag.

`ProposalSimulationRecord` (optional, nur `simulate_proposals`):

```python
@dataclass(frozen=True)
class ProposalSimulationRecord:
    proposal_id: str
    proposal_fingerprint: str
    proposal_basis: str                    # "CURRENT_SNAPSHOT" | "HISTORICAL_CONTEXT"
    proposal_snapshot_sequence: int
    expected_version_check: Literal["MATCH", "MISMATCH"]
    requirements_check: Literal["MET", "VIOLATION"]
```

`SimulationReport` — einziger Report-Typ beider Funktionen:

```python
@dataclass(frozen=True)
class SimulationReport:
    simulation_id: str                     # deterministisch abgeleitet (11.6)
    task_id: str                           # Task des übergebenen Snapshots (Provenienz, Teil der ID)
    snapshot_source: str                   # "projection" | "event_log" des übergebenen Snapshots
    snapshot_sequence: int
    simulation_checks_version: int         # = SIMULATION_CHECKS_VERSION (= 1)
    results: tuple[SimulatedChangeResult, ...]   # sortiert nach sequence
    post_evaluation: DecisionReport | None
    hypothetical_analysis: ... | None            # 1.25: Rekalculations-Wrapper (11.8); None bei deaktivierter Rekalculation
    limitations: tuple[str, ...]           # sortiert-dedupizierte Literale
```

- `task_id` ist Report-Provenienz analog `DecisionReport.task_id` und Teil des kanonischen Identitätsinhalts (11.6).
- `post_evaluation` ist `None` bei `policies=()`; sonst `evaluate_policy` über den **finalen hypothetischen Zustand** — ohne `conflict_report`/`analysis_bindings` (sie sind an den Original-Snapshot gebunden; ihre Findings/Results wurden nicht auf dem hypothetischen Zustand berechnet). `post_evaluation.snapshot_source="projection"` ist bei `Snapshot`-Übergabe ein **Typ-Pfad-Artefakt** und **keine** Provenienz-, Frische- oder Genauigkeitsaussage der Simulation — die alleinige Provenienzautorität ist `SimulationReport.task_id`/`snapshot_source`/`snapshot_sequence`. Fehler aus `evaluate_policy` propagieren unverändert (`ValidationError`/`IntegrityViolation`/`PolicyEvaluationError`).
- `limitations` enthält **immer** `"keine ausführbarkeits- oder freigabegarantie"` (11.2/11.4); `"downstream analyses not recomputed"` ist **konditional** (1.25, 11.8): es wird genau dann emittiert, wenn die hypothetische Conflict-Recalculation **nicht** ausgeführt wurde (`conflict_rules=None`); bei erfolgreicher Rekalculation entfällt es. Zusätzlich **genau dann, wenn** mindestens ein `results[*].proposal` nicht `None` ist: `"vorschlagsbasis ist keine freigabe"`. Die Literal-Regel ist inhaltsbasiert und deterministisch: `simulate_proposals(proposals=())` und `simulate_changes(changes=())` auf demselben Snapshot sind inhaltlich nicht unterscheidbar.
- `hypothetical_analysis` (1.25): `None` bei deaktivierter Rekalculation (`conflict_rules=None`); sonst der Rekalculations-Wrapper (11.8) — **auch bei leerem `findings`-Tuple**, sofern die Rekalculation erfolgreich lief. Der konkrete Record-Name, sein Feldlayout und die Typisierung werden im T2-Draft verbindlich festgelegt; der Master fixiert nur den Pflichtinhalt (11.8).

### 11.6 `simulation_id` (verbindlich, 1.21/1.25)

`simulation_id = "simulation:" + SHA256_hex(canonical_json({...}))` — Mechanismus identisch zu `report_id`/`proposal_id` (`json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)` über die kanonische Struktur, UTF-8, Hex-Digest; Domain-Präfix verhindert Kollisionen).

**Eingabe-Dokument (vollständig und abgeschlossen):**

```python
{
    "domain": "rsm.phase7.simulation_id.v1",
    "task_id": ...,
    "snapshot_source": ...,
    "snapshot_sequence": ...,
    "simulation_checks_version": ...,
    "results": [...],                        # vollständige kanonische Felder aller SimulatedChangeResult inkl. proposal-Record
    "post_evaluation_report_id": ...,        # report_id des post_evaluation oder null
    "limitations": [...],
}
```

- `simulation_id` selbst ist ausgeschlossen (kein zirkulärer Hash); `post_evaluation` geht über seine `report_id` ein, nicht über den Gesamtreport-Inhalt — Doppelzählung vermeiden (analog §9.3).
- **Identitätsgrenze (ehrlich):** die ID identifiziert den **kanonischen Report-Inhalt plus Provenienzachsen** — nicht den vollständigen Snapshot-Blob (Report-ID-Philosophie §14.3). Zwei Snapshots mit gleicher `task_id`/`snapshot_source`/`snapshot_sequence`, aber für die Simulation irrelevantem abweichendem Inhalt können identische Reports und IDs liefern. Keine Abhängigkeit von Uhrzeit, Zufall oder `repr()`-Darstellungen — ausschließlich kanonisches JSON.
- **Nicht-Zweck:** `simulation_id` ist **kein** Genehmigungsobjekt, kein Authentifizierungsnachweis, keine Persistenz-ID — Simulationsergebnisse werden nicht persistiert; die ID ist ein Reproduzierbarkeits-/Referenzwert innerhalb des Aufrufs.

**Bedingte v1/v2-Domain (1.25, O-7.5-7 — verbindlich):**

| Aufrufzustand | `domain` | Kanondokument |
|---|---|---|
| `conflict_rules=None` (Rekalculation deaktiviert) | `"rsm.phase7.simulation_id.v1"` | unverändertes v1-Dokument — **kein** zusätzliches `null`-Feld; bei identischem bisherigem Simulationsinhalt bleibt die v1-ID **exakt** gleich |
| `conflict_rules=()` oder `conflict_rules=(…)` (Rekalculation ausgeführt) | `"rsm.phase7.simulation_id.v2"` | v1-Dokument **plus** `"hypothetical_analysis_id"` (die `analysis_id` des Rekalculations-Wrapper-Records, 11.8) |

- Die v2-Identität deckt den hypothetischen Analyseinhalt **indirekt** über die `analysis_id` ab; die Analyse-ID enthält ihrerseits **keine** `simulation_id` — es entsteht **keine** zirkuläre Hash-Abhängigkeit (11.8).
- Die v1/v2-Trennung ist eine reine Identitätsregel: Report-Struktur, Ergebnisfelder und `limitations`-Semantik sind für beide Domänen identisch; nur das gehashte Dokument unterscheidet sich.

### 11.7 Proposal-Facade `simulate_proposals` (verbindlich, 1.21)

`simulate_proposals(*, snapshot: Snapshot | ContextObject | HistoricalContextObject, proposals: Iterable[SimulatedProposal], policies: Iterable[Policy] = (), conflict_rules: ... = None) -> SimulationReport` — dieselbe Maschinerie wie `simulate_changes`; **keine** zweite Ergebnissemantik, keine abweichende Matrix oder Fortschreibungsregel, **kein** paralleler Report-Typ. `conflict_rules` folgt demselben Vertrag wie bei `simulate_changes` (11.8, 1.25).

```python
@dataclass(frozen=True)
class SimulatedProposal:
    proposal: ActionProposal
    reason: str
    evidence_refs: tuple[str, ...] = ()
```

- `SimulatedProposal` koppelt das Proposal mit den konkreten Ausführungsparametern, die das Proposal bewusst nicht enthält (D22/D25: Anforderungen ≠ Werte). `reason`/`evidence_refs` folgen exakt dem `SimulatedChange`-Parametervertrag.
- **Mapping:** `proposals` wird einmal materialisiert (Iterator-Fehler → `ValidationError`); die **Position** jedes `SimulatedProposal` in der materialisierten Eingabereihenfolge bestimmt `sequence` (1..n) — die Eingabereihenfolge ist die explizite Simulationsreihenfolge, es gibt keine implizite Sortierung. Jedes Element erzeugt genau ein `SimulatedChange` (`operation="TRANSITION_ITEM"`, `item_id`/`target_status` aus dem Proposal, `reason`/`evidence_refs` aus dem `SimulatedProposal`) und läuft durch dieselbe Simulationsmaschinerie inkl. Fortschreibungsregel.
- **Proposal-Integritätsprüfung (vor Delegation; jeder Verstoß → `ValidationError`):** `proposal` ist `ActionProposal`; `proposal_id`/`proposal_fingerprint` werden über den vollständigen kanonischen Inhalt **recomputiert** und müssen mit den gespeicherten Werten übereinstimmen; `proposal.task_id` == Task des Snapshots; `proposal.operation=="TRANSITION_ITEM"`; `proposal.target_status` im `ItemStatus`-Vokabular; `proposal.expected_version`, `proposal.snapshot_sequence`, `proposal.proposal_text_version` sind `int ≥ 1`; `proposal.snapshot_source ∈ {"projection","event_log"}`; `proposal.proposal_basis ∈ {"CURRENT_SNAPSHOT","HISTORICAL_CONTEXT"}`; `proposal.approval_status=="PENDING"`; `proposal.preconditions`/`limitations` sind Tupel aus `str` (beschreibende Daten, werden nicht interpretiert); `proposal.supporting_rules` ist nicht leer und besteht aus `SupportingRule`-Einträgen; `proposal.explanation` ist `str`; `proposal.requires_evidence`/`proposal.requires_reason` sind **verpflichtende Bool-Felder** mit exakter Typprüfung `type(value) is bool` — `0`/`1`, Strings (z. B. `"true"`/`"false"`), `None` und andere truthy/falsy-Objekte sind unzulässig (Präzisierung 1.23, Audit F-7.3-A-1; die Prüfung erfolgt vor jeder Verwendung der Felder in `requirements_check`); `reason` ist `str`; `evidence_refs` erfüllt den `SimulatedChange`-Vertrag (11.3).
  - **Umfangsgrenze (verbindlich):** geprüft wird ausschließlich **Struktur, Selbstkonsistenz und Provenienz** — **keine** Policy-Evaluation, Outcome-Auflösung, Template-Prüfung oder Snapshot-Bindungsanalyse wird wiederholt. `proposal.snapshot_sequence` wird **nicht** an `snapshot_sequence` gebunden — historische Proposals sind gegen jeden Snapshot simulierbar (Analysezweck); die Sequenzen bleiben als getrennte Provenanzfelder sichtbar. Die Prüfung ist eine Caller-Eingabekonsistenzprüfung → `ValidationError`, keine `IntegrityViolation`.
- **Zusatzbefunde (`ProposalSimulationRecord`, landen in `results[i].proposal`):**
  - `proposal_id`, `proposal_fingerprint`, `proposal_basis`, `proposal_snapshot_sequence` — Provenienz wird durchgereicht.
  - `expected_version_check ∈ {"MATCH","MISMATCH"}`: `proposal.expected_version` vs. `version` des Ziel-Items im **hypothetischen Zustand zum Zeitpunkt des Changes** (nach Fortschreibungen vorheriger Änderungen). `MATCH` ist eine Simulationszustands-Aussage — **keine** Freshness-Aussage zum Ausführungszeitpunkt (`version_freshness`/`NOT_VERIFIED` bleiben dafür zuständig, verschiedene Achsen). `MISMATCH` blockiert `state_advanced` nicht.
  - `requirements_check ∈ {"MET","VIOLATION"}`: Abgleich der deklarierten `requires_reason`/`requires_evidence` gegen die gelieferten `reason`/`evidence_refs`. `VIOLATION` ist ein zusätzlicher Proposal-Befund — er ändert `precondition_result`/`state_advanced` nicht; die Core-Vorbedingungen bleiben alleinige Basis für `PRECONDITIONS_MET`/`PRECONDITION_VIOLATION`. `"leer"` heißt `not value.strip()` für `reason` und `len(evidence_refs)==0`.
- **`proposal_basis`-Behandlung:** beide Basen sind simulierbar — die Simulation ist Analyse, keine Ausführungsautorisierung; `HISTORICAL_CONTEXT` wird im Ergebnis weitergereicht, nicht „aktualisiert" und nicht abgelehnt (nur `validate_approved_proposal`, 12.2, lehnt Historie ab).
- `simulate_proposals` ist read-only (11.3/§15 — Deepcopy-Isolation, keine Events, keine Writes); Fehler propagieren nach §13.1.

### 11.8 Hypothetische Conflict-Recalculation [Teilphase 7.5-T2, 1.25]

**Umfang (O-7.5-1/O-7.5-2/O-7.5-3):** Beide Simulationsfacaden (`simulate_changes`, `simulate_proposals`) akzeptieren einen optionalen `conflict_rules`-Parameter (exakte Signatur/Typsignatur im T2-Draft). Bei Aktivierung wird die **Conflict Detection genau einmal** auf dem **finalen hypothetischen Zustand** nach Abschluss der Simulation ausgeführt — keine Rekalculation pro Change, keine Zwischenreports. **Dependency- und Impact-Recalculation bleiben ausgeschlossen**, solange der Operationsumfang auf `TRANSITION_ITEM` beschränkt ist (die Relationship-Daten ändern sich nicht; Conflict-Regeln können dagegen den Item-Status auswerten, `_ITEM_RULE_FIELDS` enthält `"status"`). **T1, T3, T4 und T5 bleiben reservierte Kandidaten** außerhalb dieses Vertrags (16.2).

**Implementierungsbindung (O-7.5-4):** Die Rekalculation verwendet **direkt** die bestehenden Phase-6-Funktionen aus `rsm/conflicts.py` — `prepare_rules`, `validate_conflict_snapshot`, `run_conflict_analysis` — auf einem `_CanonicalSnapshot`, der aus den finalen hypothetischen Dict-Zuständen (`hyp_task`, `hyp_items`, `hyp_relationships`, `hyp_item_evidence`, `hyp_evidence`) montiert wird. Es gibt **keine** Extraktion aus `core.py`, **keine** neue Analyseimplementierung, **keine** neue öffentliche Core-API und **keine** transitive Storage-Abhängigkeit. Die spätere Extraktion nach `rsm/analysis.py` bleibt eine mögliche Architekturentscheidung, falls Dependency-/Impact-Recalculation tatsächlich benötigt wird — sie ist **nicht** Teil dieses Vertrags.

**Eingabesemantik `conflict_rules` (O-7.5-5 — verbindlich, Identität statt Truthiness):**

| Eingabe | Bedeutung | Ergebnis |
|---|---|---|
| `conflict_rules=None` (Default) | Rekalculation **deaktiviert** | `hypothetical_analysis=None`; `limitations` enthält `"downstream analyses not recomputed"`; `simulation_id` nach v1 |
| `conflict_rules=()` | Rekalculation **aktiviert**, leere Regelmenge | `prepare_rules(())` → leere Registrierung; `run_conflict_analysis` emittiert **nur Marker-Findings** (regelunabhängig); Report present; `simulation_id` nach v2 |
| `conflict_rules=(rule, …)` | Rekalculation mit registrierten Regeln | Marker-Findings + Regel-Findings in `(rule_id, rule_version)`-Sortierung; `simulation_id` nach v2 |

- `None` und `()` sind **fachlich verschieden** und dürfen nicht über Truthiness zusammenfallen.
- **Marker-Findings werden auch bei leerer Regelmenge berechnet** — sie hängen nicht von registrierten Regeln ab (`run_conflict_analysis`-Vertrag, Phase 6).
- **Erfolgreiche Rekalculation mit leerem `findings`-Tuple** (nur bei `()` ohne Marker oder Regeln ohne Treffer) bleibt eindeutig von deaktivierter Rekalculation unterscheidbar: `hypothetical_analysis` ist present (nicht `None`) — die Unterscheidung erfolgt über Feldpräsenz, nicht über die Findings-Anzahl.
- **Regelvalidierung erfolgt vor Simulationsbeginn:** `conflict_rules` wird bei aktiviertem Rekalc vor der Simulationsschleife über `prepare_rules` materialisiert und validiert (deterministische Sortierung nach `(rule_id, rule_version)`); `prepare_rules`-Verstöße → `ValidationError` — analog der Materialisierung von `changes`/`policies` vor Verarbeitung.
- **Fehlgeschlagene Rekalculation** erzeugt **keinen** scheinbar erfolgreichen `SimulationReport` mit `hypothetical_analysis=None` — der Fehler propagiert, der gesamte Aufruf schlägt fehl (13.1).

**Wrapper-Record und Provenienz (O-7.5-6 — Pflichtinhalt verbindlich, konkrete Namen/Felder im T2-Draft):**

Der `SimulationReport` trägt bei aktivierter Rekalculation einen **Rekalculations-Wrapper** (Feld `hypothetical_analysis`, 11.5). Der Wrapper muss mindestens enthalten:

- `analysis_kind` — Identifikation der Analyseart (`"conflict_detection"` oder äquivalentes Literal);
- `conflict_report` — der unveränderte Phase-6-`ConflictReport`-Typ;
- `hypothetical` — expliziter Bool-/Literal-Marker, der den Bericht **ausdrücklich als hypothetisch** kennzeichnet;
- `analysis_id` — deterministische Analyse-ID (unten).

- Der `ConflictReport`-Vertrag aus Phase 6 bleibt **unverändert**; sein `snapshot_source`/`snapshot_sequence` verweist auf den **realen Ausgangs-Snapshot** (faktische Provenienz des Analyseinputs). **Es wird keine erfundene Snapshot-Sequenz für den hypothetischen Zustand erzeugt.**
- Der Wrapper muss **auch bei null Findings vorhanden sein**, sofern die Rekalculation erfolgreich ausgeführt wurde — die Bindung an die Simulation bleibt so auch ohne Findings nachvollziehbar.
- Der konkrete Klassenname, das exakte Feldlayout und die Typisierung werden im T2-Draft verbindlich festgelegt; sie dürfen nicht als bereits implementiert dargestellt werden.

**Analyse-ID `analysis_id` (O-7.5-7 — verbindlich):**

`analysis_id = "hypothetical_analysis:" + SHA256_hex(canonical_json({...}))` — Mechanismus identisch zu `simulation_id`/`report_id`/`proposal_id`; Domain **`"rsm.phase7.hypothetical_analysis.v1"`**.

**Kanonisches ID-Dokument (Pflichtinhalt; exakte `results_fingerprint`-Kanonisierung im T2-Draft):**

```python
{
    "domain": "rsm.phase7.hypothetical_analysis.v1",
    "analysis_kind": ...,                  # "conflict_detection"
    "snapshot_source": ...,                # Provenienz des Ausgangs-Snapshots
    "snapshot_sequence": ...,
    "task_id": ...,                        # Task des Ausgangs-Snapshots
    "results_fingerprint": ...,            # Fingerabdruck der finalen Simulationsergebnisse (Kanonisierung: T2-Draft)
    "conflict_rules_identity": [...],      # sortierte (rule_id, rule_version)-Paare; [] bei conflict_rules=()
    "conflict_report": {...},              # kanonischer vollständiger ConflictReport-Inhalt
}
```

- **Zirkularitätsverbot:** Die Analyse-ID enthält **keine** `simulation_id` und kein Feld, das von ihr abhängt; die `simulation_id` (v2) enthält umgekehrt die `analysis_id`. Die Bindung Analyse → Simulation erfolgt ausschließlich über die strukturelle Containment im `SimulationReport`.
- **Regelidentität:** Die kanonische Regelidentität besteht aus **sortierten Paaren `(rule_id, rule_version)`**. Diese Identität ist nur deshalb ausreichend, weil der Master ausdrücklich festlegt: **Eine Kombination aus `rule_id` und `rule_version` identifiziert unveränderlich dieselbe fachliche Regeldefinition; eine Änderung der fachlichen Regelimplementierung erfordert eine neue Regelversion.** Callable-Objekte werden **nicht** serialisiert oder gehasht — die ID identifiziert die deklarierte Regelversion, nicht den Python-Code der Callable (analog der `report_id`-Philosophie: identifiziert Report-Inhalt, nicht Eingabedefinitionen).
- **`results_fingerprint`:** muss aus der **kanonischen Darstellung der finalen Simulationsergebnisse** abgeleitet werden — vollständige, exakte Struktur, Hash-Domain und einzubeziehende Ergebnisfelder werden im T2-Draft vollständig spezifiziert. Es ist **unzulässig**, eine lose, unvollständige oder nur teilweise Zustandsbeschreibung zu hashen; der Fingerabdruck muss den analysierten hypothetischen Zustand eindeutig identifizieren.
- **Keine Uhrzeit, kein Zufall, kein `repr()`** — ausschließlich kanonisches JSON.

**Limitations-Verhalten (O-7.5-8 — verbindlich):**

| Zustand | `limitations` | `hypothetical_analysis` | `simulation_id` |
|---|---|---|---|
| `conflict_rules=None` | enthält `"downstream analyses not recomputed"` | `None` | v1 |
| `conflict_rules=()` erfolgreich | Literal **entfällt** | present (Marker-only möglich) | v2 |
| `conflict_rules=(…)` erfolgreich | Literal **entfällt** | present (Findingsanzahl irrelevant) | v2 |
| Rekalculation fehlgeschlagen | — | — | — (kein Report; Fehler propagiert) |

- Ein **positives Literal** für erfolgreich ausgeführte hypothetische Conflict Detection (z. B. `"hypothetical conflict analysis recomputed"`) darf im T2-Draft ergänzt werden, wenn es dort als sinnvoll und eindeutig begründet wird; es ist dann Teil des `limitations`-Vertrags und des v2-Kanondokuments.
- Die `limitations`-Entscheidung darf **niemals** anhand der Anzahl der Findings bestimmt werden — nur anhand des tatsächlichen Ausführungszustands.

**Fehler- und Ausführungsvertrag (verbindlich):**

1. `conflict_rules`-Materialisierung/-Validierung via `prepare_rules` **vor Simulationsbeginn** — Verstöße → `ValidationError`, nichts wird unterdrückt.
2. Vor `run_conflict_analysis` wird `validate_conflict_snapshot` auf den montierten hypothetischen `_CanonicalSnapshot` angewendet — strukturelle Inkonsistenz → `IntegrityViolation`, nichts wird unterdrückt.
3. Fehler aus `run_conflict_analysis` (u. a. `RuleEvaluationError` bei Regel-Auswertungsfehlern, `ValidationError` bei Finding-/Referenzverstößen) propagieren **unverändert** — kein stilles `None`-Ergebnis, keine Teilreport-Maskerade.
4. Eine fehlgeschlagene Rekalculation erzeugt **keinen** `SimulationReport` — der gesamte Aufruf schlägt mit dem propagierten Fehler fehl.
5. Die Rekalculation ist **read-only**: sie liest ausschließlich die bereits im Speicher vorhandenen hypothetischen Dict-Zustände, erzeugt keine Events, keine DB-Zugriffe, keine persistenten Mutationen; sie löst **keine** Konflikte auf und löst **keine** Policies erneut aus.
6. Die konkrete Fehlerzuordnung und -priorität (Reihenfolge vs. Simulationsfehler, `SimulationError`-Abgrenzung) wird im T2-Draft vollständig ausgearbeitet; es wird **keine** neue Fehlerklasse eingeführt, wenn die bestehende Hierarchie (`ValidationError`/`IntegrityViolation`/`RuleEvaluationError`/`SimulationError`) ausreicht.

**Delegierte T2-Draft-Details (nicht im Master abschließend spezifiziert):** exakter Wrapper-Klassenname und Feldlayout; exakte Signaturen beider Facaden; exakte `results_fingerprint`-Kanonisierung; positives `limitations`-Literal (falls eingeführt); konkrete Fehlerpriorität; konkrete Testfallstruktur.

**Implementierungsstatus (nicht normativ, Stand Freeze):** Phase 7.5-T2 ist **implementiert, auditiert und technisch eingefroren** (`IMPLEMENTED / AUDITED / FROZEN`) — abgeschlossener Teilbereich von Phase 7.5. Verbindliche Implementierungsgrundlage: T2-Draft Rev 1.7 (`docs/rsm-phase-7.5-t2-draft.md`); normativ bleibt dieser Master Rev 1.25. Nachweise: finaler Mini-Audit **AUD-01 PASS** (Simulation-ID v1 bit-identisch zum D42-Legacy-Vertrag; unabhängig im Test neuberechnet) und **AUD-02 PASS** (vollständiger `SimulatedProposal`-Pfad über `simulate_proposals` inkl. hypothetischer Conflict Detection auf dem finalen Zustand). Regression: **499 Tests + 277 Subtests** bestanden (`tests/test_phase7_5.py` enthält die T2-Matrix und beide Audit-Tests). **Einschränkung:** ein Vergleich gegen ein historisches Phase-7.4-Binary war nicht möglich (kein committeter Altbestand); der v1-Nachweis erfolgte per unabhängiger Neuberechnung des Legacy-Dokuments. Ab Freeze sind für T2 keine Codeänderungen, Refactorings oder Feature-Erweiterungen zulässig; Ausnahmen ausschließlich bei nachgewiesenem Fehler, Sicherheits-/Integritätsverletzung oder Regression mit explizitem Befund und Regressionstest. T1, T3, T4, T5 bleiben reservierte Kandidaten ohne Implementierungspflicht.

### 12.1 `Approval`-Modell

```python
@dataclass(frozen=True)
class Approval:
    approval_id: str                 # deterministisch: Hash über proposal_fingerprint + approved_by
    proposal_id: str
    proposal_fingerprint: str        # BINDET an den exakten Proposal-Inhalt (12.2)
    task_id: str
    snapshot_sequence: int
    approved_by: str                 # nicht-leerer String
    approved_at: str                 # ISO-Zeitstempel (Aufrufer-Angabe; kein Core-Fakt)
    scope: Literal["SINGLE_PROPOSAL"]
```

- Die Freigabe ist ein **expliziter Aufrufer-Akt** außerhalb der Engine.
- `approval_id` ist deterministisch abgeleitet: SHA-256 über die kanonische Serialisierung von `(proposal_fingerprint, approved_by)` (8.3-Mechanismus). **Entschieden (1.2): `approved_at` ist NICHT Teil der `approval_id`** — es bleibt dokumentierte Freigabe-Metadaten (Aufrufer-Angabe, kein Core-Fakt) und verändert die ID nicht. Begründung: die minimal ausreichende Identität ist „wer hat welchen Proposal-Inhalt freigegeben"; `approved_at` ist nicht entscheidungsrelevant und würde sonst dieselbe logische Freigabe zu mehreren IDs machen. Konsequenz: zwei Approval-Objekte mit gleichem `(proposal_fingerprint, approved_by)` aber unterschiedlichem `approved_at` haben **dieselbe** `approval_id` — sie sind dieselbe Freigabe mit abweichenden Metadaten; das ist vertragsgemäß, weil `approved_at` nirgendwo eine fachliche Entscheidung trägt.
- **`approval_id`-Formel (verbindlich, 1.24, VR-3):** `approval_id = "approval:" + SHA256_hex(canonical_json({...}))` — derselbe Mechanismus wie `report_id`/`proposal_id`/`simulation_id` (`canonical_json`/`request_hash`: `sort_keys`, `separators=(",",":")`, `ensure_ascii=False`, UTF-8, Hex-Digest). Vollständiger kanonischer Inhalt, keine weiteren Felder: `{"domain": "rsm.phase7.approval_id.v1", "proposal_fingerprint": proposal_fingerprint, "approved_by": approved_by}`. `approved_by` geht **unverändert** in den Hash-Inhalt ein — kein `strip()`, keine Normalisierung: die Leerheitsprüfung (`type is str`, `strip()` nicht leer, 12.2 Check 6) ist reine Eingabevalidierung und verändert den Hash-Inhalt nicht. `approved_at`, `proposal_id`, `task_id`, `snapshot_sequence` und `scope` sind **nicht** Teil der ID — sie sind über die Checks 1–8 des Prüfvertrags (12.2) abgedeckt.
- **`approval_id`-Formel (verbindlich, 1.24, VR-3):** `approval_id = "approval:" + SHA256_hex(canonical_json({...}))` — derselbe Mechanismus wie `report_id`/`proposal_id`/`simulation_id` (`canonical_json`/`request_hash`: `sort_keys`, `separators=(",",":")`, `ensure_ascii=False`, UTF-8, Hex-Digest). Vollständiger kanonischer Inhalt, keine weiteren Felder:

  ```python
  {
      "domain": "rsm.phase7.approval_id.v1",
      "proposal_fingerprint": proposal_fingerprint,
      "approved_by": approved_by,
  }
  ```

  `approved_by` geht **unverändert** in den Hash-Inhalt ein — kein `strip()`, keine Normalisierung: die Leerheitsprüfung (`type is str`, `strip()` nicht leer, 12.2 Check 6) ist reine Eingabevalidierung und verändert den Hash-Inhalt nicht. `approved_at`, `proposal_id`, `task_id`, `snapshot_sequence` und `scope` sind **nicht** Teil der ID — sie sind über die Checks 1–8 des Prüfvertrags (12.2) abgedeckt.

### 12.2 Bindungsvertrag (verbindlich)

Die Approval bindet sich **nicht** nur an die `proposal_id`-Zeichenkette, sondern an den **`proposal_fingerprint`** — den kanonischen Hash des vollständigen Proposal-Inhalts (10.4). Der Fingerprint deckt den **vollständigen kanonischen Proposal-Inhalt gemäß §10.4** ab — einschließlich `proposal_text_version` (1.18), `supporting_rules`, `preconditions`, `limitations`, `explanation` und `proposal_basis`; `approval_status` ist ausgenommen (Metadaten künftiger Freigabe, nicht Teil der Inhaltsidentität). Es gibt **keinen** separaten Approval-Fingerprint: `Approval.proposal_fingerprint` referenziert dieselbe Identität wie `proposal_fingerprint`; eine Änderung des Proposal-Inhalts nach einer Approval-Entscheidung verändert den Fingerprint und macht die Approval gegenstandslos (§12.2-Prüfvertrag, Check 2).

**Funktionsvertrag (verbindlich, 1.12):**

```python
def validate_approved_proposal(
    *,
    approval: Approval,
    proposal: ActionProposal,
    snapshot: Snapshot,
) -> ActionProposal: ...
```

- **Snapshot-Beschaffung liegt beim Aufrufer (1.12, D30):** Der Aufrufer beschafft den Validierungs-Snapshot **unmittelbar vor** dem Aufruf ausschließlich über die bestehende Core-Read-Fassade `get_snapshot(task_id)` (eine interne Read-Transaktion, endet vor Rückgabe) und übergibt das Ergebnis. Die Engine verwendet **ausschließlich** dieses eine Snapshot-Objekt — sie führt **keine** zweite Snapshot-Beschaffung durch, öffnet keine eigene Transaktion, greift nicht auf SQLite/Storage zu und führt keine Mutation aus. `task_id`-Konsistenz zwischen `approval`/`proposal` und `snapshot.task["task_id"]` wird geprüft → sonst `ValidationError`.
- **Signatur- und Beschaffungsgrenze (1.24, R-2-Klärung):** Der öffentliche Zustandsparameter von `validate_approved_proposal` bleibt der `Snapshot`-Typ; die Funktion erhält das fertige Objekt und führt **keine** Snapshot-Beschaffung durch. Die Erwähnung eines „äquivalent kanonischen Kontext-Snapshots" in 12.4 beschreibt eine **Aufrufer-seitige Beschaffungsalternative**, keine Erweiterung des Parametervertrags — kein Widerspruch zur Signatur.
- **Frische-Semantik (ehrlich begrenzt):** Die „Validierungs-Frische" ist eine Aussage über den **Inhalt des übergebenen Snapshots** (`approval.snapshot_sequence == snapshot.task["last_event_seq"]`). Die Engine kann nicht verifizieren, dass der Aufrufer den Snapshot unmittelbar zuvor beschafft hat — das ist eine dokumentierte Aufrufer-Verantwortung. Die TOCTOU-Grenze aus 12.4 bleibt unverändert; es entsteht keine neue Garantie.

**Vollständiger Approval↔Proposal-Prüfvertrag (`validate_approved_proposal`, 1.8):** `validate_approved_proposal` ist eine **reine Validierungs- und Handoff-Funktion** — „rein" bezeichnet hier das **Fehlen von Mutationen und Ausführungsoperationen**, nicht das Fehlen einer Snapshot-Beschaffung. Sie gehört zur Policy Engine, führt **keine** Mutation aus, öffnet **keine eigene** Transaktion und greift nicht direkt auf SQLite oder die Storage-Schicht zu; die Zustandbeschaffung erfolgt ausschließlich auf Aufrufer-Seite über die bestehende Core-Read-Fassade `get_snapshot` (12.4), deren interne Read-Transaktion vor der Übergabe des Snapshots endet. Ihr Vertrag (Abschnitt 12.3) erlaubt ausschließlich: vollständige Validierung von Approval und Proposal, `proposal_basis`-Prüfung, Snapshot-Frische- und `expected_version`-Prüfung, technische Voraussetzungsprüfung und — bei Erfolg — die Rückgabe eines Handoff-Ergebnisses. Sie darf **nicht**: `apply_transition` (oder eine andere schreibende Core-Fassade) aufrufen, DB-Schreiboperationen durchführen, Events erzeugen, **Schreib**-Transaktionen öffnen oder eine Mutation im Namen des Aufrufers ausführen. Die tatsächliche Ausführung erfolgt ausschließlich durch den Aufrufer über die reguläre öffentliche Core-Fassade mit eigenem `idempotency_key`.

Bevor eine Core-Operation auch nur vorgeschlagen oder aufgerufen wird, validiert `validate_approved_proposal` **jedes** der folgenden Felder. Alle Prüfungen sind rein (kein Schreibvorgang); jeder Verstoß wird als typisierter Fehler abgelehnt — es gibt keinen „Warnings-and-continue"-Pfad.

| # | Geprüftes Paar | Anforderung | Verstoß → Fehler |
|---|---|---|---|
| 1 | `approval.proposal_id` | `== proposal.proposal_id` | `ValidationError` |
| 2 | `approval.proposal_fingerprint` | `==` neu berechneter Fingerprint des vorgelegten `proposal` (kanonisch, 10.4) | `ValidationError` |
| 3 | `approval.task_id` | `== proposal.task_id` | `ValidationError` |
| 4 | `approval.snapshot_sequence` | `== proposal.snapshot_sequence` | `ValidationError` |
| 5 | `approval.approval_id` | `==` deterministische ID-Berechnung aus `(proposal_fingerprint, approved_by)` (12.1) | `ValidationError` |
| 6 | `approval.approved_by` | nicht-leerer `str` (`type is str`, `strip()` nicht leer) | `ValidationError` |
| 7 | `approval.approved_at` | `type is str`, nicht leer, per `datetime.fromisoformat()` parsbar — Metadatenprüfung, **kein** Frische-Nachweis; **keine** UTC-Normalisierung, **keine** Zeitzonenpflicht, **keine** RFC-3339-Teilmenge (VR-4, 1.24) | `ValidationError` |
| 8 | `approval.scope` | exakt `"SINGLE_PROPOSAL"` | `ValidationError` |
| 9 | `proposal.proposal_basis` | `== "CURRENT_SNAPSHOT"` | `ValidationError` — **historische Proposals sind nicht ausführbar** (10.5); eine Approval wandelt sie nicht um |
| 10 | `approval.snapshot_sequence` vs. Task-Watermark | `== task["last_event_seq"]` **des übergebenen Snapshots** (1.12: Inhalt des caller-beschafften Objekts; Beschaffungsfrische ist Aufrufer-Verantwortung) — reine Validierungsaussage, keine Ausführungsgarantie (12.4) | `StaleApprovalError` (D15) — Ablehnung, kein stiller Retry, keine Auto-Aktualisierung |
| 11 | `proposal.expected_version` vs. aktuellem `item.version` | `==` | `VersionConflict` |
| 12 | `validate_transition` (Status-Übergangsmatrix) | `item.status → proposal.target_status` gegen den Validierungs-Snapshot geprüft | `InvalidTransition` |

- **Fehlendes Ziel-Item (VR-2, 1.24):** Referenziert `proposal.item_id` ein Item, das im übergebenen Snapshot nicht existiert, wird `ItemNotFound` ausgelöst — die bestehende Core-Konvention für Referenzintegritätsverletzungen (analog `apply_transition`); weder `ValidationError` noch `IntegrityViolation`.

- **Anforderungen ≠ Werte (verbindlich, 1.5):** `validate_approved_proposal` prüft ausschließlich die **deklarierten Anforderungen** des Proposals — `requires_reason`/`requires_evidence` als strukturelle Proposal-Metadaten (das Proposal trägt sie als deklarierte Bedingungen; ihre bloße Existenz und Typkorrektheit sind Teil der Proposal-Strukturprüfung). Sie prüft **nicht** die konkreten Ausführungsparameter `reason`/`evidence_refs`: Diese Werte enthält das Proposal nicht und sie werden vom Aufrufer erst bei der Core-Ausführung übergeben — `validate_approved_proposal` erhält sie nicht und kann ihre Existenz, ihren Inhalt oder die Task-Zugehörigkeit referenzierter Evidence nicht beurteilen. Die Anforderung „Reason/Evidence wird benötigt" ist **nicht** gleichbedeutend mit der Prüfung konkreter Werte.
- **Konkrete Reason-/Evidence-Validierung ist ausschließlich Core-Aufgabe:** `MissingEvidenceOrReason`, `EvidenceNotFound`, `CrossTaskReferenceError` und alle weiteren Reason-/Evidence-Regeln des bestehenden Core-Vertrags werden **nur** im Core-Ausführungspfad geprüft — atomar innerhalb der Schreibtransaktion des Aufrufers (12.4, Ebene 4). Sie sind **keine** Fehler von `validate_approved_proposal`; ein Handoff-Erfolg behauptet nur, dass das Proposal die Anforderungen deklariert, nicht dass konkrete Werte bereits gültig sind.
- **`idempotency_key` ist kein Teil der Approval-Prüfung (1.4):** `validate_approved_proposal` kennt und prüft keinen `idempotency_key` — die Funktion führt keine schreibende Core-Operation aus (die lesende `get_snapshot`-Fassade ist zulässig, 12.4). `IdempotencyConflict` und die entsprechenden `ValidationError` entstehen ausschließlich im **Core-Ausführungspfad**, wenn der Aufrufer seinen eigenen `idempotency_key` an die jeweilige Core-Fassade übergibt.
- **Reihenfolge:** die Approval-Feldprüfungen (1–8) laufen zuerst, dann `proposal_basis` (9), dann Snapshot-Frische (10), dann Versions- und technische Re-Validierung (11–12). Ein Proposal, das die Approval-Prüfung nicht besteht, erreicht niemals eine Core-Operation.
- **Ein-Snapshot-Regel (1.6, präzisiert 1.12):** Die Zustandsdaten für die Zeilen 10–12 (`task["last_event_seq"]`, `item.version`, aktueller Item-Status für `validate_transition`, alle weiteren technischen Validierungsdaten) stammen aus **einem** konsistenten Snapshot-Objekt, das der Aufrufer über `get_snapshot` beschafft und als Parameter übergibt (12.4). Keine der Zeilen 10–12 darf einen anderen, separat beschafften Zustand verwenden; die Engine führt keine zweite Beschaffung durch.
- **Beschaffung des Validierungszustands (1.12, präzisiert 1.7):** Die Policy Engine öffnet **keine** eigene Transaktion, führt **keinen** direkten DB-Zugriff aus und führt **keine** Snapshot-Beschaffung durch. Der Aufrufer beschafft den Validierungs-Snapshot ausschließlich über die bestehende Core-Read-Fassade `get_snapshot` — verifiziert (`core.py:636`, `storage.py::_read_transaction`): genau eine `BEGIN` … `COMMIT`-Read-Transaktion, konsistenter SQLite-Read-Snapshot, endet vor Rückgabe — und übergibt das Ergebnis an `validate_approved_proposal`. Die Engine leitet daraus intern den Validierungskontext ab (Abschnitt „Validierungskontext" in 12.4).
- **Multi-Vorschlag-Ausführung (7.2):** eigenständige Ausführung pro Vorschlag durch den Aufrufer mit eigenem `idempotency_key` je Core-Aufruf; ein Fehlschlag stoppt nicht automatisch die übrigen; kein impliziter Rollback.

#### Genehmigter Inhalt einer Approval (verbindlich, 1.4)

Eine `Approval` autorisiert **ausschließlich eine abstrakte Transition**, die durch den an `proposal_fingerprint` gebundenen `ActionProposal` vollständig beschrieben ist:

- Task (`task_id`), Ziel-Item (`item_id`), Zielstatus (`target_status`), erwartete Item-Version (`expected_version`), Policy-/Rule-Provenienz (`supporting_rules`), Aktionsparameter (`operation`, `requires_evidence`, `requires_reason`), die dokumentierten Proposal-Einschränkungen (`preconditions`, `limitations`, `proposal_basis`, `snapshot_source`, `snapshot_sequence`) und die Generator-Provenienz (`proposal_text_version`, 1.18).

**Explizit nicht genehmigt:** `reason` und `evidence_refs` sind **keine** genehmigten Proposal-Inhalte — das Proposal enthält sie nicht, und die Approval behauptet nicht, konkrete Werte für sie freigegeben zu haben. Der Aufrufer ergänzt `reason`/`evidence_refs` (und alle übrigen betrieblichen Parameter) erst bei der späteren Core-Ausführung und trägt die Verantwortung für diese Ergänzungen. Der Core prüft die tatsächlichen Ausführungsparameter abschließend und atomar in seiner Schreibtransaktion (12.4, Ebene 4).

**Konsequenz:** Eine Änderung von Zielstatus, Ziel-Item, erwarteter Version oder sonstigem Proposal-Inhalt (inkl. `supporting_rules`-Menge, `preconditions`, `limitations`) verändert den `proposal_fingerprint` und erfordert damit **ein neues Proposal und eine neue Approval** — eine bestehende Approval deckt sie nicht ab.

#### Sicherheitsgrenze (verbindlich dokumentiert, 1.2)

- `proposal_fingerprint` schützt **ausschließlich die Inhaltsbindung** zwischen Approval und dem exakten Proposal-Inhalt. Er verhindert das Umlenken einer Approval auf ein inhaltlich abweichendes Proposal.
- **SHA-256 authentifiziert weder den Aufrufer noch dessen Identität.** Ein Hash beweist Gleichheit von Daten, keine Identität und keine Autorisierung.
- `approved_by` ist eine **caller-deklarierte Identitätsangabe** (Freitext-String). Es gibt in Phase 7 keine Authentifizierung, keine Signatur und keine Berechtigungsprüfung — beides liegt ausdrücklich außerhalb des Phase-7-Kerns.
- Ein **selbst konstruiertes Approval-Objekt** ist ohne externe Authentifizierung **kein** kryptografisch nachgewiesener Freigabeakt. Die `approval_id`-Berechnung ist eine Integritätsprüfung der internen Konsistenz, keine Identitäts- oder Herkunftszusage.
- Die Engine erzeugt **keine** künstliche Sicherheitsgarantie durch Hashes: `proposal_fingerprint` und `approval_id` sind Determinismus- und Bindungsmechanismen, keine Authentifizierungsmechanismen. Wer Freigaben gegen unbefugte Aufrufer absichern will, benötigt eine externe Authentifizierung/Autorisierungsschicht — sie ist nicht Teil von Phase 7.

### 12.3 Was die Policy Engine nie darf

Kein direkter DB-Zugriff, kein Event-Insert, kein `store.transaction`-Zugriff, kein `apply_transition` im Namen des Aufrufers, keine Schreibtransaktion, kein transaktionales **Schreib**verhalten, **keine Snapshot-Beschaffung** — die Read-Fassade `get_snapshot` wird ausschließlich vom Aufrufer aufgerufen; die Engine erhält das fertige `Snapshot`-Objekt als Parameter (1.12). `validate_approved_proposal` ist eine reine Funktion über dem übergebenen Snapshot: „rein" bedeutet hier das Fehlen von Mutationen, Schreiboperationen, Ausführungsverhalten und eigener Zustandsbeschaffung. Sie validiert, gibt bei Erfolg das validierte `ActionProposal` als Handoff-Ergebnis zurück (kein Token, keine Berechtigung, keine Mutation) — und endet dort. „Execution" ist ausschließlich Aufrufer-Verantwortung über öffentliche Core-Fassaden (`apply_transition` & Co. mit eigenem `idempotency_key`).

### 12.4 Freshness-Grenze und TOCTOU (verbindlich, 1.3)

Der Vertrag behauptet **nur**, was die bestehende Core-Architektur tatsächlich gewährleistet. Vier zeitlich getrennte Ebenen sind zu unterscheiden:

1. **Approval-Frische zum Snapshot-Zeitpunkt:** `validate_approved_proposal` vergleicht `approval.snapshot_sequence` mit `task["last_event_seq"]` im **vom Aufrufer übergebenen** `Snapshot` (der seinerseits aus genau einer `get_snapshot`-Read-Transaktion stammt). Aussage: „der Approval war **zum Inhalt dieses Snapshots** frisch" — nicht mehr und nicht über den Beschaffungszeitpunkt hinaus garantiert (die Beschaffung ist Aufrufer-Verantwortung, 12.2).
2. **Versionsprüfung des Ziel-Items zum Snapshot-Zeitpunkt:** `proposal.expected_version` vs. `item.version` im selben übergebenen Snapshot.
3. **Technische Voraussetzungsprüfung:** `validate_transition` (Status-Übergangsmatrix) gegen den Validierungs-Snapshot sowie die strukturelle Konsistenz der deklarierten Proposal-Anforderungen (`requires_reason`/`requires_evidence`) — ebenfalls nur eine Momentaufnahme. Konkrete `reason`/`evidence_refs`-Werte liegen der Validierung nicht vor und werden hier nicht geprüft (12.2).
4. **Atomare Validierung und Mutation durch die Core-Fassade:** Die tatsächliche Mutation erfolgt ausschließlich in der Core-Schreibtransaktion (verifiziert: `apply_transition`, `core.py`, läuft vollständig in `store.transaction()` = `BEGIN IMMEDIATE`). Sie prüft **erneut und atomar**: Item-Existenz, `version == expected_version` (sonst `VersionConflict`), Transition-Matrix, Reason/Evidence-Referenzen — gefolgt von `UPDATE ... WHERE version = expected_version` (Rowcount-Guard), Event-Insert und Idempotenz-Record in derselben Transaktion.

**Konsistenter Validierungs-Snapshot (verbindlich, 1.6, architektonisch präzisiert 1.12):** Sämtliche für die Approval-Validierung relevanten Zustandsdaten müssen aus **demselben konsistenten Snapshot-Objekt** stammen. Betroffen sind mindestens `task["last_event_seq"]`, `item.version`, der aktuelle Item-Status (soweit für `validate_transition` benötigt) und **alle** weiteren Zustandsdaten, die für die technische Validierung des Proposals erforderlich sind. Vertrag:

1. Der Aufrufer beschafft das Objekt ausschließlich über **eine** `get_snapshot`-Read-Transaktion (verifiziert: `core.py:636` → `storage.py::_read_transaction`, `BEGIN` … `COMMIT`, endet vor Rückgabe) — oder übergibt einen äquivalent kanonischen Kontext-Snapshot. Die Read-Transaktion wird **vom Aufrufer** ausgeführt, nicht von der Engine.
2. Freshness-Prüfung (Ebene 1), Versionsprüfung (Ebene 2) und Transition-Matrix-Prüfung (Ebene 3) beziehen sich auf **genau dieses** eine Snapshot-Objekt — `validate_approved_proposal` erhält es als einzigen Zustandsparameter und führt **keine** weitere Beschaffung durch.
3. Es dürfen **keine** separaten, unabhängigen Snapshot-Beschaffungen verwendet werden — die Validierung darf niemals einen künstlich aus unterschiedlichen Zeitpunkten zusammengesetzten Zustand beurteilen. Ein Aufrufer, der zwischen Beschaffung und Validierung mutiert oder ein zweites Objekt mischt, verletzt den Aufrufer-Vertrag (nicht die Engine-Garantie).
4. Die interne Konsistenz des Objekts ist durch die Single-Read-Transaktion von `get_snapshot` gewährleistet; die Read-Transaktion endet vor der Übergabe des Objekts an die Engine — die Engine erhält ein Datenobjekt ohne Transaktion und ohne Connection-Bezug.
5. Die Beschaffung ist **keine** Schreiboperation: `get_snapshot` führt keinerlei Schreiboperationen, Event-Inserts oder Mutationen aus — es ist eine reine Read-Fassade.
6. Die TOCTOU-Grenze zwischen Validierung (Ebenen 1–3) und späterer Core-Ausführung (Ebene 4) bleibt **unverändert** bestehen: Die Regel garantiert nur die interne Konsistenz des Validierungssnapshots, **keine** Task-weite Freshness bis zum Ausführungszeitpunkt (O7 bleibt offen). Zusätzlich gilt neu (1.12): die Frische-Aussage bezieht sich auf den **Inhalt des übergebenen Snapshots**; eine veraltete Übergabe durch den Aufrufer ist ein dokumentierter Vertrauensgrenzfall, kein stiller Engine-Fehler.

**Validierungskontext — architektonische Schnittstelle (verbindlich, 1.7, präzisiert 1.12):** Die Policy Engine darf keine eigene Transaktion öffnen, keinen direkten DB-Zugriff durchführen, keine Snapshot-Beschaffung ausführen, keine Core-Schreiboperation aufrufen und keine Mutation ausführen. Der konsistente Validierungszustand wird daher **ausschließlich** als vom Aufrufer übergebenes `Snapshot`-Objekt bereitgestellt — beschafft über die bestehende Core-Read-Fassade `get_snapshot(task_id)` — verifiziert (`core.py:636`, `storage.py::_read_transaction`):

1. `get_snapshot` öffnet **genau eine** Read-Transaktion (`BEGIN` … `COMMIT` — konsistenter SQLite-Read-Snapshot, kein `BEGIN IMMEDIATE`, keine Schreibsperre).
2. Alle benötigten Zustandsdaten (`task["last_event_seq"]`, `item.version`, `item.status`, `item_type`, Relationships, Evidence-Links) werden innerhalb dieser Transaktion gelesen und als `Snapshot` zurückgegeben — die äußere Unveränderlichkeit des Dataclass-Containers ist gegeben, die **tiefe** Unveränderlichkeit verschachtelter Dicts ist **nicht gegeben** (Code-verifiziert 1.17, Abschnitt „Snapshot-Immutabilität", 1.9) — die Engine arbeitet daher auf einer defensiven, isolierten Kopie.
3. Die Read-Transaktion ist **beendet**, bevor `get_snapshot` an den Aufrufer zurückkehrt — die Engine erhält thereafter nur noch ein Datenobjekt ohne Transaktion und ohne Connection-Bezug (1.12: die Beschaffung liegt vollständig auf Aufrufer-Seite).
4. `get_snapshot` führt keinerlei Schreiboperationen, Event-Inserts oder Mutationen aus — es ist eine reine Read-Fassade.
5. Die Engine leitet daraus intern den **Validierungskontext** ab: eine read-only Projektion der für die Zeilen 10–12 benötigten Felder (Task-Watermark, Ziel-Item-Version/-Status/-Typ, Snapshot-Provenienz). Der Validierungskontext ist **kein** persistierter Zustand, **kein** Token und **keine** Ausführungsberechtigung — er ist eine Momentaufnahme, ausschließlich für die Validierung.
6. **Interne Konsistenz** ist durch die Single-Read-Transaktion von `get_snapshot` gewährleistet: alle Felder des Validierungskontexts stammen per Konstruktion aus demselben Snapshot; es kann keinen Zustand geben, in dem `last_event_seq`, `item.version` und `item.status` aus unterschiedlichen Zeitpunkten stammen. Die Engine leitet den Kontext **ausschließlich** aus dem einen übergebenen Objekt ab — es gibt keinen zweiten Beschaffungspfad.
7. **Fehlersemantik bleibt erhalten:** Unbekannte Task → `TaskNotFound`; strukturell beschädigte Snapshot-Daten → `IntegrityViolation`; Storage-/SQLite-Fehler → `StorageError`/`StorageBusy` unverändert. Inkonsistente oder fehlende Daten im Validierungskontext sind ausgeschlossen, weil er aus dem bereits validierten `Snapshot` abgeleitet wird — ein Verletzungsfall ist ein `IntegrityViolation` der zugrundeliegenden Daten, kein neuer Fehlertyp.
8. **Bewusst keine neue Core-API:** Eine dedizierte Validierungs-Fassade wurde geprüft und für den 7.2-Umfang (`TRANSITION_ITEM`) als nicht erforderlich eingestuft — der bestehende `Snapshot` enthält sämtliche benötigten Felder. Sollte eine spätere Teilphase Validierungsdaten außerhalb der Snapshot-Felder benötigen, ist eine dedizierte Read-Fassade eine eigene, separat zu entscheidende Core-Erweiterung (kein stiller präventiver Contract).
9. Der Validierungskontext behauptet **keine** Transaktions- oder Ausführungsgarantie: Er dokumentiert nur „die Validierung sah diesen konsistenten Zustand". Die TOCTOU-Grenze und O7 bleiben unverändert.

**Verifizierte Core-Eigenschaft:** `apply_transition` enthält **keine** Task-Watermark-Prüfung; es existiert **keine** Phase-1–6-Core-API, die eine Task-weite Frische atomar mit der Mutation koppelt. Die SQLite-Serialisierung (`BEGIN IMMEDIATE`, `busy_timeout`) verhindert Dirty Reads und rivalisierende Schreibtransaktionen, garantiert aber **nicht**, dass zwischen Validierung und Ausführung erfolgte Änderungen anderer Task-Entitäten erkannt werden.

**Verbleibende Race-Condition (ehrlich dokumentiert):** Zwischen dem Validierungs-Snapshot (Ebenen 1–3) und der Core-Ausführung (Ebene 4) kann ein anderer Prozess den Task-Zustand verändern. Diese Lücke ist real und wird nicht wegdefiniert:

- Änderung am **Ziel-Item** (oder jeder Mutation, die dessen `version` inkrementiert) → wird von Ebene 4 atomar als `VersionConflict` erkannt. Das ist die einzige auf Item-Ebene garantierte Frische.
- Änderung an **anderen Items, Relationships, Evidence oder dem Task-Datensatz** ohne Berührung des Ziel-Items → `version` des Ziel-Items bleibt unverändert; Ebene 4 akzeptiert die Mutation. Ob das fachlich bedenklich ist, hängt vom Proposal ab — der Contract behauptet dafür **keine** Task-weite Freshness-Garantie. Wer eine solche Garantie benötigt, braucht eine spätere Core-Erweiterung (z. B. Task-Watermark als Mutationsvorbedingung) — das ist ein dokumentierter offener Punkt (O7), **kein** stiller Workaround.

**Zwei Aussagen sind nicht gleichbedeutend:** „`validate_approved_proposal` hat die Approval als frisch validiert" und „die Core-Fassade akzeptiert die Mutation zum Ausführungszeitpunkt". Ersteres ist eine Validierungsaussage zum Prüfzeitpunkt; letzteres entscheidet ausschließlich die Core-Transaktion anhand des Zustands zum Commit-Zeitpunkt. `validate_approved_proposal` verspricht keine der beiden Garantien über den anderen Zeitpunkt hinaus.

## 13. Fehlerverhalten

### 13.1 Fehlerklassen-Mapping

| Situation | Fehler |
|---|---|
| `policies` nicht iterierbar / Materialisierung schlägt fehl | `ValidationError` |
| Policy/Rule-Vertragsverletzung (unbekanntes Prädikat, `subject`-Mismatch, falsche Parameter, doppelte IDs, ungültige Versionen, `priority` nicht `type is int`, leere `description`, ungültiger `outcome`, leere `conditions`) | `ValidationError` **vor** Evaluation |
| `ActionTemplate`-Strukturverletzung bei Registrierung (`item_id` nicht `str`/leer, ungültige `operation`, Template-JSON-/Typverstoß) | `ValidationError` **bei Registrierung** |
| `ActionTemplate.item_id` ohne existierendes Item im kanonischen Snapshot (geprüft **nach** Snapshot-Laden, vor Proposal-Erzeugung) | `ValidationError` **nach** Snapshot-Laden, vor Evaluation/Proposal-Erzeugung |
| `ActionTemplate.item_id` im Snapshot vorhanden, aber **fehlend in der internen technischen Sicht** oder dort ohne gültiges `version`-Feld (`type is int` ≥ 1, kein `bool`) — **Präzisierung 1.18:** die technische Sicht ist eine interne Ableitung des kanonischen Snapshots; ihre Inkonsistenz ist Integritätsverletzung, kein Caller-Eingabefehler | `IntegrityViolation` |
| `AnalysisBinding`-Inkonsistenz — **Fall A** (8.4): `analysis_id`/`start_item_id`-Mismatch, `results`-Strukturverstoß gegen Phase-5-Vertrag, `path_relationship_ids` ohne Snapshot-Relationship, doppelte `analysis_ref`, Task-/Snapshot-Mismatch | `ValidationError` |
| `validate_approved_proposal`: Approval-Feldverstoß (proposal_id/fingerprint/task_id/snapshot_sequence/approval_id/approved_by/approved_at/scope-Mismatch), `proposal_basis != "CURRENT_SNAPSHOT"` | `ValidationError` |
| `validate_approved_proposal`: `approval.snapshot_sequence` ≠ aktueller Task-Watermark | `StaleApprovalError` (D15) |
| `validate_approved_proposal`: `proposal.expected_version` ≠ aktueller `item.version` | `VersionConflict` |
| `validate_approved_proposal`: `proposal.item_id` referenziert ein Item, das im übergebenen Snapshot nicht existiert (VR-2, 1.24) | `ItemNotFound` — Core-Konvention für Referenzintegritätsverletzung; weder `ValidationError` noch `IntegrityViolation` |
| `validate_approved_proposal`: `approved_at`-Formattiefe (VR-4, 1.24) — `type is str`, nicht leer, `datetime.fromisoformat()`-parsbar; keine UTC-Normalisierung, keine Zeitzonenpflicht, keine RFC-3339-Teilmenge | `ValidationError` |
| Konkrete `reason`/`evidence_refs`-Verletzung beim Aufrufer-Aufruf (`MissingEvidenceOrReason`, `EvidenceNotFound`, `CrossTaskReferenceError`, weitere Core-Regeln) | **ausschließlich** Core-Ausführungspfad (`apply_transition` & Co. in der Schreibtransaktion) — **nie** `validate_approved_proposal` (1.5) |
| Beschädigter Snapshot/Context (Phase-5/6-Spektrum) | `IntegrityViolation` |
| `task_id`/Parameter falschen Typs, `snapshot` nicht `Snapshot`/`ContextObject`/`HistoricalContextObject` (1.17: Signatur-Union aus 7.1) | `ValidationError` |
| Unbekannte Task | `TaskNotFound` |
| Fehler innerhalb der Policy-Auswertung (Prädikat-Katalog-Bug, unerwartete Exceptions in reinen Funktionen) | `PolicyEvaluationError` (neu, analog `RuleEvaluationError`: trägt `policy_id`/`policy_version`/`rule_id`/`rule_version`, `raise ... from exc`) |
| `simulate_changes`/`simulate_proposals`: Materialisierung, Sequenz-/Eingabe-/Proposal-Vertragsverletzungen (11.1, 11.3, 11.7) | `ValidationError` |
| `simulate_*`: Snapshot-Strukturbruch oder `check`-Wert außerhalb `SIMULATION_CHECKS_KATALOG` | `IntegrityViolation` |
| `simulate_*`: unerwartete interne Simulationsfehler (Lookup-/Montagefehler trotz Eingangsvalidierung, Bugs in der kanonischen Serialisierung) | `SimulationError` (neu 1.21 — Definition unten) |
| `simulate_*`: Fehler aus `post_evaluation` (`evaluate_policy`) | `ValidationError`/`IntegrityViolation`/`PolicyEvaluationError` — unverändert propagiert, kein Wrapper |
| `simulate_*` mit `conflict_rules` (1.25, 11.8): `conflict_rules` nicht `None` und nicht iterierbar / Regelvertragsverletzung | `ValidationError` **vor Simulationsbeginn** (`prepare_rules`) |
| `simulate_*` mit `conflict_rules` (1.25, 11.8): strukturelle Inkonsistenz des montierten hypothetischen `_CanonicalSnapshot` | `IntegrityViolation` (`validate_conflict_snapshot`) — kein stiller Fallback |
| `simulate_*` mit `conflict_rules` (1.25, 11.8): Fehler aus `run_conflict_analysis` (Regel-Auswertungsfehler, Finding-/Referenzverstöße) | `RuleEvaluationError`/`ValidationError` — **unverändert propagiert**; kein `SimulationReport` mit `hypothetical_analysis=None` |
| Storage-/SQLite-Fehler | `StorageError`/`StorageBusy` unverändert |

**Fehlende Informationen sind keine Fehler, sondern `NOT_EVALUABLE`** — die Engine ergänzt nichts und leitet aus Abwesenheit keine positiven Schlussfolgerungen ab.

**`SimulationError` (neu 1.21):** Analogausbildung zu `PolicyEvaluationError` für die Simulationsdomäne — ausschließlich für unerwartete **interne** Fehler der Simulationsverarbeitung reserviert (Lookup-Fehler trotz Eingangsvalidierung, Typfehler in der Ergebnis-Montage, Bugs in der kanonischen Serialisierung). Sie ist **niemals** das Ergebnis einer regulären negativen Simulation (`MATRIX_INVALID`/`PRECONDITION_VIOLATION`/`NOT_VERIFIABLE`/`NOT_VERIFIED`/`expected_version_check="MISMATCH"`/`requirements_check="VIOLATION"` sind Report-Daten), **niemals** ein Eingabevertrag (`ValidationError`) und **niemals** eine Datenintegritätsverletzung (`IntegrityViolation`). Sie trägt optional den Change-Kontext (`sequence: int | None`, `item_id: str | None` — beide `None` bei nicht change-attribuierbaren Fehlern, z. B. Report-Montage); die Ursache bleibt über `raise ... from exc` erhalten (11.5, 11.7, D41).

### 13.2 Reihenfolge der Validierung (beide Fassaden)

1. Parameter-Grundtypen.
2. `policies` materialisieren.
3. Sämtliche Policies validieren/registrieren — **nur** strukturelle Prüfung; `ActionTemplate.item_id` wird hier **nicht** auf Existenz geprüft (Snapshot liegt noch nicht vor).
4. Den übergebenen Snapshot/Context validieren (Typ, `task_id`-Konsistenz, Provenienz-Mapping 6.3, Snapshot-Struktur + JSON-Invariante) und Predicate-Sicht + technische Sicht ableiten — der Snapshot wird vom Aufrufer beschafft, die Engine führt keine Beschaffung durch (1.12).
5. `ActionTemplate`-Ziel-Items der **`ACTIVE`-Policies** gegen die technische Sicht prüfen (Existenz, Task-Zugehörigkeit, Version-Feld) — **vor** jeder Evaluation und jeder Proposal-Erzeugung. **Präzisierung 1.18:** für `RETIRED`-Policies findet hier **keine** Proposal-bezogene Existenzprüfung statt — sie unterliegen nur der strukturellen Registrierung (Schritt 3) und erzeugen keine Proposals. Fehlerzuordnung: Ziel-Item fehlt im kanonischen Snapshot → `ValidationError`; Item im Snapshot vorhanden, aber in der internen technischen Sicht fehlend oder mit ungültigem `version` → `IntegrityViolation`.
6. `conflict_report`/`analysis_bindings` auf Provenienz und strukturelle Gültigkeit prüfen (8).
7. Evaluation → (7.2: Vorschläge) → (7.3: Simulation) → Report.

`validate_approved_proposal` folgt einem eigenen, in 12.2 festgelegten Prüfvertrag; die obige Reihenfolge gilt für die Evaluationsfassaden.

## 14. Determinismus, Reproduzierbarkeit

### 14.1 Kanonische Eingaben

- Snapshots über bestehende Kanonierungspfade normalisiert; `PolicyAnalysisInput` ist Whitelist-Projektion (6.1).
- JSON-Invariante für alle Snapshot-Daten, `params`, `AnalysisBinding`-Inhalte.
- Analyse-Inputs werden als Eingabe erneut auf Vertragskonformität geprüft, nicht blind vertraut.

### 14.2 Stabile Registrierung und Evaluation

- `policies` vollständig und genau einmal materialisiert; alle Felder einmalig registriert (Property-Grenze wie Phase 6 dokumentiert).
- Evaluationsreihenfolge strikt `(policy_id, policy_version)` → `(rule_id, rule_version)`; `priority` ist reines Datenfeld.
- Prädikate pure Funktionen; `NOT_EVALUABLE` statt impliziter Defaults.
- Sortierung aller Ergebnislisten deterministisch gemäß den expliziten Sortierverträgen in §9 (keine zusätzlichen Sortierkriterien; die Schlüsselvektoren sind dort abschließend festgelegt — 1.17).

### 14.3 Reproduzierbarkeit historischer Entscheidungen

Ein `DecisionReport` ist reproduzierbar bei Vorliegen von:

1. dem **Snapshot** (`get_snapshot` bzw. `HistoricalContextObject` via `reconstruct_historical_context`),
2. den **Policy-Versionen** (`(policy_id, policy_version)`-Set im Report),
3. den **Analyse-Inputs** mit identischer `snapshot_sequence`/`snapshot_source` (falls verwendet),
4. der **`POLICY_PREDICATES_VERSION`**,
5. der **`PROPOSAL_TEXT_VERSION`** (1.18) — nur für Reports, die `proposals` enthalten (7.2).

**Snapshot-Identität vs. Provenienz (verbindlich, 1.8):** `snapshot_source` und `snapshot_sequence` sind **Provenienzangaben** — sie identifizieren den Snapshot-Herkunftsort und die Sequenz, ersetzen aber **nicht** den vollständigen Snapshot-Inhalt als Voraussetzung für eine reproduzierbare Evaluation. Für die erneute Evaluation wird der **ursprüngliche Snapshot** oder eine **inhaltlich identische Rekonstruktion** benötigt; zwei Snapshots mit gleicher Sequenz, aber abweichendem Inhalt, sind nicht reproduzierbar äquivalent.

**Report-Identität (verbindlich, 1.8):** Die `report_id` identifiziert den **kanonischen Report-Inhalt** und die gemäß §9.3 definierten entscheidungsrelevanten Eingaben (Report-Felder, `conflict_report`-Inhalt, `analysis_bindings` inkl. Resultat-Inhalte, `predicate_catalog_version`). Es ist **nicht** erforderlich, pauschal den vollständigen Snapshot-Blob zusätzlich zu hashen — die kanonische Report-ID-Eingabe enthält bereits alle entscheidungsrelevanten Inhalte und Provenienzangaben; der Snapshot selbst geht ausschließlich über seine Projektion in `evaluations`/`condition_states`/`matched_outcomes` ein (§9.3, Punkt 5). Es wird keine neue Hash-Architektur eingeführt.

Der Report dokumentiert alle vier Provenienzachsen über `report_id`-Eingaben. **Explizit nicht reproduzierbar** ohne diese Eingaben: nachträgliche „was hätte die Policy damals entschieden"-Aussagen. `AnalysisResult`-Reproduktion erfordert zusätzlich, dass der Aufrufer die Phase-5-Analyse mit demselben Snapshot erneut ausführt — die Binding allein garantiert das nicht (8.2). Reproduzierbar ist die **Evaluation**; die **Ausführbarkeit** eines Proposals ist keine reproduzierbare Eigenschaft des Reports, sondern wird ausschließlich zum Ausführungszeitpunkt gegen den aktuellen Zustand geprüft (10.5, 12.2) — ein reproduzierter historischer Report liefert erneut `HISTORICAL_CONTEXT`-Proposals, keine ausführbaren.

### 14.4 Fehlerverhalten

- Kein stiller Fallback, keine impliziten Standardentscheidungen, keine versteckten Schreiboperationen.
- `NOT_EVALUABLE`/`CONFLICTING` werden **immer** reported, nie kaschiert.
- `AMBIGUOUS_RULE_SET` erzeugt **kein** Outcome — die Mehrdeutigkeit ist das Ergebnis.
- Fehler in einer Regel brechen die Gesamtevaluation ab (`PolicyEvaluationError`), keine Teilreports.

## 15. Mutabilität und Isolation von Policies [verbindlich]

`frozen=True` auf `Policy`/`PolicyRule`/`PolicyCondition`/`ActionTemplate` schützt **nicht** vor nachträglicher Mutation verschachtelter `params`-Dicts, `conditions`-Listen oder `rules`-Tuples durch den Aufrufer. Daher:

- **Vollständige Strukturvalidierung** bei Registrierung: alle Felder, Typen, `params`-Verträge, JSON-Invarianten (keine `bool`-als-`int`, endliche floats, `str`-Keys, keine Zyklen in `params`).
- **Defensive Kopie:** Die Engine materialisiert und **normalisiert** die Policy-Struktur bei Registrierung in eine interne, isolierte kanonische Form (vergleiche Phase-6-Mechanismus: `deepcopy` der Eingabe + Whitelist-Kanonisierung). Mutationen des Aufrufer-Objekts nach der Übergabe beeinflussen die Evaluation **nicht**.
- **Read-only während Evaluation:** Prädikate erhalten nur lesende Sichten; `params` werden nicht verändert; die registrierte Policy ist über den Evaluationszeitraum konstant.
- **Isolation der Evaluationsdaten:** `PolicyAnalysisInput` wird pro Aufruf frisch aufgebaut; `RuleEvaluation`-Einträge sind unveränderlich.
- Konzeptionelle Orientierung an den Phase-6-Schutzmechanismen (Isolations-Test: Aufrufer mutiert `params` nach Registrierung → Evaluation unverändert). Die konkrete Implementierung ist beim Start von 7.1 gegen den Phase-6-Code zu verifizieren, nicht hier vorweggenommen.

#### Normalisierungsvertrag (verbindlich, 1.14)

Drei getrennte Schritte mit **unterschiedlichen, jeweils expliziten** Regeln — sie dürfen nicht unbemerkt dieselben Annahmen teilen und werden hier sauber abgegrenzt:

1. **Policy-Eingabe-Normalisierung (Registrierung):** die vollständige Policy-Struktur wird **vor** der Evaluation materialisiert und **rekursiv** normalisiert — `params` auf allen Verschachtelungsebenen (Bedingungs- und Template-Parameter), `conditions`/`rules`-Sammlungen und alle verschachtelten `dict`/`list`/`tuple`-Werte. Verbindlich: (a) Materialisierung vor jeder Evaluation; (b) Rekursion über die gesamte Struktur; (c) `tuple`→`list` auf jeder Ebene; (d) JSON-Invarianten auf **jeder** Verschachtelungsebene (`str`-Keys, `type is int` ohne `bool`, endliche floats, keine `set`/`bytes`/`bytearray`/Objekte, keine Zyklen, keine nicht-endlichen floats); (e) isolierte Deepcopy-Kopien aller verschachtelten Strukturen — die kanonische interne Form wird **erst nach erfolgreicher vollständiger Validierung** übernommen (kein teil-normalisierter Zustand bei `ValidationError`); (f) Mutationen am ursprünglichen Aufruferobjekt nach Registrierung sind wirkungslos; (g) deterministisch — gleiche Eingabe → gleiche kanonische Form; (h) keine fachliche Parametersemantikänderung (`list`-Reihenfolge bleibt erhalten — Reihenfolge kann semantisch sein, z. B. `relation_types`; Sortierung erfolgt nur dort, wo der jeweiligen Feldvertrag sie verlangt).
2. **Predicate-Sicht-Aufbau (§6.1/§6.2):** separate Whitelist-Projektion des Snapshots/Contexts — eigene Regeln, greift **nur lesend** auf die registrierte kanonische Policy-Struktur zu; erzeugt keine Parameter, verändert keine.
3. **Report-Serialisierung (§8.3/§9.3):** Dataclass→`dict`, `tuple`→`list`, `sort_keys`-Kanonisierung — nur für `report_id`/Fingerprint/`canonical_bytes`; verändert keine gespeicherten Werte und ist nicht Teil der Policy-Normalisierung.

`ConditionStateRecord.params` (1.13) referenziert die in Schritt 1 kanonisierte Struktur — die Werte sind identisch, die Record-Einbettung ist die Serialisierungsprojektion von Schritt 3, nicht eine zweite Normalisierung.

## 16. Phasenabgrenzung und Teilphasen

### 16.1 Verbotene Funktionen (nicht Bestandteil)

Automatische Core-Transitions, Statuskaskaden, Konfliktauflösung, Wahrheitseinschätzung, LLM-/Agenten-/Provider-Nutzung, freie Regelcode-Ausführung, persistente Policy-/Decision-Events im Core, parallele Zustandsverwaltung, versteckte DB-Zugriffe, automatische Freigabe/Ausführung.

### 16.2 Teilphasen (Reihenfolge nach Abhängigkeit — aktualisiert 1.1)

| Teilphase | Umfang | Abhängigkeit |
|---|---|---|
| **7.1** | Policy-/Rule-Definition, Validierung, Registrierung, `POLICY_PREDICATES_VERSION`-Katalog, `PolicyAnalysisInput` (Predicate-Sicht + technische Sicht), `AnalysisBinding`/`ConflictReport`-Provenienz, Evaluation (vierwertige Logik), Outcome-Matrix, `DecisionReport` **ohne** ActionProposals | nur Snapshot + optionale Analyse-Inputs |
| **7.2** | `ActionTemplate` (Registrierungs-/Snapshot-Validierung getrennt, ACTIVE-only-Existenzprüfung), `ActionProposal` inkl. `proposal_basis` + `proposal_text_version`/`PROPOSAL_TEXT_VERSION`, `DecisionReport.proposals`, Outcome→(operation,target_status)-Mapping (10.3), `expected_version` aus technischer Sicht, `proposal_id`/`proposal_fingerprint`, `preconditions`/`limitations`, `explanation`-Aggregation aus `PolicyRule.description` | benötigt 7.1-Evaluationsergebnisse + technische Sicht |
| **7.3** | Read-only-Simulation (`simulate_changes` + `simulate_proposals`-Facade, `SimulatedChange`/`SimulatedProposal`, ein gemeinsamer `SimulationReport` + `SimulatedChangeResult`/`ProposalSimulationRecord`, vier Prüfebenen 11.2, `NotVerifiedRecord` + `SIMULATION_CHECKS_KATALOG`/`SIMULATION_CHECKS_VERSION`, deterministische Fortschreibungsregel, `simulation_id`, `SimulationError`, `validate_transition`-Wiederverwendung) | technisch unabhängig, sinnvoll nach Proposal-Modell |
| **7.4** | `Approval`, vollständiger Approval↔Proposal-Prüfvertrag inkl. `proposal_basis`-Ablehnung historischer Proposals, `proposal_fingerprint`-Bindung, `validate_approved_proposal` (Snapshot-Frische, Versions-, Transition-Re-Validierung), `StaleApprovalError`, Teilfehler-Semantik | benötigt 7.2 (Proposal-Identität) |
| **7.5** | Selektive Erweiterung (1.25): **T2** = hypothetische Conflict-Recalculation im `SimulationReport` (Wrapper-Record, `analysis_id`-Domain `rsm.phase7.hypothetical_analysis.v1`, bedingte `simulation_id`-v1/v2-Domain, `conflicts.py`-Wiederverwendung ohne Core-Extraktion). **Reservierte Kandidaten (keine Implementierungspflicht):** T1 = erweiterte Operationen (durchgängige Neubewertung von Proposal-, Fingerprint-, Simulations-, Approval- und Execution-Vertrag); T3 = Multi-Policy-Sets/Konfliktberichte (Erkennung ≠ Auflösung); T4 = Change-Dependencies (kein konkreter Bedarf); T5 = maschinelle Preconditions (eigener typisierter Condition-Vertrag) | setzt alle vorherigen Verträge voraus |

**Jede Teilphase erfordert separate Spezifikation und Freigabe vor Implementierung.**

## 17. Testmatrix (Kernfälle, nicht abschließend)

| Bereich | Szenario | Invariante |
|---|---|---|
| Registrierung | `policies` nicht iterierbar / Iterator wirft | `ValidationError` |
| Registrierung | unbekanntes Prädikat / `subject`-Mismatch / falsche Parameter / doppelte `rule_id` / `rule_version=True` | `ValidationError` vor Evaluation |
| Registrierung | leere `conditions` | `ValidationError` |
| Registrierung | `status="RETIRED"` | akzeptiert, nicht evaluiert, `skipped_policies` |
| Registrierung | `priority=True` (bool) / `priority=1.5` / `priority="hoch"` | `ValidationError` (`type is int` erforderlich) |
| Registrierung | `ActionTemplate.item_id` mit unbekannter ID (7.2) | **kein** Fehler bei Registrierung; `ValidationError` nach Snapshot-Laden, vor Proposal-Erzeugung |
| Subject | Prädikat mit nicht-existierender `item_id` | `NOT_EVALUABLE`, nicht `False` |
| Subject | Prädikat referenziert `item_id`/`relationship_id` einer anderen Task | `NOT_EVALUABLE` (Task-Isolation, 5.1) — niemals `NOT_SATISFIED` |
| Subject | referenzierte Entität gehört zur Task, erfüllt Bedingung nicht | `NOT_SATISFIED` |
| Subject | `relationship_status_is` auf REVOKED-Relationship | `NOT_SATISFIED` (Entität existiert, Status-Bedingung falsch) |
| Analysis-Prädikat | `impact_candidate_exists` mit `relation_types` | Filter über `path_relationship_ids` → `relationship_type`-Auflösung via Predicate-Sicht |
| Analysis-Prädikat | `impact_candidate_exists`/`dependency_distance_lte` mit `complete=False` und ohne Treffer | `NOT_EVALUABLE` (kein `NOT_SATISFIED`-Default) |
| Analysis-Prädikat | gleiche Prädikate mit `complete=False` **mit** Treffer | `SATISFIED` (Existenz bewiesen) |
| Analysis-Prädikat | `dependency_distance_lte` mit `max_depth=0` / leeres `results` + `complete=True` | `NOT_SATISFIED` — `max_depth=0` ist gültiger Parameterwert; `distance ≥ 1` ist Phase-5-Invariante (8.4, 1.8) |
| Analysis-Prädikat | Binding mit `analysis_id`-Prädikat-Mismatch (`"dependencies"` für `impact_candidate_exists`) | `NOT_EVALUABLE` |
| Analysis-Prädikat | `AnalysisResult.results` mit Eintrag falschen Typs / `distance` kein `int ≥ 1` / `path_relationship_ids` ohne Snapshot-Bezug | `ValidationError` bei Binding-Validierung |
| Multi-Policy | zwei Policies mit gleichem Outcome | gemeinsames Outcome, vollständige Provenienz |
| Multi-Policy | zwei Policies mit verschiedenen Outcomes | `AMBIGUOUS_RULE_SET` auf Report-Ebene, keine Gewinnerregel |
| Multi-Policy | `NO_ACTION` + Aktions-Outcome über Policies | `AMBIGUOUS_RULE_SET` (keine stille Dominanz) |
| Policy-Level | Policy ohne `SATISFIED`-Regel (nur `NOT_SATISFIED`/`NOT_EVALUABLE`) | `policy_outcome=NO_MATCHING_RULE`; `NOT_SATISFIED`-Regel ist **kein** `NO_MATCHING_RULE` |
| Historisch | Evaluation auf `HistoricalContextObject` mit `as_of_sequence == current_watermark` | `proposal_basis="HISTORICAL_CONTEXT"`; `validate_approved_proposal` → `ValidationError` |
| Approval (7.4) | Approval mit `proposal_id`/`task_id`/`snapshot_sequence`/`approval_id`/`scope`-Mismatch | `ValidationError` vor Übergabe an den Core-Ausführungspfad (lesende `get_snapshot`-Fassade zulässig) |
| Approval (7.4) | `approved_at` abweichend bei gleichem `(fingerprint, approved_by)` | gleiche `approval_id`; `approved_at` nicht ID-relevant |
| Approval (7.4) | `validate_approved_proposal` auf `proposal_basis="HISTORICAL_CONTEXT"` | `ValidationError`; Approval macht Proposal nicht ausführbar |
| Approval (7.4) | `expected_version` veraltet / Snapshot-Watermark veraltet | `VersionConflict` / `StaleApprovalError` |
| Approval (7.4) | `validate_approved_proposal` auf gültigem Proposal | liefert validiertes Proposal als Handoff zurück; **keine** Mutation, kein Event, **keine Schreibtransaktion** — die interne Read-Transaktion von `get_snapshot` ist zulässig und endet vor der Rückgabe (1.8) |
| Approval (7.4) | konkurrierende Mutation am Ziel-Item zwischen Validierung und `apply_transition` | Core erkennt atomar `VersionConflict` (12.4) |
| Approval (7.4) | konkurrierende Mutation an **anderem** Item zwischen Validierung und `apply_transition` | Core akzeptiert Mutation; Task-weite Frische ist **keine** Garantie — dokumentierte TOCTOU-Grenze (12.4, O7) |
| Simulation (7.3) | `MATRIX_INVALID`-Änderung gefolgt von Folgeänderung auf dasselbe Item | erste Änderung: `state_advanced=false`, kein Zustandsupdate; Folgeänderung prüft gegen letzten gültigen Zustand |
| Simulation (7.3) | `PRECONDITION_VIOLATION`/`NOT_VERIFIABLE`-Änderung | `state_advanced=false`; keine Status-/Versionsänderung |
| Simulation (7.3) | `MATRIX_VALID`+`PRECONDITIONS_MET` mit `NOT_VERIFIED`-Einträgen | `state_advanced=true`; `NOT_VERIFIED` blockiert nicht |
| Simulation (7.3) | `SimulatedChange.item_id` nicht im Snapshot | `ValidationError` vor Simulationsbeginn |
| Simulation (7.3) | Sequenzmenge `{0,1,2}` / `{1,2,4}` / `{1,1,2}` (fehlend, außerhalb, doppelt) | `ValidationError`; keine implizite Sortierung als Ersatz (1.7) |
| Simulation (7.3) | `sequence`-Typprüfung, Einzelfälle: `True` → `ValidationError`; `1.0` → `ValidationError`; `"1"` → `ValidationError`; `1` → zulässig | `ValidationError` vor der Sequenzmengenprüfung (`type is int`; `bool`/`float` nicht über Gleichheitssemantik akzeptiert, 1.10/1.11) |
| Simulation (7.3) | `evidence_refs`-Eingabevertrag, Einzelfälle: (a) Liste statt `tuple` → `ValidationError`; (b) Eintrag kein exakter `str`-Typ (z. B. `str`-Unterklasse) → `ValidationError`; (c) Eintrag leer oder nur Whitespace → `ValidationError`; (d) Evidence-ID doppelt → `ValidationError`; (e) ID nicht im Snapshot → `ValidationError`; (f) Evidence gehört nicht zur Task → `ValidationError` | `ValidationError`; Prüfung ausschließlich gegen übergebenen Snapshot-Zustand (1.10/1.11) |
| Simulation (7.3) | `changes=()` | zulässig: `n=0`, keine Change-Einträge, hypothetischer Zustand unverändert, leere Änderungsliste, `post_evaluation` nach `policies`-Optionalitätsregel, keine `NOT_VERIFIED`-Einträge (1.10) |
| Simulation (7.3) | `NotVerifiedRecord(check="concurrent_transaction")` im Report | Eintrag behauptet **keine** reale konkurrierende Transaktion und **keinen** eintretenden Konflikt; blockiert Fortschreibung nicht (1.7) |
| Approval (7.4) | `validate_approved_proposal` verwendet ausschließlich den vom Aufrufer übergebenen `Snapshot` (via `get_snapshot`) | ein konsistenter Read-Snapshot für alle Validierungsfelder; keine eigene Transaktion/DB-Zugriffe/**Snapshot-Beschaffung** durch die Engine (1.7, 1.12) |
| Simulation (7.3) | Report-Ableitung des hypothetischen Endzustands aus `state_advanced`-Flags | deterministisch rekonstruierbar (11.3) |
| Simulation (7.3) | `NotVerifiedRecord.check` außerhalb `SIMULATION_CHECKS_KATALOG` | `IntegrityViolation` (geschlossener Katalog) |
| Simulation (7.3) | `NOT_VERIFIABLE` vs. `NOT_VERIFIED`-Verwendung | unterschiedliche Typen/Felder; `NOT_VERIFIED` nie als `precondition_result` |
| Proposal (7.2) | zwei Regeln gleiches Outcome, identische Aktionsparameter, unterschiedliche `item_id`-Templates | **zwei** eigenständige Proposals, je mit eigenem `supporting_rules` |
| Proposal (7.2) | zwei Regeln gleiches Outcome, identische Aktionsparameter | **ein** Proposal, `supporting_rules` enthält beide Provenanzen sortiert |
| Proposal (7.2) | zwei Regeln gleiches Outcome, abweichende `requires_evidence`/`requires_reason` | zwei Proposals (Aktionsparameter unterscheiden sich) |
| Proposal (7.2) | `AMBIGUOUS_RULE_SET` + Templates vorhanden | kein Proposal |
| Proposal (7.2) | `proposal_id`/Fingerprint mit `supporting_rules`-Menge | identische Eingaben → identische IDs; abweichende Regelmenge → anderer Fingerprint **und** andere `proposal_id` |
| Proposal (7.2) | Proposal-Inhalte identisch in Aktionsparametern, abweichend in `preconditions`/`limitations`/`explanation` | gleicher Aktionsparameter-Satz, aber **abweichender** Fingerprint **und** abweichende `proposal_id` (1.5: gemeinsame Inhaltsidentität) |
| Proposal (7.2) | `proposal_text_version` im kanonischen Proposal-Inhalt (1.18) | Änderung der Generierungsregeln erfordert `PROPOSAL_TEXT_VERSION`-Sprung; anderer `proposal_text_version` → anderer `proposal_fingerprint` → andere `proposal_id` und andere `report_id` (wenn `proposals` im Report) |
| Proposal (7.2) | `DecisionReport.proposals`-Sortierung (1.18) | aufsteigend nach Aktionsparameter-Menge `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)`; deterministisch unabhängig von Erzeugungsreihenfolge |
| Proposal (7.2) | `ActionTemplate.item_id` in `RETIRED`-Policy ohne Snapshot-Existenz (1.18) | **kein** Fehler — nur strukturelle Registrierung; kein Proposal, `skipped_policies`-Eintrag |
| Proposal (7.2) | `ActionTemplate.item_id` im Snapshot vorhanden, fehlt in technischer Sicht / `version` ungültig (1.18) | `IntegrityViolation` — kein `ValidationError` (technische Sicht ist interne Ableitung) |
| Proposal (7.2) | `ActionTemplate.item_id` fehlt im kanonischen Snapshot (1.18) | `ValidationError` vor Evaluation/Proposal-Erzeugung |
| Approval (7.4) | Approval deckt geänderten `target_status`/`item_id`/`expected_version`/`supporting_rules` ab | Fingerprint-Mismatch → `ValidationError`; neue Approval nötig |
| Approval (7.4) | `reason`/`evidence_refs` nicht im Proposal/Approval | Aufrufer ergänzt sie bei Core-Ausführung; Core prüft sie atomar |
| Approval (7.4) | `validate_approved_proposal` mit Proposal, das `requires_reason`/`requires_evidence` deklariert | Handoff-Erfolg prüft nur die **Deklaration** der Anforderungen; konkrete Werte nicht vorhanden → keine `MissingEvidenceOrReason`/`EvidenceNotFound`/`CrossTaskReferenceError` aus der Validierung (1.5) |
| Approval (7.4) | Aufrufer übergibt ungültige konkrete `reason`/`evidence_refs` an Core-Fassade | `MissingEvidenceOrReason`/`EvidenceNotFound`/`CrossTaskReferenceError` im Core-Ausführungspfad |
| Approval (7.4) | `idempotency_key`-Kollision beim Aufrufer-Aufruf | `IdempotencyConflict` im Core-Pfad, nicht in `validate_approved_proposal` |
| Approval (7.4) | konkurrierende Mutation **während** `validate_approved_proposal` | alle Validierungswerte (`task["last_event_seq"]`, `item.version`, aktueller Status, technische Daten) stammen aus **einem** konsistenten Read-Snapshot; kein aus verschiedenen Zeitpunkten zusammengesetzter Zustand; beweist Snapshot-Konsistenz, **keine** Freshness bis zur späteren Core-Ausführung (12.4, 1.6) |
| View-Trennung | `params` versucht `version`/`content` zu adressieren | nicht in Predicate-Sicht → `NOT_EVALUABLE` oder `ValidationError` (kein Zugriffspfad) |
| Vierwertig | alle Kombinationen aus {S,N,E,C} über 2–3 Conditions |_truth table 7.3, Priorität C>N>E>S_ |
| Outcome | zwei Regeln gleiches Outcome / verschiedene Outcomes | ein Outcome / `AMBIGUOUS_RULE_SET` |
| Outcome | keine passende Regel in einer Policy | `policy_outcome=NO_MATCHING_RULE` (Policy-Level), kein Default, kein Proposal |
| Report | `report_id`-Determinismus | gleiche Inputs → gleiche ID; geänderte `policy_version` → andere ID |
| Analysis | `analysis_ref` ohne Binding (Fall C) | `NOT_EVALUABLE` |
| Analysis | Binding mit Task-/Snapshot-Mismatch oder `result.analysis_id` ≠ Binding-`analysis_id` (Fall A) | `ValidationError` |
| Analysis | gültiges Binding mit falschem `analysis_id` für das Prädikat (Fall B, z. B. `"dependencies"` für `impact_candidate_exists`) | `NOT_EVALUABLE` |
| Conflict | `conflict_report.snapshot_sequence` ≠ Input-Sequenz | `ValidationError` |
| Mutabilität | Aufrufer mutiert `params`-Wert (inkl. verschachtelt) nach Registrierung | Evaluation unverändert (Isolation) |
| Mutabilität | Aufrufer mutiert ursprüngliche `conditions`-Liste nach Registrierung | Evaluation unverändert — registrierte Policy ist isoliert (15) |
| Mutabilität | Aufrufer mutiert `rules`-Sammlung bzw. enthaltenes Rule-Objekt nach Registrierung | Evaluation unverändert — registrierte Policy ist isoliert (15) |
| Mutabilität | Aufrufer mutiert ursprüngliche Snapshot-Daten nach Übergabe, **nach** Snapshot-Kopie/Normalisierung | bereits erzeugte interne Evaluations-/Validierungsgrundlage unverändert (6.2, 1.9) |
| JSON | `params` mit Zyklus/NaN/Nicht-str-Key | `ValidationError` |
| Fehlerpriorität | ungültige Policy + unbekannte Task | `ValidationError` vor `TaskNotFound` |
| Read-only | wiederholte Evaluation | keine Writes, `verify_replay` konsistent |
| Historisch | `HistoricalContextObject`-Pfad | identische Bewertung; `snapshot_source="event_log"` |
| Registrierung | doppelte `(policy_id, policy_version)`-Kombination in `policies` | `ValidationError` vor Evaluation (1.12) |
| Registrierung | `priority=0` / `priority=-1` | `ValidationError` (`priority ≥ 1` erforderlich, 4.4) |
| Predicate | `conflict_finding_exists` ohne übergebenen `conflict_report` | `NOT_EVALUABLE` (kein `ValidationError`, kein `NOT_SATISFIED`-Default) |
| Report-ID | `conflict_report`-Inhalt entscheidungsrelevant geändert (z. B. anderes `findings`-Element, gleiche Provenienz) | andere `report_id` (§9.3) |
| Report-ID | `analysis_bindings`-Inhalt entscheidungsrelevant geändert (z. B. anderes `result.results`-Element, gleiche Provenienz) | andere `report_id` (§9.3) |
| Report-ID | Zwei Snapshots identisch in `snapshot_source`, `snapshot_sequence`, allen Policy-/Analyse-Eingaben und allen entscheidungsrelevanten Feldern; einziger Unterschied: `metadata`-Wert eines Items (`{"src":"a"}` vs. `{"src":"b"}`) — `metadata` ist nicht in der Predicate-Sicht-Whitelist (6.1) und keine Condition referenziert es | **gleiche** `report_id` — Snapshot geht nur über `evaluations`/`condition_states`/`matched_outcomes` ein (§9.3 Punkt 5); `snapshot_sequence`/`snapshot_source` bleiben identisch (1.13) |
| Simulation (7.3) | `SimulatedChange.operation` außerhalb `"TRANSITION_ITEM"` | `ValidationError` vor Simulationsbeginn (1.12) |
| Simulation (7.3) | `SimulatedChange.target_status` außerhalb des Status-Vokabulars | `ValidationError` vor Simulationsbeginn (1.12) |
| Simulation (7.3) | `changes`-Iterator wirft bei Materialisierung | `ValidationError` vor Simulationsbeginn (analog `policies`-Materialisierung, 1.12) |
| Approval (7.4) | Konkreter Mismatch: `approval.proposal_fingerprint` ≠ neu berechneter Fingerprint des vorgelegten Proposals (z. B. `target_status` nach Approval-Erstellung geändert) **und** zusätzlich veralteter Snapshot (`approval.snapshot_sequence` ≠ `snapshot.task["last_event_seq"]`) | `ValidationError` — Approval-Feldprüfung (Tabellenzeile 2) läuft vor `proposal_basis` (9) und Frische (10) gemäß §12.2-Reihenfolge; **kein** `StaleApprovalError` (1.13) |
| Evaluation | `snapshot.task["task_id"]` ≠ `task_id`-Parameter (`evaluate_policy`) | `ValidationError` vor Evaluation (1.12) |
| Validation | `snapshot`-Objekt falschen Typs / `snapshot.task["task_id"]` ≠ `proposal.task_id` (`validate_approved_proposal`) | `ValidationError` vor jeder Zustandsprüfung (1.12) |
| Conflict-Input | `conflict_kind` außerhalb des Phase-6-Vokabulars (z. B. `"UNKNOWN_KIND"`) | `ValidationError` bei Input-Validierung, keine Evaluation (1.14) |
| Conflict-Input | `detection_basis="EXTERNAL_RULE"` mit `rule_id=None`/`rule_version=None` (oder Marker-Basis mit gesetzten Regel-Feldern) | `ValidationError` — Feldkopplungs-Invariante verletzt (1.14) |
| Conflict-Input | `item_ids` leer / nicht-kanonisch (unsortiert, Duplikate) / Element kein `str` | `ValidationError` (1.14) |
| Conflict-Input | `explanation` leer / `rule_version=True` (bool) / referenzierte ID existiert nicht im Snapshot | `ValidationError` — keine `IntegrityViolation`, da die Finding-Daten caller-deklarierte Eingabe sind (1.14) |
| Binding-Pfad | `len(path_relationship_ids) ≠ distance` oder `len(path_item_ids) ≠ distance+1` | `ValidationError` vor Evaluation (1.14) |
| Binding-Pfad | `path_relationship_ids` referenziert nicht-existente Relationship bzw. `path_item_ids` nicht-existentes Item | `ValidationError` (1.14) |
| Binding-Pfad | `path_item_ids[0]` ≠ `start_item_id` oder `path_item_ids[-1]` ≠ Ergebnis-Item (`item_id`/`affected_item_id`) | `ValidationError` (1.14) |
| Binding-Pfad | `dependencies`-Pfad nutzt `DEPENDS_ON`-Kante in Reverse-Richtung (`source`/`target` vertauscht) | `ValidationError` — Phase-5-Adjazenz würde diesen Pfad nicht erzeugen (1.14) |
| Binding-Pfad | `impact`-Pfad nutzt `DEPENDS_ON`-Kante in Vorwärtsrichtung (`source_item_id == path_item_ids[i]` statt `target_item_id`) | `ValidationError` — Phase-5 invertiert gerichtete Kanten für `impact` (1.14) |
| Binding-Pfad | `RELATES_TO`-Kante in `dependencies`-Pfad in umgekehrter Endpunkt-Reihenfolge (symmetrisch) | **gültig** — symmetrische Typen sind richtungsunabhängig (Phase-5-`_analysis_adjacency`) |
| Binding-Pfad | referenzierte Relationship hat `status="REVOKED"` | `ValidationError` — Phase-5-Adjazenz enthält nur `ACTIVE`-Kanten (1.14) |
| Normalisierung | `params` mit `tuple`-Werten auf verschachtelter Ebene / `set`-Wert in tiefer Verschachtelung / Zyklus über mehrere Ebenen | `ValidationError` bei Registrierung — rekursive Invariantenprüfung auf jeder Ebene (1.14) |
| Normalisierung | Aufrufer mutiert verschachtelte `list`/`dict`-Werte in `params` **nach** Registrierung | Evaluation unverändert — kanonische interne Form wurde erst nach Vollvalidierung übernommen und ist isoliert (15, 1.14) |
| Normalisierung | `tuple`-Eingabe → Evaluation zweimal mit identischer Eingabe | identische kanonische Form und `report_id` — Normalisierung deterministisch, keine Semantikänderung (1.14) |
| Binding-Typ | `path_item_ids` als `list` statt `tuple` (Elemente gültig, Längen stimmen) | `ValidationError` — exakte Container-Typprüfung, nicht nur Längen-/Elementfehler (1.16) |
| Binding-Typ | `path_relationship_ids` als `list` statt `tuple` (Elemente gültig, Längen stimmen) | `ValidationError` — exakte Container-Typprüfung (1.16) |
| Binding-Typ | `analysis_id` als Enum-Objekt mit Wert `"dependencies"` statt exaktem `str` | `ValidationError` — `type(analysis_id) is str` verlangt, keine implizite Konvertierung (1.16) |
| Binding-Typ | `task_id` als Objekt mit eigenem `__str__` statt `str` | `ValidationError` — exakte Typprüfung, `__str__` wird nicht aufgerufen (1.16) |
| Binding-Typ | `distance=True` (`bool` ist `int`-Subklasse, aber `type is int` verlangt) | `ValidationError` — `type is int` schließt `bool` aus (1.16) |
| Binding-Typ | `None` in einem Binding-Pflichtfeld (z. B. `analysis_ref=None`, `start_item_id=None`) | `ValidationError` — kein Binding-Feld ist nullable (1.15/1.16) |
| Analysis | zwei `AnalysisBinding` mit gleicher `analysis_ref` (unterschiedliche Inhalte) | `ValidationError` — `analysis_ref`-Eindeutigkeit (Fall A, 8.4; 1.17) |
| Report | Policy mit zwei `SATISFIED`-Regeln, identisches `outcome` | `matched_rule_refs` und `satisfied_rule_ids` enthalten exakt dieselbe `(rule_id, rule_version)`-Menge in derselben Sortierung — Projektion konsistent (9; 1.17) |
| Outcome | eine Policy mit `SATISFIED`-Regeln in zwei verschiedenen `outcome`s | `AmbiguityRecord(scope="POLICY")` mit `policy_id`/`policy_version` gesetzt; `policy_outcome="AMBIGUOUS_RULE_SET"` (9; 1.17) |
| Outcome | zwei Policies mit verschiedenen `outcome`s (je intern eindeutig) | `AmbiguityRecord(scope="REPORT")` mit `policy_id=None`/`policy_version=None`; `matched_outcomes` enthält **alle** Kandidaten (9; 1.17) |
| Provenienz | Evaluation auf `ContextObject` (frisch rekonstruiert) | `snapshot_source="projection"`, `snapshot_sequence == context.snapshot.last_event_seq` — identische Provenienz wie Live-Pfad, aber `proposal_basis`-Unterscheidung bleibt (6.3/6.4; 1.17) |
| Predicate | `conflict_finding_exists` mit `conflict_kind` + optionalem `item_id` | Match nur auf Findings mit exakt diesem `conflict_kind`; mit `item_id` zusätzlich nur Findings, deren `item_ids` das Element enthalten; kein Match → `NOT_SATISFIED` (Report vorhanden), ohne Report → `NOT_EVALUABLE` (1.17) |
| Report | `policies` enthält `status="RETIRED"`-Policy mit gültigen Regeln | `skipped_policies`-Eintrag vorhanden; **kein** `RuleEvaluation`-Eintrag für ihre Regeln in `evaluations`; `policy_set` enthält die RETIRED-Policy mit `status="RETIRED"` (1.17) |
| 7.5-T2 | `simulate_changes`/`simulate_proposals` mit `conflict_rules=None` (Default) | `hypothetical_analysis=None`; `limitations` enthält `"downstream analyses not recomputed"`; `simulation_id` exakt identisch zum v1-Verhalten ohne Rekalc |
| 7.5-T2 | `conflict_rules=()` | Rekalc aktiv: `hypothetical_analysis` present mit `hypothetical`-Marker; nur Marker-Findings möglich; `findings=()` bleibt von Deaktivierung unterscheidbar (Feldpräsenz); `simulation_id` nach v2-Domain |
| 7.5-T2 | `conflict_rules=(…)` mit Regeln | Marker- + Regel-Findings in `(rule_id, rule_version)`-Sortierung; deterministischer `analysis_id`/`simulation_id` |
| 7.5-T2 | `conflict_rules` nicht iterierbar / Regelvertragsverletzung | `ValidationError` **vor Simulationsbeginn** (`prepare_rules`) — keine Simulation, kein Report |
| 7.5-T2 | Regel-`evaluate` wirft während `run_conflict_analysis` | `RuleEvaluationError` propagiert; **kein** Report mit `hypothetical_analysis=None` |
| 7.5-T2 | `analysis_id`-Dokument | enthält keine `simulation_id`; `simulation_id` (v2) enthält `hypothetical_analysis_id` — keine zirkuläre Hash-Abhängigkeit |
| 7.5-T2 | Read-only | Rekalc erzeugt keine Events, keine DB-Zugriffe, keine Mutationen; `conflict_report.snapshot_sequence` = reale Ausgangs-Sequenz, keine erfundene hypothetische Sequenz |

*(Die Matrix enthält die für 1.3 relevanten Fälle aller Teilphasen; die vollständigen 7.2/7.3-Testlisten — Proposal-Mapping-Details, `proposal_fingerprint`-Kanonik, Simulations-Ebenen im Detail — werden in den jeweiligen Teilphasen-Spezifikationen ergänzt.)*

## 18. Abnahmekriterien (gegen die Vorgaben)

1. **Rückführbarkeit:** jedes `RuleEvaluation` referenziert `(policy_id, policy_version, rule_id, rule_version)` + `condition_states`; jedes Proposal referenziert die vollständige `supporting_rules`-Provenienz — erfüllt durch Datenmodell (10.1, 10.6).
2. **Determinismus:** gleiche Eingaben + gleiche Policy-Versionen → gleicher Report — kanonische Sortierung, registrierte Reihenfolge, pure Prädikate.
3. **`NOT_EVALUABLE` sichtbar:** vierwertige Logik, nie `False`-Default.
4. **Keine implizite Entscheidung bei Widerspruch:** `AMBIGUOUS_RULE_SET` ohne Outcome-Wahl.
5. **Vorschlag/Simulation ohne Persistenz:** reine Objekte/Funktionen, kein Schreibpfad (7.2/7.3).
6. **Freigabe ≠ Ausführung:** `Approval` ist Datenobjekt; `validate_approved_proposal` ist reine Validierungs-/Handoff-Funktion ohne Mutation; Schreiben nur via Core-Fassaden durch den Aufrufer (7.4, 12.3).
7. **Änderungen nur über Core:** `apply_transition` & Co. mit `idempotency_key`.
8. **Core-Invarianten unumgehbar:** Simulation nutzt `validate_transition` unverändert; finale Autorität `apply_transition`; Simulation behauptet keine vollständige Ausführbarkeit (11.2).
9. **Veraltete Vorschläge:** `snapshot_sequence`- + `expected_version`- + `proposal_fingerprint`-Prüfung vor Übergabe (7.4).
10. **Keine versteckten DB-Zugriffe:** Policy Engine ist SQLite-unabhängig; lesende Eingaben nur über Core-Read-APIs.
11. **Historische Reproduzierbarkeit:** Report trägt Snapshot-Sequenz/-Quelle, Policy-Versionen, Katalog-Version, Analyse-Provenienz (einschließlich der `AnalysisResult`-Einschränkung 8.2).
12. **Keine Phase-1–6-Änderungen:** Phase 7 ist additiv.
13. **Subject-Semantik eindeutig:** Task-einmal, konkrete IDs, keine Variablenbindung, kein Entity-Vergleich (5).
14. **View-Trennung:** Predicate-Sicht ohne Versions-/Audit-Felder; technische Sicht nur intern (6).
15. **Outcome-Autorität:** `outcome → (operation, target_status)` ist einzige Quelle; `ActionTemplate` hat kein `target_status` (10.3).
16. **Policy-Isolation:** Mutation nach Registrierung ohne Evaluationswirkung (15).
17. **Historie ≠ Ausführbarkeit (1.2):** historische Evaluation/Reports zulässig; `proposal_basis` kennzeichnet Historie; `validate_approved_proposal` lehnt `HISTORICAL_CONTEXT`-Proposals ab; keine Auto-Aktualisierung (6.3, 10.5, 12.2).
18. **Approval-Vollständigkeit (1.2, präzisiert 1.9):** alle acht Approval-Felder + `proposal_basis` + Frische + Version werden vor Übergabe an den Core-Ausführungspfad bzw. vor jeder **schreibenden** Core-Operation geprüft; die dafür erforderliche lesende `get_snapshot`-Operation bleibt ausdrücklich zulässig; SHA-256-/Identitäts-Sicherheitsgrenze dokumentiert; `approved_at` nicht Teil der `approval_id` (12).
19. **AnalysisResult-Bindung (1.2):** Prädikat-Semantik ausschließlich auf verifizierten Phase-5-Feldern; `complete=False` ohne Treffer → `NOT_EVALUABLE`; `relation_types` über `path_relationship_ids` aufgelöst (8.4).
20. **Task-Isolation (1.2):** Task-fremde Referenzen → `NOT_EVALUABLE`, niemals `NOT_SATISFIED`; kein Nachladen fremder Task-Zustände (5.1).
21. **Validierungsreihenfolge (1.2):** `ActionTemplate`-Existenzprüfung nach Snapshot-Laden, nicht bei Registrierung (10.1, 13.2).
22. **Report-ID-Eindeutigkeit (1.2):** kanonische ID-Eingabe vollständig definiert inkl. `conflict_report`/`analysis_bindings`-Inhalten; keine Laufzeit-/Reihenfolnartefakte (9.3).
23. **Multi-Policy (1.2):** gemeinsame Auswertung aller `ACTIVE`-Policies; `AMBIGUOUS_RULE_SET` ohne Gewinnerregel; `priority` löst nichts auf; `NO_MATCHING_RULE` als Policy-Level-Befund (7.4, 9).
24. **TOCTOU-Ehrlichkeit (1.3):** der Vertrag unterscheidet Validierungs-Frische, Item-Versionsprüfung, atomare Core-Revalidierung und die dokumentierte Rest-Race; keine Task-weite Freshness-Garantie wird behauptet, die der Core nicht bietet (12.4, O7).
25. **Simulations-Fortschreibung (1.3):** nur `MATRIX_VALID`+`PRECONDITIONS_MET` schreibt den hypothetischen Zustand fort; abgelehnte Änderungen hinterlassen keinen Zustand; `state_advanced` ist report-bar; `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE` in 7.3 nicht emittiert (11.3).
26. **Binding-Fehlertrennung (1.3):** Fall A (inkonsistent → `ValidationError`), Fall B (gültig, falscher Analyse-Typ → `NOT_EVALUABLE`), Fall C (fehlende Analyse → `NOT_EVALUABLE`) sind eindeutig getrennt (8.4, 13.1, 17).
27. **Aktions-Gruppierung (1.4):** Outcome-Aggregation und Proposal-Erzeugung sind getrennte Schritte; ein Proposal = eine Aktionsparameter-Menge; `supporting_rules` trägt vollständige Provenienz; unterschiedliche Parameter → eigenständige Proposals; `AMBIGUOUS_RULE_SET` geht vor; `priority` ohne Auswahlwirkung (10.2, 10.6).
28. **Approval-Inhalt (1.4):** Approval autorisiert ausschließlich die abstrakte Transition des Proposals; `reason`/`evidence_refs` sind nicht genehmigt und werden vom Aufrufer ergänzt; jede Inhaltsänderung erfordert neues Proposal + neue Approval (12.2).
29. **Reine Validierung (1.4, präzisiert 1.8):** `validate_approved_proposal` prüft keinen `idempotency_key` und führt keine schreibende Core-Operation aus — die lesende `get_snapshot`-Read-Fassade ist zulässig; `IdempotencyConflict` entsteht nur im Core-Ausführungspfad (12.2, 12.3, 12.4).
30. **Simulations-Katalog (1.4):** `NOT_VERIFIABLE` (Vorbedingungsstatus) und `NOT_VERIFIED` (`NotVerifiedRecord`) sind technisch getrennte Typen/Felder; `SIMULATION_CHECKS_KATALOG` geschlossen und versioniert; `state_advanced`-Regel unverändert (11.3).
31. **Prüfverantwortung (1.5):** `validate_approved_proposal` prüft nur die abstrakte Transition und die deklarierten Anforderungen (`requires_reason`/`requires_evidence`); konkrete `reason`/`evidence_refs`-Werte werden ausschließlich im Core-Ausführungspfad validiert — `MissingEvidenceOrReason`/`EvidenceNotFound`/`CrossTaskReferenceError` sind keine Validierungsfehler (12.2, 12.4, 13.1).
32. **Proposal-Identität (1.5):** `proposal_id` und `proposal_fingerprint` leiten sich aus demselben vollständigen kanonischen Proposal-Inhalt ab (`approval_status` ausgenommen); `proposal_id` wird deterministisch aus dem Fingerprint abgeleitet — keine divergierenden Inhaltsidentitäten (10.4).
33. **Konsistenter Validierungs-Snapshot (1.6):** `validate_approved_proposal` liest `task["last_event_seq"]`, `item.version`, Item-Status und alle weiteren technischen Validierungsdaten aus **einer** konsistenten Read-Transaktion ohne Schreiboperationen; Freshness-, Versions- und Matrixprüfung beziehen sich auf denselben Snapshot; die TOCTOU-Grenze zur Core-Ausführung bleibt unverändert (12.2, 12.4).
34. **Proposal-Feld-Aggregation (1.7, präzisiert 1.9):** bei mehreren unterstützenden Regeln sind `preconditions`/`limitations` sortiert-deduplizierte Vereinigung, `explanation` kanonisch verkettet, `snapshot_source`/`snapshot_sequence`/`proposal_basis` evaluations-level Konstanten; die Aggregation ist deterministisch und reihenfolgeunabhängig; die vollständige `supporting_rules`-Provenienz bleibt erhalten; alle aggregierten Felder sind Bestandteil des Proposal-Fingerprints. Die Aggregation kann die ursprüngliche Zuordnung einzelner Texte zu ihren unterstützenden Regeln verlieren — dies ist zulässig; eine individuelle Zuordnung wäre eine separate spätere Designentscheidung (10.6).
35. **Validierungskontext-Schnittstelle (1.7, präzisiert 1.12):** der Validierungszustand stammt ausschließlich als vom Aufrufer über `get_snapshot` beschafftes und übergebenes `Snapshot`-Objekt (eine Read-Transaktion auf Aufrufer-Seite, endet vor Rückgabe); die Engine führt keine eigene Transaktion, keinen DB-Zugriff und **keine Snapshot-Beschaffung** durch; TOCTOU-Grenze und O7 unverändert (12.2, 12.4).
36. **Snapshot-Immutabilität (1.9):** tiefe Unveränderlichkeit von `Snapshot`/Kontexten ist vor Implementierung gegen Phase-1–6-Code zu prüfen; falls nicht belegt, verwendet die Engine eine defensive, isolierte, kanonisch normalisierte Kopie als alleinige Evaluations-/Validierungsgrundlage; Mutation ursprünglicher Daten beeinflusst die interne Grundlage nicht (6.2, 12.4).
37. **Record-Vollständigkeit und Beschaffung (1.12):** alle `DecisionReport`-Record-Typen sind feldgenau spezifiziert (`ConditionStateRecord` mit vollständigen `params`, `RuleEvaluation`, `OutcomeRecord`, `AmbiguityRecord`, `UnevaluableRecord`, `ConflictingRecord`, `SkippedPolicy`, `PolicyOutcomeRecord`); `params` sind vollständig eingebettet, nicht referenziert; `evaluate_policy`/`validate_approved_proposal` erhalten den Snapshot als Aufrufer-Input — die Engine beschafft keinen Zustand selbst (7.1, 9, 12.2).
38. **7.2-Vertragsintegration (1.18):** `DecisionReport.proposals` ist Teil des vollständigen Report-Inhalts (`report_id`); `limitations`-Literalregel für 7.2 ist eindeutig (7.1-Literal entfällt); `proposal_text_version`/`PROPOSAL_TEXT_VERSION` ist öffentliches Proposal-Feld, Teil des kanonischen Inhalts und der Approval-Bindung; `explanation`-Quelle = `PolicyRule.description` (deklarativ); `ActionTemplate.item_id`-Existenzprüfung gilt nur für `ACTIVE`-Policies mit geteilter Fehlergrenze (`ValidationError` Snapshot vs. `IntegrityViolation` technische Sicht) (9, 9.3, 10, 13.1, 13.2, 14.3).
39. **7.5-T2-Rekalculation (1.25):** hypothetische Conflict Detection läuft genau einmal auf dem finalen hypothetischen Zustand über unveränderte `conflicts.py`-Funktionen; `conflict_rules`-Semantik (`None`/`()`/Regelmenge) ist identitätsbasiert und eindeutig; der Rekalculations-Wrapper ist bei Erfolg auch bei null Findings present und als hypothetisch gekennzeichnet; `analysis_id` (Domain `rsm.phase7.hypothetical_analysis.v1`) und bedingte `simulation_id`-v1/v2-Domains sind zirkularitätsfrei; v1-IDs bleiben bei `conflict_rules=None` bit-identisch; Fehler propagieren ohne Maskerade; keine Core-/Storage-Kopplung, keine Mutationen (11.5–11.8, 13.1).

## 19. Offene Designentscheidungen

**Entschieden (nicht mehr offen):**

- **D1** Regelmodell: deklarative Prädikate, kein DSL/Interpreter/freier Code.
- **D2** Policy-Herkunft: caller-provided, keine Core-Persistenz.
- **D3** `PolicyEvaluationError` für Policy-interne Ausführungsfehler.
- **D4** `priority`: Datenfeld, kein Sortier-/Auswahlkriterium.
- **D5** Approval: datiertes Objekt, Bindung via `proposal_fingerprint` + `snapshot_sequence`.
- **D6** Simulation: reine Funktion, `validate_transition` unverändert, vier Prüfebenen ohne Überbehauptung.
- **D7** Analyse-Inputs: optional, explizit, `AnalysisBinding` für `AnalysisResult` (Provenienz-Einschränkung dokumentiert).
- **D8** Operationen 7.2: nur `TRANSITION_ITEM`; weitere reserviert.
- **D9 (neu 1.1)** Subject-Semantik: Task-einmal, konkrete IDs, keine Variablenbindung, kein Entity-Vergleich, keine Aggregation.
- **D10 (neu 1.1)** Leere `conditions`: `ValidationError`.
- **D11 (neu 1.1)** `CONFLICTING`: reservierter defensiver Zustand, kein regulärer Erzeugungspfad in 7.1.
- **D12 (neu 1.1)** Outcome→Aktion: einziges Mapping (10.3); `ActionTemplate` ohne `target_status`.
- **D13 (neu 1.2)** Historische vs. aktuelle Proposals: `proposal_basis ∈ {CURRENT_SNAPSHOT, HISTORICAL_CONTEXT}`; nur der direkte Live-`Snapshot`-Pfad ist ausführbar; `validate_approved_proposal` lehnt Historie ab; keine Auto-Aktualisierung (10.5, 12.2).
- **D14 (neu 1.2)** `approval_id` = Hash über `(proposal_fingerprint, approved_by)`; `approved_at` ist Metadaten und **nicht** Teil der ID (12.1).
- **D15 (neu 1.2)** `StaleApprovalError` als eigene Fehlerklasse für Snapshot-Watermark-Verletzung bei `validate_approved_proposal`; `VersionConflict` für `expected_version`-Verletzung; Approval-Feld-/`proposal_basis`-Verstöße → `ValidationError` (12.2, 13.1).
- **D16 (neu 1.2)** Multi-Policy-Auflösung in 7.1: gemeinsame Auswertung aller `ACTIVE`-Policies, `AMBIGUOUS_RULE_SET` ohne Gewinnerregel, `priority` ohne Auflösungswirkung, `NO_MATCHING_RULE` als Policy-Level-Befund (7.4, 9).
- **D17 (neu 1.2)** `AnalysisResult`-Prädikate: Semantik ausschließlich auf verifizierten Feldern (`distance`, `path_relationship_ids`→`relationship_type`-Auflösung, `complete`); `complete=False` ohne Treffer → `NOT_EVALUABLE` (8.4).
- **D18 (neu 1.3, Wortlaut präzisiert 1.9)** `execute_approved` → **`validate_approved_proposal`** umbenannt: reine Validierungs-/Handoff-Funktion — die Engine öffnet **keine eigene Transaktion**, nutzt **kein** SQLite/Storage direkt, führt **keine Schreibtransaktion** und **keine Mutation** aus und ruft **kein** `apply_transition` oder eine andere schreibende Core-Operation auf; die Read-Transaktion der bestehenden Core-Read-Fassade `get_snapshot` ist ausdrücklich zulässig (12.4); Rückgabe ist das validierte `ActionProposal`; Ausführung ausschließlich durch Aufrufer via Core-Fassade (12.2, 12.3).
- **D19 (neu 1.3)** Simulations-Fortschreibung: nur `MATRIX_VALID`+`PRECONDITIONS_MET` mutiert den hypothetischen Zustand; `NOT_VERIFIABLE`/`PRECONDITION_VIOLATION`/`MATRIX_INVALID` → kein Update; `NOT_VERIFIED` blockiert nicht; `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE` in 7.3 nicht emittiert (reserviert für 7.5); `state_advanced`-Flag im Report (11.3).
- **D20 (neu 1.3)** TOCTOU-Grenze dokumentiert statt überdehnt: Validierungs-Frische ist Zeitpunkt-Aussage; atomare Garantie existiert nur auf Item-Ebene (`expected_version`/`VersionConflict` in `BEGIN IMMEDIATE`); keine Task-weite Freshness-Garantie ohne neue Core-API — als O7 offen (12.4).
- **D21 (neu 1.4)** `NotVerifiedRecord`-Katalog: `SIMULATION_CHECKS_VERSION = 1` mit genau drei `check`-Werten (`version_freshness`, `idempotency_collision`, `concurrent_transaction`), alle je simulierter Änderung; `NOT_VERIFIABLE` (Vorbedingungsstatus) und `NOT_VERIFIED` (Einschränkungsbefund) sind disjunkte Datentypen/Felder (11.3).
- **D22 (neu 1.4)** Approval-Semantik: genehmigt wird ausschließlich die abstrakte Transition des Proposals; `reason`/`evidence_refs` sind nicht genehmigte Inhalte, Aufrufer ergänzt sie, Core prüft sie atomar; Inhaltsänderung → neues Proposal + neue Approval (12.2).
- **D23 (neu 1.4)** Proposal-Gruppierung: `ActionProposal.supporting_rules` ersetzt Einzel-`policy_id`/`rule_id`-Felder; ein Proposal = eine Aktionsparameter-Menge; gleiche Parameter → geteiltes Proposal mit vollständiger Provenienz; unterschiedliche Parameter → eigenständige Proposals; `AMBIGUOUS_RULE_SET` geht vor; `priority` ohne Auswahlwirkung (10.1, 10.2, 10.6).
- **D24 (neu 1.4)** `idempotency_key` ist kein Approval-Prüfgegenstand: `validate_approved_proposal` kennt ihn nicht; `IdempotencyConflict` entsteht nur im Core-Ausführungspfad (12.2, 12.3).
- **D25 (neu 1.5)** Anforderungen ≠ Werte: `validate_approved_proposal` prüft nur deklarierte Anforderungen (`requires_reason`/`requires_evidence`) und die abstrakte Transition; konkrete `reason`/`evidence_refs`-Werte existieren zum Validierungszeitpunkt nicht und werden ausschließlich im Core-Ausführungspfad geprüft (`MissingEvidenceOrReason`/`EvidenceNotFound`/`CrossTaskReferenceError` → Core, nicht Validation) (12.2, 12.4, 13.1).
- **D26 (neu 1.5)** Vereinheitlichte Proposal-Identität: `proposal_fingerprint` = SHA-256 über vollständigen kanonischen Inhalt ohne `proposal_id`/`proposal_fingerprint`/`approval_status`; `proposal_id` = SHA-256 über `{"domain": "rsm.phase7.proposal_id.v1", "proposal_fingerprint"}` — beide aus derselben Inhaltsidentität (10.4).
- **D27 (neu 1.6)** Konsistenter Validierungs-Snapshot: `validate_approved_proposal` liest alle Zustandsdaten für Freshness-, Versions- und technische Prüfung aus einer einzigen konsistenten Read-Transaktion ohne Schreiboperationen; garantiert nur Snapshot-interne Konsistenz, keine Task-weite Freshness bis zur Core-Ausführung — O7 bleibt offen (12.4).
- **D28 (neu 1.7, präzisiert 1.12)** Validierungskontext-Beschaffung: der Aufrufer beschafft den Snapshot über die bestehende Core-Read-Fassade `get_snapshot` (verifiziert: eine `_read_transaction`-Read-Tx, endet vor Rückgabe, keine Schreiboperationen) und übergibt das Objekt; die Engine öffnet keine eigene Transaktion, führt **keine Snapshot-Beschaffung** durch und leitet den Validierungskontext ausschließlich aus dem einen übergebenen Objekt ab (äußere Unveränderlichkeit des Containers; tiefe Unveränderlichkeit wird vor Implementierung geprüft, 6.2); **keine neue Core-API** — dedizierte Fassade für 7.2-Umfang als nicht erforderlich eingestuft (12.2, 12.4).
- **D29 (neu 1.7)** Proposal-Feld-Aggregation bei mehreren unterstützenden Regeln: `preconditions`/`limitations` = sortiert-deduplizierte Vereinigung; `explanation` = kanonisch sortierte Verkettung; `snapshot_source`/`snapshot_sequence`/`proposal_basis` = evaluations-level Konstanten; alle Felder im Fingerprint; keine implizite Gewinnerregel (10.6).
- **D30 (neu 1.12)** Snapshot-Beschaffung liegt beim Aufrufer: `evaluate_policy` und `validate_approved_proposal` erhalten den Snapshot/das Kontextobjekt als Parameter; die Engine ist SQLite-unabhängig, führt keine Beschaffung, Transaktion oder Mutation aus; `get_snapshot`/`reconstruct_*` werden ausschließlich aufruferseitig genutzt; Frische-Aussagen beziehen sich auf den Inhalt des übergebenen Objekts — Aufrufer-Verantwortung für unmittelbare Beschaffung ist dokumentiert (7.1, 12.2, 12.4).
- **D31 (neu 1.12)** Report-Record-Vollständigkeit: alle `DecisionReport`-Record-Typen feldgenau spezifiziert; `ConditionStateRecord.params` bettet die vollständigen kanonisch normalisierten Parameter ein (keine Referenz) — Reproduzierbarkeit und `report_id`-Eindeutigkeit ohne implementierungsspezifischen Spielraum (9).
- **D32 (neu 1.12)** RETIRED-Policies werden bei Registrierung **vollständig strukturell validiert** und nur von der Evaluation ausgeschlossen; `skipped_policies` trägt `policy_id`/`policy_version`/`status`/`reason` — Registry-Integrität und Determinismus haben Vorrang vor „Ignoranz-Toleranz" (4.2, 9).
- **D33 (neu 1.18, schließt VR-1)** `ActionProposal.explanation`-Beitragsquelle: die `description` der unterstützenden `PolicyRule`s — deterministisch aggregiert, deklarativ, keine verifizierte Aktionsbegründung, keine LLM-Generierung (10.6.7).
- **D34 (neu 1.18)** `proposal_text_version` ist ein **öffentliches** `ActionProposal`-Feld und Teil des kanonischen Inhalts (10.4) — es fließt automatisch in `proposal_fingerprint`, `proposal_id`, die Approval-Bindung (§12.2 verweist auf den §10.4-Katalog, kein separater Approval-Fingerprint) und `report_id` ein; `PROPOSAL_TEXT_VERSION` ist eine eigene Reproduzierbarkeitsachse neben `POLICY_PREDICATES_VERSION` und `SIMULATION_CHECKS_VERSION` (10.1, 10.2, 10.4, 12.2, 14.3).
- **D35 (neu 1.18, Vertragspräzisierung)** Fehlergrenze der technischen Sicht: Ziel-Item fehlt im kanonischen Snapshot → `ValidationError`; Item im Snapshot vorhanden, aber in der internen technischen Sicht fehlend oder mit ungültigem `version` → `IntegrityViolation` — die technische Sicht ist interne Snapshot-Ableitung, ihre Inkonsistenz ist kein Caller-Eingabefehler (13.1, 13.2 Schritt 5).
- **D36 (neu 1.18)** `ActionTemplate.item_id`-Existenzprüfung ist an die Proposal-Erzeugung gebunden und gilt nur für `ACTIVE`-Policies: `RETIRED`-Policies werden nur strukturell validiert, erzeugen keine Proposals und ihre Templates werden nicht auf Existenz geprüft — Registrierungsvalidierung und Proposal-Erzeugung sind getrennte Ebenen (10.1, 13.2 Schritt 5).
- **D37 (neu 1.18)** `DecisionReport.limitations` in 7.2: genau `"keine automatische Konfliktauflösung"`, plus `"vorschläge sind nicht freigegeben"` bei vorhandenem Proposal; das 7.1-Literal `"keine aktionsvorschlagende Komponente in 7.1"` entfällt. `DecisionReport.limitations` und `ActionProposal.limitations` bleiben getrennte Felder mit getrennten Verantwortlichkeiten (9).
- **D38 (neu 1.19, schließt VR-5/O-7.2-4)** `ActionProposal.preconditions` enthält in Phase 7.2 **keine** `detection_basis`-Literale — das Feld ist das leere Tupel `()`. Begründung: Conflict-Findings sind Detektionssignale (deklarierte Relationen, teils nur `POTENTIAL_INCOMPATIBILITY`), keine notwendigen Bedingungen für einen Statusübergang; ihre Relevanz ist outcome-/policy-spezifisch und wird über `conflict_finding_exists`-Prädikate in der Evaluation abgebildet. Prüfbedingungen für Simulation/Freigabe/Ausführung sind an 7.3/7.4 mit eigenem Vertrags- und Versionsrahmen delegiert; die leere Liste bedeutet weder „keine Konflikte" noch „geprüft" oder „ausführbar" (10.2, §19 VR-5).
- **D39 (neu 1.21, aus Phase-7.3-Entscheidungsreview)** Proposal-Simulation als Facade: `simulate_proposals` bildet `SimulatedProposal` (Proposal + konkrete `reason`/`evidence_refs`) deterministisch auf `SimulatedChange` ab (Position = `sequence`) und liefert denselben `SimulationReport`-Typ wie `simulate_changes`; `ProposalSimulationRecord` in `SimulatedChangeResult.proposal` trägt Provenienz sowie `expected_version_check`/`requirements_check` als zusätzliche, nicht-blockierende Befunde — **keine** parallele Report-Architektur, **keine** Evaluationswiederholung (11.5, 11.7).
- **D40 (neu 1.21)** Reason-Semantik in der Simulation vierteilig: `type is not str` → `ValidationError`; `str` aber leer/Whitespace → `PRECONDITION_VIOLATION` + `REASON_EMPTY`; die FINAL-Regel greift nur bei gleichzeitig leerem `reason` — `REASON_EMPTY` hat kanonischen Vorrang, das FINAL-Literal wird in 7.3 nicht emittiert; `NOT_VERIFIABLE` wird in 7.3 nie emittiert (alle simulierten Vorbedingungen sind snapshot-entscheidbar) — beide Werte bleiben für spätere Erweiterungen reserviert (11.2, 11.5).
- **D41 (neu 1.21)** `SimulationError` als eigene Fehlerklasse für unerwartete interne Simulationsfehler — analog `PolicyEvaluationError`, mit optionalem Change-Kontext (`sequence`/`item_id`, `None` zulässig); niemals für reguläre negative Ergebnisse, `ValidationError` oder `IntegrityViolation` (13.1).
- **D42 (neu 1.21)** `simulation_id` = `"simulation:" + SHA256` über kanonisches Dokument `{domain: "rsm.phase7.simulation_id.v1", task_id, snapshot_source, snapshot_sequence, simulation_checks_version, results, post_evaluation_report_id, limitations}` — identifiziert kanonischen Report-Inhalt plus Provenienzachsen, nicht den Snapshot-Blob; kein Persistenz- oder Genehmigungsobjekt (11.6).
- **D43 (neu 1.25, O-7.5-1/2/3/4)** Phase-7.5-Umfang: selektive Erweiterung — zunächst ausschließlich **T2** (hypothetische Conflict-Recalculation) auf dem finalen hypothetischen Zustand, genau einmal nach Abschluss der Simulation; Dependency-/Impact-Recalculation ausgeschlossen solange `TRANSITION_ITEM`-only; direkte Wiederverwendung von `prepare_rules`/`validate_conflict_snapshot`/`run_conflict_analysis` aus `conflicts.py` — **keine** `core.py`-Extraktion, keine neue Analyseimplementierung, keine neue Core-API; T1/T3/T4/T5 sind reservierte Kandidaten ohne Implementierungspflicht (11.8, 16.2).
- **D44 (neu 1.25, O-7.5-5/6/8)** Rekalculations-Vertrag: `conflict_rules` wird ausschließlich per `None`-Identität gesteuert (`None` = deaktiviert, `()` = aktiviert mit leerer Regelmenge/Marker-only, `(…)` = Regeln + Marker); `prepare_rules`-Validierung vor Simulationsbeginn; `hypothetical_analysis`-Wrapper trägt `analysis_kind`/`conflict_report`/`hypothetical`/`analysis_id`-Pflichtinhalt (konkrete Namen im T2-Draft); `ConflictReport`-Provenienz = realer Ausgangs-Snapshot, keine erfundene Sequenz; Wrapper auch bei null Findings present; `"downstream analyses not recomputed"` entfällt bei erfolgreicher Rekalculation; Fehler aus allen drei Konflikt-Funktionen propagieren ohne Maskerade (11.5, 11.8, 13.1).
- **D45 (neu 1.25, O-7.5-7)** Getrennte Identitäten ohne Zirkel: `analysis_id` (Domain `rsm.phase7.hypothetical_analysis.v1`) hasht `{domain, analysis_kind, snapshot_source, snapshot_sequence, task_id, results_fingerprint, conflict_rules_identity, conflict_report}` — **ohne** `simulation_id`; `simulation_id` bleibt bei `conflict_rules=None` bit-identisch auf v1 (`rsm.phase7.simulation_id.v1`), bei aktivierter Rekalculation v2 (`rsm.phase7.simulation_id.v2`) mit `hypothetical_analysis_id`-Feld; kanonische Regelidentität = sortierte `(rule_id, rule_version)`-Paare unter der expliziten Master-Festlegung, dass dieses Paar unveränderlich dieselbe fachliche Regeldefinition identifiziert (Callable-Objekte werden nicht gehasht); `results_fingerprint`-Kanonisierung ist T2-Draft-Detail mit Vollständigkeitsanforderung (11.6, 11.8).

**Noch offen:**

- **O1** Prädikatenkatalog-Erweiterbarkeit: ob spätere Prädikate einen `POLICY_PREDICATES_VERSION`-Sprung erfordern (Whitelist-Erweiterung = Katalogänderung).
- ~~**O2** Hypothetische Analyse-Rekalculation in Simulation (7.3+)~~ — **teilweise geschlossen in 1.25 (D43/D44/D45, 11.8):** Conflict-Recalculation (T2) ist normativ spezifiziert; Dependency-/Impact-Rekalculation bleibt ausdrücklich reserviert bis erweiterte Operationen (T1) Relationship-Daten verändern können; Multi-Policy-Konfliktberichte (T3), Change-Dependencies (T4) und maschinelle Preconditions (T5) bleiben offen (16.2).
- **O7 (neu 1.3)** Task-weite Freshness als Mutationsvorbedingung: ob eine spätere Phase eine Core-Erweiterung einführt, die `task["last_event_seq"]` atomar in Schreibtransaktionen prüft — erforderlich für eine Task-weite Ausführbarkeitsgarantie jenseits der Item-Version (12.4).
- ~~O3~~ **entschieden (1.2, D15):** `StaleApprovalError` als eigene Klasse; kein `ValidationError`-Workaround.
- **O4** Approval-Identität: `approved_by` als freier String (Phase-7.1-Default, analog `actor`/`created_by`-Konventionen) vs. strukturiertes Identitätsobjekt. Authentifizierung/Berechtigung bleiben ausdrücklich außerhalb des Kerns (12.2 Sicherheitsgrenze).
- ~~O5~~ **entschieden (1.2, D16):** gemeinsamer Report mit `policy_set`-/`policy_outcomes`-Provenienz; keine stillen Konfliktauflösungen.
- **O6 (neu 1.1)** `AnalysisResult`-Provenienz: ob eine spätere Phase-5-Erweiterung `task_id`/`snapshot_sequence` in `AnalysisResult` aufnimmt, um die caller-deklarierte Binding (8.2) zu ersetzen — außerhalb des Phase-7-Scopes.

**Offene subphasenbezogene Anforderungen (Audit 1.16, in 1.17 nicht vorgezogen — verbindlich vor der jeweiligen Teilphase zu klären, kein stiller Abschluss):**

- ~~**VR-1 (vor 7.2, B-01):** Quelle von `ActionProposal.explanation` ist nicht definiert~~ — **geschlossen in 1.18 (D33):** Beitragsquelle = `PolicyRule.description`; deklarativ, keine verifizierte Aktionsbegründung (10.6.7).
- ~~**VR-2 (vor 7.4, B-06):** `proposal.item_id` existiert nicht im Validierungs-Snapshot → Fehlerart in `validate_approved_proposal` (Zeilen 11–12 von 12.2) ist nicht festgelegt (`ItemNotFound` vs. `ValidationError`)~~ — **entschieden in 1.24:** `ItemNotFound` — Core-Konvention für Referenzintegritätsverletzung; weder `ValidationError` noch `IntegrityViolation` (§12.2, §13.1).
- ~~**VR-3 (vor 7.4, B-07):** exakte kanonische Serialisierungsform für `approval_id` (Struktur, Domain-Präfix) ist nicht gepinnt — zwei Implementierungen könnten unterschiedliche Bytes hashen~~ — **entschieden in 1.24:** `approval_id = "approval:" + request_hash({"domain": "rsm.phase7.approval_id.v1", "proposal_fingerprint": ..., "approved_by": ...})`; `approved_by` unverändert (kein `strip()`); `approved_at` weiterhin exkludiert (§12.1).
- ~~**VR-4 (vor 7.4, B-15):** Prüftiefe des `approved_at`-ISO-8601-Formats ist nicht festgelegt~~ — **entschieden in 1.24:** `type is str` + nicht leer + `datetime.fromisoformat()`-parsbar; keine UTC-Normalisierung, keine Zeitzonenpflicht, keine RFC-3339-Teilmenge; Metadatenprüfung ohne Frische-/Autorisierungssemantik (§12.2 Check 7, §13.1). **Implementierungshinweis:** `fromisoformat` akzeptiert den `Z`-Suffix erst ab Python 3.11 — das Projekt hat keine gepinnte Mindestversion dekluiert; Runtime-Umgebung ist 3.14. Vor Implementierung Python-Minimum verifizieren oder `Z`→`+00:00`-Normalisierung dokumentieren.
- ~~**VR-5 (vor 7.2-Freigabe, O-7.2-4 — delegiert):** Die **fachliche Erforderlichkeit** der konkreten `preconditions`-Literale ist eine offene fachliche Entscheidung~~ — **geschlossen in 1.19 (D38):** fachlich entschieden — Phase 7.2 erzeugt **keine** `detection_basis`-Preconditions; `ActionProposal.preconditions` ist das leere Tupel; Conflict-Findings sind Detektionssignale, keine universellen Verbote von Statusübergängen; ihre fachliche Bewertung erfolgt outcome-/policy-spezifisch über `conflict_finding_exists`-Prädikate; Prüfbedingungen werden an Phase 7.3/7.4 mit eigenem Vertrags- und Versionsrahmen delegiert. Der Mechanismus bleibt unverändert: `preconditions` sind beschreibende, nicht ausführbare Zeichenketten (10.2); daraus entstehen **keine** automatische Prüfung, Sperre oder Ausführungslogik.
- ~~**F-1 (Audit Phase 7.3, geschlossen 1.22):** Simulations-`reason`-Typvertrag `type is str` vs. Core-`isinstance(reason, str)` in `_validate_transition` — `str`-Subclass-Divergenz~~ — **geschlossen in 1.22:** Exact-Type-Vertrag bleibt verbindlich; §11.2 dokumentiert die bewusste Strenge (JSON-kanonisch keine Abweichung; nur nicht-kanonische Python-Eingaben eingeschränkt). Kein Core-Befund.
- ~~**F-7.3-A-1 (Implementierungsaudit Phase 7.3, geschlossen 1.23):** `requires_evidence`/`requires_reason` ohne Bool-Typprüfung in der Proposal-Integritätsprüfung — nicht-boolsche, aber fingerprint-selbstkonsistente Werte konnten `requirements_check` verfälschen~~ — **geschlossen in 1.23:** §11.7 verlangt nun ausdrücklich `type(value) is bool` für beide Felder (exakter Typvertrag, vor `requirements_check`-Verwendung).
- ~~**O-7.4-1 (Draft-Review Phase 7.4, entschieden 1.24):** Öffentliche Approval-Factory (`issue_approval` o. ä.)~~ — **entschieden: keine Factory.** Der Master spezifiziert keine Erzeugungsfunktion; die ID-Bildung ist durch VR-3 vollständig gepinnt; die Caller-Seite erstellt das Approval-Datenobjekt vertragsgemäß; `validate_approved_proposal` bleibt die maßgebliche Integritätsprüfung. Eine Factory würde einen eigenständigen API-/Wartungsvertrag schaffen, ohne für die Korrektheit erforderlich zu sein — bewusste Scope-Begrenzung.
- ~~**O-7.4-2 (Draft-Review Phase 7.4, entschieden 1.24):** zusätzlicher `proposal_id`-Recompute in `validate_approved_proposal`~~ — **entschieden: nein.** Check 2 bindet den vollständigen Proposal-Inhalt über den Fingerprint, Check 1 bindet `approval.proposal_id` an `proposal.proposal_id`, Check 5 bindet die Approval an Fingerprint + `approved_by`; ein zusätzlicher Check ist nicht normativ und liefert keinen hinreichenden Grund — die Zwölf-Punkte-Prüfreihenfolge bleibt unverändert.
- ~~**O-7.5-1 (Phase-7.5-Entscheidungsvorlage, entschieden 1.25):** Scope-Zerlegung~~ — **entschieden:** selektive Erweiterung — zuerst ausschließlich T2 (hypothetische Conflict-Recalculation); T1/T3/T4/T5 reservierte Kandidaten; Phase 7.5 bleibt Abschnitt innerhalb Phase 7, keine neue Top-Level-Phase; jeder spätere Unterabschnitt benötigt eigene Spezifikation und Freigabe (D43, 16.2).
- ~~**O-7.5-2 (entschieden 1.25):** Rekalculation-Umfang~~ — **entschieden:** nur Conflict Detection; Dependency-/Impact-Recalculation ausgeschlossen solange `TRANSITION_ITEM`-only (`TRANSITION_ITEM` verändert keine Relationship-Daten; Conflict-Regeln werten `status` aus) (D43).
- ~~**O-7.5-3 (entschieden 1.25):** Rekalculation-Zeitpunkt~~ — **entschieden:** genau einmal auf dem finalen hypothetischen Zustand nach Abschluss der Simulation; keine Per-Change-Rekalculation, keine Zwischenreports (D43).
- ~~**O-7.5-4 (entschieden 1.25):** Analyse-Wiederverwendung~~ — **entschieden:** direkte Wiederverwendung von `prepare_rules`/`validate_conflict_snapshot`/`run_conflict_analysis` aus `conflicts.py`; **keine** `core.py`-Extraktion, keine neue Analyseimplementierung, keine neue Core-API; `rsm/analysis.py` bleibt mögliche spätere Entscheidung nur falls Dep/Impact-Recalc nötig wird (D43).
- ~~**O-7.5-5 (entschieden 1.25):** `conflict_rules`-Eingabesemantik~~ — **entschieden:** Identitätsprüfung auf `None`, keine Truthiness; `None` = deaktiviert, `()` = aktiviert/leer/Marker-only, `(…)` = Regeln + Marker; `prepare_rules` vor Simulationsbeginn; Marker-Findings auch bei leerer Regelmenge; null-Findings-Erfolg durch Feldpräsenz unterscheidbar (D44, 11.8).
- ~~**O-7.5-6 (entschieden 1.25):** Provenienzmodell~~ — **entschieden:** unveränderlicher `ConflictReport`-Vertrag; Wrapper-Record mit `analysis_kind`/`conflict_report`/`hypothetical`/`analysis_id`-Pflichtinhalt; Provenienz = realer Ausgangs-Snapshot; keine erfundene hypothetische Sequenz; Wrapper auch bei null Findings present (D44; konkrete Namen/Felder → T2-Draft).
- ~~**O-7.5-7 (entschieden 1.25):** Hash-/ID-Vertrag~~ — **entschieden:** getrennte Identitäten, keine Zirkelabhängigkeit; `analysis_id`-Domain `rsm.phase7.hypothetical_analysis.v1`; `simulation_id` v1 unverändert bei `None`, v2 (`rsm.phase7.simulation_id.v2`) mit `hypothetical_analysis_id` bei Rekalc; Regelidentität = sortierte `(rule_id, rule_version)`-Paare mit Master-Festlegung unveränderlicher Regeldefinition pro Paar; `results_fingerprint`-Kanonisierung → T2-Draft (D45).
- ~~**O-7.5-8 (entschieden 1.25):** Limitations~~ — **entschieden:** `"downstream analyses not recomputed"` nur bei deaktivierter Rekalculation; entfällt bei Erfolg unabhängig von Findings-Anzahl; positives Literal optional im T2-Draft (D44).
- ~~**O-7.5-9 (entschieden 1.25):** Reservierte Kandidaten~~ — **entschieden:** T1 (durchgängige Neubewertung von Proposal-/Fingerprint-/Simulations-/Approval-/Execution-Vertrag), T3 (Erkennung ≠ Auflösung), T4 (kein konkreter Bedarf), T5 (eigener typisierter Condition-Vertrag) bleiben dokumentiert zurückgestellt (16.2).

## 20. Untersuchungsnachweis

Untersucht wurden: `AGENTS.md`; `docs/rsm-phase-0-final.md`; `docs/rsm-phase-2-draft.md`; `docs/rsm-phase-3-draft.md`; `docs/rsm-phase-4-draft.md`; `docs/rsm-phase-5-draft.md`; `docs/rsm-phase-6-draft.md`; `docs/rsm-phase-6-implementation-report.md`; `rsm/transitions.py` (`TRANSITIONS`, `validate_transition`, `FINAL_REQUIRING_SUPPORT`); `rsm/core.py` (`_validate_transition`, `_validate_refs`, `propose_transition`, `apply_transition`, `get_snapshot`, `reconstruct_*`, `analyze_*`, `_snapshot`, `_read_transaction`); `rsm/models.py` (**vollständig**, inkl. `AnalysisResult`-, `ConflictReport`-, `Snapshot`-, `Context*`-Felder — Revision 1.1); `rsm/errors.py`; `rsm/storage.py`; `rsm/traversal.py`/`rsm/conflicts.py` (Phase-5/6-Muster, Kanonisierungs-Feldlisten inkl. `version` in Items); `tests/test_phase5.py`/`test_phase6.py` (Testmuster).

**Gegen Quellcode verifiziert (1.1):** `AnalysisResult`-Felder (kein `task_id`/`snapshot_sequence`), `ConflictReport`-Felder (`task_id`, `snapshot_source`, `snapshot_sequence`, `findings`), Phase-6-Item-Whitelist enthält `version` → Predicate-Sicht-Ausschluss erforderlich.

**Gegen Quellcode verifiziert (1.2, lesend):** `rsm/models.py` — `AnalysisResult` ist `NamedTuple` mit `analysis_id: Literal["dependencies","impact"]`, `start_item_id`, `results: tuple[DependencyResult | ImpactResult, ...]`, `complete: bool`; `DependencyResult`/`ImpactResult` tragen `distance`, `path_item_ids`, `path_relationship_ids` — **kein** `relation_type`-Feld, **kein** `max_depth`/`max_nodes`-Record, **kein** `task_id`/`snapshot_sequence`; `ConflictFinding` trägt `conflict_kind`, `detection_basis`, `item_ids`, `relationship_ids`, `evidence_ids`, `context_evidence_ids`, `rule_id`, `rule_version`, `explanation`; `HistoricalContextObject` trägt `as_of_sequence` **und** `current_watermark` (Wasserstand-Gleichheit möglich). `rsm/traversal.py` — BFS liefert `distance` = Pfadkanten-Anzahl (≥ 1, Startitem nie im Ergebnis), `complete`-Semantik (Ausschluss durch `max_nodes` oder Grenzprüfung), kanonische Pfadauswahl innerhalb der Stufe, Ergebnis-Sortierung `(distance, item_id/affected_item_id, path_item_ids, path_relationship_ids)`. `rsm/core.py` — `_json` = `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)`, `_request_hash` = SHA-256 über UTF-8; `_analysis_adjacency`/`_analysis_results` bilden `analysis_id ∈ {"dependencies","impact"}`; `_graph_analysis`/`analyze_historical_context` liefern `AnalysisResult` ohne Provenienzfelder; `get_snapshot`/`reconstruct_historical_context`/`_snapshot`-Signaturen und `last_event_seq`-Watermark-Semantik; `_validate_transition`/`_validate_refs`-Verträge. `rsm/conflicts.py` — kanonische Item-/Relationship-/Link-/Evidence-Feldlisten, `prepare_rules`-Registrierungsmuster, `run_conflict_analysis`-Sortierung. `docs/rsm-phase-5-draft.md` — `max_depth`/`max_nodes`-Semantik, `complete`-Definition inkl. Beispielen, vier Felder der direkten Impact-Operation. `tests/test_phase5.py` — `AnalysisResult`-Nutzung in Tests (`analysis_id`, `distance`, `complete`).

**Gegen Quellcode verifiziert (1.3, lesend):** `rsm/core.py::apply_transition` (Zeilen 593–618) — die gesamte Operation läuft in `store.transaction()` (`BEGIN IMMEDIATE`, `storage.py::transaction`); darin: Idempotenz-Lookup, Item-Reload, `version == expected_version`-Prüfung (`VersionConflict`), `_validate_transition` + `_validate_refs`, `UPDATE ... WHERE version = expected_version` mit Rowcount-Guard, Event-Insert, Idempotenz-Record — atomar in einer Transaktion. **Es gibt keine Task-Watermark-Prüfung als Mutationsvorbedingung**; `_advance_task` inkrementiert `last_event_seq` als *Folge* der Mutation, nicht als deren Vorbedingung. `rsm/storage.py` — `BEGIN IMMEDIATE`, `synchronous=FULL`, `busy_timeout=5000`, WAL für File-DBs; `SQLiteStore.transaction`/`_read_transaction`-Semantik. Konsequenz: Die einzige atomar garantierte Frische ist Item-Ebene (`expected_version`); eine Task-weite Freshness-Garantie existiert in Phase 1–6 nicht → in 12.4 als O7 dokumentiert, nicht erfunden.

**Nicht verifizierbar (ehrlich markiert):** Ob Phase 6 einen `report_id`-/Hash-Mechanismus für `ConflictReport` definiert — `ConflictReport` ist ein `NamedTuple` **ohne** ID-Feld (`rsm/models.py`), und `docs/rsm-phase-6-draft.md` enthält keine Report-Hash-Spezifikation; der kanonische JSON-Mechanismus wurde daher aus `core.py::_json`/`_request_hash` (Idempotenz-Request-Hash) abgeleitet und als Phase-7-Vertragsreferenz verwendet. Eine etwaige Phase-6-interne Serialisierung für andere Zwecke wurde nicht gefunden und nicht angenommen.

**Gegen Quellcode/Dokumente verifiziert (1.21, lesend):** `docs/rsm-phase-7.3-draft.md` Rev 1.1 (vollständiger Vertragsentwurf nach Entscheidungsreview, O-7.3-1 bis O-7.3-6 entschieden), `docs/rsm-phase-7.2-draft.md` Rev 1.7 — `ActionProposal` trägt bewusst **keine** `reason`/`evidence_refs`-Werte (D22/D25: Anforderungen ≠ Werte), daher Facade-Statt-Direkt-Signatur; `rsm/core.py::_validate_transition` — reason-Pflicht wird vor der FINAL-Regel geprüft (`not refs and not reason.strip()`), die FINAL-Regel ist im Core faktisch redundant; `rsm/transitions.py::FINAL_REQUIRING_SUPPORT` ist Importquelle, nicht zu kopieren; `rsm/errors.py`/`rsm/models.py` — `PolicyEvaluationError`-Muster und `ActionProposal`-Feldliste gegen §11.7 abgeglichen.

**Gegen Quellcode verifiziert (1.25, lesend):** `rsm/conflicts.py` — `prepare_rules(rules)` materialisiert/validiert vollständig und sortiert deterministisch nach `(rule_id, rule_version)` (`ValidationError` bei Vertragsverletzungen); `validate_conflict_snapshot`/`run_conflict_analysis(canonical, rules, source, seq)` sind storage-freie Modul-Funktionen auf `_CanonicalSnapshot`; `_ITEM_RULE_FIELDS` enthält `"status"` → Item-Statusänderungen können Regel-Findings beeinflussen; `_marker_findings` ist regelunabhängig → Marker-Findings auch bei leerer Regelmenge; `run_conflict_analysis` selbst ruft `validate_conflict_snapshot` nicht intern auf — Aufrufer-Pflicht (Präzedenz `core.py::analyze_conflicts`/`analyze_historical_conflicts`). `rsm/simulation.py::_run_simulation` — hypothetischer Zustand existiert als Dict-Kopien (`hyp_task`/`hyp_items`/`hyp_relationships`/`hyp_item_evidence`/`hyp_evidence`), `post_evaluation` läuft bereits auf diesem Zustand; `simulation_id` hasht `{domain, task_id, snapshot_source, snapshot_sequence, simulation_checks_version, results, post_evaluation_report_id, limitations}` (D42). `rsm/policy.py` importiert `conflicts.py` bereits produktiv → keine neue Modul-Kopplung. `rsm/core.py` bleibt unberührt — keine Extraktion für T2 erforderlich.

## 21. Konsistenzprüfung gegen Phase 0–6 und Änderungsnachweis 1.0→1.1

### 21.1 Konsistenz gegen Phase 0–6

- **Phase 1:** `apply_transition` bleibt einzige Item-Transition-Autorität; `expected_version`, `evidence_refs`, `reason`, `idempotency_key` unverändert der Ausführungsvertrag.
- **Phase 2:** Relationship-Operationen sind Core-Fassaden; 7.2 schlägt keine Relationship-Operationen vor (reserviert).
- **Phase 3/4:** `ContextObject`/`HistoricalContextObject` gültige Evaluationsquellen; historische `version`-Aussagekraft entspricht Replay-Semantik (6.3).
- **Phase 5:** `AnalysisResult` wird über `AnalysisBinding` konsumiert; fehlende Provenienzfelder ehrlich dokumentiert (8.2, O6).
- **Phase 6:** `ConflictReport` wird mit Provenienzprüfung konsumiert; `conflict_finding_exists` nutzt report-Ebene; keine Wiederholung der Konflikterkennung.
- **Übergreifend:** Determinismus-, Isolations-, Fehlerklassifikations-, Read-only-Muster aus Phase 5/6 übernommen; keine impliziten Prioritäten/Kaskaden/Auflösungen; keine Wahrheitseinschätzung.

### 21.2 Änderungsnachweis Revision 1.0 → 1.1

| Punkt | Änderung |
|---|---|
| 1 Phasengrenze 7.1/7.2 | `action_template` aus `PolicyRule` (7.1) entfernt; `ActionTemplate`/`ActionProposal`/Mapping/IDs vollständig nach 7.2 (Abschnitt 10) verschoben; 7.1-Report ohne `proposals`-Feld; Teilphasentabelle korrigiert |
| 2 Subject-Semantik | Neuer Abschnitt 5: Task-einmal, konkrete IDs, keine Variablenbindung, kein Entity-Vergleich, keine Aggregation, Existenz→`NOT_EVALUABLE`; Kollisionsprüfung 5.2 |
| 3 View-Trennung | Neuer Abschnitt 6: Predicate-Sicht (explizite Whitelist ohne `version`/Audit-Felder) vs. interne technische Sicht (gleicher Snapshot, nur für 7.2/Approval); `expected_version` nur aus technischer Sicht |
| 4 Simulationsaussagen | 11.2: vier Prüfebenen (Matrix / simulierte Vorbedingungen / nicht prüfbare Core-Voraussetzungen / finale Core-Validierung); explizite Aussagegrenze, `NOT_VERIFIED`-Pflicht |
| 5 Outcome/ActionTemplate | `target_status` aus `ActionTemplate` entfernt; Outcome→(operation,target_status) als einzige Autorität (10.3) |
| 6 Vierwertige Logik | 7.3: vollständige Wahrheitstabelle mit Vorrangregel C>N>E>S; leere Conditions → `ValidationError`; `CONFLICTING` als reservierter defensiver Zustand markiert |
| 7 Provenienz/Validierung | 8: verifizierte Felder (`AnalysisResult` ohne `task_id`/`snapshot_sequence` — `AnalysisBinding` als caller-deklarierte Lösung, Einschränkung dokumentiert); `ConflictReport`-Provenienzprüfung; JSON-Invarianten/kanonische Serialisierung referenziert ohne erfundene Felder |
| 8 Report-ID | 9.3: `report_id` = SHA-256 über kanonische Serialisierung des gesamten Report-Inhalts ohne `report_id`; Analyse-Inputs explizit einbezogen |
| 9 Approval-Bindung | 12.2: `proposal_fingerprint` (kanonischer Inhalts-Hash) als verbindliche Bindung; Verifikationspflicht inkl. Neu-Berechnung |
| 10 Mutabilität | 15: Strukturvalidierung + JSON-Invarianten + defensive Normalisierung/Deepcopy + Read-only während Evaluation; Phase-6-Mechanismen konzeptionell referenziert |
| 11 Abschluss | Revision 1.1, Querverweise aktualisiert, Teilphasen 7.1–7.5 konsistent, Abnahmekriterien um 13–16 erweitert, Änderungsnachweis hier dokumentiert |

**Bewusst unverändert (1.0→1.1):** Architekturmodell (Core/Analysis/Policy/Caller/Core-Execution), Fehlerklassen-Grundstruktur, Task-einmal-Evaluationsprinzip als Default, Outcome-Vokabular, `POLICY_PREDICATES_VERSION`-Konzept, read-only-Simulation, Core-alleinige-Ausführungsautorität, keine DSL.

### 21.3 Änderungsnachweis Revision 1.1 → 1.2

| Punkt (Audit) | Änderung |
|---|---|
| 1 Historische Evaluation vs. Ausführbarkeit | Neuer 6.3-Absatz + neuer Abschnitt 10.5: `proposal_basis ∈ {CURRENT_SNAPSHOT, HISTORICAL_CONTEXT}` als verbindliche Marke; nur Live-`Snapshot`-Pfad ausführbar; `snapshot_sequence`-Gleichheit genügt nicht (Provenienz entscheidend); `execute_approved` (in 1.3 umbenannt zu `validate_approved_proposal`) lehnt Historie ab (12.2 Zeile 9); keine Auto-Aktualisierung; `ContextObject`-Pfad ebenfalls `HISTORICAL_CONTEXT` |
| 2 Approval-Bindung | 12.2 als vollständige 13-Zeilen-Prüftabelle (proposal_id, fingerprint, task_id, snapshot_sequence, approval_id, approved_by, approved_at, scope + proposal_basis + Watermark-Frische + expected_version + technische Re-Validierung + Idempotenz); `approval_id`-Entscheidung: `approved_at` **nicht** Teil der ID (12.1, D14); Sicherheitsgrenze SHA-256/caller-deklarierte Identität explizit dokumentiert |
| 3 AnalysisResult-Vertrag | 8.4 neu: Prädikat-Semantik vollständig gegen verifizierte Phase-5-Strukturen (`distance`, `path_relationship_ids`→`relationship_type` via Predicate-Sicht, `complete`-Behandlung, `analysis_id`-Art-Match, `max_depth=0`-Semantik); Binding-Validierung um `results`-Struktur und `path_relationship_ids`-Auflösung erweitert (8.2) |
| 4 Task-fremde Referenzen | 5.1: verbindliche 3-Werte-Tabelle (nicht vorhanden → `NOT_EVALUABLE`; Task-fremd → `NOT_EVALUABLE`; vorhanden+kein Match → `NOT_SATISFIED`; vorhanden+Match → `SATISFIED`); kein Nachladen fremder Tasks; Negativtests ergänzt (17) |
| 5 ActionTemplate-Validierung | 10.1/13.2: Trennung Registrierung (nur Struktur: `type(item_id) is str`, nicht-leer, Operation, Template-JSON) vs. nach Snapshot-Laden (Existenz, Task-Zugehörigkeit, technische Sicht → `ValidationError` vor Proposal-Erzeugung); Widerspruch in 7.1/13.2 beseitigt |
| 6 Report-ID | 9.3: explizites kanonisches Eingabe-Dokument (`decision_report` ohne `report_id`, `conflict_report` inkl. Inhalt, `analysis_bindings` inkl. Resultat-Inhalte, `predicate_catalog_version`); Ausschlüsse (Objektidentitäten, Adressen, Einfügereihenfolge, nicht entscheidungsrelevante Zeitstempel); Serialisierungsmechanismus gegen `core.py::_json`/`_request_hash` verifiziert |
| 7 Multi-Policy-Ambiguität | 7.4 neu strukturiert: Regel-Ebene / Policy-Ebene / Outcome-Auflösung getrennt; alle `ACTIVE`-Policies gemeinsam; gleiche Outcomes aggregiert mit Provenienz, verschiedene → `AMBIGUOUS_RULE_SET`; `priority` löst nichts; RETIRED ausgenommen; O5 geschlossen (D16) |
| 8 NO_MATCHING_RULE | `PolicyOutcomeRecord`-Eintrag im Report (9) mit `policy_outcome`-Wert; nur Policy-Level, nie Regel-Ergebnis; leere `satisfied_rule_ids`; kein Default-Outcome/Proposal |
| 9 Kleinere Präzisierungen | `priority`: `type is int` (bool ausgeschlossen) + Negativtest; `aggregate_condition_states` als separat testbare pure Funktion (7.3); `ConflictFinding`-Felder gegen `models.py` verifiziert (8.1); `PolicyRule.action_template`-Kompatibilitätsvertrag für 7.2 (10.1); `NOT_VERIFIED` als `NotVerifiedRecord` strukturiert (11.3); `VersionConflict`/`StaleApprovalError`/`ValidationError`-Mapping in 12.2/13.1 eindeutig; O3 geschlossen (D15) |

**Bewusst unverändert (1.1→1.2):** Architekturmodell, Fehlerklassen-Grundstruktur (nur additive `StaleApprovalError`-/`NotVerifiedRecord`-Konzepte), Task-einmal-Evaluationsprinzip, Outcome-Vokabular, `POLICY_PREDICATES_VERSION`-Konzept, vierwertige Logik-Grundsemantik, read-only-Simulation, Core-alleinige-Ausführungsautorität, keine DSL, `AnalysisBinding`-Caller-Deklaration mit dokumentierter Provenienzgrenze.

**Verbliebene offene Fragen:** O1, O2, O4, O6 (Abschnitt 19); O3 und O5 wurden in 1.2 entschieden.

### 21.4 Änderungsnachweis Revision 1.2 → 1.3

| Audit-Befund | Änderung |
|---|---|
| 1 Approval-Frische/TOCTOU | Neuer Abschnitt **12.4** „Freshness-Grenze und TOCTOU": vier zeitlich getrennte Ebenen (Validierungs-Frische, Item-Versionsprüfung, technische Voraussetzungsprüfung, atomare Core-Revalidierung+Mutation); verifizierte Core-Eigenschaft (`apply_transition` in `BEGIN IMMEDIATE`, `expected_version`-Guard, **keine** Task-Watermark-Vorbedingung); verbleibende Race-Condition explizit dokumentiert (Ziel-Item → `VersionConflict`; andere Task-Entitäten → nicht erkannt); „Approval frisch" ≠ „Core akzeptiert"; task-weite Freshness als **O7** offen |
| 2 `execute_approved`-Semantik | Umbenennung in **`validate_approved_proposal`**: reine Validierungs-/Handoff-Funktion; explizite Erlaubnis-/Verbotsliste (kein `apply_transition`, keine Schreiboperation, keine Events, keine Transaktion, keine Mutation); Rückgabe = validiertes `ActionProposal` als Handoff; Ausführung ausschließlich Aufrufer via Core-Fassade; alle Querverweise (Diagramm, 10.5, 12.2/12.3, 13.1, 16.2, 17, 18, 19) aktualisiert |
| 3 Binding: Inkonsistenz vs. Nicht-Auswertbarkeit | 8.4: explizite Drei-Fälle-Tabelle — **A** strukturell inkonsistent → `ValidationError`; **B** gültig, aber falscher `analysis_id` für das Prädikat → `NOT_EVALUABLE`; **C** fehlende/ungebundene Analyse → `NOT_EVALUABLE`; 13.1 mit „Fall A" annotiert; Testmatrix-Zeilen in drei eindeutige Fälle aufgeteilt |
| 4 Simulations-Fortschreibung | 11.3: deterministische Fortschreibungsregel mit Ergebnis-Tabelle — nur `MATRIX_VALID`+`PRECONDITIONS_MET` schreibt fort (`state_advanced=true`, Status+Version+1); `MATRIX_INVALID`/`PRECONDITION_VIOLATION`/`NOT_VERIFIABLE` → kein Update; `NOT_VERIFIED` blockiert nicht; Folgeänderungen gegen letzten gültigen Zustand; `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE` in 7.3 nicht emittiert (für 7.5 reserviert); `state_advanced`-Flag + `SimulatedChange`-Eingabevalidierung (`item_id`-Existenz → `ValidationError`) |

**Bewusst unverändert (1.2→1.3):** Task-weite Evaluation genau einmal, keine implizite Entity-Iteration, vierwertige Condition-Logik, `priority` ohne Auflösungswirkung, historische Proposals nicht ausführbar (`proposal_basis`), `proposal_fingerprint`-Inhaltsbindung, SHA-256 ≠ Authentifizierung, Predicate-/technische Sicht getrennt, Core als alleinige Persistenz-/Ausführungsautorität, alle Phase-0–6-Verträge, keine neuen Architekturkomponenten.

**Verbliebene offene Fragen:** O1, O2, O4, O6 sowie neu **O7** (Task-weite Freshness als Core-Erweiterung, 12.4); O3 und O5 bleiben entschieden.

### 21.5 Änderungsnachweis Revision 1.3 → 1.4

| Audit-Befund | Änderung |
|---|---|
| 1 `NotVerifiedRecord`-Katalog | 11.3: `SIMULATION_CHECKS_VERSION = 1` + geschlossener `SIMULATION_CHECKS_KATALOG` mit genau drei `check`-Werten (`version_freshness`, `idempotency_collision`, `concurrent_transaction` — alle je simulierter Änderung); je Wert Bedeutung, nicht durchführbare Prüfung, Erzeugungsbedingung; `check` außerhalb Katalog → `IntegrityViolation`; `detail` ersetzt `check` nie |
| 2 Approval-Semantik | 12.2: neuer Abschnitt „Genehmigter Inhalt einer Approval" — Approval autorisiert ausschließlich die abstrakte Transition (Task, Item, Zielstatus, `expected_version`, `supporting_rules`-Provenienz, Aktionsparameter, Proposal-Einschränkungen); `reason`/`evidence_refs` sind nicht genehmigte Inhalte, Aufrufer ergänzt sie, Core prüft sie atomar; Inhaltsänderung → neues Proposal + neue Approval |
| 3 Proposal-Erzeugung bei mehreren Regeln | 10.1: `ActionProposal.supporting_rules: tuple[SupportingRule, ...]` ersetzt Einzel-Policy-/Rule-Felder; neuer 10.6: Outcome-Aggregation ≠ Proposal-Erzeugung; ein Proposal = eine Aktionsparameter-Menge; identische Parameter → geteiltes Proposal mit vollständiger Provenienz; unterschiedliche Parameter → eigenständige Proposals; `AMBIGUOUS_RULE_SET` geht vor; `priority` ohne Auswahlwirkung; `proposal_id`/Fingerprint über `supporting_rules`-Menge |
| 4 `idempotency_key` in Approval-Prüfung | 12.2: Tabellenzeile entfernt; `validate_approved_proposal` kennt keinen `idempotency_key`; `IdempotencyConflict`/`ValidationError` entstehen nur im Core-Ausführungspfad; Reihenfolge- und Multi-Vorschlag-Bullets korrigiert |
| 5 Simulations-Berichtsverträge | 11.3: `matrix_result`/`precondition_result`/`not_verified` als disjunkte Datentypen und Report-Felder; `NOT_VERIFIABLE` nur `precondition_result`-Wert, `NOT_VERIFIED` nur `NotVerifiedRecord`-Inhalt — technisch nicht vermischbar; `state_advanced` folgt nur `matrix_result`+`precondition_result`; Fortschreibungsregel unverändert |

**Bewusst unverändert (1.3→1.4):** Task-weite Evaluation, vierwertige Logic, `proposal_basis`/Historien-Ausschluss, `proposal_fingerprint`-Bindung, SHA-256-Sicherheitsgrenze, TOCTOU-Grenze (12.4), reine Handoff-Semantik von `validate_approved_proposal`, Core-alleinige Ausführungsautorität, alle Phase-0–6-Verträge, Teilphasengrenzen 7.1–7.5.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte eingeführt.

### 21.6 Änderungsnachweis Revision 1.4 → 1.5

| Audit-Befund | Änderung |
|---|---|
| 1 Approval: abstrakte Autorisierung vs. konkrete Ausführung | 12.2: Prüftabelle-Zeile 12 auf `validate_transition` (Matrix) begrenzt; neue Bindungsregeln „Anforderungen ≠ Werte" und „konkrete Reason-/Evidence-Validierung ist ausschließlich Core-Aufgabe" — `validate_approved_proposal` prüft nur deklarierte Anforderungen (`requires_reason`/`requires_evidence`), nicht konkrete Werte; `MissingEvidenceOrReason`/`EvidenceNotFound`/`CrossTaskReferenceError` ausdrücklich dem Core-Ausführungspfad zugeordnet. 12.4 Ebene 3 und 12.4 Ebene-4-Beschreibung, 13.1 (neue Fehlerzeile), 17 (zwei neue Testzeilen), 18 (Kriterium 31), D25 angepasst |
| 2 Proposal-ID/Fingerprint-Divergenz | 10.4 neu: `proposal_fingerprint` = SHA-256 über vollständigen kanonischen Inhalt ohne `proposal_id`/`proposal_fingerprint`/`approval_status`; `proposal_id` = SHA-256 über `{"domain": "rsm.phase7.proposal_id.v1", "proposal_fingerprint"}` — beide aus derselben Inhaltsidentität; `approval_status` bleibt ausgenommen; 10.6 Punkt 6, 17 (zwei Zeilen), 18 (Kriterium 32), D26 angepasst |
| 3 Redaktionelle Korrektur | „Datumsfeld" → „Datenfeld" überall (10.6 Punkt 5 und alle übrigen Vorkommen); Typregel `int \| None`, bool ausgeschlossen, unverändert |

**Bewusst unverändert (1.4→1.5):** Approval autorisiert weiterhin ausschließlich die abstrakte Transition; `proposal_basis`/Historien-Ausschluss; TOCTOU-Grenze (12.4); `idempotency_key` außerhalb der Approval-Prüfung; `supporting_rules`-Provenienz und 10.6-Gruppierungssemantik; Simulations-Katalog und Fortschreibungsregel; alle Phase-0–6-Verträge; Teilphasengrenzen 7.1–7.5.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte eingeführt.

### 21.7 Änderungsnachweis Revision 1.5 → 1.6

| Audit-Befund | Änderung |
|---|---|
| Snapshot-Konsistenz bei `validate_approved_proposal` | 12.4: neue verbindliche Regel „Konsistenter Validierungs-Snapshot" — `task["last_event_seq"]`, `item.version`, Item-Status und alle weiteren technischen Validierungsdaten aus **einer** konsistenten Read-Transaktion; Freshness-/Versions-/Matrixprüfung auf demselben Snapshot; keine separaten Read-Snapshots zwischen den Prüfungen; Read-Transaktion endet vor Handoff-Rückgabe und führt keine Schreiboperationen aus; TOCTOU-Grenze unverändert, keine Task-weite Freshness-Behauptung (O7 offen). 12.2: Ein-Snapshot-Regel als Querverweis für Prüftabelle-Zeilen 10–12. 17: Testfall „konkurrierende Mutation während `validate_approved_proposal`" — beweist Snapshot-Konsistenz, nicht Freshness bis Ausführung. 18: Kriterium 33. D27 |

**Bewusst unverändert (1.5→1.6):** Approval-Datenmodell und `approval_id`, `proposal_fingerprint`/`proposal_id`-Berechnung, Fehlerklassen und -prioritäten, abstrakte Approval-Semantik, Reason-/Evidence-Verantwortung des Core-Ausführungspfads, `idempotency_key`-Vertrag, alle Phase-1–6-Verträge, übrige Teilphasen 7.1–7.5, TOCTOU-Grenze (12.4), O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte eingeführt.

### 21.8 Änderungsnachweis Revision 1.6 → 1.7

| Audit-Befund | Änderung |
|---|---|
| 1 Proposal-Gruppierung: Aggregation der übrigen Felder | 10.6 Punkt 7 (neu): `snapshot_source`/`snapshot_sequence`/`proposal_basis` = evaluations-level Konstanten (identisch über alle unterstützenden Regeln); `preconditions`/`limitations` = sortiert-deduplizierte Vereinigung; `explanation` = Verkettung in kanonischer `supporting_rules`-Reihenfolge, Duplikate entfernt; alle Felder im `proposal_fingerprint`/`proposal_id`; reihenfolgeunabhängig, keine implizite Gewinnerregel; nicht-aggregierbarer Fall als Vertragsverstoß definiert; 7.5-Vorbehalt für maschinelle Vorbedingungen notiert. Aktionsgruppierung (Punkte 1–6), Outcome-Ambiguität und `priority` unverändert |
| 2 Konsistenter Validierungs-Snapshot: architektonische Schnittstelle | 12.4: neuer Absatz „Validierungskontext — architektonische Schnittstelle" — Beschaffung ausschließlich über bestehende Core-Read-Fassade `get_snapshot` (verifiziert `core.py:636`/`storage.py::_read_transaction`: eine Read-Tx `BEGIN`…`COMMIT`, endet vor Rückgabe, keine Schreiboperationen); Engine leitet read-only Validierungskontext ab; Fehlersemantik (`TaskNotFound`/`IntegrityViolation`/`StorageError`) unverändert; **keine neue Core-API** — dedizierte Fassade für 7.2-Umfang als nicht erforderlich dokumentiert; TOCTOU-Grenze und O7 unverändert. 12.2: Beschaffungs-Verweis ergänzt |
| 3.1 Sequenzvalidierung | 11.3: Sequenzmenge muss exakt `{1,…,n}` sein; doppelte/fehlende/außerhalb liegende Sequenzen → `ValidationError`; keine implizite Sortierung als Ersatz; Ausführungsreihenfolge aufsteigend |
| 3.2 `concurrent_transaction` | 11.3 Katalog: Eintrag beschreibt eine nicht verifizierbare Ausführungsbedingung und behauptet ausdrücklich **nicht** die Existenz einer konkurrierenden Transaktion oder eines eintretenden Konflikts; obligatorisch, blockiert Fortschreibung nicht |

**Unverändert (1.6→1.7):** Proposal-Fingerprint/ID auf gemeinsamer Inhaltsidentität; `HISTORICAL_CONTEXT`-Ausschluss; `priority` ohne Auflösungswirkung; Approval↔Fingerprint-Bindung; SHA-256-Sicherheitsgrenze; Reason-/Evidence-Verantwortung des Core; keine Mutation durch die Engine; Core als alleinige Ausführungsautorität; `NOT_VERIFIABLE`/`NOT_VERIFIED`-Trennung; vier Simulationsprüfebenen; TOCTOU-Grenze; O7; alle Phase-1–6-Verträge.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte eingeführt.

### 21.9 Änderungsnachweis Revision 1.7 → 1.8

| Audit-Befund | Änderung |
|---|---|
| 1 Transaktionssemantik `validate_approved_proposal` | 12.2/12.3: „rein" explizit definiert als Fehlen von Mutationen und Ausführungsoperationen — **nicht** als Fehlen einer Read-Transaktion; die interne Read-Transaktion der Core-Read-Fassade `get_snapshot` ist ausdrücklich zulässig und endet vor der Handoff-Rückgabe; „keine Core-Operation" präzisiert zu „keine schreibende Core-Operation" (12.2 Bullet, 13-Abnahmekriterium 29, §17-Testfall). Kein Widerspruch mehr zwischen „keine Transaktion" und `get_snapshot`-Read-Tx |
| 2 §14.3 Snapshot-Reproduzierbarkeit | neu: `snapshot_source`/`snapshot_sequence` sind Provenienzangaben und ersetzen nicht den vollständigen Snapshot-Inhalt; Re-Evaluation benötigt ursprünglichen Snapshot oder inhaltlich identische Rekonstruktion; `report_id` identifiziert kanonischen Report-Inhalt + §9.3-Eingaben; kein pauschales Hashen des Snapshot-Blobs erforderlich — keine neue Hash-Architektur, §9.3 unverändert |
| 3 `max_depth=0`-Testfall | geprüft gegen Phase-5-Vertrag (`docs/rsm-phase-5-draft.md` §6/§9, `traversal.py`): `distance ≥ 1` ist Phase-5-Invariante (Startitem nie ausgegeben); Prädikat-Parameter `max_depth=0` ist gültig (`type is int`, `≥ 0`) und kann nie `SATISFIED` werden → `NOT_SATISFIED` bei `complete=True` folgt direkt. Testfall bleibt bestehen; §8.4 um Phase-5-Begründung und Hinweis auf Parameternamen-Kollision (Prädikat-Schwelle ≠ Analyse-API-Parameter) ergänzt; §17-Zeile annotiert |

**Unverändert (1.7→1.8):** alle Phase-7-Verträge aus 1.7 (Ein-Snapshot-Regel, Validierungskontext via `get_snapshot`, Sequenzvalidierung, `concurrent_transaction`-Semantik, Proposal-Feld-Aggregation), Policy-/Predicate-/Outcome-/Proposal-/Approval-Modelle, Teilphasengrenzen, Phase-1–6-Verträge.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.10 Änderungsnachweis Revision 1.8 → 1.9

| Audit-Befund | Änderung |
|---|---|
| 1 Kriterium 34 Überbehauptung | 18/34: „keine Information geht verloren" ersetzt durch präzise Garantien — deterministische, reihenfolgeunabhängige Aggregation; sortiert-deduplizierte Vereinigung von `preconditions`/`limitations`; kanonische `explanation`-Verkettung; vollständige `supporting_rules`-Provenienz; alle Felder im Fingerprint. Verlorene Text-zu-Regel-Zuordnung ausdrücklich zulässig; individuelle Zuordnung = spätere Designentscheidung. 10.6 Punkt 7 entsprechend präzisiert |
| 2 Policy-Isolationstest | §17: drei gezielte Mutationsfälle ergänzt — verschachtelter `params`-Wert, ursprüngliche `conditions`-Liste, `rules`-Sammlung/enthaltene Objekte; Invariante: interne registrierte Policy und Evaluation unbeeinflusst |
| 3 D18-Wortlaut | 19/D18: „kein Transaktionsverhalten" ersetzt durch präzise Vertragsform — keine eigene Transaktion, kein direkter SQLite-/Storage-Zugriff, keine Schreibtransaktion/Mutation, kein `apply_transition` oder andere schreibende Core-Operation; Read-Tx via `get_snapshot` zulässig; Handoff-Rückgabe unverändert |
| 4 Kriterium 18 | 18: „vor jeder Core-Operation" präzisiert zu „vor Übergabe an den Core-Ausführungspfad bzw. vor jeder schreibenden Core-Operation"; lesende `get_snapshot`-Operation ausdrücklich zulässig |
| 5 Snapshot-Immutabilität | 6.2: neue verbindliche Regel — Unterscheidung äußere (`frozen`-Container) vs. tiefe Unveränderlichkeit; tiefe Unveränderlichkeit ist **vor Implementierung gegen Phase-1–6-Code zu prüfen**, nicht als belegt behauptet; bei Fehlen: defensive, isolierte, kanonisch normalisierte Kopie als alleinige Evaluations-/Validierungsgrundlage; 12.4 Punkte 2–3: „unveränderlich"-Behauptungen korrigiert; §17: Mutations-Test für Snapshot-Daten ergänzt; 18: Kriterium 36 |

**Unverändert (1.8→1.9):** alle übrigen Phase-7-Verträge, Policy-/Predicate-/Outcome-/Proposal-/Approval-Modelle, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte. Hinweis: ob `Snapshot`/Kontext-Objekte tief unveränderlich sind, ist eine **Implementierungsvoraussetzung** (Abschnitt 6.2), kein offener Designpunkt.

### 21.11 Änderungsnachweis Revision 1.9 → 1.10

| Audit-Befund | Änderung |
|---|---|
| 1 `preconditions`-Semantik | 10.2: „maschinenlesbare Bedingungen" ersetzt durch verbindlichen Vertrag — `preconditions` sind beschreibende, nicht ausführbare Zeichenketten; keine Interpretation/Ausführung; maschinell auswertbare Vorbedingungen nur mit eigenem später definiertem Daten- und Aggregationsvertrag; widerspricht nicht mehr 10.6.7 |
| 2 Sequenz-Typprüfung | 11.3: vor der Sequenzmengenprüfung muss `type(change.sequence) is int` gelten; `bool`/`float`/`str`/andere Typen → `ValidationError`; Typprüfung ausdrücklich vor der `{1,…,n}`-Mengenprüfung; Mengenregel unverändert |
| 3 `evidence_refs`-Vertrag | 11.3: neuer verbindlicher Eingabevertrag — exakt `tuple`, Einträge exakt `str` und nach `strip()` nicht leer, keine Duplikate, Referenzen müssen im übergebenen Snapshot existieren und zur Task gehören → sonst `ValidationError`; Prüfung ausschließlich gegen Snapshot-Zustand; keine Aussage über Evidence-Wahrheit/-Qualität; Core-Validierung bleibt allein maßgeblich |
| 4 `NotVerifiedRecord.detail` | 11.3: Kommentar korrigiert — `detail: str` bleibt Pflichtfeld, leerer String = keine zusätzliche Erläuterung; keine Optionalität (`str \| None`) eingeführt |
| 5 Leere `changes`-Sequenz | 11.3: `changes=()` ausdrücklich zulässig — `n=0` in der Sequenzmengenprüfung, keine Change-Einträge, hypothetischer Zustand unverändert, leere Änderungsliste, `post_evaluation` nach `policies`-Optionalitätsregel, keine `NOT_VERIFIED`-Einträge |

**Testmatrix (§17):** drei neue Zeilen — `sequence`-Typprüfung (`bool`/`float`/`str` → `ValidationError`), `evidence_refs`-Eingabevertrag, `changes=()`.

**Unverändert (1.9→1.10):** alle übrigen Phase-7-Verträge, Policy-/Predicate-/Outcome-/Proposal-/Approval-Modelle, Simulationsprüfebenen und `NOT_VERIFIED`-Katalog, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.12 Änderungsnachweis Revision 1.10 → 1.11

| Änderung | Betroffene Stelle |
|---|---|
| Testmatrix-Präzisierung `sequence`-Typprüfung | §17: Einzelfälle `True`/`1.0`/`"1"` → `ValidationError`, `1` → zulässig; `type is int` vor Mengenprüfung, keine Gleichheitssemantik für `bool`/`float` |
| Testmatrix-Präzisierung `evidence_refs` | §17: sechs einzeln erkennbare Szenarien — Liste statt `tuple`, nicht-exakter `str`-Typ (z. B. Unterklasse), leer/Whitespace, Duplikat, nicht im Snapshot, task-fremd → jeweils `ValidationError` |

**Unverändert (1.10→1.11):** alle fachlichen Verträge aus Revision 1.10 (11.3-Sequenz-, `evidence_refs`- und `changes=()`-Regeln, 10.2-`preconditions`), Policy-/Predicate-/Outcome-/Proposal-/Approval-Modelle, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O7. Ausschließlich Testmatrix-Zeilen in §17 präzisiert.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.13 Änderungsnachweis Revision 1.11 → 1.12

| Audit-Befund | Änderung |
|---|---|
| A-01 Snapshot-Beschaffung (MAJOR) | **Entschieden (D30):** Beschaffung liegt beim Aufrufer. `evaluate_policy(*, task_id, snapshot, policies, conflict_report=None, analysis_bindings=())` und `validate_approved_proposal(*, approval, proposal, snapshot)` erhalten den Snapshot/das Kontextobjekt als Parameter; die Engine ist SQLite-unabhängig, führt **keine** Snapshot-Beschaffung, Transaktion oder Mutation aus. `get_snapshot`/`reconstruct_*` werden ausschließlich aufruferseitig genutzt. Die Ein-Snapshot-Garantie bleibt vollständig erhalten — alle Prüfdaten stammen aus dem einen übergebenen Objekt (12.4-Regeln 1–6 umformuliert, nicht abgeschwächt). Neu dokumentierte Grenze: Frische-Aussagen beziehen sich auf den **Inhalt** des übergebenen Snapshots; unmittelbare Beschaffung ist Aufrufer-Verantwortung (12.2, 12.4, D28, Kriterium 35, §3-Diagramm, §13.2) |
| A-02 Record-Modelle (MAJOR) | §9: vollständige Feldspezifikation für `ConditionStateRecord` (inkl. **vollständiger** `params`-Einbettung — keine Referenz), `RuleEvaluation`, `OutcomeRecord`, `AmbiguityRecord` (`scope: POLICY/REPORT`), `UnevaluableRecord`, `ConflictingRecord`, `SkippedPolicy`; `PolicyOutcomeRecord` auf Konsistenz geprüft; Sortier-/Deduplizierungs-/Kanonisierungsregeln für alle Collections verbindlich (D31, Kriterium 37) |
| A-03 Feldmapping | §6.1/§4.3/§8.4: kanonischer Feldname `relation_type` in der Whitelist (identisch zu `core.py::_relationship`/DB-Spalte); **keine** Umbenennung zwischen kanonischem Modell, Predicate-Sicht und Prädikat-Parametern; `direction`-Semantik dokumentiert |
| A-04 `ContextObject`-Provenienz | §6.3: `snapshot_source="projection"`, `snapshot_sequence = context.snapshot.last_event_seq` (= Task-Wasserstand, verifiziert `core.py::reconstruct_context`); `HistoricalContextObject` unverändert `event_log`/`as_of_sequence`; `proposal_basis`-Abgrenzung bleibt Sequenz-unabhängig |
| A-05 Wertebereiche | §4.3: vollständige Parameter-Wertebereich-Tabelle — `ItemStatus`/`ItemType`/`EvidenceRelation`/`RelationshipType` aus `models.py`, Relationship-Status `{ACTIVE,REVOKED}`, `task_status_is.status` = Task-Status-Vokabular (faktisch nur `"ACTIVE"`, Core-erweitert), `conflict_kind` = offenes Phase-6-Regelvokabular |
| A-06 RETIRED-Validierung | §4.2: RETIRED-Policies werden **vollständig strukturell validiert** (identische `ValidationError`-Regeln) und nur von der Evaluation ausgeschlossen; `skipped_policies` = `(policy_id, policy_version, status="RETIRED", reason)`; Begründung: Registry-Integrität/Determinismus (D32) |
| A-07 Testmatrix | §17: 12 neue Zeilen — `(policy_id, policy_version)`-Duplikat, `priority=0`/negativ, `conflict_finding_exists` ohne Report → `NOT_EVALUABLE`, `report_id`-Sensitivität für `conflict_report`/`analysis_bindings`-Inhalte, nicht-entscheidungsrelevante Snapshot-Änderung → gleiche ID, ungültige `operation`/`target_status`, `changes`-Iterator-Fehler, Fehlerreihenfolge Approval-Mismatch+veralteter Snapshot → `ValidationError`, `task_id`-Mismatch bei beiden Fassaden |

**Konsistenzprüfung (1.12):** §3 (Diagramm + Verantwortungsgrenzen), §4.3 (Wertebereiche + Feldmapping), §6.1/6.2/6.3 (Whitelist-Feldname, Snapshot-Herkunft beider Sichten, ContextObject-Provenienz), §7.1 (Signatur + caller-provided Snapshot), §8.4 (`relation_type`-Auflösung), §9 (Record-Modelle + `report_id`-Eindeutigkeit), §10 (unverändert — `expected_version` weiterhin aus technischer Sicht des übergebenen Snapshots), §11 (`simulate_changes` bereits caller-provided — jetzt konsistent mit `evaluate_policy`), §12.2/12.3/12.4 (Beschaffung auf Aufrufer-Seite, Ein-Snapshot-Regel als Objekt-Konsistenz), §13.1/13.2 (Fehler-Mapping + Reihenfolge), §14 (Determinismus — `report_id` jetzt über vollständig spezifizierte Records), §15 (Isolation unverändert), §16 (Phasengrenzen unverändert), §17 (Testmatrix), §18 (Kriterien 35 aktualisiert, 37 neu), §19 (D30–D32 neu). **Keine neuen Widersprüche gefunden**; Verträge aus 1.10/1.11 bleiben unverändert.

**Unverändert (1.11→1.12):** alle übrigen Phase-7-Verträge, Policy-/Predicate-/Outcome-/Proposal-/Approval-Modelle, Simulationsverträge (`NOT_VERIFIED`-Katalog, Fortschreibungsregel, Sequenz-/`evidence_refs`-/`changes=()`-Regeln), `preconditions`-Semantik, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte — A-01 wurde durch D30 entschieden, nicht als offen markiert.

### 21.14 Änderungsnachweis Revision 1.12 → 1.13

| Audit-Befund | Änderung |
|---|---|
| 1 Record-Felddefinitionen | §9: `UnevaluableRecord`/`ConflictingRecord` um explizite Feldverträge ergänzt (alle Felder Pflicht, Typen, Wertebereiche, Keine-Duplikat-Regel für Prädikat-Listen); neues `MatchedRuleRef`-Dataclass (`rule_id`/`rule_version`/`outcome`/`priority`) und explizites `PolicyOutcomeRecord`-Dataclass — `matched_rule_refs: tuple[MatchedRuleRef, ...]` sortiert nach `(rule_id, rule_version)`, dedupliziert; `satisfied_rule_ids` als exakte Projektion von `matched_rule_refs` definiert (kein Divergenz-Fall); `params`-Wertevertrag: kanonische JSON-Struktur (`str`-Keys, `bool`≠`int`, endliche floats, `tuple`→`list`, keine Sets/Bytes/Zyklen → `ValidationError` bei Registrierung); D31 unverändert |
| 2 Test 6 (`report_id`, nicht-entscheidungsrelevante Änderung) | §17: Testbedingungen präzisiert — `snapshot_source`/`snapshot_sequence`/alle entscheidungsrelevanten Eingaben identisch; einziger Unterschied `metadata`-Wert eines Items (`{"src":"a"}` vs. `{"src":"b"}`), nicht in Predicate-Sicht-Whitelist; Erwartung: **gleiche** `report_id`; §9.3 unverändert |
| 3 Test 10 (Approval-Mismatch + veralteter Snapshot) | §17: konkreter Mismatch festgelegt — `approval.proposal_fingerprint` ≠ neu berechneter Fingerprint (z. B. `target_status` nach Approval geändert); zusätzlich `approval.snapshot_sequence` ≠ `snapshot.task["last_event_seq"]`; Erwartung `ValidationError` vor `StaleApprovalError` gemäß §12.2-Reihenfolge (Zeile 2 vor Zeile 10); keine neue Fehlerpriorität |

**Konsistenzprüfung (1.13):** §9 (Record-Modelle + Sortier-/Kanonisierungsregeln — `matched_rule_refs`/`satisfied_rule_ids`-Konsistenz explizit), §9.3 (`report_id`-Eingabe unverändert gültig — alle Felder nun feldgenau), §12.2 (Reihenfolge 1–8→9→10→11–12 bestätigt, Test 10 konsistent), §14 (Determinismus/Reproduzierbarkeit gestärkt durch vollständige `params`-Einbettung), §17 (zwei Zeilen präzisiert), §19 (keine neuen offenen Punkte, D30–D32 unverändert), §21 (dieser Eintrag). **Keine neuen Widersprüche.**

**Unverändert (1.12→1.13):** alle übrigen Phase-7-Verträge, Beschaffungsarchitektur (D30), Record-Grundentscheidung (D31), RETIRED-Behandlung (D32), Policy-/Predicate-/Outcome-/Proposal-/Approval-Modelle, Simulationsverträge, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.15 Änderungsnachweis Revision 1.13 → 1.14

| Befund | Änderung |
|---|---|
| 1 `AnalysisBinding`-Pfadvalidierung | §8.2: vollständige Pfadregeln für `DependencyResult`/`ImpactResult` — Längeninvarianten (`len(path_relationship_ids) == distance`, `len(path_item_ids) == distance + 1`, `distance type is int ≥ 1`), Referenzintegrität gegen Snapshot, Pfadstruktur mit Phase-5-Richtungstabelle (`dependencies`: `DEPENDS_ON`/`REQUIRES` source→target, symmetrische Typen `RELATES_TO`/`CONTRADICTS` richtungsunabhängig; `impact`: gerichtete Kanten invertiert target→source; nur `status="ACTIVE"`), Endpunkt-Checks (`path_item_ids[0]`/`[-1]`); Fehlergrenze `ValidationError` (inkonsistente Eingabe) vs. `IntegrityViolation` (beschädigter Snapshot) dokumentiert |
| 2 `ConflictFinding`-Vollvertrag | §8.1: feldgenaue Typ-/Werte-/Sortierverträge aller 9 Felder (abgeglichen mit `conflicts.py`-Konstanten `_KIND_MARKER`/`_KIND_RULE`/`_BASIS_*` und `_validate_*`/`_canonicalize_ids`), Feldkopplungs-Invarianten (`detection_basis="EXTERNAL_RULE"` ⇔ `rule_id`/`rule_version` gesetzt; `conflict_kind` passend zum Basis), Referenzintegrität gegen Snapshot, kanonische `_finding_sort_key`-Reihenfolge; Fehlergrenze `ValidationError`/`IntegrityViolation` |
| 3 Rekursive Policy-Normalisierung | §15: „Normalisierungsvertrag (verbindlich, 1.14)" — drei sauber getrennte Schritte (Policy-Eingabe-Normalisierung / Predicate-Sicht-Aufbau / Report-Serialisierung) mit 8 verbindlichen Normalisierungsregeln (Rekursion, `tuple`→`list` auf jeder Ebene, JSON-Invarianten je Ebene, Deepcopy-Isolation, kanonische Form erst nach Vollvalidierung, Determinismus ohne Semantikänderung); `ConditionStateRecord.params`-Bezug dokumentiert |

**Konsistenzprüfung (1.14):** §4–6 (Relationship-/Predicate-/Parameterverträge unverändert — Pfadsemantik bezieht sich auf Phase-5-`_analysis_adjacency`, keine neuen Typen), §8.1/§8.2 (Eingabevalidierung jetzt feld- und pfadgenau), §8.3/§9.3 (Serialisierung unverändert), §10 (Proposal-Verträge unberührt), §11 (Simulation unberührt), §12 (Approval-/Freshness-Reihenfolge unverändert), §14 (Determinismus gestärkt: Normalisierung deterministisch definiert), §15 (Normalisierungsvertrag neu, konsistent mit §9-`params`-Vertrag aus 1.13), §17 (14 neue Testzeilen — Korrektur in 1.15), §18 (Abnahmekriterien decken die neuen Validierungen über bestehende Kriterien ab), §19 (keine neuen offenen Punkte — alle Phase-6-Verträge waren aus Code verifizierbar), §21 (dieser Eintrag). **Keine neuen Widersprüche.**

**Unverändert (1.13→1.14):** Beschaffungsarchitektur (D30), Record-Modelle (D31), RETIRED-Behandlung (D32), alle Funktionssignaturen, Fehlerklassen, Simulationsverträge, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O1/O2/O4/O6/O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.16 Änderungsnachweis Revision 1.14 → 1.15

| Befund | Änderung |
|---|---|
| 1 `conflict_kind`/`detection_basis`-Zuordnung | §8.1: allgemeine Aussage „`conflict_kind` muss zum `detection_basis` passen" durch normative Zuordnungstabelle ersetzt — `CONTRADICTS_RELATIONSHIP`/`CONTRADICTS_EVIDENCE_LINK` → nur `"EXPLICIT_CONTRADICTION_MARKER"`; `EXTERNAL_RULE` → die drei Regel-Kinds (`_KIND_RULE`, `_validate_rule_finding`-verifiziert); Umkehrung (`EXPLICIT_CONTRADICTION_MARKER` nie mit `EXTERNAL_RULE`) ebenfalls normiert; jede andere Kombination → `ValidationError` |
| 2 Exakte String-Typprüfung | §8.1 + §8.2: „Laufzeit-Typregeln (verbindlich, 1.15)" — `type(value) is str` für alle String-Felder (keine implizite Konvertierung), `strip()`-Nicht-Leerheit, `type is int` ohne `bool` für Integer-Felder, `tuple`-Elementprüfung, korrekte Nullable-Behandlung (`rule_id`/`rule_version`: `None` oder typisierter Wert); §8.2 ergänzt Binding-Felder (`analysis_ref`/`start_item_id`/`task_id`, Literale, `snapshot_sequence`, `distance`, `complete`) |
| 3 Testmatrix-Zählung | §21.15 nachträglich korrigiert: tatsächlich **14** neue Testzeilen (Conflict-Input 4 + Binding-Pfad 7 + Normalisierung 3) — die Angabe „12" war falsch; keine Testfälle entfernt oder zusammengelegt |

**Konsistenzprüfung (1.15):** §4–6 (Vokabulare unverändert — die Zuordnungstabelle spiegelt nur den Phase-6-Code wider), §8.1/§8.2 (Typregeln ergänzen, widersprechen nicht den bestehenden Tabellen), §8.3/§9.3 (Serialisierung unberührt), §12 (Fehlerreihenfolge unverändert — alle neuen Prüfungen bleiben `ValidationError` vor Evaluation), §14 (Determinismus unberührt), §15 (Normalisierungsvertrag unberührt), §17 (Matrix unverändert — nur Zählkorrektur im Nachweis), §18 (Abnahmekriterien decken ab), §19 (keine neuen offenen Punkte — Zuordnung aus `_KIND_RULE`/`_KIND_MARKER`/`_BASIS_*` und `_validate_rule_finding` belegt), §21 (dieser Eintrag + Zählkorrektur). **Keine neuen Widersprüche.**

**Unverändert (1.14→1.15):** alle Inhalte aus 1.14 (Pfadvalidierung, ConflictFinding-Feldverträge, Normalisierungsvertrag), Beschaffungsarchitektur (D30), Record-Modelle (D31), RETIRED-Behandlung (D32), Funktionssignaturen, Fehlerklassen, Simulationsverträge, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O1/O2/O4/O6/O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.17 Änderungsnachweis Revision 1.15 → 1.16

| Befund | Änderung |
|---|---|
| 1 Container-Typen der Pfade | §8.2 Längeninvarianten: `path_item_ids`/`path_relationship_ids` verlangen `type(value) is tuple` — Listen und andere iterierbare Container unzulässig; Elementprüfung `type(element) is str` + `strip()` nicht leer; keine implizite Konvertierung; Pfadsemantik/Reihenfolge unverändert |
| 2 Exakter Typ von `analysis_id` | §8.2 Laufzeit-Typregeln: `type(analysis_id) is str` mit ausschließlich `"dependencies"`/`"impact"` — keine Konvertierung von Enum-/Integer-/Objekttypen; konsistent mit `AnalysisResult.analysis_id: Literal[...]` (Phase-5) und Binding-Feld-Deklaration |
| 3 Gezielte Negativtests | §17: 6 neue eigenständige Zeilen (`Binding-Typ`) — `path_item_ids`/`path_relationship_ids` als Liste, `analysis_id` als Enum, `task_id` als `__str__`-Objekt, `distance=True`, `None` in Binding-Pflichtfeld; jede prüft die exakte Typregel, nicht nur indirekte Fehler; keine Duplikate bestehender Zeilen |

**Konsistenzprüfung (1.16):** §4–6 (Phase-5-Datentypen — `tuple`-Deklaration in `DependencyResult`/`ImpactResult` bestätigt den Container-Vertrag), §8.1–8.3 (ConflictFinding-/Binding-/Serialisierungsverträge ergänzt, keine Widersprüche), §9 (Report-Modelle unberührt), §11–12 (Provenienz/Fehlerverhalten unverändert — alle neuen Prüfungen bleiben `ValidationError` vor Evaluation), §14–15 (Determinismus/Normalisierung unberührt), §17 (6 neue Zeilen), §18 (Abnahmekriterien decken ab), §19 (keine neuen offenen Punkte), §21 (dieser Eintrag). **Keine neuen Widersprüche.**

**Unverändert (1.15→1.16):** alle Inhalte aus 1.15 (Zuordnungstabelle, Laufzeit-Typregeln), 1.14 (Pfadvalidierung, Normalisierungsvertrag), Beschaffungsarchitektur (D30), Record-Modelle (D31), RETIRED-Behandlung (D32), Funktionssignaturen, Fehlerklassen, Simulationsverträge, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O1/O2/O4/O6/O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 (Abschnitt 19); keine neuen offenen Punkte.

### 21.18 Änderungsnachweis Revision 1.16 → 1.17

Grundlage: Master-Audit Revision 1.16 (Befunde B-01 bis B-16). Umgesetzt wurden die für 7.1 relevanten Präzisierungen; 7.2/7.4-Befunde sind als verbindliche Teilphasen-Voraussetzungen (VR-1 bis VR-4) dokumentiert, nicht vorgezogen.

| Befund | Änderung |
|---|---|
| B-02 RETIRED/Report-Zusammensetzung | §9: `evaluations` = nur tatsächlich evaluierte Regeln der ACTIVE-Policies (RETIRED erzeugen keine `RuleEvaluation`-Einträge); `policy_set` = alle registrierten Policies inkl. RETIRED mit `status`; §17: eigener Testfall |
| B-03 deterministische Freitextfelder | §9: `ConditionStateRecord.detail` = in Katalog v1 stets `""`; `UnevaluableRecord.detail` = Literal `"rule_result=NOT_EVALUABLE"`; `ConflictingRecord.detail` = Literal `"rule_result=CONFLICTING"`; `SkippedPolicy.reason` = Literal `"status=RETIRED"`; `limitations` = exakt zwei Literale in 7.1 (dritter Eintrag an Proposal-Vorhandensein gebunden, 7.2-Scope) |
| B-04 wiederholte Prädikatnamen | §9: Dedup-Regel — erste Occurrence in deklarierter Condition-Reihenfolge; `params`-Unterschiede bleiben in `evaluations.condition_states` vollständig sichtbar; kein stilles Gleichsetzen |
| B-05 mehrdeutige Outcomes | §9: `matched_outcomes` enthält **immer** alle `SATISFIED`-Outcome-Provenanzen (inkl. `NO_ACTION`, unabhängig von Eindeutigkeit); `AmbiguityRecord.candidates` = alle `SATISFIED`-Regeln des Scopes; Ambiguität genau bei ≥2 verschiedenen `outcome`-Werten; höchstens ein REPORT-Record; `POLICY`/`REPORT`-Scopes abgegrenzt; `priority`/Reihenfolge ohne Auflösungswirkung |
| B-08 doppelte Validierungsstufe | §13.2: redundanter Schritt 5 entfernt, Schritte 6–8 → 5–7 umnummeriert |
| B-09 veraltete Namen/Zugriffe | §13.1: `context`-Parameterverweis → Signatur-Union; `snapshot.task.task_id`/`snapshot.task_id` → `snapshot.task["task_id"]`; `task.last_event_seq` → `task["last_event_seq"]` (Dict-Zugriff) in allen normativen Stellen; §14.2: `explanation`-Sortierkriterium entfernt |
| B-10 `simulate_changes`-Signatur | §11.1: `changes: Iterable[SimulatedChange]` + Materialisierungsvertrag (einmalig, Iterator-Fehler → `ValidationError`, keine implizite Sortierung) |
| B-11 Context-Objekt-Mapping | §6.4 neu: vollständige Abbildungstabelle `Snapshot`/`ContextObject`/`HistoricalContextObject` → Predicate-/technische Sicht (`.data`-Wrapper-Entpackung, `.provenance` ausgeschlossen, `context.history` ungenutzt, `task_id`/`snapshot_source`/`snapshot_sequence` je Typ) |
| B-12 Testmatrix | §17: 7 neue eigenständige Zeilen (doppelte `analysis_ref`, `matched_rule_refs`↔`satisfied_rule_ids`, `AmbiguityRecord` POLICY/REPORT, `ContextObject`-Provenienz, `conflict_finding_exists`-Match, RETIRED nicht in `evaluations`) |
| B-13 Phase-6-Attribution | §8.1: `context_evidence_ids`-Existenzprüfung als **Phase-7-eigene verschärfte Eingangsregel** markiert (Phase 6 validiert das Feld nicht) |
| B-14 defensive Isolation | §6.2/§12.4: 1.9-Bedingung als Code-verifizierter Fakt formuliert — Container `frozen`, verschachtelte Dicts veränderlich → defensive, isolierte Kopie **zwingend**; keine Referenzen auf Eingabestrukturen |
| B-16 Fehlerklassen | bestätigt additiv: `StaleApprovalError`/`PolicyEvaluationError` sind neue Phase-7-Klassen; Phase 1–6 unverändert |
| B-01/B-06/B-07/B-15 | **nicht** ausimplementiert — als VR-1 bis VR-4 in §19 dokumentiert (vor 7.2 bzw. vor 7.4 zu klären) |
| R-01 (Re-Audit 1.17) | §7.4: veralteter Feldname `matched_rule_ids` ersetzt — Satz benennt jetzt `matched_rule_refs` (vollständige Provenienz) und `satisfied_rule_ids` (abgeleitete Projektion) semantisch korrekt |

**Konsistenzprüfung (1.17):** §4–6 (Modelle/Sichten — §6.4 ergänzt, Whitelist unverändert), §7 (Aggregation unberändert), §8 (Binding-/Konfliktverträge — Attribution präzisiert), §9 (Record-Modelle + Sortier-/Dedup-/Ambiguitätsregeln — keine Widersprüche zu 1.16-Verträgen), §10 (Proposal-Architektur unverändert; `explanation`-Quelle bleibt VR-1), §11–12 (Signatur/Validierung — Dict-Zugriffe korrigiert), §13–15 (Fehlerreihenfolge, Determinismus, Isolation — Dup-Schritt entfernt, Isolation als Fakt), §17 (7 neue Zeilen, Gesamtmatrix konsistent), §18 (Abnahmekriterien decken ab), §19 (VR-Liste ergänzt, O1/O2/O4/O6/O7 unverändert offen), §21 (dieser Eintrag). **Keine neuen Widersprüche.**

**Unverändert (1.16→1.17):** Beschaffungsarchitektur (D30), Record-Grundentscheidung (D31), RETIRED-Behandlung (D32), alle Funktionssignaturen außer `simulate_changes`-Parameter-Typ, Fehlerklassen, Simulations-/Approval-Verträge, Teilphasengrenzen, Phase-1–6-Verträge, TOCTOU-Grenze, O1/O2/O4/O6/O7.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 + VR-1 bis VR-4 (Abschnitt 19); keine weiteren.

### 21.19 Änderungsnachweis Revision 1.17 → 1.18

Grundlage: Phase-7.2-Integrationsplan (Prüfauftrag, `READY_FOR_MASTER_UPDATE`) und die drei verbindlichen Vertragsentscheidungen A/B/C. Umsetzung überträgt die bestätigten 7.2-Festlegungen in den Mastervertrag; O-7.2-4 bleibt delegiert und offen (VR-5).

| Änderung | Detail |
|---|---|
| `DecisionReport.proposals` | §9: neues Feld `proposals: tuple[ActionProposal, ...] = ()` mit Sortiervertrag (aufsteigend nach Aktionsparameter-Menge); `limitations`-Literalregel für 7.2 festgelegt (`"keine automatische Konfliktauflösung"` + bedingt `"vorschläge sind nicht freigegeben"`; 7.1-Literal entfällt); §9.3: `proposals` in `report_id_input`-Aufzählung — Entscheidung A |
| `proposal_text_version` | §10.1: öffentliches Feld (`type is int` ≥ 1, `PROPOSAL_TEXT_VERSION`); §10.4: Teil des kanonischen Proposal-Inhalts → automatisch in `proposal_fingerprint`/`proposal_id`/Approval-Bindung/`report_id`; §12.2: Feldaufzählung durch Verweis auf §10.4-Katalog synchronisiert, kein separater Approval-Fingerprint; §14.3: eigene Reproduzierbarkeitsachse |
| Versionsbindung Generierung | §10.2: Generierungsregeln für `preconditions`/`limitations`/`explanation` an `PROPOSAL_TEXT_VERSION` gebunden; Literal-Auswahl bleibt 7.2-Scope, delegierend dokumentiert |
| `explanation`-Quelle | §10.6.7: Beitragsquelle = `PolicyRule.description`; deklarativ, keine verifizierte Aktionsbegründung, keine LLM-Generierung — VR-1 geschlossen (D33) |
| Fehlergrenzen technische Sicht | §13.1/§13.2 Schritt 5: Snapshot-Nichtexistenz → `ValidationError`; Item im Snapshot, fehlend/ungültig in technischer Sicht → `IntegrityViolation` — **explizite Vertragspräzisierung**, kein Anspruch auf 1.17-Wortlaut — Entscheidung B (D35) |
| ACTIVE-only-Existenzprüfung | §10.1/§13.2 Schritt 5: Existenzprüfung nur für `ACTIVE`-Policies, gebunden an Proposal-Erzeugung; `RETIRED` nur strukturell, keine Proposals — Entscheidung C (D36) |
| Neue Entscheidungen | D33–D37 in §19; VR-1 geschlossen; VR-5 (O-7.2-4) neu als delegiertes Release-Gate dokumentiert |
| Tests/Doku | §17: 5 neue Zeilen (Textversion-Fingerprint, `proposals`-Sortierung, RETIRED ohne Existenzprüfung, technische-Sicht-`IntegrityViolation`, Snapshot-`ValidationError`); §18: Kriterium 38; §16.2: 7.2-Umfang aktualisiert |

**Konsistenzprüfung (1.18):** `DecisionReport`↔`ActionProposal`↔`proposal_fingerprint`↔`proposal_id`↔Approval-Bindung↔`report_id` konsistent — ein kanonischer Proposal-Inhalt (10.4) speist Fingerprint, ID-Ableitung und Approval-Referenz; `report_id` erfasst `proposals` automatisch über „vollständigen Report-Inhalt" (§9.3). Drei Reproduzierbarkeitsachsen klar getrennt: Evaluation = `POLICY_PREDICATES_VERSION`, Proposal-Generierung = `PROPOSAL_TEXT_VERSION`, Report = beide. `DecisionReport.limitations` und `ActionProposal.limitations` bleiben getrennte Felder. **Keine neuen Widersprüche.**

**Unverändert (1.17→1.18):** Phase-1–6-Verträge, Teilphasengrenzen 7.3–7.5, Approval-/Simulationsverträge (7.4), TOCTOU-Grenze (O7), O1/O2/O4/O6, VR-2/VR-3/VR-4, Fehlerklassen, Signaturen.

**Verbliebene offene Fragen:** O1, O2, O4, O6, O7 + VR-2, VR-3, VR-4, VR-5 (Abschnitt 19). **VR-5/O-7.2-4 ist ein eigenständiges Release-Gate der 7.2-Spezifikation** — der Mastervertrag delegiert die Literal-Auswahl und behält sie als offene fachliche Entscheidung.

### 21.20 Änderungsnachweis Revision 1.18 → 1.19

Grundlage: fachlich bestätigte Entscheidung O-7.2-4 (Option C+D — Entscheidungsbericht, `DECISION_READY_WITH_ASSUMPTIONS`). Schließt VR-5; keine neuen Architekturentscheidungen.

| Änderung | Detail |
|---|---|
| VR-5/O-7.2-4 geschlossen | §19: Literal-Auswahl der `preconditions` entschieden — Phase 7.2 erzeugt **keine** `detection_basis`-Literale; `ActionProposal.preconditions = ()`; Prüfbedingungen an 7.3/7.4 delegiert (D38) |
| §10.2 | Delegierende Formulierung aktualisiert: Literal-Auswahl nicht mehr „offene fachliche Entscheidung", sondern entschieden in der 7.2-Spezifikation (keine Findings-Literale) |
| D38 | Neue Entscheidung in §19: Begründung (Detektionssignale, keine universellen Verbote; outcome-/policy-spezifische Relevanz über `conflict_finding_exists`; leere Liste ≠ „keine Konflikte"/„geprüft") |

**Unverändert (1.18→1.19):** alle Modell-/Fingerprints-/ID-Verträge, `PROPOSAL_TEXT_VERSION`-Mechanismus (Versionsachse unverändert — die 7.2-Spezifikation legt den Versionswert und die geänderte Literal-Auswahl fest), Outcome-Ambiguität, Gruppierung, Fehlergrenzen, ACTIVE-only-Scope, `limitations`-Literalregeln, Phase-1–6-Verträge. Offene Punkte: O1, O2, O4, O6, O7 + VR-2, VR-3, VR-4 — **VR-5 geschlossen**.

### 21.21 Änderungsnachweis Revision 1.19 → 1.20

| Änderung | Detail |
|---|---|
| §10.2 `preconditions`-Beispiel | redaktionelle Korrektur: das Beispiel-Literal „keine `CONTRADICTS_EVIDENCE_LINK`-Befunde auf `item_id`" stammte aus der durch D38/VR-5 verworfenen Preconditions-Semantik und wurde durch eine neutrale Erläuterung ersetzt; die normative Festlegung (`preconditions = ()` in 7.2, Delegation an 7.3/7.4) bleibt unverändert |

**Rein redaktionell:** keine Vertrags-, Modell-, Fingerprint-, ID-, Approval-, Versions- oder Entscheidungsänderung; alle übrigen Inhalte identisch zu Rev 1.19. Offene Punkte unverändert: O1, O2, O4, O6, O7 + VR-2, VR-3, VR-4.

### 21.22 Änderungsnachweis Revision 1.20 → 1.21

| Änderung | Detail |
|---|---|
| §11.1 | Verweis auf die neue Proposal-Facade `simulate_proposals` (11.7) und den gemeinsamen `SimulationReport`-Typ (11.5) — keine parallele Report-Architektur |
| §11.2 | **M2/M5:** Reason-Semantik vierteilig präzisiert (`type is not str` → `ValidationError`; leerer/Whitespace-`reason` → `PRECONDITION_VIOLATION` + `REASON_EMPTY`); `NOT_VERIFIABLE` und FINAL-Detail-Literal in 7.3 ausdrücklich nicht emittiert (Werte bleiben reserviert) |
| §11.3 | `reason`-Eingabevertrag von „Struktur analog Core-Vertrag" auf reinen Typvertrag (`type is str`) präzisiert — Leerheit ist Vorbedingungsbefund, kein `ValidationError` |
| §11.5 (neu) | Ergebnisdatentypen `SimulatedChangeResult`/`ProposalSimulationRecord`/`SimulationReport` feldgenau; `matrix_detail`/`precondition_detail`-Literale; `limitations`-Regel; `post_evaluation`-Provenienz-Klarstellung (`snapshot_source`-Typ-Pfad-Artefakt) |
| §11.6 (neu) | **M4:** `simulation_id` mit Domain `rsm.phase7.simulation_id.v1`, kanonischem Inhalt und dokumentierter Identitätsgrenze |
| §11.7 (neu) | **M1:** `simulate_proposals`-Facade: `SimulatedProposal`, Mapping (Position = `sequence`), Proposal-Integritätsprüfung (inkl. Fingerprint-Recompute, ohne Evaluationswiederholung), `expected_version_check`/`requirements_check`, `proposal_basis`-Durchreichung |
| §13.1 | **M3:** `SimulationError` (neu, mit optionalem `sequence`/`item_id`-Kontext) + Simulations-Fehlerzeilen; verbindliche Abgrenzung zu `ValidationError`/`IntegrityViolation`/Report-Daten |
| §16.2 | 7.3-Umfang um Proposal-Facade, `simulation_id`, `SimulationError` ergänzt |
| §19 | **D39–D42** neu: Proposal-Facade ohne Parallelarchitektur, Reason-Semantik, `SimulationError`, `simulation_id` |
| §20 | Verifikationsnachweis 1.21 (7.3-Draft Rev 1.1, Core-Quellen) |

**Vertragsauswirkung:** Integration der fünf Master-Ergänzungen aus `docs/rsm-phase-7.3-draft.md` Rev 1.1 (O-7.3-1 bis O-7.3-6, entschieden). Die Reason-Klarstellung ist eine **explizit dokumentierte Präzisierung** der Lesart von §11.3 („reason-Struktur analog Core-Vertrag" → reiner Typvertrag): Der Master verlangt für `reason` weiterhin `ValidationError` bei Strukturverstoß; neu zugeordnet ist nur die **Leerheit** zur Vorbedingungsebene statt zur Eingabeebene — begründet dadurch, dass §11.2 „reason-Pflicht" unter *simulierte Vorbedingungen* führt und `PRECONDITION_VIOLATION` sonst unerreichbar wäre. Keine rückwirkende Bedeutungsänderung für 7.1/7.2/7.4/7.5. Offene Punkte unverändert: O1, O2, O4, O6, O7 + VR-2, VR-3, VR-4.

### 21.23 Änderungsnachweis Revision 1.21 → 1.22

| Änderung | Detail |
|---|---|
| §11.2 | Audit-Befund **F-1** geschlossen: Klarstellung, dass der Simulations-`reason`-Typvertrag (`type is str`) bewusst strenger ist als Core `_validate_transition` (`isinstance`); `str`-Subclasses werden abgelehnt; für JSON-kanonische Eingaben keine praktische Abweichung; Exact-Type-Disziplin spec-weit konsistent |
| §19 | F-1 als geschlossenes Audit-Ergebnis dokumentiert |

**Vertragsauswirkung:** rein dokumentative Präzisierung — keine Änderung an Contracts, Modellen, Fehlerklassen oder Core-Semantik; der Exact-Type-Vertrag gilt unverändert. Keine Auswirkung auf 7.1/7.2/7.4/7.5. Offene Punkte unverändert: O1, O2, O4, O6, O7 + VR-2, VR-3, VR-4.

## 21.24 Änderungsnachweis Revision 1.22 → 1.23

| Änderung | Detail |
|---|---|
| §11.7 | Audit-Befund **F-7.3-A-1** geschlossen: `requires_evidence`/`requires_reason` explizit als verbindliche Bool-Felder in der Proposal-Integritätsprüfung aufgenommen — exakte Typprüfung `type(value) is bool` (`0`/`1`, Strings, `None`, andere Objekte unzulässig), vor jeder Verwendung in `requirements_check` |
| §19 | F-7.3-A-1 als geschlossenes Audit-Ergebnis dokumentiert |

**Vertragsauswirkung:** präzisierende Ergänzung der §11.7-Checkliste — kein neues Modell, keine geänderte `requirements_check`-Semantik für gültige Bool-Werte, keine Auswirkung auf Fingerprint/ID-Berechnung, `simulation_id`, Core, Phase 7.1/7.2 oder 7.4/7.5. Gültige kanonische Proposals sind unberührt; nur nicht-kanonische Python-Eingaben (nicht-`bool`-Werte) werden jetzt abgelehnt. Offene Punkte unverändert: O1, O2, O4, O6, O7 + VR-2, VR-3, VR-4.

## 21.25 Änderungsnachweis Revision 1.23 → 1.24

| Änderung | Detail |
|---|---|
| §12.1 | **VR-3 geschlossen:** `approval_id`-Formel verbindlich gepinnt — `"approval:"`-Präfix, Domain `rsm.phase7.approval_id.v1`, kanonischer Inhalt `{domain, proposal_fingerprint, approved_by}` via `request_hash`; `approved_by` unverändert (kein `strip()`); `approved_at`/`proposal_id`/`task_id`/`snapshot_sequence`/`scope` exkludiert |
| §12.2 | **VR-4 geschlossen:** Check 7 `approved_at`-Tiefe — `type is str` + nicht leer + `datetime.fromisoformat()`-parsbar; keine UTC-Normalisierung, keine Zeitzonenpflicht, keine RFC-3339-Teilmenge; **VR-2 geschlossen:** fehlendes `proposal.item_id` → `ItemNotFound`; **R-2-Klärung:** Signatur bleibt `snapshot: Snapshot`, keine Beschaffung durch die Engine |
| §13.1 | Fehler-Mapping ergänzt: `ItemNotFound` für fehlendes `proposal.item_id` (VR-2), `approved_at`-Formattiefe (VR-4) |
| §19 | VR-2, VR-3, VR-4 als entschieden markiert; **O-7.4-1** (keine `issue_approval`-Factory — Scope-Begrenzung) und **O-7.4-2** (kein `proposal_id`-Recompute — Zwölf-Punkte-Vertrag unverändert) geschlossen |

**Vertragsauswirkung:** ausschließlich Präzisierungen innerhalb des bestehenden §12-Vertrags — keine Änderung an den zwölf Validierungsschritten, ihrer Reihenfolge oder Fehlerpriorität; keine neue öffentliche API; keine neuen Sicherheitsgarantien; `validate_approved_proposal` bleibt reine Funktion ohne Mutation/Beschaffung/Ausführung. O4 und O7 bleiben offen. Keine Auswirkung auf Phase 1–6 und 7.1–7.3. Phase 7.4-Status: Konzeption abgeschlossen (Draft + Review), Implementierung nicht begonnen.

## 21.26 Änderungsnachweis Revision 1.24 → 1.25

| Änderung | Detail |
|---|---|
| §3.1 | `conflicts.py`-Wiederverwendung (`prepare_rules`/`validate_conflict_snapshot`/`run_conflict_analysis`) für hypothetische Conflict-Recalculation dokumentiert — direkte Nutzung, keine Extraktion |
| §11.1/§11.7 | Signaturvermerke: beide Simulationsfacaden akzeptieren optionalen `conflict_rules`-Parameter (Vertrag 11.8) |
| §11.5 | `SimulationReport` um `hypothetical_analysis`-Feld (Wrapper, 11.8) ergänzt; `"downstream analyses not recomputed"` als **konditional** markiert (entfällt bei erfolgreicher Rekalculation) |
| §11.6 | Bedingte Identitätsregel: v1-Domain/Dokument bei `conflict_rules=None` bit-identisch; v2 (`rsm.phase7.simulation_id.v2`) mit `hypothetical_analysis_id` bei aktivierter Rekalculation — zirkularitätsfrei |
| §11.8 (neu) | Vollständiger T2-Vertrag: Umfang (nur Conflict Detection, nur finaler Zustand), `conflicts.py`-Bindung, `None`/`()`/`(…)`-Eingabesemantik, Wrapper-Pflichtinhalt + Provenienz, `analysis_id`-Domain `rsm.phase7.hypothetical_analysis.v1` + kanonisches ID-Dokument, Limitations-Tabelle, Fehlerfortpflanzung, delegierte T2-Draft-Details |
| §13.1 | Fehler-Mapping ergänzt: `prepare_rules`→`ValidationError` vor Simulationsbeginn; `validate_conflict_snapshot`→`IntegrityViolation`; `run_conflict_analysis`-Fehler propagieren unverändert ohne Report-Maskerade |
| §16.2 | 7.5-Zeile präzisiert: T2 aktiv spezifiziert, T1/T3/T4/T5 mit Rückstellungsbegründungen als reservierte Kandidaten |
| §17 | Testmatrix: 7 Zeilen für 7.5-T2 (None/()/Regeln, Fehlerpfade, ID-Zirkularität, Read-only/Provenienz) |
| §18 | Abnahmekriterium 39 für 7.5-T2 |
| §19 | D43/D44/D45 entschieden; O2 teilweise geschlossen; O-7.5-1 bis O-7.5-9 geschlossen |
| §21.26 | Dieser Nachweis |

**Vertragsauswirkung:** additiver neuer Vertrag für Phase-7.5-T2; **keine** Änderung an Phase-1–6-Verträgen, an 7.1–7.4-Verträgen, an `ConflictReport`, `validate_transition`, `apply_transition` oder der Übergangsmatrix. Bei `conflict_rules=None` bleiben `SimulationReport`-Inhalt und `simulation_id` bit-identisch zum 1.24-Verhalten. T2-Implementierung ist **nicht** freigegeben — sie erfordert separaten T2-Draft mit den delegierten Details (Wrapper-Name/Feldlayout, Signaturen, `results_fingerprint`-Kanonisierung, Fehlerpriorität, Teststruktur) und eigene Freigabe.
