# RSM Phase 2 – Relationship Core

**Status: ENTWURF – nicht freigegeben**

Dieses Dokument ist ein konzeptioneller Spezifikationsentwurf für Phase 2. Es ersetzt weder `rsm-phase-0-final.md` noch `AGENTS.md` und autorisiert keine Implementierung.

Der Entwurf basiert auf dem Repository-Stand unter `rsm/`, insbesondere auf `rsm/core.py`, `rsm/storage.py`, `rsm/models.py`, `rsm/errors.py` und `rsm/transitions.py`.

## 1. Ziel und Abgrenzung

Phase 2 ergänzt den bestehenden RSM-Core um einen eigenständigen Relationship Core. Dieser speichert explizite Beziehungen zwischen Items derselben Task, rekonstruiert sie aus dem append-only Event Log und liefert eine deterministische Liste unmittelbar verbundener Items, die von einer Item-Zustandsänderung potenziell betroffen sein können.

Der Relationship Core entscheidet nicht über Wahrheit, Gültigkeit oder Status. Eine Beziehung ist ein gespeicherter fachlicher Verweis. Auch eine Beziehung vom Typ `CONTRADICTS`, `DEPENDS_ON` oder `REQUIRES` verändert keinen Item-Status und blockiert keine Transition.

Phase 2 umfasst:

- eine eigene Relationship-Projektion;
- stabile Relationship-IDs;
- gerichtete und symmetrisch interpretierte Beziehungstypen;
- Anlegen, Lesen, Ändern und Aufheben von Beziehungen;
- Idempotenz, atomare Transaktionen und Task-Isolation;
- Relationship-Events mit vollständigen Replay-Payloads;
- Replay und Projektion-Konsistenzprüfung;
- direkte, nicht-transitive Impact-Ermittlung.

Phase 2 umfasst ausdrücklich nicht:

- automatische Invalidierung, Ablehnung, Bestätigung oder Blockierung von Items;
- automatische Statusänderungen oder Kaskaden;
- transitive Graphauswertung;
- eine Dependency Engine;
- automatische Widerspruchserkennung oder Konfliktauflösung;
- Wahrheitseinschätzung;
- Inhaltsrevisionen;
- LLM-, Agenten- oder MCP-Integration;
- komplexe Graphalgorithmen.

Die bestehende Transition-Matrix bleibt unverändert. `ITEM_TRANSITIONED` beschreibt weiterhin nur die explizit angeforderte Statusänderung des betroffenen Items.

## 2. Fachliches Datenmodell

### 2.1 Relationship als eigenständiges Objekt

Eine Relationship ist ein eigenständiges persistentes Objekt und kein Feld in `items.metadata_json`. Sie gehört genau einer Task und verbindet zwei Items dieser Task.

Vorgeschlagene fachliche Felder:

| Feld | Typ | Regel |
|---|---|---|
| `relationship_id` | String | stabile, eindeutige ID; wird beim Anlegen erzeugt und niemals wiederverwendet |
| `task_id` | String | Task-Kontext der Beziehung |
| `source_item_id` | String | erstes bzw. fachlich quellseitiges Item |
| `source_item_task_id` | String | redundante Task-ID für zusammengesetzten Foreign Key |
| `target_item_id` | String | zweites bzw. fachlich zielseitiges Item |
| `target_item_task_id` | String | redundante Task-ID für zusammengesetzten Foreign Key |
| `relation_type` | Enum/String | `RELATES_TO`, `DEPENDS_ON`, `REQUIRES` oder `CONTRADICTS` |
| `status` | Enum/String | `ACTIVE` oder `REVOKED` |
| `relationship_version` | Integer | startet bei `1`, steigt bei jeder Änderung oder Aufhebung um `1` |
| `created_at` | UTC-String | Erstellungszeitpunkt aus der injizierten Clock |
| `updated_at` | UTC-String | Zeitpunkt der letzten Projektionsänderung |
| `created_by` | String | Actor des Anlege-Events; nach Erstellung unveränderlich; maximal 128 Unicode-Zeichen |
| `revoked_at` | UTC-String/null | bei `REVOKED` identisch mit dem Aufhebungszeitpunkt |
| `revoked_reason` | String/null | bei `REVOKED` nichtleerer Aufhebungsgrund mit maximal 2000 Unicode-Zeichen |

`relationship_id`, `task_id`, `created_at` und `created_by` sind unveränderlich. `source_item_id` und `target_item_id` bleiben unverändert, wenn eine Relationship geändert wird. Der Actor späterer Änderungen und Aufhebungen wird nicht in der aktuellen Projektion dupliziert, sondern im jeweiligen Event gespeichert.

### 2.2 Richtung

Intern werden immer `source_item_id` und `target_item_id` gespeichert.

- Bei `DEPENDS_ON` und `REQUIRES` ist die Beziehung gerichtet.
- Bei `RELATES_TO` und `CONTRADICTS` ist die Beziehung fachlich symmetrisch. Für diese beiden Typen wird der Item-Paarwert beim Anlegen kanonisch gespeichert: Die lexikografisch kleinere Item-ID steht in `source_item_id`.
- Eine symmetrische Relationship darf nicht zusätzlich mit vertauschten Endpunkten als zweite aktive Relationship angelegt werden.
- Ein Wechsel zwischen den gerichteten Typen `DEPENDS_ON` und `REQUIRES` ist zulässig.
- Ein Wechsel zwischen den symmetrischen Typen `RELATES_TO` und `CONTRADICTS` ist zulässig.
- Ein Wechsel zwischen gerichteter und symmetrischer Beziehungsklasse ist unzulässig. Die fachliche Richtung eines gerichteten Relationship-Zustands darf niemals durch Kanonisierung verloren gehen. Dafür muss die bestehende Relationship aufgehoben und eine neue Relationship mit neuer ID angelegt werden.

Die kanonische Speicherung ist bei symmetrischen Typen eine technische Repräsentation. Bei Abfragen werden beide Items als gleichberechtigte Endpunkte behandelt. Bei gerichteten Typen bleiben Quelle und Ziel in jeder Projektion und jedem Event fachlich relevant.

### 2.3 Relationship-Version

`relationship_version` ist unabhängig von der `items.version`.

- Anlegen: `relationship_version = 1`, `status = ACTIVE`.
- Ändern: `relationship_version` steigt um `1`, `status` bleibt `ACTIVE`.
- Aufheben: `relationship_version` steigt um `1`, `status = REVOKED`.
- Eine `REVOKED`-Relationship kann nicht erneut aktiviert werden.

Die stabile ID bleibt auch bei Änderung und Aufhebung erhalten. Historische Zwischenstände befinden sich im Event Log; die Tabelle enthält den jeweils aktuellen Relationship-Zustand einschließlich `REVOKED`-Zustand.

### 2.4 Actor- und Reason-Werte

Für jede Relationship-Schreiboperation gelten diese verbindlichen Eingaberegeln:

