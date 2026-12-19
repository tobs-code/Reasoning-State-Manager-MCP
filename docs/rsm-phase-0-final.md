# Reasoning State Manager (RSM)

## Finale Phase-0-Spezifikation

Status: Phase 0 abgeschlossen; Phase 1 nach diesem Designreview freigegeben.

## 1. Ziel und Geltungsbereich

Der RSM ist ein deterministisches Core-Modul zur Verwaltung strukturierter Zustände innerhalb einer Aufgabe. Er verwaltet Tasks, unveränderliche Items, Evidence-Objekte, Evidence-Verknüpfungen, atomare Events und materialisierte Projektionen.

Das LLM oder ein anderer Aufrufer darf Änderungen vorschlagen. Nur der Core darf Änderungen nach seinen Regeln atomar anwenden.

Aktive Phase 1:

- Tasks
- Items
- Evidence
- Evidence-Item-Verknüpfungen
- zentrale Transition-Matrix
- atomare Events
- Versionsprüfung
- Idempotency Keys
- SQLite-Konkurrenzkontrolle
- Event Replay und Konsistenzprüfung
- Invariantentests

Nicht aktiv in Phase 1:

- Evidence Assessments
- Inhaltsrevisionen
- automatische Konfliktlogik
- Dependency Engine
- Agenten- oder LLM-Integration
- MCP, Weboberfläche und Netzwerkzugriff

Das Datenmodell darf spätere Erweiterungen ermöglichen, aber diese Erweiterungen besitzen in Phase 1 keine schreibende Core-Operation.

## 2. Architekturprinzipien

Der RSM-Core ist das tiefe Modul mit der fachlichen Interface. Der SQLite-Adapter ist ausschließlich für Persistenz zuständig und darf keine eigenen Status- oder Übergangsentscheidungen treffen.

Die autoritative Historie ist das append-only Event Log. Die Tabellen `tasks`, `items`, `evidence` und `item_evidence` sind materialisierte Projektionen. Jede reguläre Schreiboperation, die eine Projektion verändert, muss im selben SQLite-Commit das zugehörige Event erzeugen.

Es gibt keine reguläre Core-Operation, die eine Projektion ohne Event verändert.

## 3. Konsolidiertes Datenmodell

### 3.1 Task

Ein Task ist der oberste Ereignis- und Zustandskontext.

Felder:

- `task_id`: stabile ID
- `title`: nichtleerer Titel
- `status`: in Phase 1 ausschließlich `ACTIVE`; Task-Schließung ist zurückgestellt
- `created_at`: Zeit aus injizierter Clock
- `updated_at`: letzte Projektionsänderung
- `last_event_seq`: letzte monotone Event-Sequenz innerhalb des Tasks

### 3.2 Item / Claim

Ein Item repräsentiert eine Aussage, Hypothese, Entscheidung, Einschränkung oder offene Frage.

Felder:

- `item_id`
- `task_id`
- `item_type`: `FACT`, `HYPOTHESIS`, `DECISION`, `CONSTRAINT`, `OPEN`
- `status`
- `content`: nach Erstellung unveränderlich
- `content_revision`: in Phase 1 immer `1`
- `metadata_json`: nach Erstellung unveränderlich
- `created_at`
- `updated_at`
- `version`: steigt bei jedem Statusübergang

Ein neues Item startet mit `ACTIVE` und `version = 1`.

### 3.3 Evidence

Evidence ist ein eigenständiges, nach Erstellung unveränderliches Objekt.

Felder:

- `evidence_id`
- `task_id`
- `kind`
- `locator`: optionale Herkunftsreferenz
- `content`: gespeicherter Inhalt oder repräsentativer Inhalt
- `content_hash`: Integritätsnachweis
- `provenance_json`
- `metadata_json`
- `created_at`

Evidence ist kein automatischer Wahrheitsnachweis.

### 3.4 Item-Evidence-Verknüpfung

