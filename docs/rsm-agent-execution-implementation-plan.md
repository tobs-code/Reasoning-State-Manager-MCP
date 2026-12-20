# RSM – Phase 8 Execute: Implementierungsplan

Stand: **Implementierungsplan (historisch) + Umsetzungsstatus (§13).**
Ursprünglicher Code-Stand bei Erstellung: `28565ab` (master).
**Umgesetzt:** Pakete A (`e3993b0`, `998b587`, `f83cee4`, `521f796`,
`7b6a64c`), B (`31f7bf3`), C (`99c06c3`); aktueller HEAD `99c06c3`.
Regression zum Konsolidierungszeitpunkt: **940 Tests, 541 Subtests**
(`pytest tests/`).
Grundlage: `docs/rsm-agent-execution-architecture.md` (auditierter Stand
`SPECIFICATION_READY_WITH_MINOR_WARNINGS`).

> **Wichtiger Hinweis zur Lesart:** Die Abschnitte 1–12 sind der
> Planungs- und Spezifikationsstand vor der Implementierung. Aussagen wie
> „fehlt", „nicht vorhanden" oder „geplant" beziehen sich auf `28565ab`.
> Der verbindliche Ist-Stand (was implementiert, getestet, auditiert und
> committed ist) steht in §13; bei Abweichungen ist der Code maßgeblich.

**Revision 4:** `RESULT_UNCERTAIN` → **`POST_COMMIT_RESULT_UNAVAILABLE`**
(Präzisierung: der Commit ist bestätigt, nur das gespeicherte Ergebnis ist
nicht rekonstruiert). Neu: **`COMMIT_OUTCOME_UNKNOWN`** für den Fall
„Core-Call-Exception + Probe-2-`PROBE_FAILED`" (`executed: null` —
drewertig). Neu: **§4.1.5** mit vollständiger COMMIT-/Probe-2-
Outcome-Matrix; Probe 2 läuft jetzt nach **jeder** Core-Call-Exception
(begründet: `storage.transaction()` mappt COMMIT- und In-Txn-Fehler auf
dieselben Exception-Typen, `storage.py:280-287` — die Phasen sind für den
Gateway nicht unterscheidbar).

**Revision 2:** Alle zehn offenen Fragen (OQ-1 bis OQ-10) sind analysiert und
entschieden (§4). Der Plan ist damit für die Implementierung freigegeben;
keine grundlegenden Persistenz-, Identitäts- oder Response-Entscheidungen
müssen mehr improvisiert werden. Alle Code-Belege wurden am aktuellen
Repository-Zustand verifiziert.

---

## 1. Verbindliche Spec-Referenzen (Kurzfassung)

- **Idempotenzklammer (§4.5):** `Probe 1 → Gateway-Gates → bei jedem Abbruch:
  Probe 2 → autoritativer Core-Aufruf`. Dreiwert-Ergebnis der Probe:
  `REPLAY_FOUND` / `NO_REPLAY` / `PROBE_FAILED`; `IdempotencyConflict` ist ein
  eigener typisierter Fehler, kein vierter Ergebniszustand.
- **Zwei Hash-Domänen (§4.7):** Gateway-Hash (`request_hash(_canonical_request)`)
  für `validation_id` und Default-Key; **Core-Request-Hash**
  (`_request_hash` über das normalisierte Operations-Request-Dict) für
  `idempotency_records`. `based_on`/`handoff`/`idempotency_key` gehören
  **nicht** zur Core-Request-Identität.
- **Geteilte Builder (§4.7, §13 Stufe 3 Schritt 1):** Probe und Mutation nutzen
  dieselbe vollständige Param→Request-Pipeline; **Differentialnachweis ist
  Pflicht-Gate** (§5.1).
- **Response (§8):** Envelope mit `executed`, `replayed`, `idempotency_key`,
  `evaluated_at_sequence`, `executed_at_sequence`, `result`, `validation`,
  `error`. Gespeicherte `response_json` ist die unveränderliche Core-Response
  ohne Gateway-Metadaten.
- **`STALE_CONTEXT` (§6):** Gateway-Fehlercode für `based_on`-Verstöße; nur in
  `execute_change_request`.
- **Retry-Sicherheit ja, Coalescing nein (§4.6.1):** Tests dürfen keine stärkere
  Garantie erwarten als dokumentiert.

---

## 2. Tatsächlicher Repository-Zustand (verifiziert)

### 2.1 Vorhanden

| Komponente | Stand | Beleg |
|---|---|---|
| 8 Mutationsmethoden mit `_idempotent`-first | implementiert | `rsm/core.py:207-642` |
| Request-Dict-Bau | **inline pro Methode**, nach methodenspezifischer Normalisierung | `core.py:210, 227, 248, 265, 296, 345, 376, 620` |
| `_idempotent` | SELECT auf `idempotency_records`, Hash-Vergleich, `IdempotencyConflict`, `_loads(response_json)` | `core.py:1365-1371` |
| `_save` | INSERT `(operation, key, request_hash, response_json, created_at)` in derselben Txn | `core.py:1373-1375` |
| Event-Sequenz | Jede Mutation erzeugt genau ein Event; `seq` aus `_advance_task` ist an allen `_save`-Aufrufstellen im Scope (`create_task`: `event_seq`/`last_event_seq` = 1) | `core.py:220, 235-239, 257-260, 280-289, 311-315, 364-370, 390-396, 635-642, 1377-1382` |
| `request_hash` | `sha256(canonical_json(...))`, sortierte Keys | `rsm/canonical.py:16-23` |
| Schreibtransaktion | `BEGIN IMMEDIATE`, `busy_timeout=5000`, `synchronous=FULL`, WAL | `rsm/storage.py:235-250, 274-290` |
| Lesende Transaktion | `_read_transaction` (deferred `BEGIN`), mappt sqlite-Fehler auf `StorageBusy`/`StorageError` | `rsm/storage.py:292-309` |
| Normalisierungshelfer (statisch, wiederverwendbar) | `_text`, `_item_type`, `_json_object`, `_evidence_locator`, `_evidence_relation`, `_relationship_text`, `_relationship_type`, `_canonical_endpoints` | `core.py:1232-1290, 1412-1432` |
| `validate_change` (7 Ops, read-only, task-scoped) | implementiert | `core.py:657-920` |
| Gateway | `AgentGateway` mit `get_context`, `submit_change_request`; Parsing/Schema/Checks/Handoff komplett | `rsm/agent.py:312-647, 774-812` |
| `_derive_core_fields` | `actor`-Injection (Relationship-Ops), `created_by`-Default (LINK_EVIDENCE) | `agent.py:1015-1029` |
| `_canonical_request` + Default-Key-Mechanismus | `request_hash`-Domäne 1; `suggested_idempotency_key = "agent:" + request_hash({domain, request_hash})` | `agent.py:1032-1069` |
| `_CORE_METHOD`-Mapping | 7 Operationen → Core-Methoden | `agent.py:115-123` |
| Fehlerklassen | `IdempotencyConflict`, `StorageBusy`, `StorageError`, `IntegrityViolation`, `CrossTaskReferenceError`, alle Core-Fehler vorhanden | `rsm/errors.py` |
| Request-Schema | `_CHANGE_REQUEST_FIELDS` **ohne** `idempotency_key` | `agent.py:216-224` |
| MCP | genau 2 Tools, reine Weiterleitung | `rsm/mcp_server.py:55-76` |

### 2.2 Damals fehlend (geplant) — Umsetzungsstatus

> Alle Punkte dieser Liste sind inzwischen **implementiert und committed**
> (siehe §13). Die Liste bleibt als Planungsnachweis erhalten.

- `idempotent_replay` (read-only Replay-Probe) — **implementiert** (`998b587`).
- Gemeinsame Core-Request-Builder — **implementiert** (`e3993b0`).
- `AgentGateway.execute_change_request` — **implementiert** (`7b6a64c`).
- `idempotency_key` im Change-Request-Schema — **implementiert** (`521f796`;
  OQ-7: submit akzeptiert und ignoriert ihn; `test_idempotency_key_accepted_at_top_level`).
- `STALE_CONTEXT`-Fehlercode — **implementiert** (`7b6a64c`).
- MCP-Tool `rsm_execute_change_request` — **implementiert** (`99c06c3`).
- `executed_at_sequence` in `idempotency_records` — **umgesetzt als
  versionierter Wrapper in `response_json`** (`f83cee4`, OQ-1 §4.1),
  keine Spalte.

### 2.3 Hash-Normalisierungsdetails (Differentialgrundlage, verbindlich)

Die extrahierten Builder müssen **exakt** das abbilden, was heute vor
`_idempotent` steht. Dieses Verhalten ist durch den Differentialnachweis
(§5.1) als unveränderlich fixiert:

| Operation | Request-Felder (Ist-Stand) | Normalisierung, die in den Hash eingeht |
|---|---|---|
| `create_task` | `{"title": title}` | `_text` (kein Strip, nur non-empty) |
| `add_item` | `task_id, item_type, content, metadata` | `_item_type` (`ItemType(value)`, **kein** upper/strip), `_text` (content, kein Strip), `_json_object` (`None`→`{}`) |
| `add_evidence` | `task_id, kind, content, locator, provenance, metadata` | `_text` (kind, content), `_json_object` (provenance, metadata), `_evidence_locator` (None oder str, kein Strip) |
| `link_evidence` | `item_id, evidence_id, relation, created_by` | `_evidence_relation` (`upper()` für str, **kein** Strip); `created_by` roh inkl. `None`-Default |
| `create_relationship` | `source_item_id, target_item_id, relation_type, reason, actor` | `_relationship_text` (**strippt** reason/actor, Limits 2000/128), `_relationship_type` (`upper()`, **kein** Strip); **Endpunkte werden NICHT kanonisiert** — `_canonical_endpoints` läuft erst in der Txn nach `_idempotent` (`core.py:304`) |
| `change_relationship` | `relationship_id, expected_version, relation_type, reason, actor` | dto.; `expected_version` roh (kein Typcheck vor Hash) |
| `revoke_relationship` | `relationship_id, expected_version, reason, actor` | dto. |
| `apply_transition` | `item_id, expected_version, target_status, reason, evidence_refs` | `tuple(evidence_refs)`; **`reason` und `target_status` ungestrippt/unkonvertiert** — `_validate_transition` (`ItemStatus(target)`, `reason.strip()`) läuft erst in der Txn (`core.py:620, 1435-1444`) |

Weitere verbindliche Randbedingungen:

- `_require_key` prüft nur nicht-leeren String (`core.py:1413-1415`); er läuft
  **vor** dem Request-Bau und ist kein Hash-Bestandteil.
- `request_hash` hasht das Dict via `canonical_json` (sortierte Keys);
  `tuple` serialisiert wie `list` — `evidence_refs` als `tuple` ist korrekt.
- `_validate_change_*` (validate_change-Pfad) normalisiert **anders** als die
  Schreibmethoden (z. B. `_validate_change_create_relationship` gibt
  kanonisierte Endpunkte zurück, `core.py:771-784`; `submit_change_request`
  verwirft diese Rückgabe, `agent.py:557-563`). Der Builder bildet die
  **Core**-Normalisierung ab, nicht die Validierungsvariante.
- `idempotency_records`-Primärschlüssel: `(operation, idempotency_key)` —
  `operation` ist der Core-Methodenname (`"add_item"`, nicht `"ADD_ITEM"`).
- Alle acht Entity-Response-Formen (task/item/evidence/link/relationship)
  enthalten **keiner** der reservierten Wrapper-Schlüssel (`format`,
  `response`, `version`, `executed_at_sequence`) als Top-Level-Key —
  verifiziert. **Verbindliche Invariante (Revision 3):** Core-Entity-
  Responses dürfen niemals einen Top-Level-Schlüssel `format` enthalten;
  `format` ist der reservierte Wrapper-Marker (OQ-1 §4.1). Ein Golden-Test
  assertiert die Abwesenheit für alle 8 Entity-Formen.

### 2.4 Test-Konventionen (verifiziert)

- `unittest.TestCase`-Klassen, `FixedClock` (statisch `2026-12-20`),
  `SQLiteStore(":memory:")` pro Test, `tearDown` → `store.close()`.
- Concurrency: File-DB in `tempfile.TemporaryDirectory()`, je Thread eigener
  `SQLiteStore`+`ReasoningStateManager`, `threading.Barrier`
  (`tests/test_rsm.py:235-268`).
- Fehlerinjektion: SQLite-Trigger (`CREATE TRIGGER ... RAISE(ABORT)`),
  `unittest.mock.patch` (`tests/test_rsm.py:274-280`, `test_agent.py`).
- Gateway-Tests prüfen `result["error"]["code"]` und Dokumentstruktur;
  AST-Grenztest für den MCP-Adapter (`tests/test_mcp_server.py:235`).
- Testlauf: `python -m pytest` (pytest 9.1.1, Python 3.14.10).

---

## 3. Response-Vertrag (entschieden, OQ-3)

**Ein einziges Envelope für alle Outcomes** von
`execute_change_request` — auch für Fehler vor der Schema-Validierung.
Nicht ableitbare Felder werden `null`, niemals weggelassen oder geraten.

```json
{
  "schema_version": 1,
  "contract_versions": {"change_request": 1, "execution": 1, "error_codes": 1},
  "validation_id": "validation:…" | null,
  "request_hash": "…" | null,
  "operation": "…" | null,
  "task_id": "…" | null,
  "executed": true | false | null,
  "replayed": true | false,
  "idempotency_key": "…" | null,
  "evaluated_at_sequence": 123 | null,
  "executed_at_sequence": 124 | null,
  "result": { …Core-Response-Entity… } | null,
  "validation": {
    "checks": [ …12-stufige Check-Matrix wie submit_change_request… ],
    "valid": true | false,
    "handoff_result": "APPROVED_CONSISTENT" | "REJECTED" | null
  } | null,
  "error": { "code": "…", "message": "…", "details": {} } | null
}
```

### 3.1 Feldregeln (verbindlich)

