# RSM – Task Forking

## 1. Ziel und Abgrenzung

`fork_task` erzeugt aus einem bestehenden Task einen neuen, unabhängigen
Task, der den vollständigen fachlichen Zustand des Quell-Tasks zu einer
definierten Event-Watermark als historischen Snapshot enthält.

Der Fork ist eine **historische Zustandskopie**, kein Merge und keine
Synchronisation:

- Der Quell-Task bleibt unverändert und kann weiterentwickelt werden.
- Der Fork erhält eine eigene, unabhängige Event-Historie. Es werden keine
  Quell-Events und keine Quell-Idempotency-Records kopiert.
- Übernommene Objekte sind mit den normalen Core-Operationen weiter
  bearbeitbar; übernommene Versionen, Statuswerte und Zeitstempel bleiben
  erhalten.
- Ein Fork eines Forks ist erlaubt. `task_forks.source_task_id` verweist
  auf den unmittelbaren Vorgänger; es wird keine automatisch abgeflachte
  Herkunftskette gespeichert.
- Es gibt keine Rückübertragung, keine Synchronisation und keine
  Statuskaskaden zwischen Quell- und Fork-Task.

## 2. Core-API

```python
def fork_task(
    self,
    *,
    idempotency_key: str,
    source_task_id: str,
    as_of_sequence: int | None = None,
    title: str | None = None,
) -> dict[str, Any]: ...
```

```python
def get_fork_provenance(self, *, task_id: str) -> ForkProvenance | None: ...
```

### Watermark-Semantik

- `as_of_sequence=None`: innerhalb der Schreibtransaktion wird die
  aktuelle `last_event_seq`-Watermark des Quell-Tasks verwendet.
- Explizite Watermark: nur `type(value) is int` und
  `1 <= value <= current_sequence`. `bool` ist kein gültiger Integer.
- `0`, negative Werte, Werte oberhalb der aktuellen Watermark und falsche
  Typen führen zu `ValidationError`.
- Unbekannter Quell-Task führt zu `TaskNotFound`.
- Ungültige Event-Cursor, fehlendes Event an der Watermark, Events oberhalb
  des Cursors, Lücken oder fehlerhafte Event-Payloads führen zu
  `IntegrityViolation`.

Eine explizite historische Watermark bleibt gültig, auch wenn der
Quell-Task später weiterentwickelt wird. In den Fork gehen ausschließlich
Ereignisse bis einschließlich der gewählten Watermark ein. Die
Rekonstruktion verwendet die Event-Historie als maßgebliche Quelle
(`_replay_prefix`), nicht den aktuellen Projektionszustand.

## 3. Übernommene Inhalte

**Task:** neue ID, Status `ACTIVE`, historischer Quell-Titel als Standard
(optional per `title` überschrieben), `created_at`/`updated_at` =
`forked_at`.

**Items:** alle Items des historischen Zustands mit neuen Item-IDs;
`item_type`, `content`, `content_revision`, `status` (inkl. terminaler
Status), `version` sowie `created_at`/`updated_at` bleiben unverändert.

**Evidence:** alle Evidence-Datensätze mit neuen Evidence-IDs; Inhalte,
Hashes, Locator, Metadaten, Provenienz und Zeitstempel bleiben
unverändert.

**Item-Evidence-Links:** alle Links des historischen Zustands; beide
Endpunkt-IDs werden auf die neuen Fork-IDs umgestellt. `relation`,
`created_by` und `created_at` bleiben erhalten. Links ohne eigene ID
behalten ihre Identität über `(source_task_id, source_item_id,
source_evidence_id, relation)`; unterschiedliche Relationen zwischen
demselben Item-/Evidence-Paar bleiben eigenständige Links.

**Relationships:** alle Relationships mit neuen Relationship-IDs; beide
Endpunkte werden auf Fork-IDs umgestellt. `ACTIVE` und `REVOKED`
inklusive Lifecycle-Felder (`relationship_version`, `revoked_at`,
`revoked_reason`) und Zeitstempel bleiben erhalten. Symmetrische
Relationship-Typen werden nach der ID-Neuzuordnung erneut kanonisch
sortiert.

## 4. Atomarität und Idempotenz

Die gesamte Operation läuft in genau einer `BEGIN IMMEDIATE`-Transaktion:

1. Idempotenz-Probe (`fork_task`-Operation, kanonischer Request)
2. Quell-Task und Watermark prüfen
3. Historischen Quellzustand rekonstruieren
4. Fork-Titel und neue IDs bestimmen
5. Neuen Task, Provenienz- und Mapping-Projektionen, Events und
   Idempotency-Record schreiben
6. `COMMIT`

Jeder Fehler — einschließlich eines Foreign-Key-Verstoßes — rollt die
gesamte Transaktion zurück. Ein Teil-Fork bleibt niemals sichtbar.

Die Idempotenz folgt der bestehenden Core-Infrastruktur: der kanonische
Request enthält `source_task_id`, `as_of_sequence` und `title` exakt wie
übergeben (`None` bleibt `None`, keine Default-Auflösung vor der Probe).
Gleicher Key und gleicher Request liefern die ursprünglich gespeicherte
Response — auch wenn sich der Quell-Task inzwischen verändert hat; es
findet dann keine Quellrekonstruktion statt. Gleicher Key und abweichender
Request führen zu `IdempotencyConflict`. `executed_at_sequence` ist die
letzte Event-Sequenz des neuen Fork-Tasks.