- `actor` muss exakt vom Datentyp `str` sein;
- `reason` muss exakt vom Datentyp `str` sein;
- vor der weiteren Verarbeitung werden beide Werte an Anfang und Ende getrimmt;
- nach dem Trimmen muss jeder Wert mindestens ein Zeichen enthalten;
- `actor` darf höchstens 128 Unicode-Zeichen enthalten;
- `reason` darf höchstens 2000 Unicode-Zeichen enthalten;
- bei Verletzung einer Regel wird `ValidationError` ausgelöst;
- `actor` wird nicht aus Session-, Prozess- oder Benutzerkontext abgeleitet;
- der Inhalt von `actor` und `reason` wird nicht semantisch bewertet.

Die getrimmten Werte sind Bestandteil des kanonischen Requests, des Request-Hashes und des jeweiligen Event-Payloads. `created_by` erhält bei `RELATIONSHIP_CREATED` den getrimmten `actor`-Wert. Für spätere Änderungen und Aufhebungen werden `actor` und `reason` nur im jeweiligen Event gespeichert.

## 3. Beziehungstypen und Semantik

Die folgende Menge ist der für diesen Entwurf festgelegte, bewusst kleine Typenkatalog.

### 3.1 `RELATES_TO`

`RELATES_TO` beschreibt eine allgemeine fachliche Verbindung zwischen zwei Items ohne festgelegte Abhängigkeit oder Widerspruchsbehauptung.

- symmetrisch;
- beide Items sind gleichberechtigte Endpunkte;
- Quelle und Ziel haben keine fachliche Rangordnung;
- es folgt daraus keine Statusänderung, keine Relevanzbewertung und keine Wahrheitsbewertung.

### 3.2 `DEPENDS_ON`

`source_item` hängt für seine fachliche Verwendbarkeit oder Bewertung von `target_item` ab.

- gerichtet;
- `source_item_id` ist das abhängige Item;
- `target_item_id` ist das Item, von dem die Quelle abhängt;
- eine Statusänderung des Zielitems liefert einen direkten potenziellen Impact auf das Quellitem;
- daraus folgt keine automatische Invalidierung, Blockierung oder Statusänderung des Quellitems.

`DEPENDS_ON` beschreibt eine Abhängigkeit, nicht zwingend eine harte Vorbedingung. Es wird nicht angenommen, dass jede Abhängigkeit erfüllt sein muss.

### 3.3 `REQUIRES`

`source_item` benötigt `target_item` als ausdrücklich benannte Voraussetzung.

- gerichtet;
- `source_item_id` ist das Item mit der Voraussetzung;
- `target_item_id` ist die vorausgesetzte Bedingung, Entscheidung, Ressource oder Aussage;
- eine Statusänderung des Zielitems liefert einen direkten potenziellen Impact auf das Quellitem;
- daraus folgt keine automatische Prüfung, dass die Voraussetzung erfüllt, bestätigt oder gültig ist.

`REQUIRES` ist nicht synonym zu `DEPENDS_ON`: `REQUIRES` dokumentiert eine explizite Voraussetzung; `DEPENDS_ON` dokumentiert eine allgemeinere fachliche Abhängigkeit.

### 3.4 `CONTRADICTS`

`CONTRADICTS` beschreibt, dass die Inhalte oder Aussagen zweier Items nach Einschätzung des Aufrufers nicht gleichzeitig ohne weitere Klärung gelten sollen.

- symmetrisch;
- beide Items sind gleichberechtigte Endpunkte;
- der Core bewertet nicht, welches Item korrekt ist;
- daraus folgt keine automatische Ablehnung, Invalidierung, Bestätigung oder Konfliktauflösung.

Der Relationship Core übernimmt die vom Aufrufer vorgeschlagene Klassifikation nur nach struktureller Validierung. Er führt keine semantische oder automatische Widerspruchserkennung durch.

## 4. Relationship-Lebenszyklus

### 4.1 Anlegen

`create_relationship()` legt eine aktive Relationship an. Die Endpunkte, der Relationstyp und die Task-Zuordnung werden validiert. Eine bereits aktive Relationship mit gleicher logischer Identität wird abgelehnt.

Die Relationship-ID wird im Core erzeugt. Zufällige IDs beeinflussen weder die fachliche Zulässigkeit noch den Request-Hash.

Relationships dürfen zwischen Items jedes in Phase 1 vorhandenen Status angelegt werden, einschließlich `REJECTED`, `INVALIDATED` und `RESOLVED`. Ein Relationship beschreibt einen strukturellen oder fachlichen Zusammenhang und nicht die Gültigkeit eines Items. Eine terminale Item-Transition löscht, ändert oder hebt keine Relationship automatisch auf. Die Relationship-Validierung prüft für das Anlegen daher die Existenz und Task-Zugehörigkeit der Endpunkte, nicht deren Status.

### 4.2 Lesen

Die folgenden read-only-Operationen werden vorgeschlagen:

```python
get_relationship(relationship_id: str) -> dict[str, Any]
list_relationships(
    *,
    task_id: str,
    item_id: str | None = None,
    relation_type: str | None = None,
    include_revoked: bool = False,
) -> list[dict[str, Any]]
```

`list_relationships()` liefert aktive Relationships standardmäßig. Bei `include_revoked=True` werden auch aufgehobene Relationships nach `relationship_id` sortiert geliefert.

Eine Beziehung aus einer anderen Task wird nicht als Ergebnis zurückgegeben. Eine unbekannte `relationship_id` erzeugt `RelationshipNotFound`.

### 4.3 Ändern

`change_relationship()` ändert den `relation_type` derselben Relationship-ID nur innerhalb derselben Beziehungsklasse. Die Item-Endpunkte und die Task bleiben unverändert.

```python
change_relationship(
    *,
    idempotency_key: str,
    relationship_id: str,
    expected_version: int,
    relation_type: str,
    reason: str,
    actor: str,
) -> dict[str, Any]
```

Die Änderung ist nur zulässig, wenn:

- die Relationship existiert;
- sie `ACTIVE` ist;
- `expected_version` exakt `relationship_version` entspricht;
- `relation_type` gültig ist;
- der neue und der bisherige Relationstyp derselben Beziehungsklasse angehören;
- ein Wechsel zwischen gerichteter und symmetrischer Beziehungsklasse nicht vorliegt;
- die Änderung keine aktive doppelte Relationship erzeugt;
- `reason` und `actor` nichtleer sind.

Die Relationship-ID, die Task und beide Endpunkte bleiben erhalten. Bei einem zulässigen Wechsel innerhalb einer Klasse bleibt die Richtungsklasse erhalten: `DEPENDS_ON` kann zu `REQUIRES` wechseln und `RELATES_TO` zu `CONTRADICTS`, aber kein gerichteter Typ zu einem symmetrischen Typ oder umgekehrt. Ein gewünschter Klassenwechsel erfordert `revoke_relationship()` für die alte Relationship und anschließend `create_relationship()` mit neuer ID.
Jede erfolgreiche Änderung erhöht `relationship_version` genau einmal und erzeugt genau ein `RELATIONSHIP_CHANGED`-Event.

### 4.4 Aufheben

`revoke_relationship()` hebt eine aktive Relationship auf, ohne ihre Zeile oder ID zu löschen.