Die Zuordnung von Evidence zu einem Item ist eine eigene persistente Projektion.

Felder:

- `item_id`
- `item_task_id`
- `evidence_id`
- `evidence_task_id`
- `relation`: `SUPPORTS`, `CONTRADICTS` oder `CONTEXT`
- `created_at`
- `created_by`

`item_task_id` und `evidence_task_id` werden technisch verwendet, um zusammengesetzte Foreign Keys zu ermöglichen und Cross-Task-Referenzen in SQLite zu verhindern.

### 3.5 Event

Events sind unveränderlich und append-only.

Felder:

- `event_id`
- `task_id`
- `event_seq`: monotone Sequenz pro Task
- `aggregate_type`: `TASK`, `ITEM`, `EVIDENCE` oder `ITEM_EVIDENCE`
- `aggregate_id`
- `event_type`
- `previous_status`
- `new_status`
- `previous_version`
- `new_version`
- `reason`
- `evidence_refs_json`
- `payload_json`
- `created_at`

`payload_json` enthält `schema_version` und alle Daten, die für Replay der betroffenen Projektion erforderlich sind.

### 3.6 Idempotency Record

Ein Idempotency Record wird für jede erfolgreich abgeschlossene schreibende Operation gespeichert.

Felder:

- `operation`
- `idempotency_key`
- `request_hash`
- `response_json`
- `created_at`

Ein gleicher Key mit abweichendem Request-Hash ist ein eindeutiger `IdempotencyConflict`.

Idempotency Keys sind global innerhalb einer Operation eindeutig. Der Gültigkeitsbereich ist also `(operation, idempotency_key)`, nicht `(task_id, operation, idempotency_key)`. Derselbe Key darf deshalb nicht für zwei unterschiedliche Tasks innerhalb derselben Operation wiederverwendet werden. Das erzeugt einen `IdempotencyConflict`, sofern der Request-Hash abweicht.

## 4. Finales SQLite-Schema

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_event_seq INTEGER NOT NULL DEFAULT 0 CHECK (last_event_seq >= 0)
);