## 5. Event-Modell

Die Event-Historie des Fork-Tasks beginnt deterministisch mit:

1. `TASK_CREATED`
2. `TASK_FORK_RECORDED`
3. `ITEM_FORKED` … (sortiert nach Quell-Item-ID)
4. `EVIDENCE_FORKED` … (sortiert nach Quell-Evidence-ID)
5. `ITEM_EVIDENCE_FORKED` … (sortiert nach
   `(source_item_id, source_evidence_id, relation)`)
6. `RELATIONSHIP_FORKED` … (sortiert nach Quell-Relationship-ID)

`TASK_FORK_RECORDED` muss das zweite Event des Tasks sein. Alle
`*_FORKED`-Events tragen ein `fork_ref`-Objekt mit Quell-Task,
Quell-Watermark und Quell-Identität. `ITEM_EVIDENCE_FORKED` enthält
darüber hinaus die gemappten Fork-IDs; `fork_ref.relation` muss der
Entity-Relation entsprechen. Die Replay-Handler validieren alle Payloads
strikt und erzeugen keine synthetischen Folge-Transitions.

## 6. Provenienz- und Mapping-Projektionen

Drei Tabellen werden als abgeleitete Projektionen des Event-Logs
geführt:

- `task_forks`: `fork_task_id`, `source_task_id`, `source_sequence`,
  `forked_at`, `schema_version`. Der Quellbezug ist ein Foreign Key auf
  `(tasks.task_id, events.event_seq)` und verweist auf den unmittelbaren
  Vorgänger.
- `fork_id_map`: `(fork_task_id, entity_type, source_entity_id)` →
  `fork_entity_id` für `ITEM`, `EVIDENCE`, `RELATIONSHIP`.
- `fork_link_map`: Abbildung der Item-Evidence-Links über
  `(source_item_id, source_evidence_id, relation)` auf
  `(fork_item_id, fork_evidence_id, relation)`; der Parent-Key
  `(item_id, evidence_id, relation)` der `item_evidence`-Tabelle ist
  per Primary Key garantiert.

**Der Event-Log ist autoritativ.** Die drei Tabellen sind ausschließlich
rekonstruierbare Projektionen; es gibt keine unabhängigen Schreib- oder
Reparaturpfade. `verify_replay` rekonstruiert die erwarteten Inhalte
aus `TASK_FORK_RECORDED` und den `*_FORKED`-Events und vergleicht alle
drei Projektionen vollständig (mengen- und wertbasiert). Fehlende,
zusätzliche oder abweichende Einträge — ebenso Provenienzprojektionen bei
Nicht-Fork-Tasks — führen zu `IntegrityViolation`. `verify_replay`
repariert nichts und meldet eine bestehende Beschädigung bei jedem Aufruf
erneut.

`get_fork_provenance(task_id=...)` liest `task_forks`, `fork_id_map` und
`fork_link_map` in genau einer Read-Transaktion und gibt ein
`ForkProvenance`-Objekt oder `None` zurück. `None` bedeutet ausschließlich,
dass kein `task_forks`-Eintrag existiert — es ist **kein**
Integritätsnachweis. Ein vorhandenes `ForkProvenance`-Objekt ist
ebenfalls kein Integritätsnachweis; die Integritätsprüfung bleibt
`verify_replay` vorbehalten. Die Methode rekonstruiert keine Events,
prüft keine Vollständigkeit, repariert nichts und erzeugt keine
Events oder Idempotency-Records.

## 7. Schema und Foreign Keys

Die neuen Tabellen werden über `CREATE TABLE IF NOT EXISTS` im bestehenden
Schema-Initialisierungsablauf angelegt und sind mit bestehenden Datenbanken
kompatibel. Vor der Aktivierung prüft `_validate_fork_schema` die
tatsächliche Datenbank:

- `PRAGMA foreign_keys = ON` auf jeder konfigurierten Verbindung
  (`_configure_connection`, auch `new_connection()`).
- Eindeutiger Parent-Key `(item_id, evidence_id, relation)` in
  `item_evidence` (Primary Key).
- Alle benötigten Foreign Keys und Parent-Key-Eindeutigkeiten per
  `PRAGMA foreign_key_list` / Index-Inspektion.

Eine Datenbank mit ungeeignetem Alt-Schema lässt die Initialisierung
kontrolliert mit `StorageError` fehlschlagen; es gibt kein stilles
Vertrauen auf ein neueres Quellschema. Ein Foreign-Key-Verstoß beim
Schreiben eines Fork-Links rollt die gesamte Fork-Transaktion zurück.

## 8. Grenzen

- Kein Merge, keine Synchronisation, keine Rückübertragung von Änderungen.
- Keine MCP-Tools oder -Resources für Forks.
- Keine neuen Execute- oder Approval-Mechanismen.
- Keine Änderung bestehender Event-Verträge regulärer Operationen.
- `get_fork_provenance` ist eine Projektionslesung, keine
  Integritätsprüfung.