```python
revoke_relationship(
    *,
    idempotency_key: str,
    relationship_id: str,
    expected_version: int,
    reason: str,
    actor: str,
) -> dict[str, Any]
```

Die Operation ist nur zulässig, wenn die Relationship existiert, `ACTIVE` ist, die erwartete Version stimmt und `reason` sowie `actor` nichtleer sind. Danach besitzt sie `status = REVOKED`, `revoked_at = updated_at` und einen nichtleeren `revoked_reason`.

Eine zweite Aufhebung und eine Reaktivierung sind nicht zulässig. Eine fachlich erneut benötigte Beziehung wird als neue Relationship mit neuer ID angelegt.

### 4.5 Event-Immutability

Keine dieser Operationen aktualisiert oder löscht bestehende Events. Die aktuelle Projektion darf sich ändern; die Änderung wird ausschließlich durch ein neues Event und innerhalb derselben Transaktion dokumentiert.

## 5. Öffentliche Core-Operationen

Der bestehende `ReasoningStateManager` bleibt das tiefe Modul und erhält folgende zusätzliche Interface-Operationen:

```python
create_relationship(
    *,
    idempotency_key: str,
    source_item_id: str,
    target_item_id: str,
    relation_type: str,
    reason: str,
    actor: str,
) -> dict[str, Any]

get_relationship(relationship_id: str) -> dict[str, Any]

list_relationships(
    *,
    task_id: str,
    item_id: str | None = None,
    relation_type: str | None = None,
    include_revoked: bool = False,
) -> list[dict[str, Any]]

change_relationship(
    *,
    idempotency_key: str,
    relationship_id: str,
    expected_version: int,
    relation_type: str,
    reason: str,
    actor: str,
) -> dict[str, Any]

revoke_relationship(
    *,
    idempotency_key: str,
    relationship_id: str,
    expected_version: int,
    reason: str,
    actor: str,
) -> dict[str, Any]

get_potential_impact_candidates(
    *,
    item_id: str,
    relation_types: Iterable[str] | None = None,
) -> list[dict[str, Any]]
```

`get_potential_impact_candidates()` ist read-only und erzeugt kein Event. Es liefert ausschließlich potenzielle, unmittelbare Betroffenheitskandidaten aus aktiven Relationships. Die Operation bewertet nicht, ob eine Auswirkung tatsächlich eingetreten ist, und verwendet den Status des geänderten oder betroffenen Items nicht als Entscheidungsregel.

Alle drei Relationship-Leseoperationen `get_relationship()`, `list_relationships()` und `get_potential_impact_candidates()` verwenden einen konsistenten SQLite-Read-Snapshot über den bestehenden `SQLiteStore._read_transaction()`-Mechanismus. Jede Operation führt alle zugehörigen SELECTs innerhalb genau dieses Read-Snapshots aus. Sie erzeugt keine Events, keine Idempotency Records und verändert keine Projektion. Eine neue allgemeine Transaktionsabstraktion wird dafür nicht eingeführt.

`get_events(task_id=..., item_id=...)` bleibt ebenfalls read-only. Bei gesetztem `item_id` enthält der Filter:

- Ereignisse mit `aggregate_id = item_id` für normale Item-Events;
- `RELATIONSHIP_*`-Ereignisse, deren Event-Payload `relationship.source_item_id = item_id` oder `relationship.target_item_id = item_id` enthält.

Die Prüfung verwendet die vollständigen Event-Payloads und nicht die aktuelle Relationship-Projektion. Damit bleiben auch aufgehobene Relationships und historische Endpunkte auffindbar. Die Abfrage erzeugt keine Events, keine Idempotency Records und verändert keine Projektion. Sie verwendet für ihre Event-Zeilen einen konsistenten SQLite-Read-Snapshot über den bestehenden `_read_transaction()`-Mechanismus.

Die bestehenden Operationen `add_item()`, `apply_transition()`, `get_snapshot()` und `verify_replay()` behalten ihre bisherige Semantik. `apply_transition()` löst keine zusätzliche Relationship-Schreiboperation aus.

## 6. Datenbankschema und Constraints

### 6.1 Relationship-Projektion

Der folgende Tabellenentwurf ergänzt das bestehende SQLite-Schema:

```sql
CREATE TABLE relationships (
    relationship_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    source_item_id TEXT NOT NULL,
    source_item_task_id TEXT NOT NULL,
    target_item_id TEXT NOT NULL,
    target_item_task_id TEXT NOT NULL,
    relation_type TEXT NOT NULL CHECK (
        relation_type IN ('RELATES_TO', 'DEPENDS_ON', 'REQUIRES', 'CONTRADICTS')
    ),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'REVOKED')),
    relationship_version INTEGER NOT NULL CHECK (relationship_version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    revoked_at TEXT,
    revoked_reason TEXT,
    CHECK (task_id = source_item_task_id),
    CHECK (task_id = target_item_task_id),
    CHECK (source_item_id <> target_item_id),
    CHECK (
        relation_type NOT IN ('RELATES_TO', 'CONTRADICTS')
        OR source_item_id < target_item_id
    ),
    CHECK (
        (status = 'ACTIVE' AND revoked_at IS NULL AND revoked_reason IS NULL)
        OR
        (status = 'REVOKED' AND revoked_at IS NOT NULL AND revoked_reason IS NOT NULL)
    ),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (source_item_id, source_item_task_id)
        REFERENCES items(item_id, task_id),
    FOREIGN KEY (target_item_id, target_item_task_id)
        REFERENCES items(item_id, task_id)
);

CREATE UNIQUE INDEX relationships_active_identity
ON relationships(task_id, source_item_id, target_item_id, relation_type)
WHERE status = 'ACTIVE';

CREATE INDEX idx_relationships_task
ON relationships(task_id, status, relation_type);

CREATE INDEX idx_relationships_source
ON relationships(task_id, source_item_id, status);

CREATE INDEX idx_relationships_target
ON relationships(task_id, target_item_id, status);
```

Die redundanten Task-Felder folgen dem bestehenden `item_evidence`-Muster. Die Core-Prüfung und die SQLite-Constraints sind beide erforderlich.

Der partielle Unique Index ist mit den Änderungsregeln konsistent: Ein Wechsel innerhalb derselben Beziehungsklasse prüft die aktive logische Identität und behält die Endpunkte bei. Ein Wechsel zwischen Klassen ist im Core ausgeschlossen und kann nur durch Aufhebung plus Neuanlage mit neuer ID erfolgen. Da revoked Datensätze nicht aktiv sind, darf die neue Relationship dieselbe logische Item-Paarung wiederverwenden.

### 6.2 Event-Aggregat

`events.aggregate_type` wird um `RELATIONSHIP` erweitert. Für Relationship-Events gilt:

- `aggregate_type = 'RELATIONSHIP'`;
- `aggregate_id = relationship_id`;
- `task_id` ist die Relationship-Task;
- ein SQLite-Trigger prüft, dass die Relationship mit dieser ID in derselben Task existiert;
- die Relationship-Payload muss dieselbe ID und Task enthalten.