| Feld | Regel |
|---|---|
| `result` | `null` oder die **Core-Response-Entity**. Bei jedem Replay (Probe 1, Probe 2, Core-intern) **byte-identisch** zur gespeicherten `response_json`-Entity. Enthält keine Gateway-Metadaten. |
| `executed_at_sequence` | Sequenz des **ursprünglichen Commits** aus dem Idempotenz-Record (OQ-1-Wrapper, Read-Back). `null` wenn kein Record zurückgegeben wurde (Fehlerfälle inkl. `POST_COMMIT_RESULT_UNAVAILABLE`/`COMMIT_OUTCOME_UNKNOWN`, Gate-Ablehnung ohne Replay, `IdempotencyConflict`). **Niemals** aus dem aktuellen Task-Zustand rekonstruiert. Bei Legacy-Records ohne Wrapper: `null`. |
| `evaluated_at_sequence` | Task-Watermark des Snapshots, **gegen den diese Ausführung evaluierte**. `null` wenn die Gate-Region nie erreicht wurde (Probe-1-Treffer, Fehler vor Probe 1). |
| `validation` | Check-Matrix **dieser Ausführung** (`null` wenn keine Gates liefen). Bei Probe-2-Replay enthält sie die **fehlgeschlagenen** Gates — das ist beabsichtigt: Sie beschreibt die abgebrochene Gate-Evaluierung dieses Aufrufs, nicht die ursprüngliche Ausführung. `handoff_result` gespiegelt aus dem Handoff-Pfad. |
| `replayed` | `true` nur wenn `result` über Probe 1 oder Probe 2 aus dem Record kam. `false` bei frischer Mutation **und** bei Core-internem Replay (dokumentierte Flag-Einschränkung, Spec §14.2, OQ-9). |
| `executed` | `true` = Core-Commit **bestätigt** (Core-Return erfolgt oder Record gefunden); `false` = kein Commit bestätigt (Gate-Ablehnung, Pre-Commit-Fehler, Replay ohne eigenen Commit); **`null` = Commit-Ausgang unbekannt** — ausschließlich bei `COMMIT_OUTCOME_UNKNOWN` (§4.1.5). `true` mit `error != null` nur bei `POST_COMMIT_RESULT_UNAVAILABLE`/`INTEGRITY_VIOLATION` (Post-Commit-Region §4.1.4). |
| `idempotency_key` | Der aufgelöste Key (explizit oder Default). `null` wenn die Auflösung nicht erreicht wurde (Schema-Fehler). |
| `validation_id`, `request_hash`, `operation`, `task_id` | Pro-Aufruf-Gateway-Metadaten; `null` wenn nicht ableitbar (Schema-Fehler). `request_hash`/`validation_id` beschreiben **diesen** Request inkl. `based_on`/`handoff` — sie können sich zwischen Original- und Replay-Aufruf unterscheiden, während `result` identisch bleibt. |
| `error` | `null` bei jedem erfolgreichen Outcome (inkl. Replay). Andernfalls `{code, message, details}`. |

### 3.2 outcome-Matrix

| Fall | executed | replayed | result | executed_at_seq | evaluated_at_seq | validation | error.code |
|---|---|---|---|---|---|---|---|
| 1. Frische Mutation | true | false | Entity | gespeichert (Read-Back) | Watermark | Checks, valid:true | null |
| 2. Replay via Probe 1 | false | true | gespeichert, byte-identisch | gespeichert | null | null | null |
| 3. Replay via Probe 2 | false | true | gespeichert, byte-identisch | gespeichert (ursprünglich) | aktueller Watermark | Checks **dieses** Aufrufs (FAIL), valid:false | null |
| 4a. `based_on`-Verstoß | false | false | null | null | Watermark | Checks | `STALE_CONTEXT` |
| 4b. Check-Matrix FAIL | false | false | null | null | Watermark | Checks, valid:false | `VALIDATION_FAILED` |
| 4c. Handoff REJECTED | false | false | null | null | Watermark | Checks, valid:false, handoff_result:"REJECTED" | Handoff-Code (`STALE_APPROVAL`/`VERSION_CONFLICT`/`ITEM_NOT_FOUND`/`VALIDATION_ERROR`) |
| 4d. Gate-Storage-Fehler (Snapshot etc., nach Probe-2-NO_REPLAY) | false | false | null | null | null | null | `TASK_NOT_FOUND`/`STORAGE_BUSY`/`STORAGE_ERROR`/`VALIDATION_ERROR`/`INTERNAL_ERROR` (via `_map_storage_error`) |
| 5. `IdempotencyConflict` | false | false | **null** (Record-Inhalt wird **nicht** zurückgegeben) | null | Probe 1: null; Probe 2: Watermark | Probe 1: null; Probe 2: Checks | `IDEMPOTENCY_CONFLICT` |
| 6. `PROBE_FAILED` | false | false | null | null | Probe 1: null; Probe 2: Watermark | Probe 1: null; Probe 2: Checks | `STORAGE_BUSY`/`STORAGE_ERROR`/`INTERNAL_ERROR` (OQ-4) |
| 7. Schema-/Parse-Fehler (vor Probe 1) | false | false | null | null | null | null | `VALIDATION_ERROR`/`REQUEST_TOO_LARGE`/`UNSUPPORTED_SCHEMA_VERSION`/`UNKNOWN_FIELD` |
| 8. Core-Exception + Probe 2 `NO_REPLAY` (deterministischer Pre-Commit-Fehler oder gescheiterter/unerfolgener Commit ohne Record: VersionConflict, InvalidTransition, Duplicate, CrossTask, TaskNotFound, MissingEvidenceOrReason, Storage, Integrity) | false | false | null | null | Watermark | Checks (aus Gate-Phase) | ursprünglicher Core-Fehler, gemappt (`VERSION_CONFLICT`, `INVALID_TRANSITION`, `ITEM_NOT_FOUND`, `EVIDENCE_NOT_FOUND`, `RELATIONSHIP_NOT_FOUND`, `DUPLICATE_RELATION`, `DUPLICATE_RELATIONSHIP`, `INVALID_RELATIONSHIP_CHANGE`, `MISSING_EVIDENCE_OR_REASON`, `TASK_NOT_FOUND`, `CROSS_TASK_REFERENCE`, `VALIDATION_ERROR`, `STORAGE_BUSY`, `STORAGE_ERROR`, `INTEGRITY_VIOLATION`, `INTERNAL_ERROR`) |
| 9. **Post-Commit-Fehler** (Read-Back nach erfolgreichem Core-Return schlägt fehl: StorageBusy/StorageError/unerwartet) | **true** | false | null | null | Watermark | Checks (valid:true) | **`POST_COMMIT_RESULT_UNAVAILABLE`** (§4.1.4) |
| 10. **Post-Commit-Integritätsfehler** (Read-Back: `NO_REPLAY`/`CONFLICT`/CORRUPT/UNSUPPORTED-Record — Commit erfolgt, Record unbrauchbar) | true | false | null | null | Watermark | Checks (valid:true) | `INTEGRITY_VIOLATION` |
| 11. Core-Exception + Probe 2 `REPLAY_FOUND` (Commit ist erfolgt — eigener oder Zwillings-Commit) | false | true | gespeichert, byte-identisch | gespeichert (ursprünglich) | Watermark | Checks (aus Gate-Phase) | null |
| 12. Core-Exception + Probe 2 `PROBE_FAILED` (Commit-Ausgang unbekannt) | **null** | false | null | null | Watermark | Checks (aus Gate-Phase) | **`COMMIT_OUTCOME_UNKNOWN`** (§4.1.5) |
| 13. Core-Exception + Probe 2 `CONFLICT` (`IdempotencyConflict` — Key durch anderen Request belegt) | false | false | **null** (fremder Record-Inhalt wird nicht zurückgegeben) | null | Watermark | Checks (aus Gate-Phase) | `IDEMPOTENCY_CONFLICT` |

**Verbindliche Unterscheidungen:**

- Die Gateway-Response ist **nicht** byte-identisch zwischen Original- und
  Replay-Aufruf — nur `result` ist es. `request_hash`, `validation_id`,
  `evaluated_at_sequence`, `validation` sind pro-Aufruf-Metadaten.
- `validation` bei Probe-2-Replay ist **kein** Widerspruch zum Replay: Sie
  dokumentiert, warum *dieser* Aufruf an den Gates scheiterte; `result`
  bleibt die gespeicherte Original-Response.
- `IdempotencyConflict` liefert **nie** den fremden Record-Inhalt —
  `result` bleibt `null`.
- **Core-Call-Exception → Probe 2 (Revision 4, verbindlich):** Jede
  Exception aus dem Core-Aufruf (inkl. COMMIT-Phase) durchläuft Probe 2
  mit identischen Parametern — die Core-Idempotenz bleibt autoritativ,
  die Probe ist read-only und löst nur den Commit-Ausgang auf
  (§4.1.5). Begründung: `storage.transaction()` mappt COMMIT- und
  In-Txn-Fehler auf dieselben Exception-Typen (`storage.py:280-287`) —
  der Gateway kann die Phasen nicht unterscheiden.
- **Post-Commit-Region (Revision 3, verbindlich):** Sobald die Core-
  Mutationsmethode regulär zurückkehrt, ist der Commit erfolgt
  (`storage.transaction()` committet vor dem `return`, `storage.py:275-281`).
  Alle Fehler **danach** (Read-Back, Response-Konstruktion) laufen nicht
  durch Probe 2 und nicht durch das normale Core-Fehler-Mapping, sondern
  durch die Post-Commit-Regeln §4.1.3: `POST_COMMIT_RESULT_UNAVAILABLE` oder
  `INTEGRITY_VIOLATION` — niemals `NO_REPLAY`-Interpretation, niemals
  Validierungsfehler, niemals ein Retry mit neuem Key.

---

## 4. Entscheidungen der offenen Fragen

### 4.1 OQ-1 — `executed_at_sequence`: **Option A, versionierter Wrapper + Read-Back**

Diese Sektion normiert drei Entscheidungen: (1) Persistenz der
Ausführungssequenz (Wrapper), (2) die Read-Back-Variante für den frischen
Pfad, (3) die komplette Fehlersemantik des Post-Commit-Bereichs.

#### 4.1.1 Wrapper-Persistenz (unverändert: Option A)

**Analyse:**

- **Option C (Event-Log-Rekonstruktion) — verworfen.** `events` und
  `idempotency_records` haben **keine** gemeinsame Referenz: Events tragen
  weder `idempotency_key` noch `request_hash` (`storage.py:100-117`), und im
  Request-Dict steht kein Event-/Item-Bezug, der eine Zuordnung
  Request→Event→Sequenz erlauben würde. Bei wiederholten identischen
  Requests existiert genau ein Event, aber seine Auffindbarkeit aus dem
  Record ist nicht gegeben. Eine Zuordnung über `task_id`+Operation+Inhalt
  wäre mehrdeutig (mehrere Items derselben Operation in einer Task). **Kein
  eindeutiger Pfad — Option C ist technisch ausgeschlossen.**
- **Option B (eigene Spalte) — möglich, aber aufwendiger.** Erfordert
  `ALTER TABLE idempotency_records ADD COLUMN executed_at_sequence INTEGER`
  als erste Schema-Migration des Projekts (`initialize()` nutzt nur
  `CREATE TABLE IF NOT EXISTS`, `storage.py:256-272`; keine
  Migrationsinfrastruktur vorhanden). Atomarität und Replay-Korrektheit
  wären gleichwertig, der Migrations- und Alt-Daten-Umgang ist aber strikt
  komplexer als bei A.
- **Option A (versionierter Wrapper in `response_json`) — gewählt.**
  `response_json` ist `TEXT` (`storage.py:123`) — Formatwechsel ist ohne
  Schema-Migration möglich, atomar in derselben Zeile/Transaktion,
  rückwärtskompatibel per Format-Erkennung.

**Festgelegtes Format (Revision 3 — explizites `version`-Feld):**

```json
{ "format": "rsm-idem-response",
  "version": 2,
  "executed_at_sequence": <int>,
  "response": { …Core-Response-Entity, unverändert… } }
```

- `executed_at_sequence` = `event_seq` der Mutations-Event in derselben
  Transaktion (= `seq` aus `_advance_task`; `create_task` → `1`).
  Verifiziert: `seq` ist an allen acht `_save`-Aufrufstellen im Scope
  (`core.py:220-642`; `create_task` sequenziert implizit auf 1).
- **`_save`-Signatur:** `_save(conn, operation, key, request, response,
  executed_at_sequence: int)` — alle acht Aufrufstellen übergeben `seq`.
  `_save` serialisiert den Wrapper, nicht die rohe Entity.
- **`_idempotent` unverändert im Verhalten:** unwrappt den Wrapper
  transparent und gibt weiterhin nur die Entity zurück — alle bestehenden
  Mutation-Methoden und deren Tests bleiben unverändert.
- **Neue interne Methode `_idempotent_record(conn, operation, key,
  request)`** liefert das Parser-Ergebnis (siehe 4.1.2);
  `_idempotent` delegiert und gibt bei `LEGACY_RESPONSE`/`VERSION_2_RESPONSE`
  die Entity zurück. `idempotent_replay` nutzt `_idempotent_record` und
  baut `ReplayRecord(response, executed_at_sequence)`.
- **Transaktionsabbruch:** Wrapper wird nur in `_save` innerhalb der
  Transaktion geschrieben — fehlschlägt die Transaktion, existiert kein
  Record (unverändert, `test_failure_after_projection_update_rolls_back_everything`
  bleibt gültig).

#### 4.1.2 Wrapper-Erkennung: vier Parser-Kategorien (verbindlich)

Interner Parser `_parse_idempotency_response(raw_json: str)` in `core.py`,
aufrufbar von `_idempotent_record` (und damit von `_idempotent` und
`idempotent_replay`). **Interne Kategorien, keine öffentlichen
API-Fehlercodes.** Aufrufer bildet ab: `LEGACY_RESPONSE`/`VERSION_2_RESPONSE`
→ normal weiter; `UNSUPPORTED_RESPONSE_VERSION`/`CORRUPT_RESPONSE_RECORD`
→ `IntegrityViolation` (fail-safe, niemals `NO_REPLAY`, niemals Replay).

