# RSM – Read-Only Coverage Analysis

## 1. Ziel und Abgrenzung

Die Coverage Analysis ermittelt rein strukturell, ob eine explizit
ausgewählte Requirement innerhalb einer explizit ausgewählten
Verification-Menge durch mindestens eine aktive direkte Relationship eines
explizit gewählten Typs verbunden ist.

Sie ist ausschließlich lesend, deterministisch und auf einen konsistenten
Read-Snapshot bezogen. Es werden keine Events, Idempotency-Records oder
Projection-Daten geschrieben. Die Analyse trifft keine Aussage über
Test-Erfolg, Verifikationsqualität, Erfüllung einer Anforderung, Wahrheit
oder Item-Status.

Es werden keine neuen Item-Typen oder Relationship-Typen eingeführt. Es gibt
keine implizite Klassifikation anhand von `item_type`, Metadaten, Inhalt,
Evidence oder Status.

## 2. Semantik

Der Aufrufer übergibt:

- `requirement_ids`: nichtleere Liste eindeutiger Item-IDs derselben Task,
- `verification_ids`: nichtleere Liste eindeutiger Item-IDs derselben Task,
- `relation_type`: gültiger bestehender `RelationshipType`, ohne Default.

Die beiden Auswahlen müssen disjunkt sein. Die Reihenfolge der Eingaben ist
für das Ergebnis irrelevant.

Eine **aktive Coverage-Verknüpfung** liegt vor, wenn eine Relationship gilt:

- `status = ACTIVE`,
- `relation_type` entspricht dem gewählten Typ,
- ein Endpunkt ist in `requirement_ids` enthalten,
- der andere Endpunkt ist in `verification_ids` enthalten.

Die gespeicherte Richtung (`source_item_id` → `target_item_id`) ist für die
Zuordnung irrelevant und wird im Bericht unverändert ausgegeben. Damit werden
sowohl gerichtete Relationships in beiden Orientierungen als auch
symmetrische Relationships erfasst.

Für jede ausgewählte Requirement gilt:

- `COVERED`: mindestens eine aktive Coverage-Verknüpfung existiert.
- `UNCOVERED`: innerhalb der übergebenen Auswahl und des gewählten Typs
  existiert keine solche Verknüpfung.

Mehrere Verifications dürfen dieselbe Requirement abdecken; alle aktiven
Verknüpfungen werden berichtet. Es gibt keine Gewichtung, Quote oder
Qualitätsbewertung. Jede Relationship-ID wird höchstens einmal berichtet.
Widerrufene Relationships zählen nicht. Item-Status wird ignoriert. Es gibt
keine transitive Coverage.

`UNCOVERED` ist ausdrücklich auf die übergebenen IDs und den gewählten
Relationship-Typ beschränkt und keine allgemeine Aussage über die
Requirement.

## 3. Core-API

```python
ReasoningStateManager.analyze_coverage(
    *,
    task_id: str,
    requirement_ids: Iterable[str],
    verification_ids: Iterable[str],
    relation_type: str,
) -> CoverageReport
```

Der Core verwendet für `relation_type` die bestehende Normalisierung der
Relationship-APIs; der Bericht enthält den kanonischen Enum-Wert. Ein Default
existiert nicht.

### Ergebnistypen

```python
class CoverageStatus(StrEnum):
    COVERED = "COVERED"
    UNCOVERED = "UNCOVERED"

@dataclass(frozen=True)
class CoverageLink:
    relationship_id: str
    verification_item_id: str
    source_item_id: str
    target_item_id: str

@dataclass(frozen=True)
class RequirementCoverage:
    requirement_item_id: str
    status: CoverageStatus
    links: tuple[CoverageLink, ...]

class CoverageReport(NamedTuple):
    task_id: str
    relation_type: str
    verification_item_ids: tuple[str, ...]
    evaluated_at_sequence: int
    requirements: tuple[RequirementCoverage, ...]
```

`requirements` ist aufsteigend nach `requirement_item_id` sortiert. `links`
sind aufsteigend nach `(verification_item_id, relationship_id)` sortiert.
`verification_item_ids` ist aufsteigend sortiert und wird als Teil der
Auswertungsgrundlage berichtet.

## 4. Konsistenz, Validierung und Fehler

