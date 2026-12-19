# RSM Phase 7.1 – Policy Evaluation

## 1. Ziel und Abgrenzung

Phase 7.1 ist die erste Teilphase der Phase-7-Gesamtspezifikation (`docs/rsm-phase-7-draft.md`, Revision 1.6, im Folgenden „Phase-7-Vertrag"). Sie umfasst ausschließlich die **read-only Policy-Evaluation**: Policy-/Rule-Definition, Validierung, defensive Registrierung, den geschlossenen Prädikatenkatalog, den Aufbau der Predicate-Sicht und der internen technischen Sicht, die Provenienzprüfung der Analyse-Inputs, die vierwertige Condition-Auswertung, die Outcome-Aggregation und die deterministische Erzeugung eines `DecisionReport` **ohne** ActionProposals.

**Status:** Designentwurf, nicht freigegeben. **Revision 1.0** (Änderungsnachweis: Abschnitt 19).

Dieses Dokument ist der eigenständige, prüfbare Vertrag für 7.1. Es übernimmt die Phase-7-Festlegungen für den 7.1-Umfang **wortgleich inhaltlich** und ergänzt nur dort Details, wo der Phase-7-Vertrag sie der Teilphasenspezifikation überlässt (z. B. exakte Parameterspezifikationen der Prädikate, vollständige Datenmodell-Felder der Report-Records). Es werden keine neuen Architekturentscheidungen getroffen, die dem Phase-7-Vertrag widersprechen; Abweichungen und offene Punkte sind in Abschnitt 18 explizit markiert.

### 1.1 Explizit nicht Bestandteil von 7.1

- `ActionTemplate`, `ActionProposal`, `Approval` — **Phase 7.2/7.4** (keine Vorschlagserzeugung).
- `simulate_changes`, `SimulatedChange`, `SimulationReport` — **Phase 7.3**.
- `validate_approved_proposal`, Ausführungs-Handoff — **Phase 7.4**.
- Erweiterte Multi-Policy-Kombinationssemantik und Konfliktauflösungsstrategien — **Phase 7.5**.
- Jede Schreiboperation, jede Core-Transition, jedes Event, jede persistente Policy- oder Decision-Speicherung.
- LLM-, Agenten-, Provider-Integration; freie Regelcode-Ausführung; DSL/Interpreter.
- Implizite Iteration über Items/Relationships; Variablenbindung; Aggregation; Entity-Vergleiche.
- Änderungen an Phase-1–6-Verträgen.

## 2. Verbindliche Architekturgrenzen

Folgende Grenzen gelten unverändert (Phase-7-Vertrag §1.1, §2.1, §3, §16.1):

- Die Policy Engine ist **SQLite-unabhängig**: kein DB-Zugriff, kein `store`-Handle, keine Schreiboperationen, keine Events, keine Transaktionen.
- Sie konsumiert ausschließlich kanonische, vom Aufrufer übergebene Eingaben: `Snapshot`/`ContextObject`/`HistoricalContextObject` (Phase 3/4), `ConflictReport` (Phase 6), `AnalysisResult` via `AnalysisBinding` (Phase 5) und explizite Policy-Definitionen.
- Prädikate sind **reine Funktionen** über der Predicate-Sicht: kein I/O, keine Zeit, kein Zustand, keine Mutation der Eingaben.
- Die Engine trifft **keine** Wahrheitseinschätzung und **keine** implizite Entscheidung: `NOT_EVALUABLE`/`CONFLICTING` werden reported, nie kaschiert; `AMBIGUOUS_RULE_SET` ist ein Ergebnis, kein Fehler.
- Der `DecisionReport` ist ein datiertes, deterministisches Objekt; er wird **nicht persistiert** und erzeugt keine Core-Ereignisse.

## 3. Datenmodelle

### 3.1 Policy-Definitionen (unverändert aus Phase-7-Vertrag §4.1/§4.2)

```python
@dataclass(frozen=True)
class PolicyCondition:
    """Deklarative, evaluierbare Bedingung — festes Prädikaten-Vokabular."""
    predicate: str            # aus POLICY_PREDICATES_VERSION-Katalog (Abschnitt 6)
    subject: str              # Subjekt-Typ; muss zur Prädikat-Signatur passen
    params: dict[str, Any]    # nur JSON-kompatible Werte (Abschnitt 10)

@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    rule_version: int         # type is int, >= 1 (kein bool)
    description: str          # nicht leer, Pflicht
    conditions: tuple[PolicyCondition, ...]   # nicht leer; Konjunktion
    outcome: str              # Outcome-Vokabular (Abschnitt 8.4)
    priority: int | None      # optional, explizites Datenfeld; nie Sortier-/Auswahlkriterium

@dataclass(frozen=True)
class Policy:
    policy_id: str            # nicht-leerer str, kein Whitespace-Rand
    policy_version: int       # type is int, >= 1 (kein bool)
    rules: tuple[PolicyRule, ...]
    status: Literal["ACTIVE", "RETIRED"]
```

- `PolicyRule` enthält **kein** `action_template`-Feld (Phase 7.2). Ein `SATISFIED`-Outcome in 7.1 erzeugt ausschließlich `RuleEvaluation`-/`PolicyOutcomeRecord`-Einträge.
- `status="RETIRED"` ⇒ die Policy wird registriert, aber **nicht evaluiert**; sie erscheint als `SkippedPolicy`-Eintrag im Report.
- Es gibt kein inaktives Einzel-Regel-Flag; eine deaktivierte Regel wird über eine neue `policy_version` ausgedrückt.

### 3.2 Eingabe- und Provenienzmodelle

```python
@dataclass(frozen=True)
class AnalysisBinding:
    """Caller-deklarierte Provenienz eines AnalysisResult (Phase 5)."""
    analysis_ref: str            # symbolischer Name innerhalb der Policy-Aufrufe
    analysis_id: Literal["dependencies", "impact"]
    start_item_id: str           # muss result.start_item_id entsprechen
    task_id: str                 # vom Aufrufer deklariert
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int       # vom Aufrufer deklariert
    result: AnalysisResult       # Phase-5-Objekt, unverändert
```

`AnalysisBinding`-Vertragsdetails und die drei Fälle A/B/C stehen in Abschnitt 12. `AnalysisResult` besitzt **keine** eigene Task-/Snapshot-Provenienz (verifiziert: `rsm/models.py` — Felder `analysis_id`, `start_item_id`, `results`, `complete`); die Binding ist eine caller-deklarierte Aussage und bleibt als dokumentierte Provenienzgrenze bestehen.

### 3.3 Report-Datenmodelle

```python
class ConditionState(NamedTuple):
    predicate: str
    subject: str
    params: dict[str, Any]      # kanonische params der Condition (unverändert)
    state: Literal["SATISFIED", "NOT_SATISFIED", "NOT_EVALUABLE", "CONFLICTING"]

class RuleEvaluation(NamedTuple):
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    condition_states: tuple[ConditionState, ...]   # deklarierte Reihenfolge
    rule_result: Literal["SATISFIED", "NOT_SATISFIED", "NOT_EVALUABLE", "CONFLICTING"]
    outcome: str | None          # None bei Nicht-SATISFIED
    priority: int | None

class PolicyOutcomeRecord(NamedTuple):
    policy_id: str
    policy_version: int
    status: Literal["ACTIVE"]
    satisfied_rule_ids: tuple[tuple[str, int], ...]   # sortiert; leer bei NO_MATCHING_RULE
    policy_outcome: str          # outcome-Wert | "AMBIGUOUS_RULE_SET" | "NO_MATCHING_RULE"
    matched_rule_refs: tuple[tuple[str, int, str, int | None], ...]  # (rule_id, rule_version, outcome, priority), sortiert

class OutcomeRecord(NamedTuple):
    outcome: str
    matched_outcomes: tuple[tuple[str, int, str, int, str, int | None], ...]
    #   (policy_id, policy_version, rule_id, rule_version, outcome, priority), sortiert

class AmbiguityRecord(NamedTuple):
    candidates: tuple[tuple[str, int, str, int, str, int | None], ...]  # konkurrierende Provenanzen, sortiert
    scope: Literal["POLICY", "REPORT"]

class UnevaluableRecord(NamedTuple):
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    reason: str                  # maschinenlesbare Ursache (z. B. "MISSING_ANALYSIS_BINDING")

class ConflictingRecord(NamedTuple):
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    reason: str

class SkippedPolicy(NamedTuple):
    policy_id: str
    policy_version: int
    status: Literal["RETIRED"]
    reason: str                  # "RETIRED"

class DecisionReport(NamedTuple):
    report_id: str                    # deterministisch (Abschnitt 13)
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    policy_set: tuple[tuple[str, int, str], ...]   # sortierte (policy_id, policy_version, status)
    predicate_catalog_version: int    # POLICY_PREDICATES_VERSION
    evaluations: tuple[RuleEvaluation, ...]        # sortiert, ALLE registrierten Regeln
    policy_outcomes: tuple[PolicyOutcomeRecord, ...]  # sortiert, ALLE evaluierten ACTIVE-Policies
    matched_outcomes: tuple[OutcomeRecord, ...]
    ambiguities: tuple[AmbiguityRecord, ...]
    unevaluable: tuple[UnevaluableRecord, ...]
    conflicting: tuple[ConflictingRecord, ...]
    skipped_policies: tuple[SkippedPolicy, ...]
    limitations: tuple[str, ...]
```

**7.1-Report enthält kein `proposals`-Feld.** ActionProposals werden in 7.2 als Report-Erweiterung eingeführt; die 7.1-Schnittstelle bleibt frei von jeder impliziten Vorschlagserzeugung.

## 4. API-Vertrag

```python
evaluate_policy(
    *,
    policies: Iterable[Policy],
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    conflict_report: ConflictReport | None = None,
    analysis_bindings: Iterable[AnalysisBinding] = (),
) -> DecisionReport
```

- **Read-only:** Die Funktion führt keine Schreiboperation aus, öffnet keine Schreibtransaktion, erzeugt keine Events und persistiert nichts. Sie ist eine reine Funktion über den übergebenen Eingaben.
- **Snapshot-Pfade:**
  - `Snapshot` (Live-Projektion): `snapshot_source="projection"`, `snapshot_sequence = task.last_event_seq` des Snapshots.
  - `ContextObject`/`HistoricalContextObject`: `snapshot_source="event_log"`, `snapshot_sequence = as_of_sequence` (Historical) bzw. der kanonischen Kontext-Sequenz (ContextObject — siehe Abschnitt 11.3 und offenen Punkt O-7.1-2).
- **Fehler:** siehe Abschnitt 14. Die Funktion wirft typisierte Fehler; sie liefert niemals einen partiellen Report.
- **Genau eine Evaluation pro Aufruf:** Die Evaluation läuft task-weit, genau einmal. Es gibt keine implizite Iteration über Items/Relationships.

*Anmerkung:* Der Phase-7-Vertrag fixiert den Funktionsnamen `evaluate_policy` und die Rückgabe `DecisionReport`, überlässt die exakte Signatur aber der Teilphasenspezifikation. Die obige Signatur ist der **Vorschlag** dieses Entwurfs; die Wahl der Parameternamen (`snapshot`, `conflict_report`, `analysis_bindings`) und die Bundling-Form der drei Snapshot-Eingabe-Typen in einem Parameter ist in Abschnitt 18 als offener Punkt O-7.1-1 markiert.

## 5. Predicate-Sicht und interne technische Sicht

### 5.1 Predicate-Sicht (`PolicyAnalysisInput`)

Die Predicate-Sicht ist die **einzige** Datenebene, die Prädikate sehen. Sie ist eine Whitelist-Projektion; alles außerhalb der Whitelist ist für die Policy nicht erreichbar — auch nicht über `params`.

```python
@dataclass(frozen=True)
class PolicyAnalysisInput:
    task_id: str
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int
    task: dict[str, Any]            # Whitelist: task_id, title, status
    items: tuple[dict[str, Any], ...]
    #   item-Whitelist: item_id, task_id, item_type, status
    relationships: tuple[dict[str, Any], ...]
    #   relationship-Whitelist: relationship_id, task_id,
    #     source_item_id, target_item_id, relationship_type, status
    item_evidence: tuple[dict[str, Any], ...]
    #   link-Whitelist: item_id, evidence_id, relation
    evidence: tuple[dict[str, Any], ...]
    #   evidence-Whitelist: evidence_id, task_id, kind
    conflict_report: ConflictReport | None
    analysis_bindings: tuple[AnalysisBinding, ...]
```

**Explizit ausgeschlossen:** `version`, `content_revision`, `created_at`, `updated_at`, `content`, `metadata`, `provenance`, `locator`, `content_hash`, alle Audit-/Technikfelder, Endpoint-Task-Felder der Relationships (`source_item_task_id`/`target_item_task_id`), `relationship_version`, `revoked_at`, `revoked_reason`, `created_by`. Kein Prädikat und kein `params`-Wert kann auf Versions- oder Inhaltsdaten zugreifen.

**Namenshinweis (offener Punkt O-7.1-3):** Der Phase-7-Vertrag benennt das Whitelist-Feld `relationship_type`, während der kanonische Quellname im Core/Phase-6-Vertrag `relation_type` ist (`rsm/core.py` Relationship-Dict, Phase-6-Whitelist). Die Abbildung Quellfeld → Sichtfeld ist bei Implementierungsbeginn zu klären; der **Parametername** der Prädikate bleibt `relation_type` (Abschnitt 6). Beide Namen werden im Dokument dort verwendet, wo der jeweilige Vertrag sie definiert.

### 5.2 Interne technische Sicht (`_TechnicalView`, nicht public)

Parallel zur Predicate-Sicht wird **aus demselben kanonischen Snapshot innerhalb derselben Read-Transaktion** eine interne technische Sicht abgeleitet (vollständige kanonische Projektionen einschließlich `version`, Relationship-Versionen, `last_event_seq`).

- Sie ist **kein** Parameter der Evaluationsfunktionen und für Prädikate **nicht erreichbar**; kein Pfad von `params` in die technische Sicht.
- Beide Sichten stammen aus **einem** konsistenten Snapshot (eine Read-Transaktion im Current-Pfad; der übergebene Context im Historical-Pfad) — identische `snapshot_sequence` garantiert.
- In **7.1** wird die technische Sicht aufgebaut und auf Konsistenz geprüft, aber nicht weiterverwendet (7.2-Bedarf).

## 6. Predicate-Katalog (`POLICY_PREDICATES_VERSION = 1`)

Geschlossenes, versioniertes Vokabular. Jede Katalog-Erweiterung oder -Änderung erfordert einen Versionssprung. Alle Prädikate sind pure Funktionen über der Predicate-Sicht.

### 6.1 Vokabulare (verifiziert gegen `rsm/models.py`)

| Vokabular | Werte | Quelle |
|---|---|---|
| `ItemStatus` | `ACTIVE`, `UNDER_REVIEW`, `CONFIRMED`, `REJECTED`, `INVALIDATED`, `RESOLVED` | `rsm/models.py::ItemStatus` |
| `ItemType` | `FACT`, `HYPOTHESIS`, `DECISION`, `CONSTRAINT`, `OPEN` | `rsm/models.py::ItemType` |
| `EvidenceRelation` | `SUPPORTS`, `CONTRADICTS`, `CONTEXT` | `rsm/models.py::EvidenceRelation` |
| `RelationshipType` | `RELATES_TO`, `DEPENDS_ON`, `REQUIRES`, `CONTRADICTS` | `rsm/models.py::RelationshipType` |
| Relationship-Status | `ACTIVE`, `REVOKED` | `rsm/core.py` (Schema-/Lifecycle-Vertrag) |
| Task-Status | `ACTIVE` | Phase-6-Strukturvertrag (`status == "ACTIVE"`); es gibt keine Task-Status-Transition |
| `analysis_id` | `dependencies`, `impact` | `rsm/models.py::AnalysisResult` |
| `snapshot_source` | `projection`, `event_log` | Phase-3/4-Vertrag |

`item_evidence`-Links besitzen **kein** Lifecycle (`status`-Feld existiert nicht — Phase-6-Befund, `storage.py`-Schema): eine Verknüpfung existiert oder existiert nicht; „aktive Evidence-Verknüpfung" = vorhandener Link-Eintrag.

### 6.2 Parametertypen und -invarianten (für alle Prädikate)

- `type(x) is str` für alle String-Parameter; nicht-leer nach `strip()`; kein Whitespace-Rand.
- `type(x) is int` für ganzzahlige Parameter (bool ausgeschlossen); `float`/`str` → `ValidationError` bei Registrierung.
- Listen/Tupel-Parameter (`relation_types`): Sequenz von `str`, Duplikate werden bei Registrierung **sortiert dedupliziert** (kanonische Normalisierung); leere Sequenz → `ValidationError`.
- Unbekannte Parameter (außerhalb der Parameterspezifikation des Prädikats) → `ValidationError` bei Registrierung.
- `params` selbst: `dict` mit `str`-Keys, JSON-Invarianten (Abschnitt 10).

### 6.3 Katalog im Detail

#### `item_status_is` — `subject="item"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `item_id` | `str` | nicht-leer |
| `status` | `str` | `ItemStatus`-Vokabular |

- **Semantik:** Ein Item mit `item_id == params.item_id` hat `status == params.status`.
- **SATISFIED:** Item existiert in der Predicate-Sicht und `item.status == params.status`.
- **NOT_SATISFIED:** Item existiert und `item.status != params.status`.
- **NOT_EVALUABLE:** kein Item mit `item_id` in der Predicate-Sicht (unbekannte ID oder Task-fremde ID — für die Engine nicht unterscheidbar, Phase-7-Vertrag §5.1).
- **Fehler:** Parameterverstoß → `ValidationError` bei Registrierung. Kein Laufzeitfehler.

#### `item_type_is` — `subject="item"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `item_id` | `str` | nicht-leer |
| `item_type` | `str` | `ItemType`-Vokabular |

- **Semantik:** Item mit `item_id` hat `item_type == params.item_type`.
- **SATISFIED/NOT_SATISFIED/NOT_EVALUABLE:** analog `item_status_is` (Existenz → Vergleich).

#### `item_has_relation` — `subject="item"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `item_id` | `str` | nicht-leer |
| `relation_type` | `str` | `RelationshipType`-Vokabular |
| `direction` | `str` | `{"source","target","any"}` |

- **Semantik:** Das Item ist Endpunkt einer **`ACTIVE`** Relationship des Typs `params.relation_type`. `direction="source"` → `source_item_id == item_id`; `"target"` → `target_item_id == item_id`; `"any"` → eines von beiden. `REVOKED`-Relationships werden nie gezählt.
- **SATISFIED:** Item existiert **und** mindestens eine passende ACTIVE-Relationship existiert.
- **NOT_SATISFIED:** Item existiert, aber keine passende ACTIVE-Relationship (vorhandene REVOKED-Relationships oder andere Typen/Richtungen ändern daran nichts).
- **NOT_EVALUABLE:** Item existiert nicht in der Predicate-Sicht.
- **Fehler:** `direction`/`relation_type` außerhalb der Vokabulare → `ValidationError` bei Registrierung.

#### `item_has_evidence_relation` — `subject="item"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `item_id` | `str` | nicht-leer |
| `relation` | `str` | `EvidenceRelation`-Vokabular |

- **Semantik:** Ein `item_evidence`-Link mit `item_id == params.item_id` und `relation == params.relation` existiert. Da Links kein Lifecycle haben, zählt jeder vorhandene Eintrag (Phase-6-Befund).
- **SATISFIED:** Item existiert **und** ein passender Link existiert.
- **NOT_SATISFIED:** Item existiert, aber kein passender Link.
- **NOT_EVALUABLE:** Item existiert nicht in der Predicate-Sicht.
- **Hinweis:** Die Existenz des referenzierten `evidence_id` wird **nicht** geprüft — das Prädikat bewertet ausschließlich die Verknüpfung, nicht die Evidenzgüte (kein implizites „Evidence bedeutet Bestätigung").
- **Fehler:** `relation` außerhalb des Vokabulars → `ValidationError` bei Registrierung.

#### `relationship_status_is` — `subject="relationship"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `relationship_id` | `str` | nicht-leer |
| `status` | `str` | `{"ACTIVE","REVOKED"}` |

- **Semantik:** Relationship mit `relationship_id` hat `status == params.status`.
- **SATISFIED/NOT_SATISFIED/NOT_EVALUABLE:** analog `item_status_is`.

#### `task_status_is` — `subject="task"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `status` | `str` | Task-Status-Vokabular `{"ACTIVE"}` |

- **Semantik:** Der Task der Predicate-Sicht hat `task.status == params.status`.
- **SATISFIED:** `task.status == params.status`. **NOT_SATISFIED:** `task.status != params.status` (derzeit nicht erreichbar, falls `status != "ACTIVE"` durch Validierung ausgeschlossen ist — der Zustand bleibt für Katalog-Stabilität definiert). **NOT_EVALUABLE:** nicht erreichbar — der Task ist immer Teil der Sicht.
- **Fehler:** `status` außerhalb des Task-Vokabulars → `ValidationError` bei Registrierung.

#### `conflict_finding_exists` — `subject="conflict"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `conflict_kind` | `str` | nicht-leer |
| `item_id` | `str` | optional, nicht-leer |

- **Semantik:** `conflict_report` enthält einen `ConflictFinding` mit `conflict_kind == params.conflict_kind`; bei optionalem `item_id` zusätzlich `params.item_id ∈ finding.item_ids`. Es wird **ausschließlich** auf `conflict_kind` (und `item_ids`) gematcht — keine Interpretation weiterer Felder.
- **SATISFIED:** `conflict_report` vorhanden **und** passender Befund existiert.
- **NOT_SATISFIED:** `conflict_report` vorhanden, aber kein passender Befund.
- **NOT_EVALUABLE:** `conflict_report is None` (optionale Analyse nicht übergeben — Phase-7-Vertrag §8.1).
- **Fehler:** Parameterverstoß → `ValidationError` bei Registrierung; `conflict_report`-Provenienz-Verletzung → `ValidationError` bei Eingabevalidierung (Abschnitt 12.1).

#### `impact_candidate_exists` — `subject="analysis"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `analysis_ref` | `str` | nicht-leer; muss eine `AnalysisBinding.analysis_ref` referenzieren |
| `relation_types` | `tuple[str,...]`/`list[str]` | optional; Werte aus `RelationshipType`-Vokabular; leer → `ValidationError` |

- **Semantik (verbindlich aus Phase-7-Vertrag §8.4):** Die referenzierte `AnalysisBinding` muss `analysis_id="impact"` tragen (sonst Fall B → `NOT_EVALUABLE`); `result.results` wird auf `ImpactResult`-Treffer geprüft. Ein Eintrag ist Kandidat, wenn ohne `relation_types` jede Zeile zählt, mit `relation_types` mindestens eine Relationship in `path_relationship_ids` den geforderten Typ trägt (Auflösung über Predicate-Sicht `relationships`, `relationship_id` → Relationship-Typ-Feld).
- **SATISFIED:** mindestens ein passender Kandidat — auch bei `complete=False` (Existenz ist bewiesen).
- **NOT_SATISFIED:** `complete=True` und kein Kandidat.
- **NOT_EVALUABLE:** `analysis_ref` nicht gebunden (Fall C); Binding mit `analysis_id != "impact"` (Fall B); kein Kandidat bei `complete=False` (Unvollständigkeit widerlegt Abwesenheit nicht).
- **Fehler:** Parameter-/Binding-Strukturverletzung → `ValidationError` (Fall A, §12).

#### `dependency_distance_lte` — `subject="analysis"`

| Parameter | Typ | Erlaubte Werte |
|---|---|---|
| `analysis_ref` | `str` | nicht-leer; muss eine `AnalysisBinding.analysis_ref` referenzieren |
| `max_depth` | `int` | `type is int`, `≥ 0` (bool ausgeschlossen) |

- **Semantik (verbindlich aus Phase-7-Vertrag §8.4):** Binding muss `analysis_id="dependencies"` tragen (sonst Fall B → `NOT_EVALUABLE`); `SATISFIED`, wenn mindestens ein `DependencyResult` mit `distance ≤ max_depth` existiert. `max_depth=0` ist formal gültig und kann nie `SATISFIED` werden.
- **SATISFIED:** Treffer vorhanden — auch bei `complete=False`.
- **NOT_SATISFIED:** `complete=True` und kein `DependencyResult` mit `distance ≤ max_depth`.
- **NOT_EVALUABLE:** `analysis_ref` nicht gebunden; falscher `analysis_id`; kein Treffer bei `complete=False`.
- **Fehler:** Parameter-/Binding-Strukturverletzung → `ValidationError` (Fall A).

### 6.4 Subjekt-Tabelle

| `subject`-Wert | Erlaubte Prädikate |
|---|---|
| `task` | `task_status_is` |
| `item` | `item_status_is`, `item_type_is`, `item_has_relation`, `item_has_evidence_relation` |
| `relationship` | `relationship_status_is` |
| `conflict` | `conflict_finding_exists` |
| `analysis` | `impact_candidate_exists`, `dependency_distance_lte` |

`subject` muss exakt dem deklarierten Prädikat-`subject` entsprechen → sonst `ValidationError` bei Registrierung. Die erlaubten `subject`-Werte sind exakt `{"task","item","relationship","conflict","analysis"}`.

## 7. Subject-Semantik und Task-Isolation

- **Evaluationsdomäne:** Genau eine Task pro Evaluation; keine implizite Iteration.
- **Konkrete Referenzen:** alle Entitätsbezüge über explizite IDs in `params`; keine Variablenbindung, keine implizite Suche, kein impliziter Quantor, kein Entity-Vergleich innerhalb einer Regel.
- **Existenzregel (verbindlich, Phase-7-Vertrag §5.1):**

  | Referenzsituation | Condition-Zustand |
  |---|---|
  | referenzierte Entität existiert nicht im übergebenen Snapshot (unbekannte ID **oder** Task-fremde ID — für die Engine nicht unterscheidbar) | `NOT_EVALUABLE` |
  | Entität gehört zum Task, erfüllt die Bedingung nicht | `NOT_SATISFIED` |
  | Entität gehört zum Task und erfüllt die Bedingung | `SATISFIED` |

- **Task-Isolation:** Die Predicate-Sicht enthält ausschließlich Entitäten der evaluierten Task. Die Engine lädt keine fremden Task-Zustände nach. Task-fremde Referenzen sind **immer** `NOT_EVALUABLE`, niemals `NOT_SATISFIED`/`SATISFIED`.
- **Task-Konsistenz der Sicht:** alle Einträge der Predicate-Sicht tragen `task_id == evaluierte Task` (durch die Snapshot-/Context-Strukturvalidierung abgesichert); ein verletzender Eintrag ist ein Integritätsproblem → `IntegrityViolation` (Snapshot-Daten), nicht `NOT_EVALUABLE`.

## 8. Auswertungssemantik

### 8.1 Evaluationsablauf (verbindliche Reihenfolge)

1. Parameter-Grundtypen prüfen.
2. `policies` vollständig materialisieren (`tuple(policies)`) — Iterator-/Materialisierungsfehler → `ValidationError`.
3. Sämtliche Policies/Regeln validieren und registrieren (einmaliges Lesen aller Felder, defensive Normalisierung — Abschnitt 15).
4. Snapshot/Context laden und auf Struktur + JSON-Invarianten prüfen.
5. Predicate-Sicht + technische Sicht aus demselben Snapshot ableiten.
6. `conflict_report`/`analysis_bindings` auf Provenienz und Struktur prüfen (Abschnitt 12).
7. Evaluation: Policies sortiert nach `(policy_id, policy_version)`; innerhalb: Regeln sortiert nach `(rule_id, rule_version)`. **`priority` ist kein Sortierkriterium.**
8. Je Regel: Conditions in deklarierter Reihenfolge evaluieren → `condition_states` → Regel-Ergebnis (8.2) → `RuleEvaluation`-Eintrag.
9. `DecisionReport` montieren und `report_id` berechnen (Abschnitt 13).

### 8.2 Vierwertige Logic und Aggregationsfunktion

Jede `PolicyCondition` evaluiert zu genau einem Zustand: `SATISFIED`, `NOT_SATISFIED`, `NOT_EVALUABLE`, `CONFLICTING`.

**Aggregationsfunktion (verbindlich, eigenständig testbar):**

```python
def aggregate_condition_states(
    condition_states: tuple[Literal["SATISFIED","NOT_SATISFIED","NOT_EVALUABLE","CONFLICTING"], ...]
) -> Literal["SATISFIED","NOT_SATISFIED","NOT_EVALUABLE","CONFLICTING"]
```

Vorrangregel: **`CONFLICTING` > `NOT_SATISFIED` > `NOT_EVALUABLE` > `SATISFIED`**.

| Condition-Zustände (Menge) | Regel-Ergebnis | Begründung |
|---|---|---|
| enthält `CONFLICTING` | `CONFLICTING` | Integritätsproblem dominiert |
| sonst enthält `NOT_SATISFIED` | `NOT_SATISFIED` | Konjunktion nachweislich falsch — Known-False dominiert Unknown |
| sonst enthält `NOT_EVALUABLE` | `NOT_EVALUABLE` | keine Falschheit bewiesen, aber Unbestimmtheit vorhanden |
| sonst (nur `SATISFIED`) | `SATISFIED` | alle Bedingungen erfüllt |

- Die Reihenfolge der Conditions beeinflusst nur die Reihenfolge der `condition_states`-Einträge im Report, **nicht** das Ergebnis.
- Leere `conditions` sind durch `ValidationError` bei Registrierung ausgeschlossen — der Fall ist nicht erreichbar.
- **`CONFLICTING` in 7.1:** kein regulärer Erzeugungspfad; reservierter defensiver Zustand für künftige Katalog-Erweiterungen/Integritätskonflikte. `CONFLICTING`-Regeln werden wie `NOT_EVALUABLE` behandelt: kein Outcome, Eintrag in `conflicting`.
- **Vollständige Wahrheitstabelle:** Für n Conditions existieren 4ⁿ Kombinationen; die Aggregation hängt nur von der **Menge** der vorkommenden Zustände ab (nicht von Häufigkeit oder Reihenfolge). Die Testmatrix (Abschnitt 16) prüft die Aggregationsfunktion über repräsentativen Kombinationen aller vier Zustände, einschließlich Mehrfach-Vorkommen und Permutationen.

### 8.3 Regel- und Policy-Ebene

- **`SATISFIED`-Regel:** ihr `outcome` wird als Outcome-Kandidat gemeldet; `RuleEvaluation.outcome = outcome`, `rule_result="SATISFIED"`.
- **`NOT_SATISFIED`/`NOT_EVALUABLE`/`CONFLICTING`-Regel:** `outcome=None` im `RuleEvaluation`; kein Outcome-Beitrag.
- **Policy-Level `NO_MATCHING_RULE`:** für jede evaluierte `ACTIVE`-Policy mit **keiner** `SATISFIED`-Regel wird ein `PolicyOutcomeRecord` mit `policy_outcome="NO_MATCHING_RULE"` und leerer `satisfied_rule_ids`-Menge erzeugt — unabhängig davon, ob Regeln `NOT_SATISFIED`/`NOT_EVALUABLE`/`CONFLICTING` sind. `NO_MATCHING_RULE` ist **nur** ein `policy_outcome`-Wert, niemals ein `rule_result`.
- **Genau eine `SATISFIED`-Regel in einer Policy:** `policy_outcome = ihr outcome`.
- **Mehrere `SATISFIED`-Regeln, gleiches `outcome`:** `policy_outcome = outcome`, `matched_rule_refs` enthält alle.
- **Mehrere `SATISFIED`-Regeln, verschiedene `outcome`s:** `policy_outcome="AMBIGUOUS_RULE_SET"` auf **Policy-Ebene** — kein Outcome gewählt; alle Kandidaten mit Provenienz in `matched_rule_refs`/`AmbiguityRecord(scope="POLICY")`.
- **`NO_ACTION`:** gilt als Outcome-Kandidat wie jeder andere (`policy_outcome="NO_ACTION"`, `matched_outcomes` enthält ihn); erzeugt in 7.1 nur Report-Einträge.

### 8.4 Outcome-Vokabular

`outcome ∈ {"REVIEW_SUGGESTED", "CONFIRM_SUGGESTED", "REJECT_SUGGESTED", "INVALIDATE_SUGGESTED", "RESOLVE_SUGGESTED", "NO_ACTION"}` — reine Bewertungssemantik, kein Outcome ist eine Anweisung. Die einzige autoritative Abbildung Outcome→Aktion steht im Phase-7-Vertrag §10.3 und gehört zu 7.2; in 7.1 wird sie **nicht** angewendet.

### 8.5 Outcome-Auflösung über Policies (verbindlich, Phase-7-Vertrag §7.4)

- **Alle `ACTIVE`-Policies werden gemeinsam ausgewertet**; `RETIRED`-Policies sind als `skipped_policies` ausgeschlossen und nehmen nicht teil.
- **Gleiche Policy-Level-Outcomes über mehrere Policies:** ein gemeinsamer `OutcomeRecord`; `matched_outcomes` enthält die aggregierten `(policy_id, policy_version, rule_id, rule_version, outcome, priority)`-Provenanzen — vollständig, nichts zusammengefasst.
- **Unterschiedliche Outcomes (zwischen Policies oder bereits auf Policy-Ebene `AMBIGUOUS_RULE_SET`):** `AMBIGUOUS_RULE_SET` auf **Report-Ebene** (`AmbiguityRecord(scope="REPORT")`) — keine Gewinnerregel, kein implizites Ranking; `priority` ist ein Datenfeld und löst keine Mehrdeutigkeit auf.
- **`NO_ACTION` vs. Aktions-Outcome:** Kombination ist `AMBIGUOUS_RULE_SET` (keine stille Dominanz).
- **Alle Policies `NO_MATCHING_RULE`:** `matched_outcomes` bleibt leer; dokumentiert ausschließlich über `policy_outcomes` — kein report-weites `NO_MATCHING_RULE` ohne Policy-Bezug.
- Erweiterte Kombinationen und explizite Konfliktauflösung: **Phase 7.5**.

## 9. `PolicyAnalysisInput`-Aufbau und technische Sicht

- Die Predicate-Sicht wird pro Aufruf frisch aus dem übergebenen Snapshot/Context aufgebaut; sie ist `frozen` und wird den Prädikaten als lesende Sicht übergeben.
- Whitelist-Felder und -Ausschlüsse exakt nach Abschnitt 5.1; die Projektion ist Teil des versionierten Katalogvertrags — eine Erweiterung erfordert einen `POLICY_PREDICATES_VERSION`-Sprung.
- Die technische Sicht enthält die vollständigen kanonischen Projektionen (inkl. `version`, Relationship-Versionen, `last_event_seq`) aus demselben Snapshot; sie wird in 7.1 nur auf Vorhandensein und interne Konsistenz (`snapshot_sequence`-Gleichheit mit der Predicate-Sicht) geprüft.
- **Historical-Pfad** (`ContextObject`/`HistoricalContextObject`): beide Sichten aus dem rekonstruierten Kontext; `snapshot_source="event_log"`; `snapshot_sequence` = `as_of_sequence` (Historical) bzw. kanonische Kontext-Sequenz (ContextObject). Die fachliche Aussagekraft historischer Versionsfelder entspricht der Replay-Semantik der Phasen 3/4 — keine neue Zusicherung.
- **Ausführbarkeitsgrenze:** 7.1 erzeugt keinerlei Vorschläge; die Unterscheidung historisch/aktuell ist für den DecisionReport nur über `snapshot_source`/`snapshot_sequence` relevant (Provenienz, nicht Ausführbarkeit).

## 10. Defensive Registrierung und Mutabilitäts-Isolation

`frozen=True` schützt nicht vor Mutation verschachtelter `params`-Dicts, `conditions`-Listen oder `rules`-Tuples. Daher verbindlich:

- **Vollständige Strukturvalidierung bei Registrierung** (vor jeder Evaluation): alle Felder, exakte Typen (`type is str`/`type is int`, bool ausgeschlossen), `params`-Verträge je Prädikat (Abschnitt 6), JSON-Invarianten (keine `bool`-als-`int`, endliche floats, `str`-Keys, keine Zyklen in `params`), Eindeutigkeit `(policy_id, policy_version)` und `(rule_id, rule_version)` pro Policy.
- **Defensive Kopie/Normalisierung:** Die Engine materialisiert die Policy-Struktur in eine interne, isolierte kanonische Form (Deepcopy + Whitelist-Kanonisierung der `params`, analog Phase-6-Mechanismus). Mutation des Aufrufer-Objekts nach der Übergabe beeinflusst die Evaluation **nicht**.
- **Read-only während Evaluation:** Prädikate erhalten nur lesende Sichten; `params` werden nicht verändert; registrierte Policies sind über den Evaluationszeitraum konstant.
- **Evaluationsdaten-Isolation:** `PolicyAnalysisInput` wird pro Aufruf frisch aufgebaut; `RuleEvaluation`-Einträge sind unveränderlich.
- **Kanonische `params`-Normalisierung:** `relation_types` wird sortiert dedupliziert; `params`-Dicts werden für Report-/ID-Zwecke kanonisch serialisiert (Abschnitt 13).

## 11. Provenienzprüfung der Analyse-Inputs

### 11.1 `ConflictReport` (verifizierte Felder: `rsm/models.py`)

`ConflictReport` trägt `task_id`, `snapshot_source ∈ {"projection","event_log"}`, `snapshot_sequence`, `findings`. `ConflictFinding` trägt `conflict_kind`, `detection_basis`, `item_ids`, `relationship_ids`, `evidence_ids`, `context_evidence_ids`, `rule_id`, `rule_version`, `explanation`.

Anforderungen bei Übergabe:

- `task_id == evaluierte Task` → sonst `ValidationError`.
- `snapshot_sequence == snapshot_sequence` der Evaluation → sonst `ValidationError` („Analyse stammt aus anderem Snapshot").
- `snapshot_source` übereinstimmend → sonst `ValidationError`.
- `findings` strukturell gegen die verifizierten Felder geprüft (Exaktheit der Feldmenge, kanonisch sortierte/deduplizierte ID-Tupel, `explanation` nicht leer) → Verstoß `ValidationError`.
- Fehlt `conflict_report`, sind `conflict_finding_exists`-Prädikate `NOT_EVALUABLE`.

### 11.2 `AnalysisBinding` und `AnalysisResult` (verifizierte Felder: `rsm/models.py`)

`AnalysisResult` enthält **kein** `task_id` und **keine** `snapshot_sequence` — die Provenienz ist caller-deklariert und nicht verifizierbar (dokumentierte Einschränkung, kein stiller Fallback).

**Prüfungen bei Übergabe (Fall A → `ValidationError`):**

- `analysis_ref`-Eindeutigkeit innerhalb des Aufrufs.
- `result.analysis_id == analysis_id`; `result.start_item_id == start_item_id`.
- `task_id`/`snapshot_source`/`snapshot_sequence` konsistent mit der Evaluation.
- `results`-Inhalte strukturell gegen den Phase-5-Vertrag: `dependencies` → `DependencyResult` (`item_id`, `distance`, `path_item_ids`, `path_relationship_ids`); `impact` → `ImpactResult` (`affected_item_id`, `distance`, `path_item_ids`, `path_relationship_ids`); `distance` ist `type is int` und ≥ 1.
- Jeder `path_relationship_ids`-Eintrag muss eine Relationship des übergebenen Snapshots referenzieren → sonst `ValidationError`.
- `complete` ist `type is bool`.

**Nicht prüfbar:** ob `result` tatsächlich aus dem deklarierten Snapshot berechnet wurde — Binding bleibt caller-deklarierte Aussage (Phase-7-Vertrag §8.2, dokumentierte Grenze; O6 offen).

**Fall B/C (keine Eingabefehler):** gültiges Binding mit falschem `analysis_id` für das Prädikat bzw. fehlende/ungebundene Analyse → `NOT_EVALUABLE` der Condition (Abschnitt 6.3).

### 11.3 Kanonische Serialisierung und JSON-Invarianten

- Alle Snapshot-Daten und `AnalysisBinding`-Inhalte unterliegen den JSON-Invarianten der Phasen 5/6 (exakte Typen, keine `bool`-als-`int`, endliche floats, `str`-Keys, keine Zyklen): Verstoß → `IntegrityViolation` (Snapshot-Daten) bzw. `ValidationError` (Policy-/Binding-Eingaben).
- Kanonische Serialisierung für Report-IDs: `json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=False)` über eine rein JSON-kompatible Struktur, danach SHA-256 über UTF-8 — der verifizierte Phase-5/6-Mechanismus (`rsm/core.py::_json`/`_request_hash`). Dataclass-/NamedTuple-Werte werden vorher in äquivalente Dicts/Tupel→Listen überführt; die Umwandlung ist Teil des Vertrags.

## 12. Fehlerverhalten (7.1-Ausschnitt)

| Situation | Fehler |
|---|---|
| `policies` nicht iterierbar / Materialisierung schlägt fehl / Iterator wirft | `ValidationError` |
| Policy/Rule-Vertragsverletzung (unbekanntes Prädikat, `subject`-Mismatch, falsche/fehlende Parameter, doppelte `(policy_id, policy_version)` oder `(rule_id, rule_version)`, `policy_version`/`rule_version` nicht `type is int` oder < 1, `priority` nicht `type is int` oder < 1, leere `description`, ungültiger `outcome`, leere `conditions`, ungültiger `status`) | `ValidationError` **vor** Evaluation |
| `params`-JSON-Invariantenverstoß (Zyklus, `bool`-als-`int`, nicht-endlicher float, Nicht-`str`-Key) | `ValidationError` bei Registrierung |
| `AnalysisBinding`-Inkonsistenz (Fall A, §11.2) | `ValidationError` |
| `conflict_report`-Provenienz-/Strukturverstoß (§11.1) | `ValidationError` |
| Beschädigter Snapshot/Context (Phase-5/6-Spektrum) | `IntegrityViolation` |
| `task_id`/Parameter falschen Typs; `snapshot` kein anerkannter Eingabetyp | `ValidationError` |
| Unbekannte Task (Current-Pfad) | `TaskNotFound` |
| Fehler innerhalb der Policy-Auswertung (Prädikat-Katalog-Bug, unerwartete Exception in reinen Funktionen) | `PolicyEvaluationError` (trägt `policy_id`/`policy_version`/`rule_id`/`rule_version`, `raise ... from exc`) — **bricht die Gesamtevaluation ab, kein Teilreport** |

**Fehlende Informationen sind keine Fehler, sondern `NOT_EVALUABLE`** — die Engine ergänzt nichts und leitet aus Abwesenheit keine positiven Schlussfolgerungen ab. Eine fehlerhafte Policy verhindert jeden Report (kein partieller, scheinbar erfolgreicher `DecisionReport`).

## 13. `DecisionReport` und `report_id`

### 13.1 Report-Montage

- `evaluations`: **alle** registrierten Regeln (ACTIVE- und RETIRED-Policies — RETIRED-Regeln erscheinen nicht in `evaluations`, sondern nur in `skipped_policies`; `evaluations` enthält ausschließlich Rules evaluierter Policies), sortiert nach `(policy_id, policy_version, rule_id, rule_version)`.
- `policy_outcomes`: sortiert nach `(policy_id, policy_version)`; enthält jeden ACTIVE-Eintrag.
- `matched_outcomes`, `ambiguities`, `unevaluable`, `conflicting`, `skipped_policies`: deterministisch sortiert (IDs, dann `rule_version`, dann `reason`/`explanation` als letztes Kriterium).
- `limitations` enthält standardmäßig: „keine automatische Konfliktauflösung", „keine aktionsvorschlagende Komponente in 7.1", „Vorschläge sind nicht freigegeben" (soweit zutreffend — in 7.1 gibt es keine Vorschläge; der Eintrag dokumentiert die Abwesenenz).
- `policy_set`: sortierte `(policy_id, policy_version, status)`-Tupel **aller** übergebenen Policies inkl. RETIRED.

### 13.2 `report_id` (deterministisch)

`report_id` = SHA-256 über die kanonische Serialisierung eines expliziten **Eingabe-Dokuments** (Phase-7-Vertrag §9.3, übernommen):

```python
report_id_input = {
    "decision_report": { ... },   # vollständiger Report-Inhalt OHNE report_id
    "conflict_report": <kanonisiertes ConflictReport | None>,
    "analysis_bindings": [ <kanonische Bindings inkl. result-Inhalte> ],
    "predicate_catalog_version": POLICY_PREDICATES_VERSION,
}
```

- `decision_report`: alle Felder des `DecisionReport` außer `report_id` — inkl. `evaluations` mit kanonischen `params` in `condition_states`.
- `conflict_report`: vollständiger kanonischer Inhalt oder `null`.
- `analysis_bindings`: alle übergebenen Bindings inkl. vollständigem `result`-Inhalt; Reihenfolge sortiert nach `analysis_ref`.
- `predicate_catalog_version`: `POLICY_PREDICATES_VERSION`.
- **Ausgeschlossen:** Laufzeit-Objektidentitäten, Speicheradressen, Dict-Einfügereihenfolge (`sort_keys` neutralisiert), Tuple-vs-List-Unterschiede (kanonisch Listen), `report_id` selbst, nicht entscheidungsrelevante Metadaten.
- **Invariante:** gleiche entscheidungsrelevante Eingaben → gleiche `report_id`; geänderte `policy_version`, geänderte `params`, geänderte Analyse-Inputs oder geänderte `predicate_catalog_version` → andere `report_id`.

## 14. Determinismus und Reproduzierbarkeit

- `policies` wird genau einmal materialisiert; alle Felder werden einmalig gelesen (Property-Grenze wie Phase 6 dokumentiert).
- Evaluationsreihenfolge strikt `(policy_id, policy_version)` → `(rule_id, rule_version)`; `priority` ist reines Datenfeld.
- Prädikate sind pure Funktionen; keine impliziten Defaults; `NOT_EVALUABLE`/`CONFLICTING` immer reported.
- `AMBIGUOUS_RULE_SET` erzeugt kein Outcome — die Mehrdeutigkeit ist das Ergebnis.
- **Reproduzierbarkeit** erfordert: Snapshot (bzw. `HistoricalContextObject`), identische `(policy_id, policy_version)`-Menge, identische Analyse-Inputs mit gleicher `snapshot_sequence`/`snapshot_source`, gleiche `POLICY_PREDICATES_VERSION`. `AnalysisResult`-Reproduktion erfordert die erneute Phase-5-Analyse mit demselben Snapshot — die Binding allein garantiert sie nicht (dokumentierte Grenze).
- **Read-only-Nachweis:** wiederholte Evaluation mit identischen Eingaben liefert identische Reports; `verify_replay` bleibt unberührt; keine Writes.

## 15. Testmatrix (Phase 7.1)

Jeder Fall besitzt eine eindeutige erwartete Invariante. „→" trennt Szenario von Erwartung.

| Bereich | Szenario | Erwartete Invariante |
|---|---|---|
| Materialisierung | `policies` ist Generator, der Exception wirft | `ValidationError`, kein Report |
| Materialisierung | `policies=None` / nicht iterierbar | `ValidationError` |
| Registrierung | unbekanntes `predicate` | `ValidationError` vor Evaluation |
| Registrierung | `subject`-Mismatch (z. B. `task_status_is` mit `subject="item"`) | `ValidationError` |
| Registrierung | fehlender Pflichtparameter / unbekannter Zusatzparameter | `ValidationError` |
| Registrierung | `item_status_is.status` außerhalb `ItemStatus`-Vokabular | `ValidationError` |
| Registrierung | `item_has_relation.direction` nicht in `{source,target,any}` | `ValidationError` |
| Registrierung | `dependency_distance_lte.max_depth=True` (bool) / `-1` / `1.5` | `ValidationError` |
| Registrierung | `impact_candidate_exists.relation_types=[]` / `["BOGUS"]` | `ValidationError` |
| Registrierung | `priority=True` / `1.5` / `"hoch"` / `0` | `ValidationError` (`type is int`, ≥ 1) |
| Registrierung | `policy_version=True` / `0` / `rule_version="1"` | `ValidationError` |
| Registrierung | doppelte `(policy_id, policy_version)`; doppelte `(rule_id, rule_version)` in einer Policy | `ValidationError` |
| Registrierung | `rule_id` in verschiedenen `policy_version`s wiederverwendet | akzeptiert |
| Registrierung | leere `conditions` / leere `description` / ungültiger `outcome` / `status="X"` | `ValidationError` |
| Registrierung | `params` mit Zyklus / `float('nan')` / Nicht-`str`-Key / `True` als int-Wert | `ValidationError` |
| Isolation | Aufrufer mutiert `params`/`conditions`/`rules` nach Übergabe | Evaluation unverändert (defensive Kopie) |
| Isolation | verschachtelte mutierbare `params` (Dict in List in Dict) | Evaluation unverändert |
| RETIRED | `status="RETIRED"` | in `skipped_policies`, nicht in `evaluations`/`policy_outcomes`, nimmt nicht an Outcome-Auflösung teil |
| Prädikat | `item_status_is` auf existierendes Item, Status gleich/ungleich | `SATISFIED`/`NOT_SATISFIED` |
| Prädikat | `item_status_is` auf nicht-existierende `item_id` | `NOT_EVALUABLE` |
| Prädikat | `item_status_is` auf `item_id` einer anderen Task | `NOT_EVALUABLE` (Task-Isolation) |
| Prädikat | `item_has_relation` direction=source/target/any, ACTIVE vs. REVOKED | jeweilige Semantik; REVOKED zählt nie |
| Prädikat | `item_has_evidence_relation` mit/ohne Link; relation-Werte | `SATISFIED`/`NOT_SATISFIED`; Evidence-Existenz nicht geprüft |
| Prädikat | `relationship_status_is` ACTIVE/REVOKED/unbekannt | jeweilige Semantik |
| Prädikat | `task_status_is` status="ACTIVE" | `SATISFIED` (nur Wert des Vokabulars) |
| Prädikat | `conflict_finding_exists` ohne `conflict_report` | `NOT_EVALUABLE` |
| Prädikat | `conflict_finding_exists` mit Report, passender/nicht-passender Befund, optional `item_id` | `SATISFIED`/`NOT_SATISFIED` |
| Aggregation | `aggregate_condition_states` über allen Kombinationen aus {S,N,E,C} (repräsentativ: Einzelzustände, Paare, Drilling, Permutationen, Mehrfach-Vorkommen) | exakt die Wahrheitstabelle 8.2; Priorität C>N>E>S |
| Aggregation | Regel mit 2 Conditions: [SATISFIED, NOT_EVALUABLE] vs. [NOT_EVALUABLE, SATISFIED] | identisches Regel-Ergebnis `NOT_EVALUABLE`; `condition_states`-Reihenfolge = deklarierte |
| Regel | `SATISFIED`-Regel | `rule_result=SATISFIED`, `outcome` gesetzt |
| Regel | Regel mit einem `NOT_SATISFIED` und einem `NOT_EVALUABLE` | `NOT_SATISFIED` (Known-False dominiert) |
| Regel | Regel nur mit `NOT_EVALUABLE`/`CONFLICTING` | `NOT_EVALUABLE`/`CONFLICTING`, `outcome=None` |
| Policy-Level | Policy ohne `SATISFIED`-Regel (nur NOT_SATISFIED/NOT_EVALUABLE) | `policy_outcome=NO_MATCHING_RULE`, leere `satisfied_rule_ids`; `NOT_SATISFIED`-Regel ist **kein** `NO_MATCHING_RULE` |
| Policy-Level | zwei SATISFIED-Regeln gleiches outcome | ein `policy_outcome`, beide in `matched_rule_refs` |
| Policy-Level | zwei SATISFIED-Regeln verschiedene outcomes | `policy_outcome=AMBIGUOUS_RULE_SET`, `AmbiguityRecord(scope="POLICY")` |
| Multi-Policy | zwei Policies gleiches Outcome | ein `OutcomeRecord`, vollständige Provenanz |
| Multi-Policy | zwei Policies verschiedene Outcomes | `AMBIGUOUS_RULE_SET` Report-Ebene, keine Gewinnerregel |
| Multi-Policy | `NO_ACTION` + Aktions-Outcome | `AMBIGUOUS_RULE_SET` (keine stille Dominanz) |
| Multi-Policy | alle Policies `NO_MATCHING_RULE` | `matched_outcomes` leer; nur `policy_outcomes`-Einträge |
| Analysis | `analysis_ref` ohne Binding (Fall C) | `NOT_EVALUABLE` |
| Analysis | Binding mit `result.analysis_id` ≠ Binding-`analysis_id` (Fall A) | `ValidationError` |
| Analysis | gültiges Binding, `analysis_id="dependencies"` für `impact_candidate_exists` (Fall B) | `NOT_EVALUABLE` |
| Analysis | `results`-Eintrag falschen Dataclass-Typs / `distance` kein `int ≥ 1` / `path_relationship_ids` ohne Snapshot-Bezug | `ValidationError` (Fall A) |
| Analysis | `impact_candidate_exists` ohne/mit `relation_types` | Filter über `path_relationship_ids` → Relationship-Typ-Auflösung via Predicate-Sicht |
| Analysis | `impact_candidate_exists`/`dependency_distance_lte` mit `complete=False` ohne Treffer | `NOT_EVALUABLE` (kein `NOT_SATISFIED`-Default) |
| Analysis | gleiche Prädikate mit `complete=False` **mit** Treffer | `SATISFIED` |
| Analysis | `dependency_distance_lte` mit `max_depth=0` / leeres `results` + `complete=True` | `NOT_SATISFIED` |
| Conflict | `conflict_report.task_id`/`snapshot_sequence`/`snapshot_source`-Mismatch | `ValidationError` |
| Determinismus | gleiche Eingaben, andere `policies`-Reihenfolge | identischer `report_id` |
| Determinismus | `priority`-Werte variiert | identisches Outcome-Verhalten; `priority` nur reported |
| report_id | geänderte `policy_version` / `params` / Analyse-Inputs / `predicate_catalog_version` | jeweils andere `report_id` |
| Read-only | wiederholte Evaluation; `verify_replay` danach | identischer Report; Replay konsistent; keine Writes |
| Fehler | Prädikat wirft unerwartete Exception (simuliert) | `PolicyEvaluationError` mit Policy-/Rule-Provenienz; kein Report |
| Historisch | `HistoricalContextObject`-Pfad | identische Bewertung; `snapshot_source="event_log"` |

## 16. Abnahmekriterien

1. **Rückführbarkeit:** jedes `RuleEvaluation` referenziert `(policy_id, policy_version, rule_id, rule_version)` + `condition_states`; jedes Policy-/Outcome-Ergebnis trägt vollständige Provenienz.
2. **Determinismus:** gleiche Eingaben + gleiche Policy-Versionen → gleicher Report (kanonische Sortierung, registrierte Reihenfolge, pure Prädikate).
3. **`NOT_EVALUABLE` sichtbar:** vierwertige Logik, nie `False`-Default.
4. **Keine implizite Entscheidung:** `AMBIGUOUS_RULE_SET` ohne Outcome-Wahl; `priority` ohne Auswahlwirkung.
5. **Kein Schreibpfad:** keine DB-Zugriffe, keine Events, keine Persistenz, keine Core-Operationen.
6. **Task-einmal-Evaluation:** genau eine Evaluation pro Task; keine implizite Entity-Iteration.
7. **View-Trennung:** Predicate-Sicht ohne Versions-/Audit-Felder; technische Sicht nicht public, nicht von `params` erreichbar.
8. **Subject-Semantik:** konkrete IDs, keine Variablenbindung, keine Aggregation, Task-Isolation (`NOT_EVALUABLE` für fremde Referenzen).
9. **AnalysisResult-Bindung:** Prädikat-Semantik ausschließlich auf verifizierten Phase-5-Feldern; `complete=False` ohne Treffer → `NOT_EVALUABLE`; Fall-A/B/C-Trennung (Fall A → `ValidationError`).
10. **ConflictReport-Provenienz:** Task-/Snapshot-Konsistenz erzwungen; nur verifizierte `ConflictFinding`-Felder.
11. **Policy-Isolation:** Mutation nach Registrierung ohne Evaluationswirkung; JSON-Invarianten erzwungen.
12. **Report-Vollständigkeit:** `DecisionReport` enthält alle Felder aus Abschnitt 3.3 inkl. `report_id`, `policy_set`, `predicate_catalog_version`; **kein** `proposals`-Feld.
13. **Report-ID-Eindeutigkeit:** kanonische ID-Eingabe vollständig definiert; keine Laufzeit-/Reihenfolg-Artefakte.
14. **Keine Phase-1–6-Änderungen:** Phase 7.1 ist additiv; alle bestehenden Verträge unverändert.
15. **Keine vorgezogene 7.2–7.5-Arbeit:** keine ActionTemplates, keine Proposals, keine Simulation, kein Approval.

## 17. Offene Designentscheidungen

- **O-7.1-1 (neu):** Exakte `evaluate_policy`-Signatur — Parameterbündelung der drei Snapshot-Eingabetypen in einem `snapshot`-Parameter vs. getrennte Parameter; endgültige Parameternamen. Der Phase-7-Vertrag fixiert nur Name und Rückgabetyp.
- **O-7.1-2 (aus Phase-7-Vertrag ableitbar, hier explizit):** `snapshot_sequence` für den `ContextObject`-Pfad (nicht `as_of_sequence` — `ContextObject` hat `history.last_event_seq`/`snapshot.last_event_seq` als Kandidaten). Der Phase-7-Vertrag §6.3 nennt für Historical `as_of_sequence`; für `ContextObject` ist der Wert „kanonische Kontext-Sequenz" — die konkrete Feldwahl ist bei Implementierungsbeginn gegen den Phase-3/4-Vertrag zu verifizieren.
- **O-7.1-3 (neu, dokumentierte Inkonsistenz):** Feldname `relationship_type` (Phase-7-Predicate-Sicht-Whitelist) vs. `relation_type` (kanonischer Quellname in Core/Phase-6). Parametername bleibt `relation_type`; die Abbildungsregel Sichtfeld←Quellfeld ist zu klären, bevor Prädikate implementiert werden.
- **O-7.1-4 (aus Phase-7-Vertrag O1 übernommen):** Prädikatenkatalog-Erweiterbarkeit — ob spätere Prädikate einen `POLICY_PREDICATES_VERSION`-Sprung erfordern (Whitelist-Erweiterung = Katalogänderung).
- **O-7.1-5 (aus Phase-7-Vertrag O6 übernommen):** `AnalysisResult`-Provenienz — ob eine spätere Phase-5-Erweiterung `task_id`/`snapshot_sequence` in `AnalysisResult` aufnimmt, um die caller-deklarierte Binding zu ersetzen.

**Entschieden (nicht offen):** Declaratives Prädikatmodell ohne DSL; Task-einmal-Evaluation; vierwertige Logic mit Priorität C>N>E>S; `CONFLICTING` reserviert ohne Erzeugungspfad; leere `conditions` verboten; `NO_MATCHING_RULE` als Policy-Level-Befund; `AMBIGUOUS_RULE_SET` ohne Gewinnerregel; `priority` ohne Auswahlwirkung; `AnalysisBinding` als Provenienzlösung; `POLICY_PREDICATES_VERSION = 1` mit geschlossenem Katalog; RETIRED-Policies werden registriert aber nicht evaluiert.

## 18. Untersuchungsnachweis (verifiziert, lesend)

**Verifiziert gegen Quellcode (`rsm/`):**
- `rsm/models.py`: `ItemType`/`ItemStatus`/`EvidenceRelation`/`RelationshipType`-Werte; `AnalysisResult`-Felder (`analysis_id`, `start_item_id`, `results`, `complete` — keine Provenienz); `DependencyResult`/`ImpactResult`-Felder (`distance`, `path_item_ids`, `path_relationship_ids` — kein `relation_type`-Einzelfeld); `ConflictReport`/`ConflictFinding`-Felder; `Snapshot`/`ContextObject`/`HistoricalContextObject`-Strukturen.
- `rsm/core.py`: Task wird mit `status="ACTIVE"` erstellt; Task-Status-Transition existiert nicht (`UPDATE tasks` nur `updated_at`/`last_event_seq`); Relationship-Dict-Feld `relation_type`, Status `ACTIVE`/`REVOKED`; `item_evidence`-Links ohne Statusfeld (Phase-6-Befund bestätigt); Snapshot-Feldstruktur.
- `rsm/storage.py`: `item_evidence`-Schema ohne Lifecycle-Spalten.
- `docs/rsm-phase-6-draft.md`: Task-Strukturvertrag `status == "ACTIVE"`; Relationship-Whitelist `relation_type`; `item_evidence`-Kein-Lifecycle-Befund.
- `docs/rsm-phase-5-draft.md`: `AnalysisResult`-Vertrag, `distance`-Semantik, `complete`-Bedeutung.
- `docs/rsm-phase-7-draft.md` Rev. 1.6: alle hier übernommenen Festlegungen (§4–§9, §13.1/13.2, §14, §15).

**Nicht verifizierbar / dokumentierte Grenzen:**
- Ob `AnalysisResult` tatsächlich aus dem deklarierten Snapshot stammt — `AnalysisBinding` bleibt caller-deklariert (O-7.1-5).
- Ob Phase 6 intern einen Report-Hash verwendet — `ConflictReport` hat kein ID-Feld; kanonischer JSON-Mechanismus aus `core.py::_json`/`_request_hash` abgeleitet.
- Konkrete Phase-6-Isolations-Implementierung — als Referenzmechanismus zitiert, nicht vorweggenommen.

## 19. Änderungsnachweis

| Revision | Änderung |
|---|---|
| 1.0 | Erster Entwurf: vollständige 7.1-Spezifikation auf Basis des Phase-7-Vertrags Rev. 1.6 — Datenmodelle, API-Vorschlag, Prädikatenkatalog (9 Prädikate mit exakten Parameterspezifikationen), Subject-/Task-Isolation, vierwertige Logic + Aggregationsfunktion, Regel-/Policy-/Outcome-Ebenen, Multi-Policy-Auflösung, Analyse-Input-Provenienz (A/B/C), DecisionReport + report_id, Fehlerverhalten, Determinismus, Defensive Registrierung, Testmatrix, Abnahmekriterien, offene Punkte O-7.1-1 bis O-7.1-5 |