**Erkennungsregel (explizit, nicht „zwei Schlüssel vorhanden"):**

1. `json.loads` schlägt fehl **oder** Top-Level ist kein `dict` →
   `CORRUPT_RESPONSE_RECORD`.
2. `dict` **ohne** Top-Level-Schlüssel `format` → `LEGACY_RESPONSE`
   (`response` = das gesamte Dict, `executed_at_sequence = None`).
3. `dict` mit `format == "rsm-idem-response"` → Wrapper-Pfad:
   - `version` fehlt oder ist nicht `int` (`type(v) is int`, `bool`
     explizit ausgeschlossen) → `CORRUPT_RESPONSE_RECORD`;
   - `version` ist `int` aber `!= 2` → `UNSUPPORTED_RESPONSE_VERSION`;
   - `version == 2`: `response` fehlt oder ist kein `dict` →
     `CORRUPT_RESPONSE_RECORD`; `executed_at_sequence` fehlt, ist kein
     `int` (`type(x) is int`, `bool` ausgeschlossen) oder `< 1` →
     `CORRUPT_RESPONSE_RECORD`; sonst → `VERSION_2_RESPONSE`
     (`response`, `executed_at_sequence` extrahiert). **Unbekannte
     Zusatzfelder werden toleriert** (Forward-Kompatibilität innerhalb v2).
4. `dict` mit `format`-Schlüssel, dessen Wert **anders** ist →
   `UNSUPPORTED_RESPONSE_VERSION` (unbekanntes Wrapper-Format —
   fail-safe, **niemals** still als Legacy behandeln).

**Begründung der Schärfe:** `format` ist ein **reservierter** Top-Level-
Schlüssel für gespeicherte Responses (Invariante §2.3: Entity-Responses
dürfen ihn nie enthalten — per Golden-Test abgesichert). Dadurch ist die
Erkennung ein exakter Marker-Vergleich auf einem Schlüssel, den Entities
strukturell nicht besitzen können — kollisionsfrei auch für zukünftige
Entity-Erweiterungen, ohne auf bloße Schlüssel-Existenz zu vertrauen.

**Verhalten je Kategorie:**

| Kategorie | `_idempotent` (Core-Txn) | `idempotent_replay` (Gateway-Probe) | Read-Back (Post-Commit) |
|---|---|---|---|
| `LEGACY_RESPONSE` | Entity zurückgeben (heutiges Verhalten) | `ReplayRecord(entity, None)` | `executed_at_sequence=null` in Envelope |
| `VERSION_2_RESPONSE` | Entity (unwrap) zurückgeben | `ReplayRecord(entity, seq)` | `executed_at_sequence=seq` |
| `UNSUPPORTED_RESPONSE_VERSION` | `IntegrityViolation` → Rollback | `IntegrityViolation` → `PROBE_FAILED` → `INTERNAL_ERROR` | `INTEGRITY_VIOLATION` |
| `CORRUPT_RESPONSE_RECORD` | `IntegrityViolation` → Rollback | `IntegrityViolation` → `PROBE_FAILED` → `INTERNAL_ERROR` | `INTEGRITY_VIOLATION` |

**Garantien:** Ein beschädigter oder unbekannter Record wird **nie** als
erfolgreicher Replay ausgegeben und **nie** als `NO_REPLAY` behandelt —
in allen drei Pfaden gilt: Fehler → kein Replay, kein zweiter Schreibversuch.
Die gespeicherte Core-Response wird bei `VERSION_2_RESPONSE` byte-identisch
rekonstruiert (`response`-Feld wird unverändert zurückgegeben).

#### 4.1.3 Read-Back-Variante: **Variante A — nachträglicher Read-Back** (verbindlich)

**Vergleich:**

| Kriterium | A: Read-Back nach Commit | B: Sequenz direkt aus Core zurückgeben |
|---|---|---|
| Atomarität | Record+Mutation atomar im selben Commit; Read-Back liest committeten Stand | Gleichwertig (seq stünde im selben Commit) |
| Zusätzliche DB-Zugriffe | 1 indexierter SELECT (PK `(operation, key)`) nach Commit | 0 |
| Fehlerfenster | Commit→Read-Back: Fehler möglich → `POST_COMMIT_RESULT_UNAVAILABLE` (spezifiziert, retry-sicher) | Kein Fenster nach Return |
| API-Kompatibilität | **Keine Änderung** an den 8 öffentlichen Methodensignaturen (`-> dict`) | Erfordert Tuple-/Envelope-Return → **Breaking Change** für alle Caller inkl. Tests, oder parallele Methoden (DRY-Verstoß) bzw. Out-Parameter (unpythonisch) |
| Rückwärtskompatibilität | Volle | Breaking |
| Komplexität | Gering: ein SELECT + Fehler-Mapping | Hoch: neuer Return-Vertrag quer durch Core+Agent+Tests |
| Retry-Verhalten | Read-Back-Fehler → Retry mit **gleichem** Key liefert Replay (Record committet) | Fehler vor Return unmöglich (seq im selben Wert) |

**Entscheidung: Variante A.** Die Sequenz wird beim Commit in den Wrapper
geschrieben (atomar); der Gateway liest sie nach dem Core-Return per
`idempotent_replay` (read-only, PK-SELECT). Variant B würde die
Rückgabe-Verträge aller acht öffentlichen Core-Methoden brechen — das
verletzt „öffentliche APIs nur additiv" und ist durch die Kosten (8
Signatur-Änderungen + alle Caller) nicht gerechtfertigt für ein Feld, das
sowieso persistent vorliegt. Der zusätzliche SELECT ist vernachlässigbar
(`PRIMARY KEY (operation, idempotency_key)`, `storage.py:125`).

**Read-Back-Ablauf (verbindlich):**

```text
core_result = manager.<op>(idempotency_key=key, **core_params)   # return ⇒ COMMIT erfolgt
try:
    rec = manager.idempotent_replay(operation=op_name, idempotency_key=key,
                                     request=core_request)
except IdempotencyConflict / IntegrityViolation(CORRUPT|UNSUPPORTED):
    → INTEGRITY_VIOLATION (details.post_commit:true) — §4.1.4
except <beliebige andere Exception>:
    → POST_COMMIT_RESULT_UNAVAILABLE — §4.1.4
if rec is None:                    # Record muss existieren — PK atomar
    → INTEGRITY_VIOLATION
if rec.executed_at_sequence is None:   # nur für Alt-Legacy-Records möglich
    → Envelope mit executed_at_sequence=null (Fall 1, dokumentiert)
sonst:                             # VERSION_2_RESPONSE
    → Envelope Fall 1, executed_at_sequence=rec.executed_at_sequence,
      result=rec.response (byte-identisch zum Core-Return)
```

**Konsequenz für `result`:** Bei frischer Mutation wird `result` aus dem
Read-Back-Record genommen (nicht aus dem Core-Returnwert) — so ist
`result` in **allen** Erfolgsfällen byte-identisch zur gespeicherten
`response_json`-Entity, auch bei Core-internem Replay (Fall 3 §4.6).
Der Core-Returnwert dient nur als Commit-Indikator.

#### 4.1.4 Post-Commit-Fehlersemantik (verbindlich, neu normiert)

**Fehlerklassen (strikt getrennt):**

| Phase | Bedingung | Behandlung |
|---|---|---|
| vor Core-Commit | Schema/Gates/Probe-1/Probe-2-Pfade | unverändert (§3.2 Fälle 1–7) |
| während Core-Transaktion | Exception im `with`-Block → `_rollback_quietly` (`storage.py:280-281`) | Rollback garantiert; Fehler → Probe-2-Pfad |
| beim COMMIT | `COMMIT` selbst wirft (`storage.py:279`) — Phase für den Gateway **nicht unterscheidbar** (siehe §4.1.5) | **Commit-Ausgang unbekannt** → MethodException → **Probe 2** (§4.1.5) |
| **nach Core-Return** | Read-Back oder Response-Konstruktion schlägt fehl — **Commit ist bestätigt** | **Post-Commit-Region** → `POST_COMMIT_RESULT_UNAVAILABLE` oder `INTEGRITY_VIOLATION` (unten) |
| erneuter Aufruf | Caller retried mit identischem Key+Request | Probe 1 findet Record → Replay (Fall 2), `result` + `executed_at_sequence` aus Record |

**`POST_COMMIT_RESULT_UNAVAILABLE` (neuer Gateway-`error.code`, additiv zu
`error_codes: 1`; Revision 4: präziser Name — der Commit ist **bestätigt**,
unsicher ist ausschließlich die Verfügbarkeit des gespeicherten Ergebnisses):**

- Auslösend: **jede** Exception im Post-Commit-Bereich, die keinen
  Integritätsverstoß darstellt — konkret `StorageBusy`, `StorageError`,
  unerwartete Exceptions beim Read-Back (und vorsorglich bei jeder
  Exception zwischen Core-Return und Envelope-Return).
- Envelope: `executed: true` (Core-Commit **bestätigt** — Pflicht, sonst
  würde `executed:false` fälschlich „nichts passiert" suggerieren und
  einen Retry mit neuem Key einladen), `replayed: false`, `result: null`
  (gespeichertes Ergebnis nicht rekonstruiert),
  `executed_at_sequence: null` (Record nicht gelesen),
  `evaluated_at_sequence`: Gate-Watermark, `validation`: Checks des Laufs
  (`valid: true`), `error: {code: "POST_COMMIT_RESULT_UNAVAILABLE", message, details:
  {operation, idempotency_key, committed: true, retry: "repeat with same
  idempotency_key and identical request"}}`.
- **Kein** Probe-2-Versuch im Post-Commit-Bereich (Commit ist sicher;
  Probe würde nur dieselbe Storage-Störung wiederholen).
- **Kein** automatischer Retry, **kein** neuer Key — der Gateway gibt den
  Fehler an den Aufrufer weiter; Recovery ist ausschließlich der
  Client-Retry mit identischem Key.

**`INTEGRITY_VIOLATION` im Post-Commit-Bereich:** Read-Back liefert
`NO_REPLAY` (Record fehlt trotz Commit — Unmöglichkeit), `CONFLICT`
(IdempotencyConflict — Hash-Mismatch gegen den gerade geschriebenen
Record), oder `UNSUPPORTED_RESPONSE_VERSION`/`CORRUPT_RESPONSE_RECORD`
(Record unbrauchbar). In allen Fällen ist ein Same-Key-Retry **nicht**
recovery-fähig → `INTEGRITY_VIOLATION` mit `details.post_commit: true`
statt `POST_COMMIT_RESULT_UNAVAILABLE`. Retry mit identischem Key würde scheitern —
das ist die ehrliche Antwort.

**Mapping der sechs Invarianten:**

1. *Commit nicht als Fehlschlag*: `executed:true` + `POST_COMMIT_RESULT_UNAVAILABLE`
   signalisiert committed; nie `executed:false` nach Core-Return.
2. *Kein Retry mit neuem Key*: Gateway retry-t nie selbst; Fehler-Details
   schreiben „same key" vor; `POST_COMMIT_RESULT_UNAVAILABLE` ist kein Validierungsfehler.
3. *Aufrufer erkennt Commit-Möglichkeit*: `error.code ==
   POST_COMMIT_RESULT_UNAVAILABLE` + `details.committed == true` (bestätigt);
   `error.code == COMMIT_OUTCOME_UNKNOWN` + `executed == null` (unbekannt,
   §4.1.5).
4. *Gleicher Key+Request stellt Record wieder her*: Probe 1 →
   `REPLAY_FOUND` → Fall 2 (Response byte-identisch, `replayed:true`).
5. *Kein Validierungsfehler*: `POST_COMMIT_RESULT_UNAVAILABLE`/`INTEGRITY_VIOLATION`
   sind eigene Codes, nicht `VALIDATION_FAILED`/`VALIDATION_ERROR`.
6. *Keine zweite Mutation zur Rekonstruktion*: Read-Back ist read-only;
   Recovery erfolgt ausschließlich über den autoritativen Replay-Pfad.

#### 4.1.5 Core-Call-Exception → Probe 2: vollständige Outcome-Matrix (Revision 4, verbindlich)

**Auslöser:** **Jede** Exception aus dem Core-Mutationsaufruf — Domain-
Fehler (`ValidationError`, `ItemNotFound`, `VersionConflict`, …), Storage-
Fehler und **COMMIT-Phase-Fehler** gleichermaßen. Begründung: Die
Storage-Schicht mappt `COMMIT`- und `In-Transaction`-Fehler auf dieselben
Exception-Typen (`storage.py:280-289`: `OperationalError`→`StorageBusy`/
`StorageError`, `sqlite3.Error`→`StorageError`, sonst `raise`) — der
Gateway **kann die Phase nicht unterscheiden**. Ein uniformer Probe-2-
Aufruf nach jeder Core-Call-Exception ist daher die einzige korrekte
Verfahrensweise; für deterministische Pre-Commit-Fehler liefert er
`NO_REPLAY` (Rollback ist garantiert, §4.1.4) und das Original-Fehler-
Mapping bleibt unverändert. Spec §4.5 verlangt die Probe nach dem
Core-Aufruf nicht, verbietet sie aber nicht (Präzedenzfall: Read-Back,
§4.1.3); die Core-Idempotenz bleibt autoritativ — die Probe ist
read-only und löst nur den Commit-Ausgang auf.

**Storage-Garantien (verifiziert, `storage.py:274-315`, `core.py`):**

- Mutation **und** Idempotenz-Record liegen in **derselben**
  Transaktion: `_save` (INSERT in `idempotency_records`) läuft innerhalb
  des `with store.transaction()`-Blocks vor dem `return`; ein einzelnes
  `COMMIT` (`storage.py:279`) persistiert beides atomar. Es gibt **keinen**
  Zustand „Mutation committet, Record fehlt" (oder umgekehrt).
- SQLite-`COMMIT` ist atomar: Entweder der gesamte Transaktionsinhalt ist
  persistent, oder die Transaktion bleibt aktiv und wird per
  `_rollback_quietly` (`storage.py:311-315`) zurückgerollt. Ein
  fehlgeschlagener `COMMIT` kann **praktisch** keinen isolierten Record
  hinterlassen; theoretisch möglich ist nur „Commit tatsächlich erfolgt,
  Fehler trotzdem gemeldet" (z. B. Fehler nach dem Persistenzpunkt) —
  genau diesen Fall fängt `REPLAY_FOUND` ab.
- **Sichtbarkeit:** `_read_transaction` öffnet ein neues deferred `BEGIN`
  auf derselben Connection; in WAL liest es den neuesten committeten
  Stand. Ein tatsächlich committeter Record ist für die Probe **immer**
  sichtbar — es gibt keine legitime „vorübergehende Unsichtbarkeit" für
  einen neuen Read-Snapshot.
- **Verbindungsfehler:** Schlägt die Connection fehl, schlägt die Probe
  selbst fehl → `PROBE_FAILED` (nie `NO_REPLAY`) — fail-safe.
- **Offene Transaktion:** Schlägt `_rollback_quietly` fehl und bleibt die
  Connection transaktional aktiv, schlägt `BEGIN` in `_read_transaction`
  mit „cannot start a transaction within a transaction" fehl →
  `StorageError` → `PROBE_FAILED`. Die Probe kann **kein** uncommittetes
  Zwischenergebnis als Replay melden. (Optionales Hardening, nicht
  blockierend: `transaction()` könnte nach `_rollback_quietly` per
  `connection.in_transaction` prüfen und `StorageError` werfen —
  ändert nichts an der Korrektheit, nur an der Fehlerklarheit.)