Alle benötigten Daten werden in einer einzigen `_read_transaction` gelesen:
Task-Watermark, Item-IDs der Task und Relationships der Task.
`evaluated_at_sequence` ist `last_event_seq` der Task aus demselben Snapshot.
Die Analyse führt ausschließlich lesende Datenbankoperationen aus.

Fehler verwenden bestehende Fehlerklassen:

- `TaskNotFound`: Task fehlt.
- `ItemNotFound`: mindestens eine ausgewählte ID fehlt oder gehört zu einer
  anderen Task; es wird kein Teilbericht geliefert.
- `ValidationError`: ungültiger Relationship-Typ, leere Auswahl, doppelte IDs,
  Überschneidung der Auswahlen oder ungültige ID-Typen.
- `IntegrityViolation`: strukturell korrupte Projection-Daten im
  Relationships-Bereich.

Die Validierung der Relationships folgt den bestehenden Analyse-Invarianten
(Task-Zugehörigkeit, vorhandene Endpunkte, gültige Enum-Werte und
kanonische symmetrische Endpunkte). Zusätzlich werden kanonische
`created_by`-/`revoked_reason`-Werte geprüft und aktive
Relationship-Identitäten der aktuellen Projektion auf Duplikate geprüft;
beides führt zu `IntegrityViolation`. Alle Relationships der Task werden
vor der Filterung validiert, damit beschädigte, nicht ausgewählte oder
widerrufene Datensätze nicht stillschweigend entfallen.

## 5. AgentGateway-Vertrag

`AgentGateway.analyze_coverage(request)` folgt dem Muster von
`analyze_item_graph`: strikte Request-Validierung, strukturierte
Fehlerdokumente, keine Exceptions für erwartete Fehler und keine Mutation.

### Request

```json
{
  "schema_version": 1,
  "task_id": "<task-id>",
  "requirement_item_ids": ["<item-id>"],
  "verification_item_ids": ["<item-id>"],
  "relation_type": "DEPENDS_ON"
}
```

- Alle fünf Felder sind erforderlich; unbekannte Felder werden abgelehnt.
- `schema_version` muss exakt `1` sein.
- `requirement_item_ids` und `verification_item_ids` müssen nichtleere Listen
  nichtleerer Strings ohne Duplikate sein und dürfen sich nicht überschneiden.
- `relation_type` muss exakt einem `RelationshipType`-Wert entsprechen
  (`RELATES_TO`, `DEPENDS_ON`, `REQUIRES`, `CONTRADICTS`); es gibt keinen
  Default.

### Response

Der Erfolg ist ein JSON-Dokument mit:

- `schema_version: 1`
- `kind: "COVERAGE_ANALYSIS"`
- `task_id`, `relation_type`, `verification_item_ids`
- `evaluated_at_sequence`
- `requirements`: Liste aus `requirement_item_id`, `status` und `links`
  (jeweils `relationship_id`, `verification_item_id`, `source_item_id`,
  `target_item_id`)
- `covered_count`, `uncovered_count`
- `consistency: "single_read_snapshot"`
- `contract_versions: {"coverage_analysis": 1}`
- `trust` und `limitations`

Das Dokument enthält keine Item-Inhalte, Evidence, Metadaten oder
agentengenerierten Text. Die Limitations benennen die Beschränkung auf die
explizite Auswahl und den gewählten Typ, die Unsichtbarkeit widerrufener
Relationships, die irrelevante Richtung, die rein strukturelle Bedeutung von
`COVERED` und den Ausschluss transitiver Coverage.

### Fehlercodes

- `TASK_NOT_FOUND`
- `ITEM_NOT_FOUND`
- `VALIDATION_ERROR`
- `INTEGRITY_VIOLATION`
- `UNSUPPORTED_SCHEMA_VERSION`
- `UNKNOWN_FIELD`
- `REQUEST_TOO_LARGE`
- `STORAGE_BUSY`, `STORAGE_ERROR`
- `INTERNAL_ERROR`

## 6. Nicht-Ziele

- Keine MCP-Erweiterung; die bestehende Tool-Anzahl und der Resource-Vertrag
  bleiben unverändert.
- Keine Persistenz von Rollen oder Coverage-Ergebnissen.
- Keine neuen Item-/Relationship-Typen, Schemaänderungen, Mutationen,
  Replay-Änderungen oder Statusfortpflanzung.
- Keine transitive Coverage, keine Qualitätsbewertung und keine
  Autorisierungs- oder Gate-Funktion.