Das Relationship-Event darf nicht nur anhand der ID auf eine aktuelle Tabelle vertrauen. Die Payload-Prüfung bleibt Core-Verantwortung.

## 7. Eventmodell und Payload-Verträge

### 7.1 Gemeinsame Regeln

Relationship-Events verwenden `schema_version = 1` und enthalten die folgenden Pflichtfelder:

```json
{
  "schema_version": 1,
  "relationship": {},
  "task": {},
  "event": {
    "task_id": "...",
    "aggregate_id": "...",
    "aggregate_type": "RELATIONSHIP",
    "event_type": "...",
    "previous_status": null,
    "new_status": null,
    "previous_version": null,
    "new_version": 1,
  "reason": "...",
  "actor": "...",
    "evidence_refs": [],
    "created_at": "..."
  }
}
```

`task` ist der vollständige resultierende Task-Projektionsstand einschließlich `last_event_seq`. `relationship` ist der vollständige resultierende Relationship-Projektionsstand einschließlich Status, Version, Endpunkten, Zeitstempeln und Aufhebungsfeldern. `event.actor` ist ein nichtleerer Herkunftswert für die konkrete Schreiboperation. `event.reason` ist der nichtleere fachliche Änderungsgrund. Beide Werte sind Teil jedes Relationship-Event-Payloads.

Die bestehenden generischen Event-Spalten `previous_status`, `new_status`, `previous_version` und `new_version` werden für Relationship-Events wie folgt verwendet:

- Statusfelder: alter und neuer Relationship-Status, bei `CREATED` `NULL` und `ACTIVE`;
- Versionsfelder: alte und neue `relationship_version`;
- `evidence_refs_json`: immer `[]`, da Relationships keine Evidence-Referenzen benötigen.

### 7.2 `RELATIONSHIP_CREATED`

Header:

```text
aggregate_type = RELATIONSHIP
event_type = RELATIONSHIP_CREATED
previous_status = NULL
new_status = ACTIVE
previous_version = NULL
new_version = 1
```

Payload:

- vollständige Relationship-Projektion mit `status = ACTIVE` und `relationship_version = 1`;
- vollständiger resultierender Task-Cursor;
- Event-Metadaten mit kanonisierten Endpunkten, nichtleerem `reason` und nichtleerem `actor`.

### 7.3 `RELATIONSHIP_CHANGED`

Header:

```text
aggregate_type = RELATIONSHIP
event_type = RELATIONSHIP_CHANGED
previous_status = ACTIVE
new_status = ACTIVE
previous_version = N
new_version = N + 1
```

Payload:

- vollständige neue Relationship-Projektion;
- `relationship_id` unverändert;
- dieselbe Task;
- dieselbe logische Item-Paarung;
- neuer `relation_type`;
- vollständiger Task-Cursor;
- nichtleerer Änderungsgrund und nichtleerer `actor`.

Replay muss zusätzlich prüfen, dass der zuvor rekonstruierte Relationship-Zustand `relationship_version = N` und `status = ACTIVE` hatte.

### 7.4 `RELATIONSHIP_REVOKED`

Header:

```text
aggregate_type = RELATIONSHIP
event_type = RELATIONSHIP_REVOKED
previous_status = ACTIVE
new_status = REVOKED
previous_version = N
new_version = N + 1
```

Payload:

- vollständige neue Relationship-Projektion mit `status = REVOKED`;
- `revoked_at` gleich dem Event-Zeitpunkt;
- nichtleerer `revoked_reason`;
- vollständiger Task-Cursor;
- nichtleerer Aufhebungsgrund im Event-Metadatum `reason` und nichtleerer `actor`.

Replay muss zusätzlich prüfen, dass der vorherige Relationship-Zustand aktiv war und die Version `N` besaß.

## 8. Transaktionsabläufe

Alle Schreiboperationen folgen dem bestehenden Muster in `SQLiteStore.transaction()`:

1. `BEGIN IMMEDIATE` starten.
2. Request kanonisieren und Request-Hash bilden.
3. Idempotency Record für `(operation, idempotency_key)` lesen.
4. Bei gleichem Hash die gespeicherte Response zurückgeben und committen.
5. Bei anderem Hash `IdempotencyConflict` auslösen und rollbacken.
6. Alle fachlichen Prüfungen in derselben Transaktion ausführen.
7. Relationship-Projektion, Task-Cursor, Event und Idempotency Record schreiben.
8. Committen.
9. Bei jedem Fehler vollständig rollbacken.

### 8.1 `create_relationship`

1. Idempotency Key, nichtleeren `reason` und nichtleeren `actor` validieren.
2. Relationstyp validieren.
3. Beide Items laden.
4. `ItemNotFound` für unbekannte Endpunkte auslösen.
5. Prüfen, dass beide Items dieselbe Task besitzen.
6. Bei abweichenden Tasks `CrossTaskReferenceError` auslösen.
7. Selbstbeziehung ablehnen.
8. Bei symmetrischem Typ die Endpunkte kanonisieren.
9. Prüfen, dass keine aktive Relationship mit gleicher logischer Identität existiert.
10. Aktuelle Task laden.
11. Neue Relationship-ID und UTC-Zeit erzeugen.
12. Task-Cursor atomar erhöhen.
13. Relationship mit `ACTIVE`, Version `1` und vollständigen Feldern einfügen.
14. `RELATIONSHIP_CREATED` mit vollständiger Payload einfügen.
15. Idempotency Record speichern.
16. Committen.

### 8.2 `change_relationship`

1. Idempotency Key, `expected_version`, Zieltyp sowie nichtleeren `reason` und `actor` validieren.
2. Relationship innerhalb der Transaktion laden.
3. `RelationshipNotFound` bei unbekannter ID auslösen.
4. Bei anderer Task-ID ist die Relationship nicht über eine Task-fremde Operation erreichbar; die Relationship-ID bleibt global eindeutig.
5. `status = ACTIVE` verlangen.
6. `expected_version` mit `relationship_version` vergleichen; bei Abweichung `VersionConflict` auslösen.
7. Prüfen, dass der neue Typ derselben Beziehungsklasse wie der bisherige Typ angehört. Bei einem Klassenwechsel `InvalidRelationshipChange` auslösen; die alte Relationship muss stattdessen aufgehoben und eine neue Relationship angelegt werden.
8. Doppelte aktive Relationship ablehnen.
9. Task-Cursor erhöhen.
10. Relationship-Projektion mit neuem Typ, `updated_at` und `relationship_version + 1` aktualisieren. Die Endpunkte werden bei diesem Vorgang nicht neu kanonisiert und nicht vertauscht.
11. `RELATIONSHIP_CHANGED` mit vollständigem neuen Zustand einfügen.
12. Idempotency Record speichern.
13. Committen.

Der Update-Ausdruck muss zusätzlich `WHERE relationship_id = ? AND relationship_version = ? AND status = 'ACTIVE'` verwenden. Bei einer betroffenen Zeilenanzahl ungleich `1` ist `VersionConflict` auszulösen.

### 8.3 `revoke_relationship`

