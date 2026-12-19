# RSM Phase 4 – Historical State Reconstruction

## 1. Ziel und Scope

Phase 4 spezifiziert eine read-only Rekonstruktion des RSM-Zustands nach einer bestimmten Event-Sequenz. Sie ist deterministisch, task-isoliert und verwendet das Event Log als alleinige Quelle des historischen Domain-Zustands. Der Zustand entspricht exakt dem Zustand nach Anwendung des Events mit der Zielsequenz.

**BELEGT:** Phase 0 definiert ein append-only Event Log, monotone `event_seq` pro Task und Replay als Rekonstruktion nach Sequenz.

Nicht enthalten sind Zeitstempelrekonstruktion, historische Persistenz, Caches, Agenten-/LLM-Integration sowie Wahrheits- oder Konfliktbewertung.

## 2. API-Vertrag

```python
reconstruct_historical_context(
    *, task_id: str, as_of_sequence: int
) -> HistoricalContextObject
```

`as_of_sequence` ist der einzige historische Referenzparameter. Er ist nur gültig, wenn `type(as_of_sequence) is int`; insbesondere ist `bool` ungültig. Die Fehlerbehandlung erfolgt in dieser festen Reihenfolge:

1. Task innerhalb des etablierten SQLite-Read-Snapshots suchen.
2. Existiert der Task nicht, `TaskNotFound` auslösen.
3. Den aktuellen Task-Watermark und die technischen Cursorbedingungen prüfen.
4. Bei beschädigtem Cursor `IntegrityViolation` auslösen.
5. `as_of_sequence` gegen den gültigen aktuellen Watermark prüfen.
6. Bei falschem Typ, 0, negativen Werten oder einem Wert oberhalb des Watermarks `ValidationError` auslösen.
7. Erst danach das historische Eventpräfix rekonstruieren und validieren.

Diese Reihenfolge ist auch bei gleichzeitig vorliegenden Fehlerbedingungen maßgeblich. Beschädigte Events, fehlende Sequenzen, ungültige Header, Payloads oder Referenzen innerhalb des anschließend geprüften Präfixes führen zu `IntegrityViolation`.

Die Operation ruft `verify_replay()` nicht automatisch auf, repariert nichts und verändert keine Daten.

**OFFEN:** Der konkrete Modulpfad und Exportname sind vor der Implementierung zu bestätigen. Die oben definierte Semantik bleibt davon unberührt.

## 3. Sequenzsemantik

Der gültige Bereich ist `1 <= as_of_sequence <= current_watermark`.

- Das vollständige Präfix `1 .. as_of_sequence` muss vorhanden und lückenlos sein.
- Ein fehlendes Event innerhalb des Präfixes oder an der Zielsequenz ist `IntegrityViolation`.
- Die Event-Reihenfolge wird ausschließlich über `event_seq` bestimmt.
- `created_at` bestimmt weder Auswahl noch Reihenfolge.
- Eine automatische Begrenzung auf den letzten bekannten Zustand ist unzulässig.

**BELEGT:** Phase 0 verbietet Zeitstempel als Event-Reihenfolge; die aktuelle Implementierung erzeugt und liest sequenzbasiert.

## 4. Historische Datenquelle

Das Event Log ist die alleinige Quelle für historischen Task, Items, Evidence, Item-Evidence-Verknüpfungen und Relationships.

Der historische Task beginnt mit dem `TASK_CREATED`-Event. Spätere Task-Payloads dürfen den Task-Zustand nur entsprechend den bereits bestehenden Eventverträgen fortschreiben; zusätzliche Task-Änderungsregeln werden in Phase 4 nicht erfunden. `task.last_event_seq` im historischen Ergebnis bezeichnet ausschließlich den Rekonstruktionsstand und hat immer den Wert `as_of_sequence`. Dieser Cursorwert wird nicht ungeprüft aus einem Event-Payload übernommen. Die Provenienz des Tasks bezeichnet weiterhin das Event, aus dessen Payload der zuletzt rekonstruierte Task-Domain-Zustand stammt. Cursorwert und Provenienz haben damit unterschiedliche Bedeutungen und dürfen nicht miteinander verwechselt werden.

Die aktuelle Task-Projektion darf ausschließlich für Task-Existenz, den aktuellen `last_event_seq`-Watermark und die technische Cursorprüfung gelesen werden. Aktuelle Task-Felder und alle anderen aktuellen Projektionen dürfen nicht in den historischen Zustand übernommen oder als Fallback verwendet werden. Fehlende historische Informationen sind ein Integritätsfehler.

Events nach `as_of_sequence` werden nicht angewendet und ihr fachlicher Inhalt beeinflusst den historischen Zustand nicht.

