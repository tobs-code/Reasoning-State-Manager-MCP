# RSM Phase 3 – Context Reconstruction

Status: Spezifikationsentwurf; nicht implementiert.

## 1. Ziel und Abgrenzung

Phase 3 ergänzt eine read-only Rekonstruktionsoperation. Sie erzeugt aus einem konsistenten SQLite-Read-Snapshot einen strukturierten Kontext für einen späteren externen Aufrufer.

Der RSM bleibt unabhängig von LLMs, Agenten und Providern. Context Reconstruction bewertet keine Wahrheit, löst keine Konflikte, priorisiert keine Items und verändert keinen persistenten Zustand.

Nicht Bestandteil dieser Phase sind:

- historische `as_of`-Projektionen;
- transitive Dependency- oder Impact-Auswertung;
- automatische Statusinterpretation oder Kaskaden;
- Konflikterkennung oder Konfliktauflösung;
- Agenten- oder LLM-Integration;
- persistente Context-Objekte, Events oder Caches.

## 2. Verantwortlichkeit und Seam

Der bestehende Core bleibt für fachliche Regeln, Integrität, Task-Isolation und Replay verantwortlich. Der Storage-Adapter bleibt für SQLite-Verbindungen und Read-Transaktionen verantwortlich.

Context Reconstruction ist ein read-only Modul am Core-Seam. Es darf bestehende Core-Reads verwenden, muss für eine gemeinsame Ausgabe aber eine einzige Read-Transaktion verwenden. Es darf keine Schreiboperation, kein Event und keinen Idempotency Record erzeugen.

Der externe Aufrufer erhält ein Context Object und interpretiert dieses außerhalb des RSM.

## 3. Öffentliche Operation

Vorgesehen ist eine einzige tiefe Operation:

```python
reconstruct_context(
    *,
    task_id: str,
    include_events: bool = False,
    event_after_sequence: int = 0,
    event_limit: int | None = None,
) -> ContextObject
```

Regeln:

- `task_id` ist Pflicht und wird innerhalb des Read-Snapshots geprüft.
- Unbekannte Tasks erzeugen `TaskNotFound`.
- `event_after_sequence < 0` erzeugt `ValidationError`.
- `event_limit` ist entweder `None` oder mindestens `1`; sonst `ValidationError`.
- `include_events=False` liefert keine Event-Historie, aber weiterhin deren Watermark.
- `event_after_sequence` und `event_limit` werden unabhängig von `include_events` validiert; bei deaktivierter Historie beeinflussen sie keine Ausgabe.
- Impact-Kandidaten sind nicht Bestandteil des Context Objects.

## 4. Context Object

Der Datentyp ist versioniert und unveränderlich:

```python
@dataclass(frozen=True)
class ContextObject:
    schema_version: int
    task: ContextTask
    snapshot: ContextSnapshot
    history: ContextHistory
```

`ContextTask` enthält die vollständigen Task-Projektionsfelder und ein `provenance: ContextProvenance`-Feld. Ebenso enthält jeder Eintrag in `ContextSnapshot` und `ContextHistory` genau ein `provenance`-Feld; die fachlichen Daten bleiben vom Herkunftsobjekt getrennt.

```python
@dataclass(frozen=True)
class ContextSnapshot:
    last_event_seq: int
    items: tuple[ContextItem, ...]
    evidence: tuple[ContextEvidence, ...]
    item_evidence: tuple[ContextItemEvidence, ...]
    relationships: tuple[ContextRelationship, ...]
```

```python
@dataclass(frozen=True)
class ContextHistory:
    included: bool
    complete: bool
    after_sequence: int
    first_event_seq: int | None
    last_event_seq: int | None
    events: tuple[ContextEvent, ...]
```

`schema_version` startet mit `1`.

Die äußeren Context-Dataclasses sind `frozen=True`. Das verhindert die Zuweisung neuer Attributwerte am äußeren Objekt. Eingebettete Dictionaries müssen beim Aufbau unabhängige Datenkopien sein und dürfen keine internen SQLite- oder Storage-Referenzen enthalten. Tiefe Unveränderlichkeit verschachtelter Werte ist in Phase 3 nicht erforderlich.

Die Datentypen `ContextItem`, `ContextEvidence`, `ContextItemEvidence`, `ContextRelationship` und `ContextEvent` enthalten jeweils:

- `data`: die fachlichen Felder der bestehenden Projektion beziehungsweise des unveränderten Event-Datensatzes;
- `provenance`: eine explizite Herkunftsangabe.

Eine mögliche Provenienzstruktur ist:

```python
@dataclass(frozen=True)
class ContextProvenance:
    source: str                # "projection" oder "event_log"
    task_id: str
    event_seq: int | None
    event_id: str | None
```

