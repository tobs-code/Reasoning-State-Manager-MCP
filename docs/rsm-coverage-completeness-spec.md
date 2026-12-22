# RSM – Coverage Completeness Analysis

## 1. Ziel und Abgrenzung

Die Coverage Completeness Analysis ermittelt, ob die im Task registrierten
`REQUIREMENT`-Items durch `VERIFICATION`-Items abgedeckt sind. Sie
unterscheidet sich von der bestehenden `analyze_coverage`-Analyse
(`docs/rsm-coverage-analysis-spec.md`) in zwei wesentlichen Punkten:

- Das Requirement-Inventar wird **selbstständig** aus allen
  `REQUIREMENT`-Items des Tasks ermittelt. Es werden keine Item-IDs vom
  Aufrufer übergeben.
- Die Coverage-Semantik ist **typbasiert und gerichtet**: nur
  `VERIFICATION → REQUIREMENT` über den neuen Relationship-Typ
  `VERIFIES` zählt; nur `CONFIRMED`-Verifications gelten als
  abgeschlossene Coverage.

Die Analyse ist ausschließlich lesend, deterministisch und auf einen
konsistenten Read-Snapshot bezogen. Es werden keine Events,
Idempotency-Records oder Projektionen geschrieben. Es findet keine
transitive Coverage statt: eine Verifikation, die selbst nur indirekt
mit einem Requirement verknüpft ist, zählt nicht.

## 2. Neue Typen

### 2.1 Item-Typen

`ItemType` wird um zwei Werte erweitert:

- `REQUIREMENT` — eine zu verifizierende Anforderung.
- `VERIFICATION` — ein Nachweis-/Prüfobjekt für Requirements.

Beide Typen erhalten dieselbe konservative Transition-Matrix wie
`CONSTRAINT` — ohne Übergang nach `RESOLVED`:

```text
ACTIVE        → UNDER_REVIEW
UNDER_REVIEW  → CONFIRMED
UNDER_REVIEW  → REJECTED
UNDER_REVIEW  → ACTIVE
CONFIRMED     → INVALIDATED
```

### 2.2 Relationship-Typ `VERIFIES`

`RelationshipType.VERIFIES` ist ein **gerichteter** Relationship-Typ mit
verbindlicher Richtung:

```text
VERIFICATION ──VERIFIES──▶ REQUIREMENT
(source_item_id)         (target_item_id)
```

Die Richtung ist für die Coverage-Bewertung relevant: nur
`VERIFICATION → REQUIREMENT` ist eine konforme Coverage-Verknüpfung. Die
allgemeine Relationship-Erstellung bleibt typneutral; falsche
Endpunkttypen werden nicht bei der Erstellung abgelehnt, sondern in der
Analyse als nicht konforme Verknüpfung ausgewiesen.

`VERIFIES` ist ein gültiger `RelationshipType` für Storage, Event-Vertrag,
Replay und Forking. Es ist jedoch **nicht** Teil der generisch
traversierbaren Relationship-Typen (`_TRAVERSABLE_RELATION_TYPES`):

- `VERIFIES` wird in `DEPENDENCIES` nicht traversiert.
- `VERIFIES` wird in `IMPACT` nicht traversiert.
- `VERIFIES` wird nicht als generischer Impact-Kandidat ausgegeben
  (`_impact_candidate` liefert `None`; beide Aufrufstellen —
  `get_potential_impact_candidates` und der History-Pfad
  `direct_impact` — filtern `None` bereits heraus).

Begründung: Eine Verifikationsbeziehung beschreibt eine fachliche
Nachweisbeziehung. Sie impliziert weder eine technische Abhängigkeit noch
eine Auswirkung auf den jeweils anderen Endpunkt.

## 3. Statussemantik

### 3.1 REQUIREMENT-Status

| Requirement-Status | Bewertung |
|---|---|
| `ACTIVE` | wird bewertet (`COVERED`/`UNCOVERED`) |
| `UNDER_REVIEW` | wird bewertet |
| `CONFIRMED` | wird bewertet |
| `REJECTED` | `NOT_APPLICABLE` |
| `INVALIDATED` | `NOT_APPLICABLE` |
| `RESOLVED` | `NOT_APPLICABLE` (nicht erreichbar, defensiv behandelt) |

Alle registrierten Requirements bleiben im Ergebnis sichtbar — auch
nicht anwendbare.

### 3.2 VERIFICATION-Status

| Verification-Status | Zählt als Coverage? |
|---|---|
| `ACTIVE` | Nein (pending Link) |
| `UNDER_REVIEW` | Nein (pending Link) |
| `CONFIRMED` | Ja |
| `REJECTED` | Nein |
| `INVALIDATED` | Nein |
| `RESOLVED` | Nicht erreichbar gemäß Lifecycle |

