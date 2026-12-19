# AGENTS.md — Reasoning State Manager (RSM)

## 1. Projektziel

Der Reasoning State Manager (RSM) ist ein deterministisches Core-Modul zur Verwaltung des Wissens- und Entscheidungszustands einer Aufgabe.

Er verwaltet insbesondere:

- Tasks
- Items / Claims
- Evidence
- Evidence-Zuordnungen
- definierte Statusübergänge
- unveränderliche Ereignishistorie
- aktuelle Zustandsprojektionen
- Idempotenz
- überprüfbare Rekonstruktion durch Replay

Der RSM ist unabhängig von LLMs, Modellen, Providern und Agentenframeworks.

**Grundprinzip:**

> Ein LLM oder Agent darf Zustandsänderungen vorschlagen. Ausschließlich der deterministische Core entscheidet anhand expliziter Regeln, ob eine Änderung zulässig ist.

Der RSM bewertet nicht eigenständig, ob eine Aussage wahr ist. Er verwaltet nachvollziehbar, welche Aussagen existieren, welchen Status sie haben und welche Evidenz ihnen zugeordnet wurde.

## 2. Verbindliche Architekturprinzipien

Diese Prinzipien haben Vorrang vor Implementierungskomfort und Funktionsumfang.

### 2.1 Deterministischer Core

- Fachliche Regeln liegen ausschließlich im Core.
- Die Transition-Matrix liegt zentral und darf nicht über mehrere Module verteilt werden.
- Versionsprüfung, Idempotenz und Replay-Regeln sind Core-Verantwortung.
- Der Storage-Adapter darf keine fachlichen Entscheidungen treffen.
- Gleiche Eingaben und gleicher Ausgangszustand müssen zu gleichen fachlichen Ergebnissen führen.
- Zufällige IDs und Zeitstempel dürfen die fachliche Entscheidung nicht beeinflussen.

### 2.2 Klare Verantwortungsgrenzen

| Komponente | Verantwortung |
|---|---|
| Core | Fachregeln, Validierung, Transitionen, Idempotenz, Replay |
| Storage | Persistenz und technische Datenbankoperationen |
| API | Strukturierte Requests, Responses und Fehler |
| Agent / LLM | Vorschläge und externe Eingaben |
| Evidence | Nachvollziehbare Referenzen und Inhalte |
| Event Log | Unveränderliche Änderungshistorie |

SQLite ist ein persistenter Adapter und nicht der Ort für fachliche Logik.

### 2.3 Keine impliziten Wahrheitsentscheidungen

Folgendes ist ausdrücklich unzulässig:

- Evidence automatisch als Beweis behandeln.
- Ein Item allein aufgrund vorhandener Evidence bestätigen.
- LLM-Bewertungen automatisch in Statusübergänge umwandeln.
- Confidence-Scores als Ersatz für explizite Zustandsregeln verwenden.
- Aus einer Evidence-Verknüpfung eine Bestätigung ableiten.

Eine Evidence-Verknüpfung beschreibt ausschließlich eine Zuordnung.

`SUPPORTS`, `CONTRADICTS` und `CONTEXT` sind Beziehungen, keine Wahrheitsgarantien.

### 2.4 Keine versteckten Schreiboperationen

Jede persistente Zustandsänderung muss:

1. durch eine definierte Core-Operation erfolgen,
2. vollständig validiert werden,
3. innerhalb einer Transaktion stattfinden,
4. ein entsprechendes Event erzeugen,
5. die Projektion und das Event Log konsistent halten.

Keine direkte Statusänderung außerhalb dieses Ablaufs.

## 3. Arbeitsweise des Coding-Agents

### 3.1 Vor jeder Implementierung

Zuerst das vorhandene Repository untersuchen:

- Verzeichnisstruktur
- vorhandene Module
- bestehende Architekturentscheidungen
- Abhängigkeiten
- Teststruktur
- Python-Version und unterstützte Laufzeitumgebung
- vorhandene Konventionen

Keine Greenfield-Struktur voraussetzen, bevor das Repository tatsächlich untersucht wurde.

Bestehende Implementierungen und Entscheidungen nicht ohne Begründung ersetzen.

Wenn eine bestehende Architekturentscheidung mit dieser Datei kollidiert, den Konflikt benennen und vor einer grundlegenden Änderung klären.

### 3.2 Kleine, überprüfbare Schritte