1. Idempotency Key, `expected_version` sowie nichtleeren `reason` und `actor` validieren.
2. Relationship laden.
3. `RelationshipNotFound` bei unbekannter ID auslösen.
4. `status = ACTIVE` verlangen.
5. Version prüfen.
6. Task-Cursor erhöhen.
7. `status = REVOKED`, `revoked_at = now`, `revoked_reason = reason`, `updated_at = now` und Version `+1` schreiben.
8. `RELATIONSHIP_REVOKED` mit vollständiger Payload einfügen.
9. Idempotency Record speichern.
10. Committen.

Ein `REVOKED`-Datensatz wird nicht gelöscht. Die Unique-Index-Regel erlaubt danach eine neue aktive Relationship mit derselben logischen Identität, jedoch neuer `relationship_id`.

## 9. Replay und Konsistenzprüfung

### 9.1 Replay-Zustand

Der Replay-Zustand wird um `relationships` erweitert:

```text
task
items
evidence
item_evidence
relationships
```

Relationship-Einträge werden nach `relationship_id` indexiert.

Zusätzlich führt Replay eine unabhängige Menge aktiver logischer Identitäten. Der Schlüssel lautet `(task_id, source_item_id, target_item_id, relation_type)`. Für `RELATES_TO` und `CONTRADICTS` müssen `source_item_id` und `target_item_id` vor der Schlüsselbildung kanonisch in lexikografischer Reihenfolge stehen. Diese Menge wird aus den Event-Payloads aufgebaut und nicht aus dem aktuellen Datenbank-Unique-Index gelesen.

### 9.2 Reihenfolge

Events werden ausschließlich nach `event_seq` gelesen. Ein Relationship-Event darf erst nach den `ITEM_CREATED`-Events beider Endpunkte erscheinen. Diese Reihenfolge wird beim Replay geprüft, indem beide Items zum Zeitpunkt des Events im rekonstruierten Zustand existieren müssen.

### 9.3 Handler

Replay wendet zentral an:

- `RELATIONSHIP_CREATED`: Relationship darf noch nicht existieren; Version muss `1`, Status muss `ACTIVE` sein.
- `RELATIONSHIP_CHANGED`: Relationship muss existieren, aktiv sein und die angegebene Vorversion besitzen; `source_item_id` und `target_item_id` des neuen Zustands müssen exakt den Endpunkten des rekonstruierten Vorgängerzustands entsprechen; der neue Zustand wird ersetzt.
- `RELATIONSHIP_REVOKED`: Relationship muss existieren, aktiv sein und die angegebene Vorversion besitzen; `source_item_id` und `target_item_id` des neuen Zustands müssen exakt den Endpunkten des rekonstruierten Vorgängerzustands entsprechen; der neue Zustand wird als `REVOKED` gespeichert.

Bei `RELATIONSHIP_CHANGED` muss der neue Relationstyp derselben Beziehungsklasse wie der bisherige Typ angehören. Replay verwirft ein Event mit einem gerichteten/symmetrischen Klassenwechsel als `IntegrityViolation`; die gerichtete Endpunktreihenfolge des Vorgängerzustands wird nicht aus einem symmetrisch kanonisierten Zustand rekonstruiert.

Nach jedem angewendeten Relationship-Event prüft Replay die aktive logische Eindeutigkeit. Ein `RELATIONSHIP_CREATED` fügt genau einen aktiven Schlüssel in die Replay-Menge ein; ein bereits vorhandener Schlüssel führt zu `IntegrityViolation`. Ein `RELATIONSHIP_CHANGED` entfernt zuerst den Schlüssel des rekonstruierten Vorgängerzustands und fügt danach den Schlüssel des neuen Zustands ein; ein bereits vorhandener neuer Schlüssel führt zu `IntegrityViolation`. Ein `RELATIONSHIP_REVOKED` entfernt den vorherigen aktiven Schlüssel. Die Prüfung gilt unabhängig vom SQLite-Unique-Index.

Ein Relationship-Event darf keine aktuelle Relationship-Tabelle als historische Quelle verwenden.

### 9.4 Konsistenzvergleich

`Snapshot` erhält ein zusätzliches Feld:

```python
relationships: tuple[dict[str, Any], ...]
```

Damit beschreibt `Snapshot` den vollständigen Task-Zustand einschließlich aktiver und aufgehobener Relationships. `get_snapshot()` liest die Relationship-Projektion innerhalb desselben Read-Snapshots wie Task, Items, Evidence und Item-Evidence-Verknüpfungen. `verify_replay()` rekonstruiert Relationships aus den Events, vergleicht die rekonstruierte und die gespeicherte Relationship-Projektion vollständig und sortiert nach `relationship_id`. Die Erweiterung ändert weder die Bedeutung der vorhandenen Snapshot-Felder noch die Event-Reihenfolge.

`IntegrityViolation` wird ausgelöst bei:

- unbekanntem Relationship-Eventtyp;
- falscher `schema_version`;
- inkonsistentem Aggregate-Typ oder Aggregate-ID;
- fehlenden Relationship-Feldern;
- falscher Task-ID;
- Cross-Task-Endpunkten;
- ungültigem Relationstyp oder Status;
- ungültiger Versionserhöhung;
- Änderung einer nicht aktiven Relationship;
- Aufhebung einer nicht aktiven Relationship;
- falscher vorheriger Version oder falschem vorherigem Status;
- geänderten oder aufgehobenen Relationship-Endpunkten gegenüber dem rekonstruierten Vorgängerzustand;
- falschem Datentyp, Whitespace-only-Wert oder Längenverstoß bei `event.actor` oder `event.reason`;
- fehlendem Endpunkt im Replay-Zustand;
- nicht kanonischer symmetrischer Endpunktreihenfolge;
- doppelter aktiver logischer Relationship-Identität im Replay-Zustand;
- abweichender Relationship-Projektion;
- abweichendem Task-Cursor.

Replay führt keine Reparatur aus.

## 10. Impact Tracking

### 10.1 Ergebnis ist abgeleitet

Impact Tracking ist eine read-only Auswertung und erzeugt keine Projektion, kein Event und keinen Idempotency Record. Das ist die einfachste Lösung, die Nachvollziehbarkeit erhält: Die zugrunde liegenden Relationship- und Item-Änderungen sind bereits durch `RELATIONSHIP_*`- und `ITEM_TRANSITIONED`-Events dokumentiert.

Ein Impact-Ergebnis ist daher nicht selbst autoritativer Zustand. Es kann bei unverändertem Zustand deterministisch erneut berechnet werden.

Die Operation bewertet weder die konkrete Statusänderung noch den Status des betroffenen Items, entscheidet nicht über die Gültigkeit einer Relationship und stellt nicht fest, dass ein Impact eingetreten ist. Sie liefert ausschließlich Kandidaten, die ein nachgelagerter Aufrufer ausdrücklich weiter untersuchen kann.

### 10.2 Direkte Auswahlregel

`get_potential_impact_candidates(item_id=changed_item_id)` verarbeitet nur aktive Relationships, die den angegebenen Item-Endpunkt unmittelbar enthalten.

Für `DEPENDS_ON` und `REQUIRES` gilt:

- Ist das geänderte Item `target_item_id`, ist `source_item_id` ein potenziell betroffenes Item.
- Ist das geänderte Item `source_item_id`, wird das Ziel nicht als abhängiger Impact gemeldet.

Für `RELATES_TO` und `CONTRADICTS` gilt:

- Der jeweils andere Endpunkt ist ein potenziell betroffenes Item.

Das Ergebnis enthält genau diese vier Felder:

```json
{
  "affected_item_id": "...",
  "relationship_id": "...",
  "changed_item_role": "target",
  "impact_kind": "POTENTIAL_DIRECT_CANDIDATE"
}
```

`changed_item_role` ist bei gerichteten Relationships `source` oder `target`; bei symmetrischen Relationships ist der Wert `endpoint`. `impact_kind` ist immer `POTENTIAL_DIRECT_CANDIDATE`. Die Ergebnisliste wird deterministisch nach `(affected_item_id, relationship_id)` sortiert. Revoked Relationships werden nicht berücksichtigt. Es gibt keine rekursive Suche und keine weitere Auswertung des Zielstatus.

### 10.3 Verhalten bei Transitionen

`apply_transition()` schreibt ausschließlich den bestehenden `ITEM_TRANSITIONED`-Event. Es ruft kein Impact-Schreibverfahren auf und ändert kein verbundenes Item.

Ein Aufrufer kann nach einer erfolgreichen Transition `get_potential_impact_candidates()` ausführen. Die Ausgabe ist eine abgeleitete Information über mögliche Betroffenheitskandidaten, keine Feststellung einer tatsächlichen Auswirkung und keine Entscheidung.

### 10.4 Zyklen

Zyklen sind für die Phase-2-Grundfunktion relevant, weil gerichtete Relationships graphisch zirkulär sein können. Phase 2 interpretiert Zyklen jedoch nicht. Es gibt keine transitive Suche und keine Zyklusprüfung.

Selbstbeziehungen sind trotzdem unzulässig, weil sie keinen zusätzlichen Informationswert besitzen und die direkte Impact-Ausgabe sonst ein Item als eigenen Impact liefern würde. Mehrknoten-Zyklen wie `A DEPENDS_ON B` und `B DEPENDS_ON A` werden gespeichert und bei direkter Abfrage lediglich als jeweils direkte Relationship ausgegeben.

## 11. Fehlerfälle und Fehlerklassen

Folgende Fehlerklassen bilden den öffentlichen Fehlervertrag der Relationship-Operationen:

| Fehler | Auslöser |
|---|---|
| `RelationshipNotFound` | unbekannte Relationship-ID |
| `ValidationError` | unbekannter Typ, falscher Datentyp oder Längenverstoß bei `actor`/`reason`, leerer Wert, ungültige Filter oder Änderung/Aufhebung einer `REVOKED`-Relationship |
| `CrossTaskReferenceError` | Endpunkte gehören verschiedenen Tasks an |
| `DuplicateRelationship` | aktive Relationship mit gleicher logischer Identität existiert bereits |
| `InvalidRelationshipChange` | Wechsel zwischen gerichteter und symmetrischer Beziehungsklasse |
| `VersionConflict` | veraltete `expected_version` |
| `IdempotencyConflict` | gleicher Key mit abweichendem Request |
| `StorageBusy` | SQLite bleibt nach bestehender Storage-Logik gesperrt |
| `StorageError` | sonstiger technischer SQLite-Fehler |
| `IntegrityViolation` | beschädigter Event-Payload oder Replay-Widerspruch |
| `ItemNotFound` | unbekanntes Quell- oder Zielitem beim Anlegen |
| `TaskNotFound` | unbekannte Task bei einer task-bezogenen Relationship-Abfrage |
Relationship-Operationen geben keine rohen SQLite-Ausnahmen aus. `InvalidRelationshipChange` wird ausschließlich für den verbotenen Wechsel der Beziehungsklasse verwendet. Für eine Änderung oder Aufhebung einer `REVOKED`-Relationship wird `ValidationError` verwendet; dafür wird keine zusätzliche Relationship-State-Fehlerklasse eingeführt. Der bestehende Phase-1-Fehler `DuplicateRelation` wird ausschließlich für Evidence-Links verwendet und gehört nicht zum Relationship-Fehlervertrag.

## 12. Invarianten

1. Jede Relationship besitzt genau eine stabile `relationship_id`.
2. Jede Relationship gehört genau einer Task.
3. Beide Endpunkte gehören derselben Task wie die Relationship an.
4. Cross-Task-Relationships werden sowohl im Core als auch durch zusammengesetzte Foreign Keys verhindert.
5. Eine Relationship verbindet nicht ein Item mit sich selbst.
6. Jeder aktive Relationstyp ist einer der vier spezifizierten Typen.
7. `RELATES_TO` und `CONTRADICTS` werden kanonisch gespeichert.
8. Ein Wechsel zwischen zwei gerichteten Typen oder zwischen zwei symmetrischen Typen ist zulässig; ein Wechsel zwischen den Klassen ist unzulässig.
9. Bei einem Klassenwechsel bleibt die alte Relationship erhalten und eine neue Relationship erhält eine neue ID.
10. Es existiert höchstens eine aktive Relationship je logischer Identität.
11. Eine Relationship startet mit Version `1` und `ACTIVE`.
12. Jede zulässige Änderung erhöht die Relationship-Version genau um `1`.
13. Eine revoked Relationship bleibt als Projektion erhalten.
14. Eine revoked Relationship kann weder geändert noch erneut aktiviert werden.
15. Jede persistente Relationship-Änderung erzeugt genau ein Relationship-Event.
16. Event, Relationship-Projektion, Task-Cursor und Idempotency Record werden atomar gespeichert.
17. Bestehende Events werden nicht geändert oder gelöscht.
18. Relationship-Events enthalten den vollständigen resultierenden Relationship-Zustand sowie `actor` und `reason`.
19. Replay verwendet Event-Payloads und keine aktuellen Tabellenwerte als historische Quelle.
20. Replay und Projektion liefern denselben Relationship-Zustand.
21. Event-Sequenzen bleiben pro Task lückenlos und monoton.
22. Wiederholung desselben Requests erzeugt kein zweites Relationship-Event.
23. Ein Idempotency Key mit abweichendem Request erzeugt `IdempotencyConflict`.
24. Relationship-Read-Operationen verwenden jeweils einen konsistenten SQLite-Read-Snapshot.
25. Impact Tracking liest nur direkte aktive Relationships.
26. Impact Tracking erzeugt keine Statusänderung, Projektion oder Event.
27. Impact Tracking liefert nur potenzielle Betroffenheitskandidaten und bewertet keine tatsächliche Auswirkung.
28. Kein Relationstyp erzeugt automatisch eine Wahrheits-, Gültigkeits- oder Statusentscheidung.
29. Relationships dürfen mit terminalen Items bestehen; terminale Item-Transitionen verändern Relationships nicht automatisch.
30. Mehrknoten-Zyklen werden weder automatisch abgelehnt noch interpretiert.
31. `RELATIONSHIP_CHANGED` und `RELATIONSHIP_REVOKED` übernehmen `source_item_id` und `target_item_id` unverändert aus dem rekonstruierten Vorgängerzustand.
32. Replay prüft aktive logische Relationship-Eindeutigkeit unabhängig vom aktuellen Datenbank-Unique-Index.
33. Jede erfolgreiche Relationship-Änderung erhöht die Relationship-Version genau einmal und erzeugt genau ein Event.