- **`NO_REPLAY`-Aussage:** `NO_REPLAY` nach einer Core-Call-Exception
  bedeutet **beweisbar** (unter den oben genannten Storage-Garantien):
  Für `(operation, idempotency_key, request_hash)` existiert kein
  committeter Record. Da Mutation und Record atomar sind, wurde die
  Mutation **nicht** committed. Diese Aussage gilt **nur** unter diesen
  Garantien — kein pauschales „NO_REPLAY = nichts passiert" außerhalb
  des Systems.

**Outcome-Matrix (Probe 2 nach Core-Call-Exception):**

| Probe-2-Ergebnis | Verbindliches Verhalten | Envelope (§3.2) |
|---|---|---|
| `REPLAY_FOUND` | Gespeicherte Response zurückgeben — die ursprüngliche Mutation gilt als **bestätigt** (eigener Commit, der tatsächlich persistierte, oder Zwillings-Commit). `result`/`executed_at_sequence` aus dem Record. | Fall 11: `executed:false`, `replayed:true`, `result`=Entity, `executed_at_sequence`=Record, `error:null` |
| `NO_REPLAY` | Kein Record → Mutation nachweislich nicht committed. **Ursprünglichen Core-Fehler** gemäß `_map_execute_core_exception` zurückgeben. **Keine** zusätzliche Mutation innerhalb dieses Aufrufs. | Fall 8: `executed:false`, `error`=gemappt |
| `PROBE_FAILED` | Ausgang **unbekannt** (Record könnte committed sein, Probe las nicht). **Keine** erneute Mutation. Fehler als Ergebnisunsicherheit kennzeichnen, Same-Key-Retry ermöglichen. | Fall 12: `executed:null`, `result:null`, `error.code=COMMIT_OUTCOME_UNKNOWN` |
| `IdempotencyConflict` | Key ist durch **anderen** Request belegt → eigenständiger Konflikt. **Niemals** als `NO_REPLAY` interpretieren, fremden Record-Inhalt nicht zurückgeben. | Fall 13: `executed:false`, `error.code=IDEMPOTENCY_CONFLICT` |

**`COMMIT_OUTCOME_UNKNOWN` (neuer Gateway-`error.code`, additiv zu
`error_codes: 1`):**

- Auslösend: **nur** Core-Call-Exception + Probe-2-`PROBE_FAILED`
  (`StorageBusy`/`StorageError`/`IntegrityViolation`/unerwartet beim
  Probe-Lesen). Der Commit-Ausgang ist **unbekannt** — im Gegensatz zu
  `POST_COMMIT_RESULT_UNAVAILABLE` (dort bestätigt).