Eine vorhandene `VERIFIES`-Beziehung allein ist **kein**
Verifikationsnachweis: nur eine `CONFIRMED` Verification mit einer
aktiven, korrekt gerichteten `VERIFIES`-Beziehung zählt als `COVERED`.
`ACTIVE`/`UNDER_REVIEW`-Verifications werden als Links mit ihrem
exakten `verification_status` berichtet, erzeugen aber keinen
COVERED-Zustand.

### 3.3 Relationship-Status

- Nur `ACTIVE` `VERIFIES`-Relationships werden ausgewertet.
- `REVOKED`-Relationships zählen nicht und werden auch nicht als
  nicht konform ausgewiesen.
- Es findet keine transitive Coverage statt.

## 4. Core-API

```python
ReasoningStateManager.analyze_coverage_completeness(
    *,
    task_id: str
) -> CoverageCompletenessReport
```

Der Aufrufer übergibt ausschließlich `task_id`; alle weiteren Daten
werden von der Analyse selbst ermittelt.

### Ergebnistypen

```python
class RequirementCoverageState(StrEnum):
    COVERED = "COVERED"
    UNCOVERED = "UNCOVERED"
    NOT_APPLICABLE = "NOT_APPLICABLE"

class NonconformingVerifiesReason(StrEnum):
    NOT_VERIFICATION_TO_REQUIREMENT = "NOT_VERIFICATION_TO_REQUIREMENT"

@dataclass(frozen=True)
class CoverageVerificationLink:
    relationship_id: str
    verification_item_id: str
    verification_status: ItemStatus
    source_item_id: str
    target_item_id: str

@dataclass(frozen=True)
class NonconformingVerifiesLink:
    relationship_id: str
    source_item_id: str
    target_item_id: str
    source_item_type: ItemType
    target_item_type: ItemType
    reason: NonconformingVerifiesReason

@dataclass(frozen=True)
class RequirementCoverageEntry:
    requirement_item_id: str
    requirement_status: ItemStatus
    state: RequirementCoverageState
    links: tuple[CoverageVerificationLink, ...]

class CoverageCompletenessReport(NamedTuple):
    task_id: str
    relation_type: RelationshipType          # immer VERIFIES
    evaluated_at_sequence: int
    requirement_count: int
    assessed_count: int
    covered_count: int
    uncovered_count: int
    not_applicable_count: int
    requirements: tuple[RequirementCoverageEntry, ...]
    nonconforming_links: tuple[NonconformingVerifiesLink, ...]
```

`COVERED` bedeutet „mindestens eine aktive, konforme `VERIFIES`-Edge zu
einer `CONFIRMED` Verification existiert" — keine Aussage über fachliche
Erfüllung, Test-Erfolg oder Wahrheit.

### Sortierung (deterministisch)

- `requirements`: aufsteigend nach `requirement_item_id`.
- `links` je Requirement: aufsteigend nach
  `(verification_item_id, relationship_id)`.
- `nonconforming_links`: aufsteigend nach `relationship_id`.

### Nicht-konforme Verknüpfungen

Eine aktive `VERIFIES`-Relationship, deren Endpunkte nicht dem Muster
`VERIFICATION → REQUIREMENT` entsprechen (falsche Richtung oder falsche
Item-Typen), wird als `NonconformingVerifiesLink` mit
`reason = NOT_VERIFICATION_TO_REQUIREMENT` ausgewiesen. Sie erzeugt
**keine** Coverage. Es gibt genau einen Reason-Code; zusätzliche
Differenzierungen sind nicht vorgesehen.

## 5. Konsistenz, Validierung und Fehler

Die gesamte Analyse läuft in **einer** `_read_transaction`:

- Task lesen und Existenz prüfen (`TaskNotFound` bei Fehlen);
- `evaluated_at_sequence = last_event_seq` aus demselben Snapshot;
- alle Items und Relationships der Task lesen;
- Aggregation im Arbeitsspeicher.

Alle Relationships der Task werden vor der fachlichen Filterung
strukturell validiert (`_validate_analysis_relationships` sowie die
Duplikatprüfung aktiver Relationship-Identitäten) — konsistent mit
`analyze_coverage`. Beschädigte Projektionen führen zu
`IntegrityViolation`, niemals zu stiller Filterung.

Fehler: `TaskNotFound`, `IntegrityViolation` (korrupte
Projection-Daten). Keine `ValidationError`-Pfade — es gibt keine
Aufrufer-Eingaben außer `task_id`.