## 5. Rückgabemodell

Phase 4 verwendet ein vom aktuellen Context unterscheidbares äußeres Ergebnis:

```python
@dataclass(frozen=True)
class HistoricalContextObject:
    schema_version: int
    as_of_sequence: int
    current_watermark: int
    task: ContextTask
    snapshot: ContextSnapshot
```

Die Phase-3-Datentypen für Task, Items, Evidence, Links, Relationships und Provenienz werden wiederverwendet, sofern ihre Semantik unverändert bleibt.

- `schema_version == 1`.
- `task.data` stammt ausschließlich aus dem Eventpräfix.
- `snapshot.items`, `evidence`, `item_evidence` und `relationships` zeigen ausschließlich den Stand nach der Zielsequenz.
- `snapshot.last_event_seq == as_of_sequence`; `current_watermark` bleibt separat.
- Jedes historische Objekt — Task, Item, Evidence, Item-Evidence-Verknüpfung und Relationship — trägt `ContextProvenance(source="event_log")` mit dem tatsächlichen `event_seq` und `event_id` des Events, das seinen zuletzt rekonstruierten Zustand geliefert hat.
- Provenienz beschreibt Herkunft, nicht eine vollständige kausale Kette.
- Äußere Dataclasses bleiben frozen; Daten-Dictionaries sind unabhängige Kopien ohne Storage-Referenzen.
- Aktuelle `ContextHistory`-Daten werden nicht automatisch übernommen; das Ergebnis ist ein Zustand, keine aktuelle Eventanzeige.

`ContextSnapshot` wird wiederverwendet. `snapshot.last_event_seq` ist stets die letzte Sequenz des repräsentierten Zustands; bei historischer Rekonstruktion entspricht sie `as_of_sequence`. Der aktuelle Watermark bleibt ausschließlich als `HistoricalContextObject.current_watermark` separat.

## 6. Replay-Architektur

Historische Rekonstruktion und `verify_replay()` verwenden gemeinsame Event-Validierung, gemeinsame Aggregate-Handler und gemeinsame Integritätsregeln, aber getrennte Orchestrierung und getrennte Operationen.

`verify_replay()` rekonstruiert weiterhin die vollständige Historie, vergleicht sie mit aktuellen Projektionen und repariert nichts. Die historische Operation verarbeitet ausschließlich `1 .. as_of_sequence`, verwendet einen unabhängigen flüchtigen Replay-Zustand, vergleicht nicht mit aktuellen Domain-Projektionen und schreibt nichts.

Sie darf nicht als vollständiges Replay mit anschließendem Abschneiden implementiert werden, wenn dadurch aktuelle Projektionen zur historischen Quelle werden.

Die gemeinsame Infrastruktur darf die bestehenden Phase-1-/Phase-2-Replay-Verträge nicht verändern, nur um Phase 4 zu vereinfachen.

## 7. Event-Validierung

Das Präfix wird vollständig validiert:

- Header, `schema_version`, `task_id`, `event_seq`, `event_type`, `aggregate_type` und `aggregate_id`;
- exakte Sequenzkontinuität und zulässige Eventtypen;
- Payload-Schema und Datentypen;
- Task-Isolation und Cross-Task-Referenzen;
- Aggregate-Lifecycle, Versionsübergänge und unveränderliche Felder;
- historische Endpunktintegrität;
- Relationship-Lifecycle.

Das Task-Anfangsevent muss am Präfixanfang stehen. Aggregate dürfen nur einmal angelegt werden. Änderungsereignisse setzen ein bereits rekonstruiertes Aggregate und die passende Vorgängerversion voraus. Links setzen beide bereits existierenden Endpunkte voraus.

Relationships dürfen nur entstehen, wenn beide Endpunkte zu diesem historischen Zeitpunkt existieren und zur Task gehören. Changes und Revokes benötigen passende ID, Version, unveränderliche Endpunkte und die Phase-2-Lifecycle-Regeln. Spätere Existenz eines Endpunkts heilt kein früher ungültiges Relationship-Event.

**BELEGT:** Phase 1/2 verlangen Replay, Cross-Task-Integrität, unveränderliche Inhalte, Versionsprüfung und Relationship-Endpunkt-/Lifecycle-Prüfungen.

## 8. Events außerhalb des Präfixes und Cursor

Events oberhalb `as_of_sequence` werden weder fachlich validiert noch angewendet. Davon getrennt gelten die globalen technischen Cursorprüfungen im aktuellen Snapshot:

- Das Event am aktuellen `tasks.last_event_seq` muss existieren.
- Kein Event darf oberhalb dieses Watermarks existieren.