## 13. Negativtests und Testmatrix

### 13.1 Anlegen

- unbekanntes Quellitem wird abgelehnt;
- unbekanntes Zielitem wird abgelehnt;
- Quell- und Zielitem aus verschiedenen Tasks werden abgelehnt;
- Quell- und Zielitem identisch werden abgelehnt;
- unbekannter Relationstyp wird abgelehnt;
- leere Begründung wird abgelehnt;
- leerer Actor wird abgelehnt;
- nicht-`str`-Werte für `actor` oder `reason` werden mit `ValidationError` abgelehnt;
- ausschließlich aus Whitespace bestehende `actor`- oder `reason`-Werte werden abgelehnt;
- `actor` und `reason` mit genau einem Zeichen werden akzeptiert;
- `actor` mit genau 128 und `reason` mit genau 2000 Zeichen werden akzeptiert;
- `actor` mit 129 und `reason` mit 2001 Zeichen werden abgelehnt;
- führende und abschließende Whitespace-Zeichen werden vor Request-Hashbildung entfernt; ein getrimmter Wiederholungsrequest verwendet denselben kanonischen Hash;
- doppelte aktive gerichtete Relationship wird abgelehnt;
- doppelte aktive symmetrische Relationship in vertauschter Reihenfolge wird abgelehnt;
- Fehler beim Event-Insert rollt Relationship, Task-Cursor und Idempotency Record zurück;
- Wiederholung mit gleichem Key und Request liefert dieselbe Response und kein zweites Event;
- gleicher Key mit verändertem Endpunkt oder Typ erzeugt `IdempotencyConflict`.
- Relationship-Anlage mit einem terminalen Quell- oder Zielitem ist zulässig;
- eine terminale Item-Transition löscht oder hebt keine Relationship automatisch auf.
- `RELATIONSHIP_CREATED`, `RELATIONSHIP_CHANGED` und `RELATIONSHIP_REVOKED` enthalten jeweils den nichtleeren `actor` und `reason` des konkreten Schreibvorgangs;

### 13.2 Ändern

- unbekannte Relationship-ID wird abgelehnt;
- veraltete Version wird mit `VersionConflict` abgelehnt;
- Änderung einer revoked Relationship wird abgelehnt;
- Änderung auf einen unbekannten Typ wird abgelehnt;
- Wechsel von `DEPENDS_ON` oder `REQUIRES` zu `RELATES_TO` oder `CONTRADICTS` wird als `InvalidRelationshipChange` abgelehnt;
- Wechsel von `RELATES_TO` oder `CONTRADICTS` zu `DEPENDS_ON` oder `REQUIRES` wird als `InvalidRelationshipChange` abgelehnt;
- zulässiger Wechsel innerhalb derselben Klasse vertauscht keine gerichteten Endpunkte;
- Änderung, die eine doppelte aktive Relationship erzeugt, wird abgelehnt;
- erfolgreiche Änderung behält `relationship_id` und logische Endpunkte;
- erfolgreiche Änderung erzeugt genau ein `RELATIONSHIP_CHANGED`-Event;
- Fehler nach der Projektionsänderung rollt Projektion, Event, Cursor und Idempotency Record zurück;
- manipuliertes `previous_version`-Feld wird durch Replay erkannt.

### 13.3 Aufheben

- unbekannte Relationship-ID wird abgelehnt;
- veraltete Version wird abgelehnt;
- bereits revoked Relationship wird abgelehnt;
- leerer Aufhebungsgrund wird abgelehnt;
- leerer Aufhebungs-Actor wird abgelehnt;
- erfolgreiche Aufhebung löscht die Relationship-Zeile nicht;
- erfolgreiche Aufhebung erzeugt genau ein `RELATIONSHIP_REVOKED`-Event;
- eine neue Relationship gleicher logischer Identität kann danach mit neuer ID angelegt werden;
- manipulierte `revoked_at`-, `revoked_reason`- oder Statusdaten werden durch Replay erkannt.

### 13.4 Cross-Task und Datenbank

- direkter SQL-Insert mit fremder `source_item_task_id` wird durch Foreign Key abgelehnt;
- direkter SQL-Insert mit fremder `target_item_task_id` wird abgelehnt;
- inkonsistente `task_id`-Felder werden durch Constraints abgelehnt;
- Relationship-Event mit fremdem Aggregate oder fremder Task wird abgelehnt;
- unbekannter `RELATIONSHIP`-Aggregate-Typ wird abgelehnt;
- direkte Änderung oder Löschung eines Events wird durch Trigger abgelehnt.

### 13.5 Replay

- fehlendes Relationship-Created-Event erzeugt Projektionsabweichung;
- Relationship-Event vor einem Endpunkt-Create-Event wird abgelehnt;
- nichtkontinuierliche Event-Sequenz wird abgelehnt;
- falsche Relationship-ID im Payload wird abgelehnt;
- falscher Task-Cursor wird abgelehnt;
- falsche Relationship-Version wird abgelehnt;
- fehlender oder manipulierter `actor` bzw. `reason` im Relationship-Event wird abgelehnt;
- falsche Actor-/Reason-Datentypen oder Grenzwertüberschreitungen im Event-Payload werden abgelehnt;
- geänderte Relationship-Endpunkte in `RELATIONSHIP_CHANGED` werden als `IntegrityViolation` erkannt;
- geänderte Relationship-Endpunkte in `RELATIONSHIP_REVOKED` werden als `IntegrityViolation` erkannt;
- zwei aktive Relationships mit identischer logischer Identität werden im Replay auch ohne Datenbank-Unique-Index als `IntegrityViolation` erkannt;
- Änderung einer nicht existierenden Relationship wird abgelehnt;
- Aufhebung einer nicht aktiven Relationship wird abgelehnt;
- beschädigtes Relationship-Payload-JSON wird abgelehnt;
- manipulierte Relationship-Projektion wird als `IntegrityViolation` erkannt;
- gleiche Zeitstempel verändern die Replay-Reihenfolge nicht.

### 13.6 Impact Tracking

- `get_relationship()` liest die Relationship und alle zugehörigen Felder innerhalb eines konsistenten Read-Snapshots;
- `list_relationships()` mischt bei paralleler Relationship-Änderung keine Zeilen aus unterschiedlichen Snapshots;
- `get_potential_impact_candidates()` liest Item-Existenz und aktive Relationships im selben Read-Snapshot;
- jedes Impact-Ergebnis enthält exakt `affected_item_id`, `relationship_id`, `changed_item_role` und `impact_kind` und kein weiteres Feld;
- `DEPENDS_ON` meldet bei Änderung des Targets das Source-Item;
- `DEPENDS_ON` meldet bei Änderung des Sources nicht automatisch das Target;
- `REQUIRES` folgt derselben gerichteten Auswahllogik;
- `RELATES_TO` meldet den jeweils anderen Endpunkt;
- `CONTRADICTS` meldet den jeweils anderen Endpunkt;
- revoked Relationships erzeugen keinen Impact;
- mehrstufige Ketten werden nicht verfolgt;
- ein Zyklus erzeugt keine Endlosschleife;
- Impact Tracking verändert weder Status noch Event Log;
- Impact Tracking meldet nur potenzielle Betroffenheitskandidaten und bewertet keine tatsächliche Auswirkung;
- Ergebnisreihenfolge ist bei identischem Zustand deterministisch.

