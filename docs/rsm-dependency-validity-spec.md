# RSM – Read-Only Dependency Validity Analysis

## 1. Ziel und Abgrenzung

Die Dependency Validity Analysis ermittelt rein strukturell, ob die aktiven
direkten `REQUIRES`-Voraussetzungen einer `DECISION` einen Item-Status
besitzen, der nicht `ACTIVE` ist.

Sie ist ausschließlich lesend, deterministisch und auf einen konsistenten
Read-Snapshot bezogen. Es werden keine Events, Idempotency-Records oder
Projection-Daten geschrieben. Die Analyse trifft keine Aussage über
Wahrheit, fachliche Gültigkeit, Verwendbarkeit oder Erfüllung einer
Voraussetzung und ändert weder Item- noch Relationship-Status.

Es werden keine neuen Item-Typen, Statuswerte, Relationship-Typen oder
Persistenzstrukturen eingeführt.

## 2. Semantik

### 2.1 Ausgewertete Items

Berücksichtigt werden alle Items des angegebenen Tasks mit
`item_type = DECISION`. Der aktuelle `ItemStatus` der Entscheidung schließt
sie nicht von der Analyse aus und wird im Ergebnis exakt ausgewiesen.

### 2.2 Ausgewertete Relationships

Berücksichtigt werden ausschließlich Relationships mit:

- `status = ACTIVE`,
- `relation_type = REQUIRES`,
- `source_item_id` ist ein `DECISION`-Item derselben Task,
- `target_item_id` ist das Ziel-Item derselben Task (die Voraussetzung).

Die Richtung ist verbindlich: Die Entscheidung ist Source, die Voraussetzung
ist Target. `DEPENDS_ON`, `RELATES_TO`, `CONTRADICTS`, widerrufene
Relationships und transitive Ketten werden nicht ausgewertet. Widerrufene
Relationships erzeugen kein Finding.

Das Ziel-Item darf von beliebigem `ItemType` sein.

### 2.3 Statussemantik

Die einzige positive Statusfeststellung ist:

```python
prerequisite_status == ItemStatus.ACTIVE
```

Jeder andere existierende `ItemStatus` gilt als nicht `ACTIVE` und wird mit
seinem exakten Enum-Wert berichtet (`UNDER_REVIEW`, `CONFIRMED`, `REJECTED`,
`INVALIDATED`, `RESOLVED`). Eine Zusammenfassung zu `INACTIVE`, `INVALID`
oder `UNUSABLE` findet nicht statt. Ein Item-Status `REVOKED` existiert im
Modell nicht.

`NON_ACTIVE` bedeutet ausschließlich „Status ungleich `ACTIVE`" und ist
keine Aussage über Wahrheit, fachliche Gültigkeit oder Verwendbarkeit.

### 2.4 Finding und Zustandsklassifikation

Für jede ausgewertete aktive Voraussetzung gilt:

- `finding = None`, wenn `prerequisite_status == ItemStatus.ACTIVE`,
- `finding = "DECISION_HAS_NON_ACTIVE_PREREQUISITE"` andernfalls.

Der Zustand einer Entscheidung ergibt sich ausschließlich aus ihren aktiven
direkten `REQUIRES`-Voraussetzungen:

| Bedingung | State |
|---|---|
| Keine aktive `REQUIRES`-Voraussetzung | `NO_ACTIVE_PREREQUISITES` |
| Mindestens eine Voraussetzung, alle `ACTIVE` | `ALL_PREREQUISITES_ACTIVE` |
| Mindestens eine Voraussetzung ist nicht `ACTIVE` | `HAS_NON_ACTIVE_PREREQUISITE` |

Eine Entscheidung ohne aktive Voraussetzung erhält ein leeres
`prerequisites`-Tuple.

## 3. Core-API und Ergebnistypen

```python
ReasoningStateManager.analyze_dependency_validity(
    *,
    task_id: str,
) -> DependencyValidityReport
```

```python
class DecisionDependencyState(StrEnum):
    NO_ACTIVE_PREREQUISITES = "NO_ACTIVE_PREREQUISITES"
    ALL_PREREQUISITES_ACTIVE = "ALL_PREREQUISITES_ACTIVE"
    HAS_NON_ACTIVE_PREREQUISITE = "HAS_NON_ACTIVE_PREREQUISITE"

@dataclass(frozen=True)
class PrerequisiteAssessment:
    relationship_id: str
    prerequisite_item_id: str
    prerequisite_status: ItemStatus
    finding: Literal["DECISION_HAS_NON_ACTIVE_PREREQUISITE"] | None

@dataclass(frozen=True)
class DecisionDependencyValidity:
    decision_item_id: str
    decision_status: ItemStatus
    state: DecisionDependencyState
    prerequisites: tuple[PrerequisiteAssessment, ...]

class DependencyValidityReport(NamedTuple):
    task_id: str
    relation_type: RelationshipType
    evaluated_at_sequence: int
    decisions: tuple[DecisionDependencyValidity, ...]
```

`relation_type` ist ausschließlich `RelationshipType.REQUIRES`.
`decisions` ist aufsteigend nach `decision_item_id` sortiert.
`prerequisites` ist aufsteigend nach `(prerequisite_item_id,
relationship_id)` sortiert. Die Reihenfolge der Datenbankzeilen oder
nicht spezifizierter Iterationen hat keinen Einfluss auf das Ergebnis.

## 4. Konsistenz, Validierung und Fehler

Alle benötigten Daten werden in genau einer `_read_transaction` gelesen:
Task-Watermark, Items der Task und Relationships der Task.
`evaluated_at_sequence` ist `last_event_seq` der Task aus demselben
Snapshot. Die Analyse führt ausschließlich lesende Datenbankoperationen aus.

Fehler verwenden bestehende Fehlerklassen:

- `TaskNotFound`: Task fehlt.
- `IntegrityViolation`: strukturell korrupte Item- oder Relationship-Daten
  der Projektion, fehlende oder taskfremde Relationship-Endpunkte,
  unbekannte Item-Typen/Statuswerte oder doppelte aktive
  Relationship-Identitäten. Es gibt keine stillschweigende Reparatur und
  keinen Teilbericht.

Alle Relationships der Task werden vor der Filterung validiert, damit
beschädigte, nicht ausgewählte oder widerrufene Datensätze nicht
stillschweigend entfallen.

## 5. Nicht-Ziele

- Keine `DEPENDS_ON`-Auswertung, keine transitive Analyse.
- Keine automatische Statusänderung, keine Kaskaden, keine
  Konflikterkennung oder Policy-Evaluation.
- Kein Execute-Gate, keine Gateway-Erweiterung, keine MCP-Tools oder
  -Resources.
- Keine Änderung bestehender Transitionen, keine neue Persistenz und keine
  Schemaänderung.