- Kleine Änderungen gegenüber großen Umbauten bevorzugen.
- Jede Änderung muss einen klaren Zweck haben.
- Keine unnötigen Abstraktionsschichten.
- Keine vorsorglichen Frameworks.
- Keine spekulativen Erweiterungen.
- Keine Änderungen außerhalb des vereinbarten Umfangs.

Nach jedem sinnvollen Implementierungsschritt:

1. Tests ausführen.
2. Ergebnisse prüfen.
3. Regressionen untersuchen.
4. Änderungen nachvollziehbar dokumentieren.

Keine Tests als erfolgreich melden, die nicht tatsächlich ausgeführt wurden.

### 3.3 Keine stillschweigenden Architekturentscheidungen

Bei unklaren Anforderungen:

- Problem konkret beschreiben.
- Betroffene Invarianten benennen.
- Mögliche Lösungen gegenüberstellen.
- Vor einer irreversiblen oder grundlegenden Entscheidung Rückfrage stellen.

Nicht eigenmächtig eine fachliche Bedeutung erfinden.

Insbesondere Statussemantik, Event-Verträge und Persistenzgarantien dürfen nicht aus Bequemlichkeit verändert werden.

## 4. Phase 1 — Stable Core

Phase 1 ist bewusst eng begrenzt.

Ziel ist ein kleiner, zuverlässiger und vollständig testbarer Core.

### Vorgesehener Funktionsumfang

- `create_task`
- `add_item`
- `add_evidence`
- `link_evidence`
- `get_item`
- `list_items`
- `propose_transition`
- `apply_transition`
- `get_events`
- `get_snapshot`
- `verify_replay`

`assess_evidence` ist zunächst optional und nicht Bestandteil des notwendigen Phase-1-Funktionsumfangs.

### Nicht Bestandteil von Phase 1

Folgende Funktionen dürfen nicht eigenständig vorgezogen werden:

- MCP-Integration
- LLM-Integration
- automatische Wahrheitsbewertung
- automatische Widerspruchserkennung
- Dependency Engine
- Vektordatenbank
- semantische Suche
- automatische Konfliktauflösung
- persistente Transition-Proposals
- vollständige Content-Revisionsverwaltung
- Hash-Chaining oder kryptografische Event-Signaturen
- verteilte Datenbankunterstützung
- zusätzliche Agenten- oder Workflow-Frameworks

Diese Funktionen können später separat bewertet werden.

## 5. Datenintegrität

### 5.1 Unveränderliche Inhalte

Nach Erstellung sind folgende Inhalte in Phase 1 unveränderlich:

- Item-Content
- Item-Metadaten
- Evidence-Inhalt
- Evidence-Provenance
- bereits gespeicherte Events

Eine spätere Inhaltsänderung ist keine normale Statusänderung und benötigt ein eigenes, ausdrücklich entworfenes Revisionsmodell.

### 5.2 Event Log

Das Event Log ist append-only.

- Keine Updates bestehender Events.
- Keine Löschung bestehender Events.
- Monotone `event_seq` pro Task.
- Eindeutigkeit von `(task_id, event_seq)`.
- Event-Payloads müssen Replay ermöglichen.
- Event-Payloads enthalten eine `schema_version`.

Die Event-Reihenfolge wird ausschließlich anhand der Sequenznummer bestimmt, niemals anhand von Zeitstempeln.

### 5.3 Projektion und Replay

Der aktuelle Datenbankzustand ist eine materialisierte Projektion der Ereignishistorie.

`verify_replay()` muss:

1. Events in Sequenzreihenfolge lesen.
2. den Zustand deterministisch rekonstruieren.
3. die rekonstruierte Projektion mit dem gespeicherten Zustand vergleichen.
4. Abweichungen eindeutig melden.

Replay darf keine automatische Reparatur durchführen.

Eine Reparaturfunktion wäre eine eigenständige spätere Operation.

### 5.4 Cross-Task-Integrität

Referenzen zwischen Items, Evidence und Events müssen zur gleichen Task gehören.

Eine einfache Existenzprüfung reicht nicht.

Die Datenbank soll Cross-Task-Referenzen zusätzlich durch geeignete zusammengesetzte Foreign Keys absichern, soweit das Schema dies ermöglicht.

Der Core muss entsprechende Fehler ebenfalls als typisierte Fehler behandeln.