- Envelope: `executed: null` (drewertig — weder „bestätigt" noch
  „nicht passiert"), `replayed: false`, `result: null`,
  `executed_at_sequence: null`, `evaluated_at_sequence`: Watermark,
  `validation`: Checks des Laufs, `error: {code:
  "COMMIT_OUTCOME_UNKNOWN", message, details: {operation,
  idempotency_key, commit_state: "unknown", retry: "repeat with same
  idempotency_key and identical request — do NOT use a new key"}}`.
- **Zentrale Invariante:** Ein unbekannter Commit-Ausgang wird **niemals**
  durch einen erneuten Schreibversuch innerhalb desselben Gateway-Aufrufs
  aufgelöst. Auflösung ausschließlich über den Idempotenz-Record und einen
  späteren Aufruf mit identischem Key (dort entscheidet Probe 1:
  `REPLAY_FOUND` → Fall 2; `NO_REPLAY` → sicherer Neustart).
- `executed: null` zwingt Clients, `error.code` auszuwerten — ein
  `executed:false` würde fälschlich „nichts committed" suggerieren und
  einen New-Key-Retry (mit Duplicate-Gefahr) einladen.

**Fehlerklassen der Probe selbst (Probe 2 nach Core-Exception):**
`StorageBusy` (BEGIN/SELECT-Lock), `StorageError` (sqlite/Connection),
`IntegrityViolation` (`UNSUPPORTED_RESPONSE_VERSION`/
`CORRUPT_RESPONSE_RECORD`), unerwartete Exceptions — **alle** →
`PROBE_FAILED` → `COMMIT_OUTCOME_UNKNOWN`. `IdempotencyConflict` →
eigener Fall 13. `None` → `NO_REPLAY` → Fall 8.

### 4.2 OQ-2 — Replay-Probe-Schnittstelle: **Request-Dict + `ReplayRecord`**

```python
class ReplayRecord(NamedTuple):
    response: dict[str, Any]            # gespeicherte Core-Response-Entity
    executed_at_sequence: int | None    # None für Legacy-Records

def idempotent_replay(
    self, *,
    operation: str,
    idempotency_key: str,
    request: Mapping[str, Any],
) -> ReplayRecord | None:
```

- `request` ist das **fertige Builder-Output-Dict** (Identität =
  `_request_hash(request)`, identisch zu `_idempotent`). Keine zweite
  Normalisierung: Die Probe hat keinen eigenen Builder und keine
  Params-Interpretation — der Caller (Gateway) übergibt dasselbe Dict,
  das er auch für den Core-Aufruf verwendet.
- `operation` = Core-Methodenname (`"add_item"`, …) — dieselbe Domäne wie
  `idempotency_records.operation`. Kein Enum-Zwang; unbekannte Werte
  ergeben `None` (kein Record möglich).
- Rückgabe: `None` → `NO_REPLAY`; `ReplayRecord` → `REPLAY_FOUND`.
- `IdempotencyConflict` propagiert als Exception (Hash-Mismatch) —
  **kein** `None`, **kein** `PROBE_FAILED`.
- `StorageBusy`/`StorageError` aus `_read_transaction` und
  `IntegrityViolation`/unerwartete Exceptions propagieren — das Gateway
  bildet sie auf `PROBE_FAILED` ab (OQ-4). `IntegrityViolation` umfasst
  auch die Wrapper-Kategorien `UNSUPPORTED_RESPONSE_VERSION` und
  `CORRUPT_RESPONSE_RECORD` (§4.1.2) — sie werden **niemals** als
  `NO_REPLAY` oder Replay interpretiert.
- `_require_key(idempotency_key)` am Eingang (defensive Konsistenz;
  Gateway validiert bereits vor Probe 1 — unerreichbarer Pfad).
- Read-only-Garantie: ausschließlich `self.store._read_transaction()`
  (deferred `BEGIN`); kein Schreibzugriff, keine Event-, Mutations- oder
  Idempotenz-Operation. Testpflicht: State- unverändert.

### 4.3 OQ-3 — Response-Vertrag

→ vollständig in §3 festgelegt. Kernentscheidungen:

- Ein Envelope für alle Outcomes; nicht ableitbare Felder = `null`.
- `validation`/`evaluated_at_sequence` werden **nur** gesetzt, wenn die
  Gate-Region betreten wurde; `result`/`executed_at_sequence` nur wenn ein
  Record zurückgegeben wurde.
- Probe-2-Replay liefert die **fehlgeschlagene** Matrix dieses Aufrufs in
  `validation` (Auditierbarkeit), `error=null`.
- `IdempotencyConflict` gibt `result=null` zurück — fremder Record-Inhalt
  wird nie exponiert.
- `replayed` bleibt bei Core-internem Replay `false` (OQ-9).
- Gateway-Response ist nicht byte-identisch zum Original — nur `result`.

### 4.4 OQ-4 — `PROBE_FAILED`-Code-Mapping: **entschieden**

| Ausnahme im Probe-Pfad | `error.code` | Begründung |
|---|---|---|
| `StorageBusy` | `STORAGE_BUSY` | transienter Busy-Lock |
| `StorageError` | `STORAGE_ERROR` | sqlite/Storage-Fehler |
| `IntegrityViolation` (korrupter `response_json`, unbekanntes Wrapper-Format) | `INTERNAL_ERROR` | Datenintegritätsproblem, kein transienter Storage-Fehler; Spec §4.5 lässt `INTERNAL_ERROR` zu |
| unerwartete Exception | `INTERNAL_ERROR` | fail-safe |

`IdempotencyConflict` wird **vor** dieser Tabelle abgefangen und ergibt
`IDEMPOTENCY_CONFLICT` — niemals `PROBE_FAILED`, niemals `NO_REPLAY`.

### 4.5 OQ-5 — `CROSS_TASK_REFERENCE`: **Code `CROSS_TASK_REFERENCE`**

Core kann `CrossTaskReferenceError` werfen (`link_evidence`,
`create_relationship`, `_validate_refs`). Über den Gateway ist das
praktisch unerreichbar (validate_change ist task-scoped → Fremd-Referenzen
erscheinen als `*_NOT_FOUND` vor dem Core-Aufruf), aber das Mapping muss
für den autoritativen Core-Pfad existieren. Neuer Gateway-Code
`CROSS_TASK_REFERENCE` (additiv zu `error_codes: 1`; kein Spec-Konflikt —
§8 listet „gemapptes RequestError" nicht abschließend). `details` trägt
optional die Core-Message.

### 4.6 OQ-6 — `get_snapshot`-Fehler in der Gate-Region: **Probe 2**

Einheitliche Regel: **jeder** Abbruch zwischen Probe 1 und Core-Aufruf —
einschließlich `get_snapshot`-Exceptions — durchläuft Probe 2. Ein
committeter identischer Zwilling könnte existieren; die Snapshot-Beschaffung
ist state-abhängig und gehört in die Gate-Region. Nach Probe-2-`NO_REPLAY`
wird der ursprüngliche Storage-Fehler via `_map_storage_error` zurückgegeben
(`TASK_NOT_FOUND`/`STORAGE_BUSY`/`STORAGE_ERROR`/`VALIDATION_ERROR`/
`INTERNAL_ERROR`). Spec §17.2 stuft `TaskNotFound` als praktisch unmöglich
und Storage-Fehler als transient ein — die Probe-2-Behandlung ist damit
sowohl spec-konform als auch fail-safe.

### 4.7 OQ-7 — `idempotency_key` in `submit_change_request`: **akzeptiert, ignoriert**

`_CHANGE_REQUEST_FIELDS` ist geteilt → `submit_change_request` akzeptiert
das Feld automatisch. Es hat **keinen** Idempotenz-Effekt dort (read-only),
und `_canonical_request` enthält es nicht → `request_hash`/`validation_id`
bleiben identisch mit/ohne Key. Kein Code-Unterschied zwischen den Tools
erforderlich; dokumentiertes Verhalten.

### 4.8 OQ-8 — Key-Längenlimit: **keines in v1**

`_require_key` verlangt nur nicht-leeren String (`core.py:1413-1415`);
Gateway-Validierung spiegelt das (`type str` + `strip()` non-empty).
`ContextLimits` bleibt unverändert — ein späteres Limit wäre ein
vertragsbrechender Constraint für existierende lange Keys; lieber von
Anfang an dokumentiert offen lassen (Spec §14.5 „kosmetisch"). Default-Key
(`"agent:"+64 hex` = 70 Zeichen) liegt weit unter jedem realistischen Limit.

### 4.9 OQ-9 — `replayed`-Flag bei Core-internem Replay: **Einschränkung akzeptiert**

Fall 3 §4.6 (beide Requests passieren die Gates, `_idempotent` in der
Schreibtransaktion liefert Replay) ist für das Gateway nicht von einer
frischen Mutation unterscheidbar — die Core-Response ist in beiden Fällen
die Entity. `executed:true`, `replayed:false`, `result` byte-identisch.
Read-Back (OQ-1) liefert die ursprüngliche `executed_at_sequence`, ändert
aber nichts an der Flag-Unsicherheit. Spec §14.2 führt das als offenen
Punkt (optionale Signatur-Erweiterung später) — **akzeptierte, dokumentierte
Einschränkung**, kein Korrektheitsdefekt (Retry-Sicherheit ist gewahrt,
Coalescing wird nicht behauptet).

### 4.10 OQ-10 — `CREATE_TASK`-Probe-Abdeckung: **Builder ja, Probe nicht im Pfad**

`create_task` ist nicht in `_OPERATIONS`/`_CORE_METHOD` (separater Pfad,
Spec §10/§11/§17.3). Der Builder wird dennoch für alle 8 Operationen
extrahiert (§13 Schritt 1). `idempotent_replay` ist operations-agnostisch
und funktioniert technisch auch für `"create_task"`-Records — der
Gateway-Execute-Pfad ruft sie für `create_task` nie auf. Core-Level-Tests
des Probes decken alle 8 Operationen ab (inkl. `create_task`-Record),
Gateway-Tests decken die 7 Execute-Operationen ab.

---

## 5. Hash-Semantik: Differentialnachweis (verbindliche Vorbedingung)

### 5.1 Pflicht-Gate vor jeder Methodenumstellung

**Die extrahierten Builder müssen zunächst exakt dieselben normalisierten
Core-Request-Dictionaries und Request-Hashes erzeugen wie die bisherige
Implementierung.** Vorgehen in Schritt 1:

1. **Charakterisierung zuerst:** Für jede der 8 Operationen werden
   Golden-Tests geschrieben, die das **Ist-Verhalten** fixieren —
   erwartete Request-Dicts wörtlich aus §2.3 (inkl. aller
   Normalisierungsfallen) und `_request_hash`-Werte.
2. **Builder-Implementierung** gegen diese Goldens.
3. **Methodenumstellung** erst nach grünem Golden-Satz; die Methode
   ersetzt `request = {...}` durch den Builder-Aufruf, sonst unverändert.
4. **Nachweis:** `_request_hash(Builder(params))` == bisheriger Hash —
   verifiziert über Idempotenz-Roundtrip (Record mit altem Pfad → Probe/
   Replay mit neuem Builder trifft) und über Golden-Vergleich.
5. **Verbot:** Jede „Vereinheitlichung" der Normalisierung (z. B.
   Endpunkt-Sortierung in den Hash, Strip-Verhalten, Case-Konvertierung)
   ist eine **separate, versioniert zu entscheidende** Architekturänderung
   und ausdrücklich nicht Teil der Extraktion.

### 5.2 Implizite Hash-Semantik, die der Differentialnachweis absichern muss

| Falle | Aktuelles Verhalten | Verbotene „Korrektur" |
|---|---|---|
| `create_relationship` Endpunkte | un-sortierte IDs im Hash | Sortierung in Builder |
| `apply_transition` reason/target_status | ungestrippt/unkonvertiert | `ItemStatus()`/`strip()` im Builder |
| `_evidence_relation` | `upper()`, kein Strip | zusätzliches Strip |
| `_relationship_type` | `upper()`, kein Strip | zusätzliches Strip |
| `_item_type` | `ItemType(value)`, kein upper | `value.upper()` |
| `_text` (content/kind/title) | kein Strip | `value.strip()` |
| `created_by`-Default | `None` im Core-Request; `actor`-Default ausschließlich in `_derive_core_fields` (Gateway) | Default-Auflösung in Builder |
| `expected_version` | roh (kein Typcheck vor Hash) | Validierung im Builder |
| `evidence_refs` | `tuple()` | `list()` (Hash ist zwar identisch, aber Dict-Form fixieren) |
| `metadata`/`provenance`/`locator` | `None`→`{}`/`None` via `_json_object`/`_evidence_locator` | andere Defaults |

---

## 6. Implementierungsreihenfolge

### Schritt 1 – Gemeinsame Core-Request-Builder (+ `_idempotent_record`-Vorbereitung)

**Ziel:** Probe und Mutation verwenden byte-identisch dieselbe
Request-Identität; `executed_at_sequence`-Infrastruktur (OQ-1) liegt bereit.

**Geplante Änderung:**

- `rsm/core.py`: pro Operation eine Builder-Funktion (Vorschlag:
  `_core_request_<operation>(**params) -> dict` oder Dispatcher
  `_core_request(operation, params)`), die **exakt** die Normalisierung aus
  §2.3 anwendet.
- Alle acht Mutationsmethoden ersetzen ihr inline `request = {...}` durch
  den Builder-Aufruf; Signaturen, `_require_key`-Platzierung,
  Validierungsreihenfolge und Transaktionsstruktur bleiben unverändert.
- `create_task` wird mit-extrahiert (Spec §13 Schritt 1 verlangt Builder
  für alle 8), erhält aber keinen Probe-Pfad.
- **OQ-1-Teil:** `_save` erhält Parameter `executed_at_sequence`; alle
  acht Aufrufstellen übergeben `seq` (`create_task`: `1`); `_save`
  schreibt den v2-Wrapper (`{"format": "rsm-idem-response", "version": 2,
  "executed_at_sequence": seq, "response": response}`). Neuer interner
  Parser `_parse_idempotency_response(raw_json)` mit den vier Kategorien
  §4.1.2 (`LEGACY_RESPONSE`/`VERSION_2_RESPONSE`/
  `UNSUPPORTED_RESPONSE_VERSION`/`CORRUPT_RESPONSE_RECORD`);
  `_idempotent` wird auf `_idempotent_record` umgestellt (unwrappt
  transparent, gibt Entity zurück); `_idempotent_record` ist die neue
  interne Lookup-Methode und nutzt den Parser — Parse-Fehler werfen
  `IntegrityViolation`, **kein** `None`/`NO_REPLAY`.
- **Reihenfolge innerhalb Schritt 1:** erst Golden-Tests (§5.1), dann
  Builder, dann Methoden-Umbau, dann `_save`/`_idempotent_record`.
  Die Wrapper-Änderung kann in demselben Schritt erfolgen, da sie
  rückwärtskompatibel ist (Legacy-Records lesbar).

**Betroffene Dateien/Funktionen:** `rsm/core.py` — 8 Builder,
8 Mutationsmethoden (`request`-Zeilen + `_save`-Aufrufe), `_save`,
`_idempotent`, neue `_idempotent_record`,
`_parse_idempotency_response` (+ Kategorie-Konstanten).

**Tests (`tests/test_core_request_builders.py` + Erweiterung
`tests/test_rsm.py`-Idempotenzfälle):**

- Golden-Satz §5.1: Builder-Output == erwartetes Dict (§2.3) für alle 8
  Operationen inkl. aller Normalisierungsfallen.
- `_request_hash(Builder(params))` == `_request_hash` des Ist-Pfads —
  Golden-Hashes dokumentiert.
- Idempotenz-Roundtrip: Record via altem Format → Replay via neuem
  Builder → identische Response (kein `IdempotencyConflict`-Fehlalarm).
- `_save`-Wrapper: `response_json` enthält `format`/`version`/
  `response`/`executed_at_sequence`; `_idempotent` gibt weiterhin Entity
  (bestehende Tests unverändert grün).
- **Wrapper-Parser-Matrix (§4.1.2, alle Kategorien):**
  - gültiger v2-Wrapper → `VERSION_2_RESPONSE`, Entity + seq korrekt;
  - Legacy-Record (direkt per SQL als rohe Entity eingefügt) →
    `LEGACY_RESPONSE`, `executed_at_sequence=None`;
  - `version: 3` (oder andere int) → `UNSUPPORTED_RESPONSE_VERSION` →
    `IntegrityViolation` in `_idempotent_record`;
  - fehlendes `version`, `version` als String/bool → `CORRUPT_RESPONSE_RECORD`;
  - fehlendes `response`, `response` als Liste/String → `CORRUPT`;
  - fehlende `executed_at_sequence`, Sequenz als String/`0`/`-1`/`null`/
    `true` (bool) → `CORRUPT`;
  - beschädigtes JSON, JSON-Top-Level als Liste/String → `CORRUPT`;
  - Entity-Response mit **ähnlichen** Schlüsseln (`"response"`,
    `"version"` ohne `format`) → `LEGACY_RESPONSE` (verbatim);
  - Entity-Response mit fremdem `format`-Wert →
    `UNSUPPORTED_RESPONSE_VERSION` → `IntegrityViolation`;
  - unbekannte Zusatzfelder im v2-Wrapper → toleriert, Parse ok;
  - Replay gibt Entity byte-identisch zurück (`_loads`-Vergleich).
- `executed_at_sequence` == `event_seq` des Mutations-Events (Assertion
  über `get_events`).

**Abnahmekriterium:** Differentialnachweis für alle 8 Operationen grün;
bestehende Suite vollständig grün; kein zweites Request-Dict-Muster in
`core.py`.

**Risiko:** Mittel — `apply_transition`/`create_relationship` sind die
schwersten Normalisierungsfälle; Wrapper-Änderung ist mechanisch, aber
`_idempotent`-Umbau berührt alle Mutationspfade. Abmilderung: Golden-Tests
vor Umbau.

---

### Schritt 2 – Read-only Replay-Probe (`idempotent_replay`)

**Ziel:** Lesende Idempotenzprüfung mit identischem
`(operation, key, request_hash)`-Vertrag wie `_idempotent`, Rückgabe
`ReplayRecord`.

**Geplante Änderung:**

- `rsm/core.py`: neue Methode `idempotent_replay(*, operation,
  idempotency_key, request) -> ReplayRecord | None` — Signatur und
  Semantik exakt wie OQ-2 §4.2. Implementierung: `_require_key` +
  `with self.store._read_transaction() as conn: return
  self._idempotent_record(conn, operation, idempotency_key, request)`.
- `ReplayRecord` als `NamedTuple` (response, executed_at_sequence) —
  placement: `rsm/models.py` oder `core.py` (Entscheidungsdetail:
  `models.py` für öffentliche Typen, `core.py` sufficient wenn nur
  intern+Gateway genutzt; Empfehlung `models.py` wegen Gateway-Import).
- **Keine** Schemaänderung, keine neue Tabelle, kein Schreibzugriff.

**Betroffene Dateien/Funktionen:** `rsm/core.py` — `idempotent_replay`;
`rsm/models.py` — `ReplayRecord` (falls dort platziert);
`rsm/storage.py` — **unverändert**.

**Tests (`tests/test_idempotent_replay.py`):**

- Record vorhanden + gleicher Request → `ReplayRecord` mit identischer
  Entity + korrekter `executed_at_sequence`.
- Unbekannter Key → `None`.
- Gleicher Key + anderer Request → `IdempotencyConflict`.
- Alle 8 Operationen (je ein committeter Record).
- Beschädigter `response_json` → `IntegrityViolation` (`CORRUPT_RESPONSE_RECORD`).
- `UNSUPPORTED_RESPONSE_VERSION` (fremdes `format` oder `version != 2`)
  → `IntegrityViolation` — niemals `None`/`NO_REPLAY`.
- `CORRUPT_RESPONSE_RECORD` (fehlende/invalid `version`/`response`/
  `executed_at_sequence`, kaputtes JSON) → `IntegrityViolation`.
- Legacy-Record → `ReplayRecord(entity, None)` (`LEGACY_RESPONSE`).
- v2-Record → `ReplayRecord(entity, seq)` (`VERSION_2_RESPONSE`), Entity
  byte-identisch.
- Kein State-Change: Task-Watermark, Event-Count, Items unverändert.
- Probe sieht committeten Record aus anderem Store (File-DB).
- Storage-Busy während Probe → `StorageBusy`.

**Abnahmekriterium:** Probe nachweislich read-only; Konflikt =
`IdempotencyConflict`; `executed_at_sequence` aus Record, nicht aus
aktuellem State; `git diff` auf `storage.py` leer.

**Risiko:** Niedrig — minimale Surface, `_idempotent_record` aus
Schritt 1 wiederverwendet.

---

### Schritt 3 – Fehler- und Response-Semantik

**Ziel:** Dreiwert-Semantik, Fehler-Mapping und Response-Envelope
vollständig implementiert und getestet.

**Geplante Änderung:**

- `rsm/agent.py`:
  - `_idempotent_probe(operation, key, core_request) ->
    tuple[str, ReplayRecord | BaseException | None]` — ruf
    `idempotent_replay` auf; mappt: `ReplayRecord`→`("REPLAY_FOUND", rec)`,
    `None`→`("NO_REPLAY", None)`, `IdempotencyConflict`→`("CONFLICT", exc)`,
    `StorageBusy`→`("PROBE_FAILED", exc)`, `StorageError`→`("PROBE_FAILED",
    exc)`, `IntegrityViolation`/andere→`("PROBE_FAILED", exc)`.
    `CONFLICT` ist ein eigener Status, **kein** `PROBE_FAILED`.
  - `_probe_failed_document(exc)` → `_Reject` mit OQ-4-Mapping
    (`STORAGE_BUSY`/`STORAGE_ERROR`/`INTERNAL_ERROR`).
  - `_execute_response(...)` — Envelope-Builder gemäß §3
    (alle Felder, `null`-Regeln, `validation`-Block-Aufbau).
  - `_probe_after_core_exception(exc)` (§4.1.5, Revision 4) — wird bei
    **jeder** Exception aus dem Core-Mutationsaufruf aufgerufen (die
    Storage-Schicht unterscheidet COMMIT- nicht von In-Txn-Fehlern,
    `storage.py:280-289`): führt `_idempotent_probe` mit identischen
    Parametern aus und mappt: `REPLAY_FOUND`→Fall 11 (`replayed:true`,
    `result`/`executed_at_sequence` aus Record), `NO_REPLAY`→ursprünglicher
    Core-Fehler via `_map_execute_core_exception` (Fall 8),
    `PROBE_FAILED`→**`COMMIT_OUTCOME_UNKNOWN`** (`executed:null`,
    `details.commit_state:"unknown"`, Fall 12), `CONFLICT`→
    `IDEMPOTENCY_CONFLICT` (Fall 13). **Keine** erneute Mutation.
  - `_map_execute_core_exception(exc)` — Core-Fehler → `_Reject`-Codes
    gemäß §3.2 Zeile 8 (`_CORE_EXCEPTION_MAP` wiederverwenden +
    `TASK_NOT_FOUND`, `CROSS_TASK_REFERENCE`, Storage/Integrity).
  - `validation`-Block-Bau: `{"checks": [...], "valid": bool,
    "handoff_result": str | None}` — `checks` über `_build_checks`
    (wiederverwendet), `valid` wie in submit, `handoff_result` aus dem
    Handoff-Pfad.
- **Read-Back** (OQ-1 §4.1.3/§4.1.4): nach erfolgreichem Core-Return
  (⇒ Commit erfolgt) einmal `idempotent_replay` in einer eigenen
  Post-Commit-Region. `result` wird aus `rec.response` gebaut
  (byte-identisch zur `response_json`-Entity); `executed_at_sequence`
  aus `rec.executed_at_sequence` (`null` bei Legacy). Fehler-Mapping:
  - `REPLAY_FOUND` → Envelope Fall 1;
  - `NO_REPLAY` → `INTEGRITY_VIOLATION` (`details.post_commit: true`) —
    Record muss existieren, sonst Datenintegrität verletzt;
  - `IdempotencyConflict` → `INTEGRITY_VIOLATION` (Hash-Mismatch gegen
    den gerade geschriebenen Record — praktisch unmöglich, fail-safe);
  - `UNSUPPORTED_RESPONSE_VERSION`/`CORRUPT_RESPONSE_RECORD` →
    `INTEGRITY_VIOLATION` (Record unbrauchbar, Same-Key-Retry nutzlos);
  - `StorageBusy`/`StorageError`/unerwartete Exception →
    **`POST_COMMIT_RESULT_UNAVAILABLE`** (neu, §4.1.4): `executed:true`, `result:null`,
    `executed_at_sequence:null`, `error.details.committed:true`.
  - **Kein** Probe-2, **kein** automatischer Retry, **kein** neuer Key
    im Post-Commit-Bereich.
- **Keine** Produktionsänderung an `core.py` über Schritt 1 hinaus.

**Betroffene Dateien/Funktionen:** `rsm/agent.py` — neue private Helfer;
`rsm/core.py` — nur falls `ReplayRecord`-Placement `core.py` erfordert
(sonst `models.py`).

**Tests (`tests/test_execute_response.py`, Unit-Ebene):**

- Jeder §3.2-Fall: Envelope-Felder exakt wie Matrix (inkl. `null`-Setzung).
- `result` byte-identisch zur gespeicherten Entity (`json.dumps`-Vergleich
  oder `_loads`-Vergleich).
- `executed_at_sequence` == `event_seq` des ursprünglichen Events;
  **nicht** aktueller Watermark (Test: weitere Mutation nach Replay →
  `executed_at_sequence` bleibt alt).
- Probe-2-Replay: `validation.valid == false`, `error is None`.
- `IdempotencyConflict`: `result is None`, `error.code ==
  "IDEMPOTENCY_CONFLICT"`.
- `PROBE_FAILED` je Code-Pfad (`STORAGE_BUSY`/`STORAGE_ERROR`/
  `INTERNAL_ERROR`).
- Schema-Fehler: Envelope mit `null`-Feldern, `error.code` korrekt.
- **Read-Back / Post-Commit (§4.1.4, Mock-Injektion):**
  - Commit + erfolgreicher Read-Back → Fall 1, `executed_at_sequence`
    = Event-Seq, `result` byte-identisch;
  - Commit + Read-Back `StorageBusy`/`StorageError` → `POST_COMMIT_RESULT_UNAVAILABLE`:
    `executed:true`, `result:null`, `error.details.committed:true`;
  - Commit + Read-Back `NO_REPLAY` (Mock) → `INTEGRITY_VIOLATION`;
  - Commit + Read-Back `IdempotencyConflict` (Mock) → `INTEGRITY_VIOLATION`;
  - Commit + Read-Back CORRUPT/UNSUPPORTED-Record → `INTEGRITY_VIOLATION`;
  - **Retry nach `POST_COMMIT_RESULT_UNAVAILABLE`:** erneuter Aufruf mit identischem
    Key+Request → Probe 1 `REPLAY_FOUND` → Fall 2, `result` byte-identisch,
    `replayed:true`; Assertion: genau 1 Mutation, 1 Event, 1 Record
    (keine zweite Mutation);
  - Core-interner Replay (beide Requests passieren Gates) → Read-Back
    liefert Record → Fall 1 mit `executed:true`, `replayed:false`
    (OQ-9), `executed_at_sequence` = ursprüngliche Seq;
  - Fehler vor Commit (Gate-Ablehnung) → Probe 2 `NO_REPLAY` →
    ursprünglicher Fehler, **kein** Record geschrieben;
  - Transaktionsabbruch (Mock-Fehler in Txn) → Rollback, kein Record;
  - **Core-Call-Exception → Probe 2 (§4.1.5, Mock-Orchestrierung):**
    - deterministischer Core-Fehler (z. B. `VersionConflict`) → Probe 2
      `NO_REPLAY` → ursprünglicher Fehler-Code, `executed:false`;
    - COMMIT-Exception + Record committet (Mock: COMMIT wirft, Record
      existiert) → `REPLAY_FOUND` → Fall 11, `replayed:true`,
      `result` byte-identisch;
    - COMMIT-Exception + kein Record → `NO_REPLAY` → ursprünglicher
      `STORAGE_ERROR`/`STORAGE_BUSY`, `executed:false`;
    - COMMIT-Exception + Probe selbst `StorageBusy` → `PROBE_FAILED` →
      `COMMIT_OUTCOME_UNKNOWN`: `executed:null`, `result:null`,
      `details.commit_state:"unknown"`;
    - COMMIT-Exception + Probe `IdempotencyConflict` → Fall 13
      `IDEMPOTENCY_CONFLICT`, `result:null`;
    - **Same-Key-Retry nach `COMMIT_OUTCOME_UNKNOWN`:** identischer
      Key+Request → Probe 1 entscheidet (`REPLAY_FOUND`→Fall 2 oder
      `NO_REPLAY`→sicherer Neustart); Assertion: max. 1 Mutation,
      Event-Sequenz und Idempotenz-Record unverändert;
    - **keine automatische Mutation** nach `PROBE_FAILED`/`COMMIT_OUTCOME_UNKNOWN`
      (Record-/Event-Count unverändert);
  - Event-Sequenz beim Replay unverändert (`get_events`-Count).

**Abnahmekriterium:** §3-Matrix vollständig testabgedeckt; keine
`NO_REPLAY`-Behandlung von Probe-Fehlern; `result`-Byte-Identität
bewiesen.

**Risiko:** Niedrig–mittel — Envelope-Logik ist mechanisch; einziges
neues Konzept ist Read-Back (ein zusätzlicher SELECT, dokumentiert).

---

### Schritt 4 – Request-Schema und Idempotency-Key

**Ziel:** `idempotency_key` als optionales Top-Level-Feld; identischer
aufgelöster Key über Parsing → Probe 1 → Probe 2 → Core-Aufruf → Read-Back.

**Geplante Änderung:**

- `rsm/agent.py`:
  - `_CHANGE_REQUEST_FIELDS` um `"idempotency_key"` ergänzen.
  - `_validate_change_request`: `idempotency_key` optional; wenn
    vorhanden: `type(value) is str` und `value.strip()` non-empty, sonst
    `_Reject("VALIDATION_ERROR", ...)` — deterministisch vor Probe 1.
    **Kein** Längenlimit (OQ-8).
  - `_resolve_idempotency_key(req)` (neu): expliziter Key → unverändert;
    fehlend/`null` → `"agent:" + request_hash({"domain":
    "rsm.phase8.idem_key.v1", "request_hash":
    request_hash(_canonical_request(req))})` — identisch zum
    Envelope-Mechanismus (`agent.py:1061-1067`).
  - **Verbindlich:** `idempotency_key` wird **nicht** in
    `_canonical_request` aufgenommen (sonst ändert sich der
    Gateway-Hash und der Default-Key würde rekursiv).
  - `submit_change_request` akzeptiert das Feld (geteiltes Schema),
    ignoriert es fachlich — `request_hash`/`validation_id` bleiben stabil
    (OQ-7).
  - `test_idempotency_key_forbidden_at_top_level`
    (`tests/test_agent.py:727`) wird angepasst: Feld ist jetzt gültig,
    nicht `UNKNOWN_FIELD`.

**Betroffene Dateien/Funktionen:** `rsm/agent.py` —
`_CHANGE_REQUEST_FIELDS`, `_validate_change_request`,
`_resolve_idempotency_key`; `_canonical_request` unverändert.

**Tests (`tests/test_execute_schema.py` oder Erweiterung test_agent.py):**

- Expliziter Key → unverändert in `idempotency_key` der Response.
- Fehlender/`null`-Key → deterministischer Default (`agent:`-Präfix,
  reproduzierbar).
- Ungültige Keys (`""`, `"   "`, `123`, `true`, `{}`) → `VALIDATION_ERROR`
  vor jeder Storage-Berührung (Mock-Assertion: Probe nicht aufgerufen).
- `submit_change_request` mit `idempotency_key` → gültig, identischer
  `request_hash`/`validation_id` wie ohne Key.
- Key unverändert über Probe 1, Probe 2, Core-Aufruf, Read-Back
  (Instrumentierungs-Test).
- `based_on`/`handoff` nicht in Core-Request-Identität (zwei Requests
  mit gleichem Kern + Key aber unterschiedlichem `based_on` → Replay,
  `result` identisch, `request_hash` unterschiedlich).

**Abnahmekriterium:** Default-Key bit-genau wie Envelope; Key ∉
`_canonical_request` ∉ Core-Request; ungültiger Key vor Probe 1.

**Risiko:** Niedrig — additives Feld; einzige Falle ist
Hash-Domänen-Disziplin.

---

### Schritt 5 – Execute-Gateway integrieren

**Ziel:** `AgentGateway.execute_change_request(request)` implementiert die
Idempotenzklammer aus Spec §4.5 mit dem Response-Vertrag §3.

**Geplante Änderung (Ablauf, normativ §4.5 + OQ-Entscheidungen):**

```text
public execute_change_request(request)
  → try/except wie submit (_Reject→error-doc→Envelope,
    RequestTooLarge/ContextTooLarge/ValidationError→Envelope,
    Exception→INTERNAL_ERROR)
    1. document_in = _parse_input(request)                    (Pfad A/B/C)
    2. req = _validate_change_request(document_in)            (inkl. Key)
    3. key = _resolve_idempotency_key(req)
    4. core_fields = _derive_core_fields(req)
    5. core_params = dict(core_fields)                        (alle 7 Ops,
       Core-Signaturen verifiziert)
    6. core_request = _core_request(operation, core_params)   (Schritt 1)
    7. PROBE 1: status, payload = _idempotent_probe(...)
       REPLAY_FOUND → Response Fall 2 (§3.2)
       CONFLICT     → Response Fall 5 (error IDEMPOTENCY_CONFLICT)
       PROBE_FAILED → Response Fall 6 (error STORAGE_*/INTERNAL)
       NO_REPLAY    → weiter
    8. GATE-REGION (state-abhängig, alles in EINEM Fehlerbereich):
       a. snapshot = manager.get_snapshot(req["task_id"])      (Fehler→
          ABLAUFREGEL: Probe 2, OQ-6)
       b. evaluated_at = snapshot.task["last_event_seq"]
       c. BASED_ON-GATE (§6): fehlt→ok; SNAPSHOT/CONTEXT seq==watermark→ok;
          HISTORICAL seq==watermark→ok; sonst→Ablehnung STALE_CONTEXT
       d. CHECK-MATRIX: manager.validate_change(task_id, operation,
          fields=core_fields, snapshot=snapshot) — Exceptions→
          _map_core_exception→Check-FAIL-Ablehnung VALIDATION_FAILED
       e. HANDOFF (nur TRANSITION_ITEM): _parse_handoff_documents +
          validate_approved_proposal → REJECTED-Ablehnung
       f. Bei Erfolg: validation-Block bauen (_build_checks)
   ABLAUFREGEL: Jeder Abbruch in Schritt 8 (Ablehnung, früher Return,
   Exception — auch unerwartete, auch get_snapshot-Fehler) → zuerst
   PROBE 2 mit identischen Parametern:
     REPLAY_FOUND → Response Fall 3
     CONFLICT     → Response Fall 5
     PROBE_FAILED → Response Fall 6 (Storage-Fehler **statt** Gate-Fehler)
     NO_REPLAY    → ursprüngliche Ablehnung/Exception → Response
   9. CORE-AUFRUF: getattr(manager, _CORE_METHOD[op])(
          idempotency_key=key, **core_params)
       → Exception → PROBE 2' (§4.1.5, Revision 4 — ausnahmslos,
         da COMMIT-/In-Txn-Phase nicht unterscheidbar):
           REPLAY_FOUND → Response Fall 11 (replayed:true, Record-Daten)
           NO_REPLAY    → _map_execute_core_exception → Response Fall 8
           PROBE_FAILED → Response Fall 12 (COMMIT_OUTCOME_UNKNOWN,
                          executed:null)
           CONFLICT     → Response Fall 13 (IDEMPOTENCY_CONFLICT)
         KEINE erneute Mutation in diesem Aufruf.
       → Erfolg → POST-COMMIT-REGION (§4.1.3/§4.1.4):
         READ-BACK: idempotent_replay ein letztes Mal
           REPLAY_FOUND → result=rec.response, seq=rec.executed_at_sequence
                          → Response Fall 1
           NO_REPLAY / CONFLICT / CORRUPT / UNSUPPORTED
                        → INTEGRITY_VIOLATION (details.post_commit:true)
           StorageBusy/StorageError/unerwartet
                        → POST_COMMIT_RESULT_UNAVAILABLE (executed:true, result:null,
                          details.committed:true)
         KEIN Probe 2, KEIN automatischer Retry, KEIN neuer Key.
```

**Strukturvorgabe (Probe-2-Vollständigkeit):** Die Gate-Region liegt in
einem einzigen `try`-Block; alle Ablehnungen werfen `_Reject` (oder
kehren über eine zentrale Exit-Funktion zurück), und der
`except`/Ablehnungs-Pfad ruft **zentral** Probe 2 auf — keine verstreuten
Return-Pfade. Die Response-Matrix §3.2 ist die Referenz für jeden Ausgang.

**Post-Commit-Region (Revision 3):** Der Abschnitt ab Core-Return
(Read-Back + Erfolg-Envelope) liegt in einem **eigenen** `try`-Block,
der **nicht** in die Gate-Region-/Probe-2-Logik mündet, sondern in das
Mapping §4.1.4 (`POST_COMMIT_RESULT_UNAVAILABLE`/`INTEGRITY_VIOLATION`). Damit ist
ausgeschlossen, dass ein Post-Commit-Fehler versehentlich als Gate-Fehler
oder `NO_REPLAY` interpretiert wird.

**Docstring-Pflicht:** `agent.py` Modul- und Klassen-Docstrings
(„führt niemals Mutationen aus", `agent.py:3, 313`) werden präzisiert —
Gateway orchestriert weiterhin ausschließlich Core-Methoden, führt aber
jetzt kontrollierte Mutationen über den autoritativen Core-Pfad aus.

**Betroffene Dateien/Funktionen:** `rsm/agent.py` —
`execute_change_request` (public), `_execute_change_request`,
`_idempotent_probe`, `_probe_after_core_exception`,
`_probe_failed_document`, `_execute_response`,
`_map_execute_core_exception`, `_resolve_idempotency_key`,
`_CHANGE_REQUEST_FIELDS`, `_validate_change_request`, Docstrings.
`rsm/core.py` — nur `ReplayRecord`-Import (sonst unverändert).

**Tests (`tests/test_execute_gateway.py`):**

- **Jeder Gate-Ablehnungspfad × {Record vorhanden, kein Record,
  Probe-Fehler}** — `STALE_CONTEXT`, Check-FAIL (`ITEM_NOT_FOUND` etc.),
  Handoff REJECTED; jeweils mit direktem Core-Call als „Zwilling".
- Replay zwischen Probe 1 und Probe 2 (deterministisch via Mock:
  `get_snapshot`-Wrapper committet Zwilling vor Gate-Auswertung) →
  `replayed:true` statt `STALE_CONTEXT`.
- `get_snapshot`-StorageFehler → Probe 2 → `NO_REPLAY` →
  `STORAGE_BUSY`/`TASK_NOT_FOUND` (OQ-6).
- Unerwartete Exception in Gate-Region (Mock `RuntimeError`) → Probe 2 →
  `INTERNAL_ERROR` bei `NO_REPLAY`, Replay bei `REPLAY_FOUND`.
- Fehler in Probe 2 selbst → Storage-Fehlerdokument statt Gate-Fehler.
- Probe 1 `REPLAY_FOUND` → Gates nicht aufgerufen (Mock-Assertion).
- Probe 1 `PROBE_FAILED` → keine Gates, keine Mutation.
- Erfolgspfad: `executed:true`, `result` = Entity, `validation.valid
  ==true`, Mutation + Event + Record atomar.
- `based_on`-Matrix: fehlt/SNAPSHOT/CONTEXT aktuell/HISTORICAL am
  Watermark → Erfolg; sonst `STALE_CONTEXT` + `current_sequence`.
- Core-Fehler nach Aufruf → Probe 2 → `NO_REPLAY` → `VERSION_CONFLICT`
  etc. (§4.1.5); `REPLAY_FOUND` → Fall 11; `PROBE_FAILED` →
  `COMMIT_OUTCOME_UNKNOWN` (Fall 12); `CONFLICT` → Fall 13.
- Read-Back: `executed_at_sequence` = ursprüngliche Event-Sequenz;
  `result` byte-identisch zur `response_json`-Entity.
- **Post-Commit (Mock, §4.1.4):** Read-Back `StorageBusy` →
  `POST_COMMIT_RESULT_UNAVAILABLE` mit `executed:true`, `result:null`,
  `details.committed:true`; Read-Back `NO_REPLAY` → `INTEGRITY_VIOLATION`;
  Retry mit identischem Key nach `POST_COMMIT_RESULT_UNAVAILABLE` → Replay (Fall 2),
  keine zweite Mutation (Event-/Record-Count unverändert).

**Abnahmekriterium:** Spec §4.5-Kontrollfluss 1:1; Probe-Aufruf-Counter
beweist Probe 2 auf **jedem** Abbruchpfad; keine state-abhängige Operation
vor Probe 1.

**Risiko:** Hoch — größte neue Fläche. Hauptgefahren: ein Return-/
Exception-Pfad ohne Probe 2; Response-Shape (§3 jetzt entschieden).
Abmilderung: ein Fehlerbereich + zentrale Probe-2-Funktion; §3-Matrix
als Test-Referenz.

---

### Schritt 6 – Race- und Retry-Tests

**Ziel:** Dokumentierte Semantik beweisen, keine stärkere.

**Geplante Tests (`tests/test_execute_race.py`):**

- **Parallele identische Requests** (2 Threads, eigener Store/Gateway,
  `Barrier`, File-DB): identischer Change-Request mit explizitem Key →
  genau 1 `idempotency_records`-Zeile, genau 1 Event; beide `result`
  identisch; **kein** Anspruch auf identische Gateway-Antworten
  (Coalescing nicht garantiert).
- **Commit zwischen Probe 1 und Probe 2** (Mock-Orchestrierung) →
  `replayed:true` mit Original-Response.
- **Ablehnung vor Commit** (Probe 2 → `NO_REPLAY` → Gate-Fehler; Zwilling
  committet danach) → Gate-Fehler legitim; **Retry** → `replayed:true`.
- **Beide erreichen Core** (File-DB, `BEGIN IMMEDIATE`) → genau eine
  Mutation, identische `result`-Response.
- **Gleicher Key + anderer Request** → `IDEMPOTENCY_CONFLICT` auf Probe 1,
  Probe 2 **und** Core-Pfad.
- **Response-Verlust nach Commit** (Read-Back-Fehler →
  `POST_COMMIT_RESULT_UNAVAILABLE`) → Retry mit identischem Key liefert
  Original-Response inkl. `executed_at_sequence` (Fall 2, `replayed:true`);
  Assertion: keine zweite Mutation, keine zweite Event-Sequenz.
- **Storage-Busy während Probe** → `PROBE_FAILED`-Pfad.
- **Negative Coalescing-Garantie:** Request mit Probe-2-`NO_REPLAY`
  erhält Gate-Fehler (bewusster Test, dokumentiert §4.6.1).
- **Read-Back-Edge:** `executed_at_sequence` bleibt nach weiteren
  Mutationen stabil (alter Record).

**Abnahmekriterium:** Spec §4.6-Fälle 1–7 testabgedeckt; kein Test
erwartet Coalescing außer im bereits-committeten Fall.

**Risiko:** Mittel — Mock-Orchestrierung für deterministische
Interleavings ist Pflicht; reine Thread-Tests nur für Core-
Serialisierung (Vorbild `test_parallel_identical_writes_are_idempotent`).

---

### Schritt 7 – Vollständiger Regressionstest und Audit

**Ziel:** Vor MCP-Erweiterung der vollständige Nachweis.

- Gesamte Testsuite: `python -m pytest` — alle bestehenden Tests grün.
- Gezielte Regression: `test_idempotency_repeats_and_conflicts`,
  `test_parallel_identical_writes_are_idempotent`,
  `test_failure_after_projection_update_rolls_back_everything`,
  `verify_replay`-Tests, Context-Isolation-Tests.
- **Angepasste Bestands­tests:** `test_idempotency_key_forbidden_at_top_level`
  (Schritt 4), `test_tool_inventory_exactly_two` (Schritt 8),
  `test_public_api_has_no_write_methods` (verifizieren: Liste enthält nur
  Core-Methodennamen; `execute_change_request` ist Gateway-Methode →
  kein Konflikt, aber explizit prüfen).
- **Unabhängiger Audit-Auftrag gegen tatsächlichen Code:** Prüfpunkte —
  Probe-1-vor-Gates, Probe-2-Vollständigkeit (jeder Abbruchpfad inkl.
  `get_snapshot`-Fehler), Builder-Identität (kein zweiter Request-Bau),
  `PROBE_FAILED` ≠ `NO_REPLAY`, `IdempotencyConflict`-Typisierung,
  `result`-Byte-Identität, `executed_at_sequence` aus Record (nicht aus
  aktuellem State), Read-Back-Korrektheit, Response-Matrix §3.2,
  Race-/Retry-Semantik ohne Coalescing-Übertreibung.

**Abnahmekriterium:** Audit-Verdict mindestens
`READY_WITH_MINOR_WARNINGS`; alle OQ-Entscheidungen im Code nachweisbar.

**Risiko:** Niedrig — Gate vor MCP.

---

### Schritt 8 – MCP-Erweiterung

**Ziel:** `rsm_execute_change_request` als drittes Tool, pure Weiterleitung.

**Geplante Änderung:**

- `rsm/mcp_server.py`: `build_server` um `@server.tool()`
  `rsm_execute_change_request(request: str) -> dict` erweitern —
  `return gateway.execute_change_request(request)`; Docstring analog zu
  bestehenden Tools (Mutation, nicht nur Validierung).
- `main()`-Help-Text aktualisieren („drei Tools").
- **Keine** Idempotenz-, Storage- oder Fachlogik im Adapter; weiterhin
  genau ein Gateway-Aufruf.

**Betroffene Dateien/Funktionen:** `rsm/mcp_server.py` —
`build_server` (neues Tool), `main` (Help-Text).

**Tests (`tests/test_mcp_server.py` erweitern):**

- Tool-Inventar: 3 Tools (`test_tool_inventory_exactly_two` → angepasst).
- `rsm_execute_change_request` ruft `gateway.execute_change_request`
  (Mock-Assertion).
- Erfolg, Replay (`replayed:true`), `IDEMPOTENCY_CONFLICT`,
  `PROBE_FAILED`/`STORAGE_BUSY`, generischer Fehler → Gateway-Dokument
  unverändert durchgereicht.
- AST-Grenze bleibt grün — Adapter importiert nur `AgentGateway`.
- `test_results_identical_to_direct_gateway_calls` um Execute-Fall
  erweitern.
- Kein direkter Storage-Zugriff, keine Mutation außerhalb Gateway→Core.

**Abnahmekriterium:** MCP-Server exponiert genau 3 Tools; Adapter thin;
execute-Audit (Schritt 7) bestanden.

**Risiko:** Niedrig — mechanisch, strikt von Schritt 7 abhängig.

---

## 7. Abhängigkeiten und Risiken

| Schritt | Abhängigkeiten | Hauptrisiko | Abnahmekriterium |
|---|---|---|---|
| 1 Builder + Wrapper | — | Hash-Normalisierungsfallen (§5.2); `_idempotent`-Umbau | Differentialnachweis alle 8 Ops; Suite grün |
| 2 Probe | Schritt 1 (`_idempotent_record`, Builder) | Signatur/`ReplayRecord`-Placement | Read-only; Konflikt typisiert; Seq aus Record |
| 3 Fehler/Response | Schritt 2; OQ-1 (Wrapper), OQ-3 (Vertrag), OQ-4 (Mapping) — **alle entschieden** | Envelope-Null-Regeln; Read-Back-Edge | §3-Matrix testabgedeckt |
| 4 Schema/Key | Schritte 1–3 | Hash-Domänen-Disziplin; Bestands­test-Anpassung | Default-Key bit-genau |
| 5 Gateway | Schritte 1–4; OQ-2/OQ-3/OQ-4/OQ-5/OQ-6 — **alle entschieden** | Probe-2-Vollständigkeit; ein Fehlerbereich | Kontrollfluss 1:1; Counter-Test |
| 6 Race/Retry | Schritt 5 | Timing-Sensitivität | §4.6-Fälle 1–7 testabgedeckt |
| 7 Regression+Audit | Schritte 1–6 | Audit findet verdeckte Lücke | Audit ≥ READY_WITH_MINOR_WARNINGS |
| 8 MCP | Schritt 7 | — | 3 Tools; thin adapter; AST-Test grün |

**Kritischste Punkte:**

- **Core-Request-Identität:** Schritt 1 ist Grundlage; Fehler →
  systematische `IdempotencyConflict`-Fehlalarme oder übersehene Replays.
  Differentialnachweis ist Pflicht-Gate.
- **`executed_at_sequence`:** nur aus dem Idempotenz-Record (OQ-1-Wrapper)
  — niemals aus aktuellem Task-Zustand. Read-Back ist die einzige
  spec-konforme Quelle für den Frisch-Pfad.
- **Atomare Idempotenz:** `_save`-in-Tx garantiert; Wrapper-Änderung
  ändert daran nichts.
- **Transaktionsgrenzen:** Probe in `_read_transaction` (deferred),
  Mutation in `BEGIN IMMEDIATE`; keine Probe innerhalb der
  Schreibtransaktion.
- **Probe-Fehler:** `PROBE_FAILED` ≠ `NO_REPLAY` — eigener Mapping-Pfad.
- **Probe-2-Vollständigkeit:** strukturelle Absicherung = ein
  Fehlerbereich + zentrale Probe-2-Funktion.
- **Parallele Requests:** garantiert = genau eine Mutation +
  Replay-Sicherheit; **kein** Coalescing.

---

## 8. Änderungsumfang (Gesamt)

| Datei | Änderung | Art |
|---|---|---|
| `rsm/core.py` | 8 Builder; `request = {...}` ersetzt; `_save` + `executed_at_sequence`-Wrapper; `_idempotent`→`_idempotent_record`-Umbau; `_parse_idempotency_response` (4 Kategorien); neue `idempotent_replay` | Produktiv |
| `rsm/models.py` | `ReplayRecord` (NamedTuple) — falls dort platziert | Produktiv |
| `rsm/agent.py` | `_CHANGE_REQUEST_FIELDS` + `idempotency_key`; `_validate_change_request` Key-Validierung; `_resolve_idempotency_key`; `execute_change_request` + private Helfer (`_idempotent_probe`, `_probe_after_core_exception`, …); Response-Builder; Fehler-Mapping inkl. `POST_COMMIT_RESULT_UNAVAILABLE`/`COMMIT_OUTCOME_UNKNOWN`/`INTEGRITY_VIOLATION`; Docstrings | Produktiv |
| `rsm/storage.py` | **keine** | — |
| `rsm/mcp_server.py` | neues Tool `rsm_execute_change_request`; Help-Text | Produktiv |
| `rsm/errors.py`, `rsm/canonical.py`, `rsm/transitions.py`, `rsm/approval.py` | **keine** | — |
| `tests/test_core_request_builders.py` | neu (Golden-Satz) | Test |
| `tests/test_idempotent_replay.py` | neu | Test |
| `tests/test_execute_response.py` | neu | Test |
| `tests/test_execute_schema.py` | neu (oder in test_agent.py) | Test |
| `tests/test_execute_gateway.py` | neu | Test |
| `tests/test_execute_race.py` | neu | Test |
| `tests/test_agent.py` | `test_idempotency_key_forbidden_at_top_level` anpassen | Test (verhaltensbedingt) |
| `tests/test_mcp_server.py` | Tool-Inventar + Execute-Tests | Test |
| `docs/rsm-agent-execution-architecture.md` | **unverändert** | — |

**Additive-API-Regel:** alle öffentlichen Core-Signaturen unverändert
(Rückgabewerte bleiben Entity-Dicts); `idempotent_replay` neue Core-
Methode; `ReplayRecord` neuer Typ; Gateway bekommt `execute_change_request`
additiv; MCP-Tools bestehende zwei unverändert.

> **Umsetzungsabweichung (Testdateien, dokumentiert):** Die tatsächlich
> angelegten Testdateien weichen von der Planung ab: Statt
> `test_execute_response.py`/`test_execute_schema.py` wurden die
> Response-/Schema-Tests in `tests/test_execute_gateway.py` gebündelt;
> zusätzlich existieren `tests/test_idempotency_response_wrapper.py` und
> `tests/test_context_isolation.py`. Inhaltlich ist die geplante Abdeckung
> erreicht (siehe §13.3). `tests/test_agent.py` wurde angepasst
> (`test_idempotency_key_forbidden_at_top_level` →
> `test_idempotency_key_accepted_at_top_level`, OQ-7).

---

## 9. Spec-Abgleich und Abnahmekriterien des Plans

| Spec-Anforderung | Plan-Abdeckung |
|---|---|
| Alle 8 Mutationsoperationen | Schritt 1 (Builder + Wrapper), Schritt 2 (Probe-Tests je Op), Schritt 5 (`_CORE_METHOD` 7 Ops; `create_task` separater Pfad) |
| Gemeinsame Core-Request-Identität | Schritt 1 + §5-Differentialnachweis (Pflicht-Gate) |
| Probe 1/Probe 2 vollständig | Schritt 5 Kontrollfluss + Counter-Test; Schritt 6 Race-Fälle; `get_snapshot`-Fehler eingeschlossen (OQ-6) |
| `PROBE_FAILED` fail-safe | Schritt 3 Mapping (OQ-4) + Schritt 5 Integration + Negativtests |
| `IdempotencyConflict` typisiert | Schritt 2/3/5, alle drei Prüfstellen; `result=null` |
| Response-Semantik replay-fest | §3-Vertrag; `result` byte-identisch; `executed_at_sequence` aus Record (OQ-1); Read-Back |
| Post-Commit-Fehlersemantik (Revision 3/4) | §3.2 Fälle 9/10; §4.1.3 Variantenwahl A; §4.1.4 `POST_COMMIT_RESULT_UNAVAILABLE`/`INTEGRITY_VIOLATION`; Schritte 3+5 |
| COMMIT-/Probe-2-Matrix (Revision 4) | §3.2 Fälle 8, 11–13; §4.1.5 Outcome-Matrix + Storage-Garantien; `executed:null` für `COMMIT_OUTCOME_UNKNOWN`; Schritte 3+5+6 |
| Wrapper-Rückwärtskompatibilität (Revision 3) | §4.1.2 vier Kategorien; Schritt 1 Parser-Matrix; Schritt 2 Probe-Tests |
| Race/Retry korrekt | Schritt 6; Coalescing explizit nicht erwartet; Same-Key-Recovery nach `POST_COMMIT_RESULT_UNAVAILABLE` getestet |
| MCP erst nach Audit | Schritt 7 Gate vor Schritt 8 |
| Keine neuen Features | Alle Schritte innerhalb Spec §4–§8, §13 Stufe 3 |
| `executed_at_sequence` aus gespeicherter Ausführung | OQ-1 Wrapper + Read-Back (Variante A) — **entschieden** |

**Offene Fragen:** **keine** — alle zehn OQs sind entschieden
(§4), und die Revision-3/4-Normierungen (Read-Back-Variante A,
Post-Commit-Fehlersemantik, Wrapper-Kategorien, COMMIT-/Probe-2-Matrix
mit `COMMIT_OUTCOME_UNKNOWN`) sind in §4.1.2–4.1.5 verbindlich
festgelegt. Einzige „offene" Punkte sind die dokumentierten
Spec-Einschränkungen (`replayed`-Flag bei Core-internem Replay, §14.2;
Key-Längenlimit, §14.5), die bewusst nicht Teil dieses Vorhabens sind.

**Plan-Vollständigkeit:** Der Plan ist ausführbar. Vor Implementierungsbeginn
sind **keine** weiteren Architektur- oder Persistenzentscheidungen
erforderlich.

---

## 10. Entscheidungsübersicht (priorisiert)

| OQ | Entscheidung | Priorität | Blockiert welchen Schritt? | Erforderlicher Nachweis |
|---|---|---|---|---|
| OQ-1 | Option A: v2-Wrapper in `response_json` + **Read-Back Variante A** + `POST_COMMIT_RESULT_UNAVAILABLE`/`INTEGRITY_VIOLATION` Post-Commit + `COMMIT_OUTCOME_UNKNOWN` + Probe 2 nach jeder Core-Exception + 4 Wrapper-Kategorien (§4.1.1–4.1.5) | **vor Beginn zwingend** | Schritt 1 (`_save`, Parser), 3, 5, 6 | Wrapper-Parser-Matrix, `executed_at_sequence`==Event-Seq, Post-Commit-Tests, COMMIT-/Probe-2-Matrix, Same-Key-Recovery |
| OQ-2 | `idempotent_replay(*, operation, key, request: Mapping) -> ReplayRecord \| None` | vor Schritt 2 zwingend | Schritt 2, 5 | Signatur-Test, `_idempotent`-Hash-Identität |
| OQ-3 | Einzel-Envelope §3, Null-Regeln, Outcome-Matrix | vor Schritt 3 zwingend | Schritt 3, 5 | §3.2-Matrix testabgedeckt |
| OQ-4 | `PROBE_FAILED`-Mapping: Busy→STORAGE_BUSY, StorageError→STORAGE_ERROR, Integrity/unerwartet→INTERNAL_ERROR | vor Schritt 3 zwingend | Schritt 3, 5 | PROBE_FAILED-Tests je Code |
| OQ-5 | `CROSS_TASK_REFERENCE`-Code | während Implementierung entscheidbar | Schritt 5 | Mapping-Test (theoretisch) |
| OQ-6 | `get_snapshot`-Fehler → Probe 2 | vor Schritt 5 zwingend | Schritt 5 | Gate-Storage-Fehler-Test |
| OQ-7 | `submit` akzeptiert+ignoriert Key | vor Schritt 4 zwingend | Schritt 4 | Hash-Stabilitäts-Test |
| OQ-8 | Kein Key-Längenlimit in v1 | optional (dokumentiert) | — | — |
| OQ-9 | `replayed=false` bei Core-Replay (Einschränkung) | dokumentiert, kein Blocker | — | Flag-Test dokumentiert |
| OQ-10 | `create_task`: Builder ja, Probe nicht im Pfad | vor Schritt 1/2 zwingend | Schritt 1, 2 | Builder-Golden für create_task; Probe-Core-Test optional |

**Zwingend vor Beginn:** OQ-1 (Wrapper-Design), OQ-2 (Signatur),
OQ-3 (Vertrag), OQ-4 (Mapping) — alle entschieden.
**Zwingend je Schritt:** OQ-5/OQ-6 vor Schritt 5, OQ-7 vor Schritt 4,
OQ-10 vor Schritt 1/2 — entschieden.
**Optional/offen-lassbar:** OQ-8 (kein Limit), OQ-9 (Einschränkung
akzeptiert) — dokumentiert, keine Blocker.

---

## 11. Abschlusszustand

> **Historisch — durch §13 ersetzt.** Dieser Abschnitt beschreibt den
> Planungs-Abschluss vor Implementierungsbeginn.

- Plan-Datei: `docs/rsm-agent-execution-implementation-plan.md`
  (Revision 4, diese Datei).
- `docs/rsm-agent-execution-architecture.md`: unverändert.
- Alle OQ-1 bis OQ-10 entschieden und in den Schritten verankert.
- Keine Produktionsdateien verändert, keine Tests implementiert,
  kein Commit, kein Push.

---

## 12. Audit-Nachtrag — Paket A Teil 2 (Execute-Gateway)

Unabhängiges Audit der `execute_change_request`-Implementierung:
**PASS_WITH_WARNINGS** — keine funktionalen Vertragsverletzungen;
alle 13 Outcome-Matrix-Fälle geprüft, Regression 986 passed /
568 subtests. Die folgenden Punkte sind dokumentierte
Implementierungsbeobachtungen, **keine** Vertragsänderungen.

### W1 — Fehlerpriorität bei mehreren Gate-Verstößen

Bei gleichzeitig veraltetem `based_on` und fehlerhafter Handoff-
Konsistenz (`_parse_handoff_documents` → `_Reject`) kann
`VALIDATION_ERROR` statt `STALE_CONTEXT` zurückgegeben werden:
der Handoff-Parse-`Reject` propagiert als Exception aus der
Gate-Region, bevor das Verdict `based_on_violation` entscheidet.

Beide Pfade bleiben vor jeder Mutation und durchlaufen Probe 2;
die normative Spezifikation legt die Priorität bei
Mehrfachverstößen nicht fest. **Keine Codeänderung**, solange
keine verbindliche Prioritätsentscheidung getroffen wurde. Das
aktuelle Verhalten ist per Vertragstest
(`test_stale_based_on_and_handoff_error_priority`) festgehalten.

### W2 — `validation`-Block vs. Freshness-Gate

`validation.valid=true` kann gemeinsam mit
`error=STALE_CONTEXT` auftreten: Der `validation`-Block
deskribiert die Core-Check-Matrix (`validate_change` + Handoff);
`based_on`-Freshness ist ein **separates** Execute-Gate und
arbeitet über `STALE_CONTEXT`, nicht über einen FAIL-Check
(`SNAPSHOT_FRESHNESS` ist für STALE/INVALID-Basis `NOT_VERIFIABLE`,
nur `sequence > watermark` erzeugt `FAIL`). Konsumenten dürfen
die beiden Ebenen nicht verwechseln: `valid:true` + `STALE_CONTEXT`
bedeutet „Core-Checks bestanden, Freshness-Gate abgelehnt".

### W3 — `validation_id` Execute vs. Submit

Die Execute-`validation_id` kann sich von der
Submit-`validation_id` für denselben Request unterscheiden,
obwohl derselbe Domain-String
(`rsm.phase8.validation_id.v1`) verwendet wird: Das Hash-Payload
enthält `contract_versions`, und Execute nutzt
`_EXECUTION_CONTRACT_VERSIONS` (`change_request`/`execution`/
`error_codes`), Submit `_VALIDATION_CONTRACT_VERSIONS`
(`context_document`/`change_request`/`validation`/`error_codes`).
Bewusst keine Vereinheitlichung — die IDs gehören zu
unterschiedlichen Contract-Oberflächen.

---

## 13. Umsetzungs- und Verifikationsstatus (Ist-Stand)

Dieser Abschnitt dokumentiert den **tatsächlich implementierten** Stand.
Er ist maßgeblich; die Abschnitte 1–12 bleiben als Planungs- und
Entscheidungsnachweis erhalten. Code-Stand: `99c06c3` (master).

### 13.1 Paket- und Commit-Übersicht

| Paket | Commits | Inhalt | Audit | Regression (Zeitpunkt) |
|---|---|---|---|---|
| A Teil 1 (Schritte 1–4) | `e3993b0` Builder, `998b587` Probe (zusätzlich: öffentliche Exporte in `rsm/__init__.py`), `f83cee4` Wrapper, `521f796` Schema-Key | Core-Builder, `idempotent_replay`, v2-Wrapper, `idempotency_key`-Feld | kein separater Audit-Nachweis dokumentiert; Implementierung und Regression im späteren Paket-A-Gesamtkontext berücksichtigt | in Folgeregression enthalten |
| A Teil 2 (Schritt 5–7) | `7b6a64c` | `AgentGateway.execute_change_request` inkl. Idempotenzklammer, Envelope, Post-Commit-Pfade | **PASS_WITH_WARNINGS** (unabhängiges Audit; 986 passed / 568 subtests zum Audit-Zeitpunkt) | 986/568 |
| B (Schritt 6) | `31f7bf3` | Race-, Retry-, Robustheitstests (`tests/test_execute_race.py`, 12 Tests) | unabhängig geprüft (Race/Retry) | in Folgeregression enthalten |
| C (Schritt 8) | `99c06c3` | MCP-Tool `rsm_execute_change_request` + Tests inkl. stdio-Integration | **PASS** (Finalaudit) | **940 passed / 541 subtests** |

### 13.2 Schritt-für-Schritt-Status

| Schritt | Inhalt | Status |
|---|---|---|
| 1 | Gemeinsame Core-Request-Builder | **implementiert** (`e3993b0`); Golden-Tests `test_core_request_builders.py` |
| 2 | Read-only `idempotent_replay` + `ReplayRecord` | **implementiert** (`998b587`); `test_idempotent_replay.py` |
| 3 | Fehler-/Response-Semantik inkl. Wrapper-Parser, `POST_COMMIT_RESULT_UNAVAILABLE`, `COMMIT_OUTCOME_UNKNOWN` | **implementiert** (`f83cee4`, `7b6a64c`); `test_idempotency_response_wrapper.py`, `test_execute_gateway.py` |
| 4 | Request-Schema + Idempotency-Key | **implementiert** (`521f796`); `test_agent.py::test_idempotency_key_accepted_at_top_level` |
| 5 | Execute-Gateway (Probe 1/2, Gates, Core-Aufruf, Post-Commit) | **implementiert** (`7b6a64c`); `test_execute_gateway.py` (43 Tests) |
| 6 | Race-/Retry-/Robustheitstests | **implementiert** (`31f7bf3`); `test_execute_race.py` (12 Tests) |
| 7 | Regression + Audit | **durchgeführt** — Audit PASS_WITH_WARNINGS, Befunde W1–W3 dokumentiert (§12) |
| 8 | MCP-Erweiterung | **implementiert** (`99c06c3`); `test_mcp_server.py` (21 Tests, inkl. stdio-Vollpfad); Finalaudit PASS |

### 13.3 Tatsächliche Testlandschaft (Abweichung zu §8)

- `tests/test_core_request_builders.py` — Golden-Charakterisierung.
- `tests/test_idempotent_replay.py` — Probe-Semantik.
- `tests/test_idempotency_response_wrapper.py` — Wrapper/Parser.
- `tests/test_execute_gateway.py` — 43 Tests (Envelope, Outcome-Matrix,
  Probe-Pfade, Post-Commit). **Enthält** die geplanten
  Response-/Schema-Tests (geplante Dateien `test_execute_response.py`/
  `test_execute_schema.py` wurden nicht separat angelegt).
- `tests/test_execute_race.py` — 12 Tests (Package B).
- `tests/test_mcp_server.py` — 21 Tests (Package C, inkl.
  `MCPStdioIntegrationTests` mit echtem `ClientSession`/`stdio_client`
  und unabhängiger SQLite-Kontrolle).
- `tests/test_context_isolation.py` — ergänzende Isolationstests.
- `tests/test_agent.py` — `idempotency_key`-Vertrag angepasst (OQ-7).

### 13.4 Audit- und Verifikationsnachweise

- **Paket A Teil 2:** unabhängiges Audit → `PASS_WITH_WARNINGS`
  (986 passed / 568 subtests). Befunde W1–W3 in §12 — dokumentierte
  Implementierungsbeobachtungen, keine Vertragsverletzungen.
- **Paket B:** Race-/Retry-Verhalten unabhängig geprüft.
- **Paket C:** Finalaudit → `PASS` (940/541); P3-Hinweise dokumentiert
  in `docs/rsm-mcp-execute-integration.md` §10.
- **Konsolidierung (dieses Dokument):** Code-Stand `99c06c3`,
  `pytest tests/` → 940 passed / 541 subtests.

### 13.5 Dokumentierte Einschränkungen (verbleibend)

- **Concurrent Request Coalescing ist keine Garantie** — nur
  Retry-Sicherheit + atomare Core-Idempotenz (Spec §4.6.1).
- **Legacy-Idempotenz-Records** ohne v2-Wrapper liefern
  `executed_at_sequence=null` (Parser-Kategorie `LEGACY_RESPONSE`).
- **W1:** Priorität `VALIDATION_ERROR` vs. `STALE_CONTEXT` bei
  Mehrfachverstößen ist implementierungsbedingt und per Test fixiert.
- **W2:** `validation.valid=true` + `error=STALE_CONTEXT` möglich
  (Core-Checks vs. Freshness-Gate sind getrennte Ebenen).
- **W3:** Execute- vs. Submit-`validation_id` können abweichen
  (unterschiedliche `contract_versions`-Payloads).
- **Kein vollständiger E2E-Crash-Test** für Prozess-/Client-Abbruch
  während eines laufenden Commits; Atomarität + Replay decken die
  Persistenzseite ab.
- **P3 (MCP):** stdio-Test prüft Idempotenz-Records nur für den
  erwarteten Key; Fachfehler über stdio nicht explizit getestet;
  `structuredContent=None` für dict-Tools (FastMCP-Standard);
  Closure-Test nutzt private FastMCP-API.

### 13.6 Weiterhin offen (nicht Teil der Pakete A–C)

- Stufe-1/2/4-Tools der Architecture-Matrix §11 (`rsm_create_task`,
  `rsm_list_tasks`, `rsm_get_snapshot`, `rsm_propose_transition`,
  `rsm_query_events`, `rsm_analyze`, `rsm_verify_replay`,
  `rsm_simulate`, `rsm_evaluate_policy`).
- Approval-Gate für finale Transitionen (v1.1), `actor`-Provenienz,
  `list_tasks`-Signatur, Policy-Input-Modell.