Diese Prüfungen stellen nur die Existenz des Events am aktuellen Watermark und das Fehlen von Events oberhalb dieses Watermarks fest. Sie validieren keine Payloads von Events außerhalb des angeforderten Präfixes und ersetzen kein vollständiges Replay. Ein beschädigter aktueller Cursor führt zu `IntegrityViolation`, auch wenn das gewünschte Präfix isoliert rekonstruierbar wäre. Lücken außerhalb des Präfixes sind Sache von `verify_replay()`.

## 9. Transaktion und Nebenläufigkeit

Alle Reads erfolgen auf einer Verbindung in genau einer SQLite-Read-Transaktion. Der erste Task-SELECT etabliert den Snapshot. Innerhalb dieses Snapshots gilt die Fehlerreihenfolge des API-Vertrags: zuerst Task-Existenz, danach Watermark und Cursorprüfungen, anschließend die Sequenzvalidierung und erst danach das Lesen, Rekonstruieren und Validieren des Eventpräfixes. Die Anwendung erfolgt ausschließlich im Speicher.

Ein konkurrierender Commit darf keinen Mischzustand erzeugen: Watermark und Eventdaten stammen aus demselben Snapshot. Es gibt keine Writes, Migrationen, Events, Projektionupdates oder Idempotency-Änderungen. Fehler beenden die Transaktion vollständig und erzeugen keine teilweise Rückgabe.

## 10. Determinismus und Provenienz

Bei gleichem Eventpräfix ist das Ergebnis deterministisch: Anwendung in `event_seq`-Reihenfolge, stabile Sortierung nach bestehenden Phase-3-Regeln, keine Zeitstempelordnung und keine Zufallswerte. `created_at` bleibt Dateninhalt, ist aber keine Referenz. Historische Provenienz verwendet ausschließlich `source="event_log"`.

## 11. Abnahmekriterien

Nachzuweisen sind:

1. Rekonstruktion repräsentativer Sequenzen über den vollständigen Lifecycle.
2. Historische Daten ausschließlich aus dem Präfix.
3. Unabhängigkeit von manipulierten aktuellen Projektionen.
4. Typisierte Fehler für unbekannte Task, ungültige Sequenz, fehlendes Event und beschädigte Payload.
5. Historische Prüfung von Versions-, Lifecycle-, Cross-Task- und Endpunktinvarianten.
6. Keine Beeinflussung durch Events nach der Zielsequenz.
7. Erkennung eines beschädigten aktuellen Cursors.
8. Read-only-Verhalten, deterministische Wiederholbarkeit und Snapshot-Konsistenz.
9. Unveränderter bestehender `verify_replay()`-Vertrag.

## 12. Testszenarien

Tests müssen mindestens abdecken: Task-Anfang, Items und Transitionen, Evidence und Links, Relationship Create/Change/Revoke, terminale Zustände, Sequenzgrenzen, unbekannte Tasks, fehlende Präfixevents, beschädigte Header/Payloads, falsche Versionen, Lifecycle-Fehler, Cross-Task-Referenzen, Relationships mit noch nicht existierenden Endpunkten, Events nach der Zielsequenz, aktueller Watermark ohne Event, Event oberhalb des Watermarks, manipulierte aktuelle Projektionen, Wiederholbarkeit, Sortierung, Read-only-Nachweis und einen kontrollierten Zwei-Verbindungs-Snapshot-Test ohne Sleeps. Thread-Fehler müssen im Haupttest sichtbar werden.

**OFFEN:** Konkrete Fixtures und Synchronisationsobjekte sind Testimplementierungsdetails, keine zusätzliche Fachsemantik.

## 13. Explizite Nicht-Ziele

Nicht Bestandteil sind `as_of` nach Zeitstempel, historische Persistenz, Caches, automatische Konflikterkennung/-auflösung, transitive Dependency- oder Impact-Auswertung, automatische Statusinterpretation oder Kaskaden, Agenten/MCP/LLM, neue Eventtypen, Änderungen bestehender Payloads, Reparatur sowie vollständige Replay-Verifikation als versteckte Nebenoperation.

Änderungen an Phase 1–3 sind nur zulässig, soweit sie ausdrücklich notwendige gemeinsame Replay-Infrastruktur betreffen und bestehende Verträge unverändert lassen.

## 14. Offene Entscheidungen vor Implementierung

1. Öffentlicher Modulpfad und Exportname der Operation.
2. Konkrete interne Ausgestaltung der gemeinsamen Replay-Infrastruktur, ohne bestehende Verträge zu verändern.

Diese Punkte dürfen nicht durch eine stille Änderung der Phase-1-, Phase-2- oder Phase-3-Semantik entschieden werden.