## 6. Transitionen

Alle erlaubten Statusübergänge werden zentral definiert.

Vorgesehener Ort:

`core/transitions.py`

Kein anderes Modul darf eigene Transition-Regeln implementieren.

### 6.1 Propose und Apply

`propose_transition()`:

- ist read-only,
- prüft die grundsätzliche Zulässigkeit,
- verändert keine Daten,
- erzeugt kein Event,
- stellt keine Freigabe dar.

`apply_transition()`:

- vertraut keinem vorherigen Proposal,
- liest den aktuellen Zustand erneut,
- prüft die erwartete Version,
- validiert die Transition vollständig erneut,
- prüft Evidence-Referenzen,
- führt die Änderung atomar aus.

Ein Proposal ist weder Berechtigung noch Sicherheitstoken.

### 6.2 Statussemantik

Die vorgesehene Statusmatrix ist Teil des Phase-0-Designs.

Sie darf nicht eigenständig erweitert oder umgedeutet werden.

Insbesondere folgende Punkte müssen fachlich geklärt sein, bevor die endgültige Matrix implementiert wird:

- Bedeutung von `CONFIRMED` bei `DECISION`
- Unterschied zwischen `CONFIRMED` und `RESOLVED`
- Wiederaktivierung abgelehnter Hypothesen
- erneute Prüfung invalidierter Items
- Lebenszyklus von `OPEN`

Wenn diese Punkte nicht eindeutig entschieden sind, die Implementierung der betroffenen Regeln zurückstellen und die offenen Entscheidungen dokumentieren.

## 7. Transaktionen und Idempotenz

### 7.1 Atomarität

Eine erfolgreiche Schreiboperation muss alle zugehörigen Änderungen gemeinsam committen:

- Projektion
- Event
- Event-Sequenz
- Idempotency Record

Ein Fehler an beliebiger Stelle muss die gesamte Transaktion zurückrollen.

Es darf keinen Zustand geben, in dem eine Mutation erfolgreich gespeichert wurde, das zugehörige Event aber fehlt.

### 7.2 SQLite

Vorgesehene Konfiguration für Phase 1:

- Foreign Keys aktiviert
- WAL-Modus
- `synchronous = FULL`
- begrenzter `busy_timeout`
- `BEGIN IMMEDIATE` für Schreibtransaktionen
- kurze Transaktionen
- explizites Commit und Rollback

Keine externen Aufrufe innerhalb einer Transaktion.

Keine LLM-Aufrufe innerhalb einer Transaktion.

Keine unbegrenzten Retry-Schleifen bei Datenbankkonflikten.

SQLite wird in Phase 1 nicht als verteilte oder netzwerkbasierte Datenbank behandelt.

### 7.3 Idempotenz

Idempotency Keys sind Bestandteil des öffentlichen Schreibvertrags.

Regeln:

- Gleicher Key und gleicher Request: ursprüngliche Response zurückgeben.
- Gleicher Key und anderer Request: `IdempotencyConflict`.
- Keine doppelte Mutation.
- Kein doppeltes Event.
- Idempotency Record und Mutation werden atomar gespeichert.

Der Request-Hash muss aus einer kanonischen Darstellung der fachlichen Requestdaten entstehen.

Zufällige interne IDs und Zeitstempel gehören nicht in den fachlichen Request-Hash.

## 8. Fehlerbehandlung

Keine rohen SQLite-Ausnahmen über die externe API durchreichen.

Fehler müssen strukturiert und typisiert sein.

Vorgesehene Fehlerklassen umfassen unter anderem:

- `ValidationError`
- `TaskNotFound`
- `ItemNotFound`
- `EvidenceNotFound`
- `InvalidTransition`
- `VersionConflict`
- `IdempotencyConflict`
- `CrossTaskReferenceError`
- `MissingEvidenceOrReason`
- `StorageBusy`
- `IntegrityViolation`
- `StorageError`

Fehler dürfen nicht stillschweigend in Erfolg, leere Ergebnisse oder alternative Zustände umgewandelt werden.

Insbesondere gilt:

> Ein fehlgeschlagener Schreibvorgang darf niemals einen teilweise veränderten persistenten Zustand hinterlassen.

## 9. Testpflichten

Tests sind Bestandteil der Implementierung und keine nachträgliche Qualitätssicherung.

Mindestens folgende Invarianten müssen geprüft werden:

| Invariante | Erwartung |
|---|---|
| State Integrity | Projektion und Event Log sind konsistent |
| Atomicity | Fehler hinterlassen keine Teiländerungen |
| No Silent Mutation | Jede Mutation erzeugt ein Event |
| Deterministic Transitions | Nur definierte Übergänge sind möglich |
| Version Integrity | Veraltete Versionen werden abgelehnt |
| Evidence Separation | Evidence bedeutet keine Bestätigung |
| Cross-Task Integrity | Fremde Referenzen werden abgelehnt |
| Idempotency | Wiederholungen erzeugen keine Duplikate |
| Reconstructability | Replay rekonstruiert den Zustand |
| Event Immutability | Events können nicht geändert oder gelöscht werden |
| Concurrency | Parallele Schreibzugriffe verletzen keine Invarianten |
| Time Determinism | Zeitstempel bestimmen nicht die Event-Reihenfolge |

### Negativtests

Explizit testen:

- ungültige Transition
- veraltete Version
- fehlende Evidence
- unbekannte Evidence
- Cross-Task-Referenz
- doppelter Idempotency Key mit abweichendem Request
- Fehler beim Event-Insert
- Fehler nach einer Projektion-Änderung
- parallele identische Requests
- parallele konkurrierende Transitionen
- manipulierte Projektion
- fehlende oder beschädigte Events
- fehlerhaftes Event-Payload

Tests müssen das tatsächliche Verhalten prüfen und dürfen nicht nur interne Implementierungsdetails bestätigen.

## 10. Codequalität

- Klare Modulgrenzen.
- Kleine Funktionen mit eindeutiger Verantwortung.
- Typisierte Requests, Responses und Fehler.
- Explizite Abhängigkeiten.
- Injizierbare Clock.
- Keine versteckten globalen Zustände.
- Keine unnötigen externen Abhängigkeiten.
- Keine übermäßige Abstraktion.
- Keine Duplikation fachlicher Regeln.

Code soll nachvollziehbar und wartbar bleiben.

Eine einfachere Lösung ist vorzuziehen, sofern sie dieselben Invarianten erfüllt.

## 11. Dokumentation und Änderungsnachweise

Bei Architekturänderungen dokumentieren:

- Ausgangsproblem
- betroffene Invariante
- getroffene Entscheidung
- technische Konsequenzen
- neue oder geänderte Tests

Bestehende Architekturentscheidungen nicht stillschweigend überschreiben.

Bei offenen Punkten klar zwischen folgenden Kategorien unterscheiden:

- entschieden
- vorgeschlagen
- noch offen
- technisch umgesetzt
- getestet
- nicht getestet

Eine geplante Funktion darf nicht als implementiert dargestellt werden.

## 12. Abschlussbericht jeder Implementierungsphase

Nach Abschluss eines Arbeitsschritts eine kurze, überprüfbare Zusammenfassung liefern:

1. Was wurde geändert?
2. Welche Dateien wurden angelegt oder geändert?
3. Welche Architekturentscheidungen wurden umgesetzt?
4. Welche Invarianten werden dadurch abgesichert?
5. Welche Tests wurden ausgeführt?
6. Wie lautet das tatsächliche Testergebnis?
7. Welche Punkte sind noch offen?
8. Gibt es bekannte Einschränkungen oder Risiken?

Keine unbelegten Aussagen wie „vollständig sicher“, „race-condition-frei“ oder „100 % deterministisch“.

Solche Aussagen müssen auf konkrete Eigenschaften und Tests zurückgeführt werden.

---

## 13. Oberste Priorität

Die Prioritäten des Projekts lauten:

1. **State Integrity**
2. **Atomicity**
3. **Deterministic Behavior**
4. **Idempotency**
5. **Reconstructability**
6. **Minimal Complexity**
7. **Extensibility**

Neue Funktionen dürfen keine dieser Eigenschaften schwächen.

Der RSM soll zuerst ein kleiner, verlässlicher Zustandsmanager sein.

Erst wenn dieser Core nachweisbar stabil ist, werden zusätzliche Fähigkeiten erwogen.

**Leitgedanke:**

> Nicht möglichst viel Reasoning speichern. Sondern jederzeit nachvollziehbar wissen, was der aktuelle Zustand ist, wie er entstanden ist und ob er sich zuverlässig rekonstruieren lässt.s