### 13.7 `get_events(item_id=...)`

- ein `RELATIONSHIP_CREATED`-Event wird über sein `source_item_id` gefunden;
- ein `RELATIONSHIP_CREATED`-Event wird über sein `target_item_id` gefunden;
- ein `RELATIONSHIP_CHANGED`-Event wird über beide historischen Endpunkte gefunden;
- ein `RELATIONSHIP_REVOKED`-Event bleibt über beide historischen Endpunkte auffindbar;
- die Filterung verwendet die Relationship-Felder des jeweiligen Event-Payloads und nicht die aktuelle Relationship-Projektion;
- eine nach dem Revoke neu angelegte Relationship mit neuer ID verändert die Treffer der alten Relationship-Historie nicht.

### 13.8 Parallelität und Read-Snapshots

- paralleles Anlegen derselben logischen Relationship mit verschiedenen Idempotency Keys lässt genau einen Request erfolgreich sein; es entsteht genau eine aktive Relationship und genau ein `RELATIONSHIP_CREATED`-Event;
- parallele Änderungen derselben Relationship mit derselben `expected_version` lassen genau einen Request erfolgreich sein; der andere erzeugt `VersionConflict`; es entsteht genau ein `RELATIONSHIP_CHANGED`-Event;
- parallele Revoke-Operationen derselben Relationship mit derselben `expected_version` lassen genau einen Request erfolgreich sein; der andere erzeugt `VersionConflict`; es entsteht genau ein `RELATIONSHIP_REVOKED`-Event;
- nach jedem Konkurrenztest sind Task-Cursor, Relationship-Projektion und Event Log konsistent und `verify_replay()` erfolgreich;
- eine Änderung während `list_relationships()` führt dazu, dass alle gelesenen Relationship-Zeilen aus einem einzigen Read-Snapshot stammen;
- ein Revoke während `get_relationship()` führt dazu, dass die Operation entweder vollständig den vorherigen oder vollständig den revoked Zustand sieht, aber keine Feldkombination aus beiden Zuständen;
- ein Anlegen oder Revoke während `get_potential_impact_candidates()` führt dazu, dass Item-Lesen und Relationship-Lesen denselben Snapshot verwenden;
- keine der genannten Read-Operationen erzeugt ein Event, einen Idempotency Record oder eine Projektionänderung.

## 14. Abgrenzung zu Phase 3 und späteren Phasen

Folgende Funktionen werden nicht in Phase 2 spezifiziert:

- transitive Dependency Engine;
- Zyklenerkennung oder Zyklusauflösung;
- automatische Statusblockierung;
- automatische Invalidierungs- oder Kaskadenregeln;
- Konflikterkennung auf Basis von Item-Inhalten;
- semantische Prüfung, ob eine Relationship fachlich zutrifft;
- automatische Auswahl eines widersprechenden Items;
- persistente Impact- oder Notification-Events;
- Impact-Snapshots und historische Impact-Projektionen;
- Relationship-Anmerkungen oder Content-Revisionen;
- externe Graphdatenbank oder Suchindex;
- LLM-gestützte Relationsextraktion;
- Berechtigungs- und Rollenmodell für Relationship-Autoren.

Ein späteres Impact-Event wäre eine neue fachliche Operation. Es darf nicht dadurch eingeführt werden, dass `apply_transition()` in Phase 2 verdeckt weitere Events erzeugt.

## 15. Offene Entscheidungen und Annahmen

### 15.1 Für diesen Entwurf festgelegte Entscheidungen

Der vorliegende Entwurf verwendet folgende Vorschläge:

- eigene Tabelle `relationships`;
- stabile `relationship_id`;
- eigene `relationship_version`;
- vier Relationstypen;
- symmetrische Speicherung für `RELATES_TO` und `CONTRADICTS` durch kanonische Endpunktreihenfolge;
- `DEPENDS_ON` und `REQUIRES` als gerichtete Typen;
- Aufhebung als `REVOKED`-Projektion statt Löschung;
- Änderung des Typs über `RELATIONSHIP_CHANGED` unter derselben ID;
- direkte Impact-Ermittlung als read-only Ergebnis ohne eigene Events;
- Selbstbeziehungen verboten;
- Mehrknoten-Zyklen erlaubt, aber nicht interpretiert;
- keine automatische Änderung an `apply_transition()`;
- einheitliches Event-Feld `actor` für Anlegen, Ändern und Aufheben;
- `get_potential_impact_candidates()` als präziser Name für eine abgeleitete Kandidatenliste;
- konsistenter Read-Snapshot für alle Relationship-Read-Operationen;
- Relationships mit terminalen Items bleiben zulässig und werden nicht automatisch verändert.

Diese Punkte sind keine Freigabe und müssen vor Implementierungsbeginn bestätigt werden.

### 15.2 Freigabestatus

Die in diesem Auftrag genannten Architekturentscheidungen sind für diesen Entwurf festgelegt. Offen bleibt ausschließlich die formale Freigabe des Dokuments; es gibt keine ungeklärte technische Regel innerhalb des beschriebenen Phase-2-Umfangs.

## Selbstcheck

- Jede Relationship ist über `relationship_id` eindeutig identifizierbar.
- Richtung und Symmetrie sind pro Typ festgelegt.
- Änderung und Aufhebung erzeugen neue, vollständige Events; alte Events bleiben unverändert.
- Cross-Task-Isolation ist im Core und über zusammengesetzte Foreign Keys vorgesehen.
- Schreiboperationen sind atomar und idempotent.
- Impact Tracking ist ohne Statusänderung möglich.
- Impact Tracking betrachtet nur direkte Relationships und liefert genau die vier Felder `affected_item_id`, `relationship_id`, `changed_item_role` und `impact_kind`.
- `actor` und `reason` sind exakt typisierte, getrimmte Strings mit den festgelegten Längenlimits.
- `get_events(item_id=...)` umfasst Relationship-Events für beide Relationship-Endpunkte anhand des Event-Payloads.
- `Snapshot.relationships` ist Teil des vollständigen Task-Zustands und wird im Replay verglichen.
- Relationship-Read-Operationen verwenden den vorhandenen konsistenten Read-Snapshot.
- Es gibt keine automatische Wahrheit-, Konflikt- oder Statusentscheidung.
- Zyklen werden nicht stillschweigend interpretiert.
- Die Erweiterung folgt den Phase-0-Prinzipien für Event Log, Replay, Projektionen und Transaktionen.