## 6. Schema-Migration

Die CHECK-Constraints in `items.item_type` und
`relationships.relation_type` wurden um die neuen Werte erweitert.
SQLite kann CHECK-Constraints nicht verändern; die Migration läuft
aus diesem Grund als atomarer Tabellen-Rebuild mit
`PRAGMA user_version`-Versionierung.

### Ablauf (`SQLiteStore.initialize`)

Neue Datenbank:

1. Schema mit den erweiterten CHECK-Constraints wird direkt angelegt.
2. `PRAGMA user_version = 1` wird im selben Erstellvorgang gesetzt.

Bestehende Datenbank (`user_version = 0`):

1. `PRAGMA foreign_keys = OFF` — **vor** jeder Transaktion
   (verbindungsbezogen, in Transaktionen nicht änderbar).
2. `BEGIN IMMEDIATE` — prozessübergreifende Schreibsperre.
3. `PRAGMA user_version` **innerhalb** der Transaktion erneut lesen:
   - `0` → Migration durchführen;
   - `1` → überspringen (ein anderer Prozess hat bereits migriert);
   - `> 1` → `StorageError` (unbekannte Schema-Version).
4. Pro vorhandener Tabelle (`items`, `relationships`) Rebuild:
   `*_new`-Tabelle mit neuem CHECK anlegen, `INSERT ... SELECT`,
   alte Tabelle droppen, umbenennen, Indizes neu erstellen. Sehr alte
   Bestände ohne `relationships`-Tabelle werden toleriert — die Tabelle
   entsteht im Schema-Run mit dem aktuellen CHECK.
5. `PRAGMA foreign_key_check` — muss fehlerfrei sein.
6. `PRAGMA user_version = 1` **innerhalb derselben Transaktion** setzen
   (transaktional — bei Rollback bleibt `user_version = 0`).
7. `COMMIT`.
8. `PRAGMA foreign_keys = ON` wiederherstellen.

`PRAGMA user_version` wurde empirisch als transaktional verifiziert
(Rollback → alter Wert, Commit → neuer Wert). Es existiert kein
Absturzfenster zwischen Schema-Änderung und Versionssetzung. Nach einem
Prozessabbruch vor dem Commit ist der vollständige Altzustand
wiederhergestellt; nach Commit ist `user_version = 1` dauerhaft. Die
Migration ist idempotent: erneute Initialisierung erkennt Version 1 und
überspringt den Rebuild. `_INITIALIZE_LOCK` ist nur prozesslokal; die
tatsächliche Serialisierung erfolgt über `BEGIN IMMEDIATE`.

## 7. Regressionseigenschaften

- `analyze_coverage` und `analyze_dependency_validity` sind unverändert.
- Dependency-/Impact-Graph-Ergebnisse ändern sich für Datenbanken ohne
  `VERIFIES` nicht.
- `VERIFIES` ist in `analyze_coverage` als `relation_type` zulässig
  (generische Coverage-Semantik), wird aber von der hier beschriebenen
  Analyse nicht als solches ausgewertet — `analyze_coverage_completeness`
  ist eine eigenständige Core-Analyse.
- Replay und Forking erhalten `VERIFIES`-Relationships und die neuen
  Item-Typen über die generischen Mechanismen unverändert.
- Keine automatische Statuskaskade, keine Mutation, kein Task-Level-
  Status wie `ALL_REQUIREMENTS_SATISFIED`.
- Historischer Implementierungsumfang des Core-Commits: keine
  Gateway- oder MCP-Erweiterung; `agent.py` war damals unverändert.
  Die spätere Gateway-Methode `AgentGateway.analyze_coverage_completeness`
  und das MCP-Tool `rsm_analyze_coverage_completeness` sind eine
  separate, dünne Expositionsschicht; die Core-Implementierung bleibt
  unverändert (Vertrag: `docs/rsm-mcp-request-contract.md` §14).

## 8. Bekannte Grenzen

- Das Inventar umfasst **nur registrierte `REQUIREMENT`-Items**. Die
  Analyse kann nicht beweisen, dass außerhalb des RSM keine weiteren
  Anforderungen existieren.
- `COVERED` ist eine strukturelle Aussage über die Existenz einer
  bestätigten Verifikations-Verknüpfung — keine Aussage über den Inhalt
  der Verifikation, Test-Erfolg oder fachliche Erfüllung.
- `ACTIVE`/`UNDER_REVIEW`-Verifications signalisieren nur „Verification
  existiert und ist noch nicht entschieden" — kein Qualitätsurteil.
- Ein Task erhält durch die Analyse keinen automatischen `COMPLETE`-
  oder Erfolgsstatus.