CREATE TABLE items (
    item_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK (
        item_type IN ('FACT', 'HYPOTHESIS', 'DECISION', 'CONSTRAINT', 'OPEN')
    ),
    status TEXT NOT NULL CHECK (
        status IN (
            'ACTIVE', 'UNDER_REVIEW', 'CONFIRMED',
            'REJECTED', 'INVALIDATED', 'RESOLVED'
        )
    ),
    content TEXT NOT NULL,
    content_revision INTEGER NOT NULL DEFAULT 1 CHECK (content_revision = 1),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    UNIQUE (item_id, task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE evidence (
    evidence_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    locator TEXT,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (evidence_id, task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE item_evidence (
    item_id TEXT NOT NULL,
    item_task_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    evidence_task_id TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (
        relation IN ('SUPPORTS', 'CONTRADICTS', 'CONTEXT')
    ),
    created_at TEXT NOT NULL,
    created_by TEXT,
    PRIMARY KEY (item_id, evidence_id, relation),
    FOREIGN KEY (item_id, item_task_id)
        REFERENCES items(item_id, task_id),
    FOREIGN KEY (evidence_id, evidence_task_id)
        REFERENCES evidence(evidence_id, task_id),
    CHECK (item_task_id = evidence_task_id)
);

CREATE TABLE events (
    event_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    event_seq INTEGER NOT NULL CHECK (event_seq >= 1),
    aggregate_type TEXT NOT NULL,
    aggregate_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    previous_status TEXT,
    new_status TEXT,
    previous_version INTEGER,
    new_version INTEGER,
    reason TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (task_id, event_seq),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE idempotency_records (
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (operation, idempotency_key)
);

CREATE INDEX idx_items_task_status ON items(task_id, status);
CREATE INDEX idx_evidence_task ON evidence(task_id);
CREATE INDEX idx_events_task_seq ON events(task_id, event_seq);
CREATE INDEX idx_events_aggregate ON events(aggregate_type, aggregate_id);

CREATE TRIGGER events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;
```

Die redundanten Task-Felder in `item_evidence` sind beabsichtigt. Sie ermöglichen die Durchsetzung der Cross-Task-Integrität durch SQLite statt ausschließlich durch Python-Code.

## 4.1 Vollständigkeit der Event-Payloads

Jedes Event enthält neben den allgemeinen Eventfeldern einen vollständigen Payload der durch dieses Event erzeugten oder veränderten Projektion. Replay darf niemals auf aktuelle Tabellenwerte zurückgreifen.

| Event | Pflichtinhalt des `payload_json` |
|---|---|
| `TASK_CREATED` | sämtliche Task-Felder einschließlich `task_id`, `title`, `status`, `created_at`, `updated_at` und `last_event_seq` |
| `ITEM_CREATED` | sämtliche Item-Felder einschließlich `item_id`, `task_id`, `item_type`, `status`, `content`, `content_revision`, `metadata_json`, `created_at`, `updated_at` und `version`; zusätzlich der resultierende Task-Cursor |
| `EVIDENCE_CREATED` | sämtliche Evidence-Felder einschließlich `evidence_id`, `task_id`, `kind`, `locator`, `content`, `content_hash`, `provenance_json`, `metadata_json` und `created_at`; zusätzlich der resultierende Task-Cursor |
| `ITEM_EVIDENCE_LINKED` | sämtliche Verknüpfungsfelder einschließlich Item- und Evidence-ID, Task-IDs, `relation`, `created_at` und `created_by`; zusätzlich der resultierende Task-Cursor |
| `ITEM_TRANSITIONED` | Item-ID, Task-ID, alter und neuer Status, alte und neue Version, unveränderlicher Item-Inhalt und Metadaten, `updated_at`, Reason und Evidence-Referenzen; zusätzlich der resultierende Task-Cursor |

`schema_version` ist in jedem Payload verpflichtend. Unveränderliche Felder wie Item-Metadaten sowie Evidence-Provenance müssen vollständig replaybar sein. Ein Replay, das nur Status und IDs rekonstruiert, ist nicht ausreichend.

## 5. Erlaubte Schreiboperationen und erforderliche Events

| Operation | Projektionen | Erforderliches Event |
|---|---|---|
| `create_task` | `tasks` | `TASK_CREATED` |
| `add_item` | `items`, `tasks.last_event_seq` | `ITEM_CREATED` |
| `add_evidence` | `evidence`, `tasks.last_event_seq` | `EVIDENCE_CREATED` |
| `link_evidence` | `item_evidence`, `tasks.last_event_seq` | `ITEM_EVIDENCE_LINKED` |
| `apply_transition` | `items`, `tasks.last_event_seq` | `ITEM_TRANSITIONED` |

Nicht erlaubt in Phase 1:

- direkte Statusupdates
- direkte Inhaltsupdates
- direkte Metadata-Updates
- direkte Evidence-Updates
- direkte Löschung von Tasks, Items, Evidence oder Events
- direkte Änderung von Event- oder Idempotency-Datensätzen

`propose_transition`, `get_item`, `list_items`, `get_events`, `get_snapshot` und `verify_replay` verändern keine Projektion und erzeugen kein Event.

## 6. Fachlich geprüfte Transition-Matrix

### 6.1 Begriffe

- `FACT`: eine als sachliche Aussage behandelte Behauptung.
- `HYPOTHESIS`: eine ausdrücklich vorläufige Erklärung oder Vermutung.
- `DECISION`: eine für die Aufgabe geltende Handlungs- oder Designentscheidung.
- `CONSTRAINT`: eine verbindliche Einschränkung oder Anforderung.
- `OPEN`: eine noch ungeklärte Frage oder ein offener Sachverhalt.

Statussemantik:

- `ACTIVE`: derzeit gültiger, aber noch nicht abschließend bewerteter Zustand.
- `UNDER_REVIEW`: wird ausdrücklich geprüft.
- `CONFIRMED`: für den aktuellen Task als bestätigt übernommen.
- `REJECTED`: als nicht gültig oder nicht verwendbar verworfen.
- `INVALIDATED`: war zuvor gültig, gilt aufgrund neuer Information nicht mehr.
- `RESOLVED`: offene Frage oder Untersuchung ist abgeschlossen.

Ein neu angelegtes Item startet immer mit `ACTIVE`.

### 6.2 Matrix

| Typ | Erlaubte Übergänge | Fachliche Bedeutung |
|---|---|---|
| `FACT` | `ACTIVE -> UNDER_REVIEW` | Aussage wird geprüft |
| `FACT` | `UNDER_REVIEW -> CONFIRMED` | Aussage wird übernommen |
| `FACT` | `UNDER_REVIEW -> ACTIVE` | Prüfung wird ohne Abschluss zurückgestellt |
| `FACT` | `CONFIRMED -> INVALIDATED` | bestätigte Aussage gilt nicht mehr |
| `HYPOTHESIS` | `ACTIVE -> UNDER_REVIEW` | Hypothese wird untersucht |
| `HYPOTHESIS` | `UNDER_REVIEW -> CONFIRMED` | Hypothese wird als aktuelle Erkenntnis übernommen |
| `HYPOTHESIS` | `UNDER_REVIEW -> REJECTED` | Hypothese wird verworfen |
| `HYPOTHESIS` | `UNDER_REVIEW -> ACTIVE` | Untersuchung wird zurückgestellt |
| `HYPOTHESIS` | `CONFIRMED -> INVALIDATED` | bestätigte Hypothese wird durch neue Evidenz ungültig |
| `DECISION` | `ACTIVE -> UNDER_REVIEW` | Entscheidung wird geprüft |
| `DECISION` | `UNDER_REVIEW -> CONFIRMED` | Entscheidung ist für den Task verbindlich |
| `DECISION` | `UNDER_REVIEW -> ACTIVE` | Entscheidung bleibt vorläufig |
| `DECISION` | `CONFIRMED -> INVALIDATED` | Entscheidung ist nicht mehr gültig |
| `DECISION` | `ACTIVE -> RESOLVED` | vorläufige Entscheidung wurde abgeschlossen, ohne als bestätigt markiert zu werden |
| `CONSTRAINT` | `ACTIVE -> UNDER_REVIEW` | Gültigkeit oder Anwendbarkeit wird geprüft |
| `CONSTRAINT` | `UNDER_REVIEW -> CONFIRMED` | Einschränkung ist verbindlich |
| `CONSTRAINT` | `UNDER_REVIEW -> REJECTED` | Einschränkung gilt nicht |
| `CONSTRAINT` | `UNDER_REVIEW -> ACTIVE` | Prüfung wird zurückgestellt |
| `CONSTRAINT` | `CONFIRMED -> INVALIDATED` | Einschränkung ist nicht mehr gültig |
| `OPEN` | `ACTIVE -> UNDER_REVIEW` | offene Frage wird bearbeitet |
| `OPEN` | `UNDER_REVIEW -> RESOLVED` | Frage ist beantwortet oder anderweitig abgeschlossen |
| `OPEN` | `UNDER_REVIEW -> ACTIVE` | Bearbeitung wird zurückgestellt |
| `OPEN` | `RESOLVED -> ACTIVE` | Frage wird wieder geöffnet |

Nicht erlaubte Übergänge:

- `REJECTED` ist in Phase 1 terminal.
- `INVALIDATED` ist in Phase 1 terminal.
- `CONFIRMED -> REJECTED` ist nicht erlaubt; dafür wird `INVALIDATED` verwendet.
- `RESOLVED -> CONFIRMED` ist nicht erlaubt.
- `ACTIVE -> CONFIRMED` ist nicht erlaubt; eine Prüfung muss explizit durchlaufen werden.

Für `CONFIRMED`, `REJECTED`, `INVALIDATED` und `RESOLVED` ist mindestens eine gültige Evidence-Referenz oder ein nichtleerer expliziter Validierungsgrund erforderlich. Der Core bewertet den Wahrheitsgehalt weder der Evidence noch des Grundes.

## 7. Transaktionsabläufe

Alle schreibenden Operationen verwenden pro SQLite-Verbindung verbindlich:

```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = FULL;
PRAGMA busy_timeout = 5000;
```

Der SQLite-Adapter setzt `foreign_keys`, `synchronous` und `busy_timeout` bei jeder neu geöffneten Verbindung. Eine einmalige Prozess- oder Datenbankinitialisierung reicht nicht aus. `journal_mode = WAL` wird als Datenbankkonfiguration einmalig gesetzt und bei der Adapterinitialisierung überprüft; es ist keine reine Verbindungsoption.

Der Adapter besitzt keine öffentliche Verbindungserzeugung außerhalb dieser zentralen Konfiguration. Tests öffnen mehrere Verbindungen über denselben Adapter und prüfen die gesetzten Optionen mit `PRAGMA`-Abfragen.

Jede schreibende Operation beginnt mit `BEGIN IMMEDIATE` und endet ausschließlich mit `COMMIT` oder `ROLLBACK`.

### 7.1 Gemeinsames Idempotenzschema

1. Request fachlich kanonisieren und `request_hash` berechnen.
2. `BEGIN IMMEDIATE` starten.
3. Idempotency Record für `(operation, key)` lesen.
4. Bei vorhandenem Record:
   - gleicher Hash: gespeicherte Response zurückgeben und committen;
   - anderer Hash: `IdempotencyConflict`, Rollback.
5. Fachliche Validierung innerhalb derselben Transaktion durchführen.
6. Projektion, Event und Idempotency Record schreiben.
7. Commit.

Validierungs-, Busy- und Storage-Fehler werden nicht als erfolgreiche Idempotency Records gespeichert.

### 7.2 `create_task`

Transaktionsgrenze:

1. Idempotenz prüfen.
2. Task-ID erzeugen.
3. Task mit `last_event_seq = 1` anlegen.
4. `TASK_CREATED` mit vollständigem Task-Payload einfügen.
5. Response im Idempotency Record speichern.
6. Commit.

Task-Erzeugung und erstes Event sind atomar.

### 7.3 `add_item`

Transaktionsgrenze:

1. Idempotenz prüfen.
2. Task lesen und auf `ACTIVE` prüfen.
3. Item mit `ACTIVE`, `version = 1`, `content_revision = 1` anlegen.
4. `tasks.last_event_seq` erhöhen.
5. `ITEM_CREATED` mit vollständigem Item-Payload einfügen.
6. Response speichern.
7. Commit.

### 7.4 `add_evidence`

Transaktionsgrenze:

1. Idempotenz prüfen.
2. Task lesen und auf `ACTIVE` prüfen.
3. Inhaltshash berechnen und Eingabe validieren.
4. Evidence anlegen.
5. `tasks.last_event_seq` erhöhen.
6. `EVIDENCE_CREATED` einfügen.
7. Response speichern.
8. Commit.

### 7.5 `link_evidence`

Transaktionsgrenze:

1. Idempotenz prüfen.
2. Item und Evidence mit ihren `task_id`-Werten lesen.
3. Cross-Task-Prüfung zusätzlich durch zusammengesetzte Foreign Keys absichern.
4. Verknüpfung einfügen.
5. `tasks.last_event_seq` des gemeinsamen Tasks erhöhen.
6. `ITEM_EVIDENCE_LINKED` einfügen.
7. Response speichern.
8. Commit.

Ein Fremdschlüssel- oder Unique-Constraint-Fehler wird als strukturierter Core-Fehler übersetzt.

### 7.6 `apply_transition`

Transaktionsgrenze:

1. Idempotenz prüfen.
2. Item innerhalb der Transaktion lesen.
3. `expected_version` vergleichen.
4. Transition-Matrix prüfen.
5. Grund und erforderliche Evidence-Referenzen prüfen.
6. Evidence-IDs müssen existieren und zur Task gehören.
7. neue Version berechnen.
8. Item-Projektion mit Status, Zeit und Version aktualisieren.
9. `tasks.last_event_seq` erhöhen.
10. `ITEM_TRANSITIONED` mit altem und neuem Status, alter und neuer Version einfügen.
11. Response im Idempotency Record speichern.
12. Commit.

Bei jedem Fehler erfolgt Rollback. Insbesondere darf bei einem Versionskonflikt kein Event entstehen.

### 7.7 Read-only-Operationen

`get_item`, `list_items`, `get_events`, `get_snapshot` und `verify_replay` verwenden keine schreibende Transaktion. Sie dürfen keine Daten verändern.

## 8. Replay und Event-/Projection-Konsistenz

Replay erfolgt immer anhand `event_seq`, niemals ausschließlich anhand von Zeitstempeln.

Für jeden Task:

1. Events nach `event_seq` laden.
2. leeren Rekonstruktionszustand für Task, Items, Evidence und Item-Evidence-Verknüpfungen erzeugen.
3. `TASK_CREATED`, `ITEM_CREATED`, `EVIDENCE_CREATED`, `ITEM_EVIDENCE_LINKED` und `ITEM_TRANSITIONED` mit zentralen Handlern anwenden.
4. sämtliche Felder aus den Event-Payloads rekonstruieren, einschließlich unveränderlicher Metadaten, Content-Hashes, Provenance, Zeitstempeln und Task-Cursor.
5. rekonstruierten Zustand mit allen Tabellenprojektionen vergleichen.
6. bei jeder Abweichung `IntegrityViolation` melden.

Es gibt keine stille Reparatur. Eine spätere Reparaturfunktion wäre eine eigene, ausdrücklich autorisierte Schreiboperation.

## 9. Invarianten und konkrete Negativtests

### I-01 State Integrity

- Event mit falschem `previous_version` wird beim Replay erkannt.
- Event mit falschem `previous_status` wird beim Replay erkannt.
- manuell veränderter Item-Status erzeugt eine Replay-Abweichung.
- fehlendes Event erzeugt eine Replay-Abweichung.

### I-02 Atomicity

- Fehler vor Item-Update hinterlässt kein Event.
- Fehler nach Item-Update rollt Item-Update und Event zurück.
- Fehler beim Event-Insert rollt die Projektionsänderung zurück.
- Idempotency Record wird bei Rollback ebenfalls nicht gespeichert.

### I-03 No Silent Mutation

- direkter Statusupdate über das Core-Interface existiert nicht.
- jede erfolgreiche Statusänderung besitzt genau ein `ITEM_TRANSITIONED`-Event.
- Event-Update und Event-Delete werden durch Trigger abgelehnt.

### I-04 Deterministic Transitions

- jeder erlaubte Matrixeintrag wird positiv getestet.
- jeder nicht erlaubte Übergang wird negativ getestet.
- `ACTIVE -> CONFIRMED` wird abgelehnt.
- `REJECTED -> ACTIVE` wird abgelehnt.
- `INVALIDATED -> ACTIVE` wird abgelehnt.

### I-05 Version Integrity

- veraltete Version erzeugt `VersionConflict`.
- konkurrierende Übergänge mit derselben Version lassen höchstens einen Erfolg zu.
- bei Versionskonflikt entsteht kein Event.

### I-06 Evidence Separation

- Evidence wird unabhängig vom Item persistiert.
- Evidence allein bestätigt kein Item.
- Evidence aus anderer Task wird durch zusammengesetzte Foreign Keys verhindert.
- ungültige Evidence-Referenz verhindert den Übergang.

### I-07 Explicit Rejection

- unbekannte Task-ID, Item-ID und Evidence-ID werden abgelehnt.
- leerer Grund wird abgelehnt.
- fehlender Grund und fehlende Evidence bei einem abschließenden Übergang werden abgelehnt.
- gleicher Idempotency Key mit anderem Request erzeugt `IdempotencyConflict`.

### I-08 Reconstructability

- Task aus Events rekonstruierbar.
- Item aus Events rekonstruierbar.
- Evidence und Item-Evidence-Verknüpfungen aus Events rekonstruierbar.
- Item-Content und Item-Metadaten aus Events rekonstruierbar.
- Evidence-Provenance, Locator, Content-Hash und Metadaten aus Events rekonstruierbar.
- alle Task-Cursor und Projektionszeitpunkte aus Events rekonstruierbar.
- gleiche Zeitstempel verändern Replay-Reihenfolge nicht.

### I-09 No LLM Authority

- es gibt keine Core-Operation, die eine externe Freigabe als Autorität akzeptiert.
- `apply_transition` validiert unabhängig von `propose_transition` vollständig erneut.
- ein Proposal verändert weder Projektion noch Event Log.

### I-10 Cross-Task Integrity

- Item aus Task A kann nicht mit Evidence aus Task B verknüpft werden.
- manipulierte `item_task_id`- oder `evidence_task_id`-Werte werden durch Constraints abgelehnt.
- Core- und SQLite-Prüfung werden jeweils separat getestet.

### I-11 Idempotency

- identischer Request mit identischem Key liefert dieselbe Response.
- Wiederholung erzeugt kein zweites Event.
- parallele identische Requests erzeugen nur eine Mutation.
- gleicher Key mit verändertem Request wird eindeutig abgelehnt.

## 10. Verbleibende Einschränkungen

1. Evidence Assessments werden nicht implementiert und beeinflussen keine Transition.
2. Inhaltsrevisionen werden nicht implementiert. Item-Inhalte bleiben in Phase 1 unveränderlich.
3. Automatische Konfliktlogik, Widerspruchserkennung und Abhängigkeitsinvalidierung sind ausgeschlossen.
4. `REJECTED` und `INVALIDATED` sind in Phase 1 terminal.
5. Es gibt keine automatische Reparatur beschädigter Projektionen.
6. SQLite unterstützt in diesem Design einen Writer gleichzeitig; verteilte oder netzwerkbasierte Nutzung ist ausgeschlossen.
7. Die Transition-Matrix bewertet nicht die Wahrheit einer Aussage, sondern nur Zulässigkeit und strukturelle Voraussetzungen.
8. Event-Payloads werden versioniert, aber ein vollständiges Migrationssystem gehört nicht zu Phase 1.
9. Direkte Manipulation der SQLite-Datei außerhalb des Adapters liegt außerhalb des Bedrohungsmodells.
10. Die fachliche Statussemantik ist für Phase 1 festgelegt, kann aber nach realen Nutzungstests in einer späteren Version erweitert werden.

## 11. Phase-1-Freigabe

Die drei letzten Designkorrekturen sind verbindlich eingearbeitet:

- Replay rekonstruiert sämtliche Projektionen und alle unveränderlichen Felder.
- Idempotency Keys sind global pro Operation dokumentiert.
- SQLite-Verbindungsoptionen werden zentral bei jeder Verbindung erzwungen und getestet; WAL bleibt Datenbankkonfiguration.

Phase 0 ist damit abgeschlossen. Phase 1 ist für die Implementierung freigegeben. Die Implementierung muss weiterhin mit Tests beginnen und darf den hier definierten Umfang nicht erweitern.