Dieses Provenienzobjekt wird bei allen Context-Datentypen einschließlich Task verwendet. Für aktuelle Projektionsdaten gilt `source="projection"`, `event_seq=None` und `event_id=None`. Für historische Event-Daten gilt `source="event_log"` und `event_seq` sowie `event_id` identifizieren genau den Event-Datensatz.

Eine Projektion darf nicht ohne ausreichende Grundlage einem einzelnen Event als vollständige Ursache zugeordnet werden. Ihre Provenienz bezeichnet ausschließlich die Quelle der ausgegebenen Daten, nicht eine kausale Erklärung ihrer Entstehung.

Die aktuellen Datenobjekte stammen ausschließlich aus der Projektion. Historische Eventobjekte stammen ausschließlich aus dem Event Log. Historische Events werden nicht in aktuelle Objekte umgewandelt und nicht mit der Projektion vermischt.

## 5. Inhalt des aktuellen Snapshots

`ContextObject.task` enthält die vollständigen Task-Projektionsfelder und genau ein `ContextProvenance`-Objekt. `ContextSnapshot` enthält ausschließlich:

- `last_event_seq` als Snapshot-Watermark;
- alle Items einschließlich terminaler Items;
- alle Evidence-Objekte;
- alle Item-Evidence-Verknüpfungen;
- aktive und revoked Relationships;

Task-Metadaten werden nicht zusätzlich im `ContextSnapshot` dupliziert.

Die Inhalte entsprechen den bestehenden Projektionen. Evidence wird vollständig entsprechend der bestehenden Projektion ausgegeben. Phase 3 führt keine zusätzlichen Evidence-Darstellungsmodi oder Kürzungsmechanismen ein. Phase 3 erfindet keine zusätzlichen Statusfelder und interpretiert keinen Status.

## 6. Read-Snapshot und Watermark

Die Operation führt alle SELECTs für Task, Projektionen und optionale Events innerhalb genau einer SQLite-Read-Transaktion aus.

Der Watermark ist der Wert `tasks.last_event_seq`, der innerhalb des gemeinsamen Read-Snapshots genau einmal als maßgeblicher Watermark gelesen wird. Er ist unverändert Bestandteil des Context Objects. Falls dieser Wert zusätzlich im Task-Datenobjekt enthalten ist, muss er identisch sein.

Für `include_events=True` gilt:

```sql
event_seq > event_after_sequence
AND event_seq <= last_event_seq
ORDER BY event_seq
```

Alle Event-Abfragen verwenden genau diesen Watermark. Die Eventgrenze wird aus demselben Read-Snapshot bestimmt. Ein parallel commitierter Event ist entweder vollständig außerhalb des Snapshots oder nicht enthalten; er darf nicht teilweise erscheinen.

Der Watermark ist kein Berechtigungs- oder Versions-Token und erlaubt keine spätere Schreiboperation.

## 7. Begrenzte Event-Historie

Die Historie ist optional und kann begrenzt werden.

- Ohne `event_limit` werden alle Events nach `event_after_sequence` bis zum Watermark geliefert.
- Mit `event_limit` werden die ersten passenden Events in aufsteigender `event_seq`-Reihenfolge geliefert.
- Bei gesetztem `event_limit` soll die Abfrage nicht unnötig die gesamte passende Historie laden. Sie darf beispielsweise höchstens `event_limit + 1` Datensätze lesen; der zusätzliche Datensatz dient ausschließlich zur Feststellung, ob weitere passende Events existieren.
- `include_events=False` setzt `included=False` und `complete=False`.
- `include_events=True` setzt `included=True`.
- Bei `include_events=True` ist `complete=True`, wenn alle passenden Events geliefert wurden.
- Bei `include_events=True` ist `complete=False`, wenn innerhalb desselben Read-Snapshots weitere passende Events existieren.
- Die Vollständigkeit wird durch eine tatsächliche Prüfung auf weitere passende Events innerhalb desselben Read-Snapshots festgestellt, nicht aus der Anzahl gelieferter Events abgeleitet.
- Bei leerer Ausgabe sind `first_event_seq` und `last_event_seq` `None`.
- `included=False` bedeutet, dass keine Event-Historie ausgegeben wird; `complete` ist dann zwingend `False`.

`event_after_sequence` und `event_limit` werden unabhängig von `include_events` validiert. Ungültige Werte erzeugen auch bei `include_events=False` `ValidationError`.

Die Begrenzung ist eine Ausgabegrenze, keine Projektion und keine historische Rekonstruktion.

## 8. Deterministische Sortierung

Innerhalb des Context Objects gelten folgende Sortierungen:

- Items nach `item_id`;
- Evidence nach `evidence_id`;
- Item-Evidence nach `(item_id, evidence_id, relation)`;
- Relationships nach `relationship_id`;
- Events nach `event_seq`.

Sortierungen dürfen nicht von Zeitstempeln, Hashwerten oder zufälligen IDs außerhalb der gespeicherten stabilen IDs abhängen.

## 9. Fehler und Integrität

Die Operation gibt bei inkonsistenten Daten keine teilweise rekonstruierte Ausgabe zurück.

- unbekannte Task-ID: `TaskNotFound`;
- ungültige Filterwerte: `ValidationError`;
- SQLite-Sperr- oder technische Fehler: bestehende `StorageBusy`-/`StorageError`-Semantik;
- beschädigte JSON-Projektionen oder Event-Payloads: `IntegrityViolation`;
- Cross-Task- oder strukturelle Inkonsistenzen: `IntegrityViolation`.

`reconstruct_context()` ruft `verify_replay()` nicht automatisch auf. Die Rekonstruktion prüft jedoch alle strukturellen und datenbezogenen Voraussetzungen, die für eine gültige Ausgabe erforderlich sind. Sie darf keine fehlenden Projektionen aus Events stillschweigend ersetzen.

Replay bleibt eine separate Integritätsoperation. Eine erfolgreiche Context Reconstruction ist keine vollständige Replay-Verifikation und darf nicht als solche dokumentiert oder interpretiert werden.

## 10. Testspezifikation

Mindestens zu testen sind:

- vollständiger aktueller Kontext mit Items, Evidence, Zuordnungen und Relationships;
- terminale Items und revoked Relationships bleiben enthalten;
- deterministische Sortierungen;
- `schema_version` und Provenienzfelder;
- `include_events=False` ohne Event-Ausgabe;
- vollständige Event-Historie bis zum Watermark;
- `event_after_sequence`;
- `event_limit` und korrekte `complete`-Kennzeichnung;
- leerer historischer Bereich;
- unbekannte Task-ID und ungültige Grenzen;
- beschädigte Projektion oder Event-Payload führt zu `IntegrityViolation`;
- keine Events, Idempotency Records oder Projektionänderungen durch Reads;
- paralleler Write während der Rekonstruktion: Ausgabe stammt vollständig aus einem einzigen Read-Snapshot;
- ein nach Beginn des Read-Snapshots commitierter Event wird nicht mit älteren Projektionen vermischt;
- Task-Isolation.

Die Paralleltests müssen Thread- oder Prozessfehler vollständig sammeln und im Haupttest auslösen.

## 11. Abgleich mit bestehenden Grundlagen

### AGENTS.md

Der Entwurf ist read-only, verändert keine Projektion, führt keine Wahrheitsentscheidung ein und respektiert Core-/Storage-/Event-Log-Verantwortlichkeiten.

### Phase 0

Der Entwurf verwendet die materialisierte Projektion als aktuellen Zustand, das append-only Event Log als Historie, die Read-Transaktion als Konsistenzmechanismus und Replay als Integritätsprüfung.

### Phase 2

Relationships werden vollständig als aktuelle Projektion einschließlich `REVOKED` übernommen. Relationship-Historie bleibt im Event Log. Impact-Kandidaten, transitive Analyse und automatische Statuslogik werden nicht in das Context Object aufgenommen.

### Tatsächliche Codebasis

Die aktuelle Codebasis besitzt bereits `Snapshot`, `_snapshot()`, `get_events()` und `_read_transaction()`. Sie besitzt noch kein `ContextObject` und keine Operation, die Projektion und Event-Historie gemeinsam in einem Read-Snapshot zurückgibt. Diese Lücke ist der eigentliche Implementierungsumfang einer späteren Phase-3-Implementierung.

## 12. Offene Entscheidungen

Für den initialen Phase-3-Umfang bestehen nach den getroffenen Entscheidungen keine offenen semantischen Punkte in diesem Entwurf. Eine spätere Erweiterung der Historienfensterung wäre eine neue, separat zu spezifizierende Anforderung.

## 13. Status

- Spezifiziert: read-only Rekonstruktion, gemeinsamer Read-Snapshot, Watermark, Trennung von Projektion und Historie, Sortierung, Fehlerklassen, Ausschlüsse.
- Bereits implementiert: zugrunde liegende Projektionen, Events, Replay, Read-Snapshots und Relationship-/Impact-Grundlagen.
- Noch nicht implementiert: `ContextObject`, Context-Reconstruction-Operation und gemeinsamer Projektion-/Historie-Read.
- Fachlich offen: keine Punkte für den initialen Phase-3-Umfang.
