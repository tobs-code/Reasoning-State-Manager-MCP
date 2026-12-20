# RSM Phase 10 — Implementationsspezifikation: `rsm_verify_replay`

**Status:** Spezifikation, keine Implementierung.
**Baseline:** Commit `b2fabd4` (Phase-10-Design-Dokument committed).
**Scope:** Ausschließlich spezifizieren, wie die existierende Core-Fähigkeit
`verify_replay()` als erstes read-only MCP-Tool exponiert wird. Keine
Produktionscode-Änderungen in dieser Aufgabe.

---

## 1. Ziel

`rsm_verify_replay` ist das erste der drei im Phase-10-Design
(`docs/rsm-phase-10-draft.md`) empfohlenen read-only Tools. Es exponiert
ausschließlich die bereits existierende, getestete Core-Methode
`ReasoningStateManager.verify_replay()` — ohne Core-Änderung, ohne neue
Persistenz, ohne neue Autorität.

Die Spezifikation ist an der **tatsächlichen Implementierung**
ausgerichtet, nicht an einem gewünschten Verhalten.

---

## 2. Verifiziertes Implementierungsverhalten

Alle Aussagen gegen Commit `b2fabd4` geprüft.

### 2.1 Core-Einstiegspunkt

`rsm/core.py:1018-1020`:

```python
def verify_replay(self, task_id: str) -> ReplayResult:
    with self.store._read_transaction() as conn:
        return self._verify_replay(conn, task_id)
```

- Signatur: ein positionaler Parameter `task_id: str`. **Keine**
  Core-seitige Validierung von `task_id` (kein Typ-/Leer-Check) —
  Validierung ist Aufgabe des Gateway.
- Rückgabe: `ReplayResult(task_id, event_count, consistent)`
  (`rsm/models.py:199-203`, frozen Dataclass).

### 2.2 Read-Transaktion und Snapshot-Konsistenz

`SQLiteStore._read_transaction()` (`rsm/storage.py:293-309`):

- Führt `BEGIN` (deferred) → `yield` → `COMMIT` aus; bei Fehler
  `ROLLBACK`.
- Der gesamte Verifikationslauf — Projektion lesen **und** vollständiges
  Event Log lesen — erfolgt auf **einer einzigen Connection in einer
  einzigen Transaktion**. SQLite garantiert innerhalb einer Transaktion
  einen konsistenten Snapshot (WAL-Modus, `storage.py:250`).
- Ein paralleler Writer kann während der Verifikation committen; seine
  Events sind für diese Transaktion **unsichtbar**. Der Leser wird nicht
  blockiert (WAL), das Ergebnis ist an den Snapshot des Transaktions-
  Beginns gebunden.
- Beweis auf Core-Ebene: `tests/test_rsm.py:401-420`
  (`test_replay_uses_one_consistent_read_snapshot`) injiziert eine
  Mutation nach dem Task-Read und zeigt, dass `verify_replay` das
  ursprüngliche Snapshot sieht.

### 2.3 Was `_verify_replay` tatsächlich prüft

`rsm/core.py:1083-1103`:

1. `actual = self._snapshot(conn, task_id)` — liest Task + komplette
   gespeicherte Projektion (Items, Evidence, Item-Evidence, Relationships)
   **innerhalb derselben Transaktion**. Fehlt der Task → `TaskNotFound`
   (`core.py:1542-1547`).
2. `rows = SELECT * FROM events WHERE task_id = ? ORDER BY event_seq` —
   **vollständiges** Event Log des Tasks, aufsteigend.
3. `_replay_prefix(rows, task_id, len(rows), …)` (`core.py:1105-1183`)
   rekonstruiert den Zustand deterministisch aus allen Events.
4. Abschlussprüfungen (`core.py:1089-1102`):
   - erstes Event ist `event_seq == 1` und `event_type == "TASK_CREATED"`;
   - genau ein `TASK_CREATED` im gesamten Log;
   - `_json`-Gleichheit (kanonischer JSON-Vergleich) zwischen gespeicherter
     Projektion und Rekonstruktion für **alle fünf** Entitätsmengen:
     `task`, `items`, `evidence`, `item_evidence`, `relationships`.
5. Erfolg: `ReplayResult(task_id, len(rows), True)`.

### 2.4 Was `_replay_prefix` pro Event prüft

`rsm/core.py:1105-1183` plus `_validate_event_contract`
(`core.py:1185-1244+`):

- **Sequenzkontiguität:** `len(rows) == target` und `event_seq ==
  enumerate`-Position (lückenlos, keine Duplikate,
  `core.py:1109-1113`).
- **Payload-Integrität:** JSON-Objekt, `schema_version == 1`, bekannter
  `event_type` aus `_EVENT_CONTRACTS`, vollständige Entity-/Task-/Event-
  Metadaten-Felder, typen- und domainvalidierte Feldwerte
  (`core.py:1186-1244`).
- **Task-Einbettung:** Jedes Event-Payload trägt die Task-Projektion
  **nach** diesem Event; `_validate_event_contract` erzwingt
  `task.last_event_seq == event_seq` (`core.py:1226`) und
  `task.task_id == task_id` (`core.py:1229-1230`). Damit ist die
  Watermark-Kette über den gesamten Log verkettet.
- **Aggregate-Existenz:** Entity-`task_id` muss dem Event-Task
  entsprechen (keine Cross-Task-Payloads,
  `core.py:1228-1232`).
- **ITEM_CREATED:** keine Doppel-Erstellung (`core.py:1129-1130`).
- **ITEM_TRANSITIONED:** passender Vorzustand — `previous_status`,
  `previous_version`, `new_version == previous + 1` und Payload-Item-
  Version konsistent (`core.py:1131-1137`).
- **EVIDENCE_CREATED:** keine Doppel-Erstellung (`core.py:1143-1144`).
- **ITEM_EVIDENCE_LINKED:** referenziertes Item und Evidence existieren
  bereits im Rekonstruktionsstand; kein doppelter Link
  (`core.py:1148-1155`).
- **RELATIONSHIP_CREATED:** keine Doppel-Erstellung; Lifecycle-Regeln
  via `_apply_relationship_created/changed/revoked`
  (`core.py:1156-1175`).
- **RELATIONSHIP_CHANGED / RELATIONSHIP_REVOKED:** Vorgänger-Relationship
  muss existieren, `previous_status`/`previous_version` müssen dem
  Rekonstruktionsstand entsprechen.

### 2.5 Fehler- und Ergebnisrepräsentation

- **Es gibt keinen `consistent=false`-Erfolgspfad.** `consistent` ist im
  Code hard-coded `True` (`core.py:1103`). Jede erkannte Inkonsistenz —
  fehlende/gap-hafte/duplizierte Events, manipulierte Payloads,
  abweichende Projektion — wirft `IntegrityViolation` mit einer
 specific_message (z. B. `"item projection differs from replay"`,
  `"event sequence is not contiguous"`).
- `ReplayResult.consistent` ist als Feld vorhanden, wird aber bei Erfolg
  ausschließlich `True`. Das Response-Design darf das nicht als
  Zweig-Ergebnis darstellen.
- `event_count = len(rows)` = Anzahl Events im Log zum Snapshot-Zeitpunkt.

### 2.6 Nebenwirkungen

- **Keine.** Der gesamte Pfad besteht aus `SELECT`-Statements innerhalb
  einer Read-Transaktion. Keine `INSERT`/`UPDATE`/`DELETE`, keine Events,
  keine Idempotency-Records, keine Transaktionsschreibvorgänge.
- Read-only-Nachweis existiert als Testmuster:
  `tests/test_idempotent_replay.py:285` (`test_probe_is_read_only`)
  vergleicht vollständigen DB-State vor/nach.
- `verify_replay` wird im Testbestand bereits produktiv als
  Zustandsprobe genutzt (`tests/test_agent.py:1325,1393,2652`;
  `tests/test_mcp_server.py:358`).

### 2.7 Determinismus und Nebenläufigkeit

- Deterministisch: gleiche DB + gleicher Snapshot ⇒ identisches Ergebnis.
  Keine Zeit-, Zufalls- oder Aufrufreihenfolge-Abhängigkeit.
- Gleichzeitige Writes: unsichtbar für den laufenden Read-Snapshot
  (WAL). Ein nach `BEGIN` committeter Event kann das Ergebnis **nicht**
  verändern — und wird vom Response auch nicht behauptet (siehe §5).

### 2.8 Beantwortung der Inspektionsfragen (§6 der Aufgabe)

| # | Frage | Befund |
|---|---|---|
| 1 | Signatur | `verify_replay(task_id: str) -> ReplayResult` — positional, kein `*`-Keyword-Zwang (`core.py:1018`) |
| 2 | Task-Scoping | Ausschließlich `WHERE task_id = ?` auf Events; Task muss existieren (`_task` → `TaskNotFound`) |
| 3 | Read-Transaktion | Ja — `_read_transaction`, `BEGIN`/`COMMIT`, `storage.py:293-309` |
| 4 | Vollständiges Log | Ja — alle Events des Tasks, `ORDER BY event_seq`, kein Limit/Cursor |
| 5 | Geprüfte Bedingungen | §2.3/§2.4 — Kontiguität, Event-Contract, Aggregate-Lifecycle, finale Projektion-Gleichheit über 5 Mengen |
| 6 | Integrity-Fehler | `IntegrityViolation` (alle Fälle), `TaskNotFound` (fehlender Task), `StorageBusy`/`StorageError` (Transaktion) |
| 7 | Normaler `false`-Result | **Nein** — nur `consistent=True` oder Exception |
| 8 | Side Effects | Keine (nur SELECTs) |
| 9 | Determinismus | Ja, pro Snapshot |
| 10 | Concurrent Writes | Snapshot-Isolation; spätere Commits unsichtbar und nicht Teil des Ergebnisses |

---

## 3. Vorgeschlagener MCP-Vertrag

Konventionen des Bestands werden übernommen: ein `request: str`-Parameter,
striktes JSON (`_parse_input`: keine Duplicate-Keys, kein NaN/Infinity,
Tiefenlimit, kanonische Größe ≤ `max_request_bytes` = 1 MiB,
`agent.py:1163-1205`), `schema_version`, strukturierte Dokumente,
`_error_document`-Envelope (`agent.py:2032-2046`).

**Korrektur zum Design-Entwurf:** Das Design-Dokument zeigte in §4.2 ein
`"ok": true`-Feld im Erfolgs-Response. Der tatsächliche Konvention
entsprechend haben **Erfolgsdokumente kein `ok`-Feld** — nur
Fehlerdokumente tragen `"ok": false` (Kontext-Dokumente,
`agent.py:475-505`; `_error_document`, `agent.py:2035-2043`). Die Spec
 folgt der realen Konvention.

### 3.1 Request

`VerifyReplayRequest`, `schema_version: 1` — kleinstmöglich, keine
Filter/Optionen (kein Bedarf in der Implementierung):

| Feld | Required | Typ | Prüfung |
|---|---|---|---|
| `schema_version` | ja | int | `== 1`, sonst `UNSUPPORTED_SCHEMA_VERSION` |
| `task_id` | ja | str | non-empty nach `strip()` (`_require_id`-Konvention) |

Unbekannte Felder → `VALIDATION_ERROR` (`_check_fields`-Konvention,
analog `_CONTEXT_REQUEST_FIELDS`, `agent.py:242`).

### 3.2 Erfolgs-Response

```json
{
  "schema_version": 1,
  "kind": "REPLAY_VERIFICATION",
  "task_id": "<uuid>",
  "consistent": true,
  "event_count": 15,
  "evaluated_at_sequence": 15,
  "contract_versions": {"replay_verification": 1},
  "scope": "events_1_to_evaluated_at_sequence",
  "limitations": [
    "Consistency between the event log and the reconstructed projection under the implemented checks only; no guarantee of truth, decision correctness or authorization",
    "Covers only the task snapshot at read time; events committed after the read transaction began are not included"
  ]
}
```

Begründung der Felder:

- `kind: "REPLAY_VERIFICATION"` — Dokumenttyp-Diskriminator in
  Kontext-Dokument-Konvention (`kind` ist das bestehende Muster,
  `agent.py:477,521`).
- `consistent: true` — literale Wiedergabe von
  `ReplayResult.consistent`. `false` kommt als Erfolgswert **nie** vor
  (Inkonsistenz ist ein `INTEGRITY_VIOLATION`-Fehlerdokument); das
  Dokument muss das verdeutlichen (siehe `limitations` und
  Vertragstext).
- `event_count` — `ReplayResult.event_count` = `len(rows)`.
- `evaluated_at_sequence` — der Task-Watermark, den die Verifikation
  abdeckt. **Begründung der Gleichheit:** Bei Erfolg gilt
  `event_count == task.last_event_seq` zwingend — die Ereignis-Contracts
  erzwingen `payload.task.last_event_seq == event_seq` pro Event
  (`core.py:1226`), die Rekonstruktion übernimmt die letzte Task-
  Projektion, und der finale JSON-Vergleich gegen die gespeicherte
  Projektion erzwingt `actual.task.last_event_seq ==
  rebuilt.task.last_event_seq == event_count`. Ein abweichender
  Watermark ist damit selbst eine `IntegrityViolation`.
- `scope` — dokumentiert explizit, dass nur das Intervall
  `1..evaluated_at_sequence` verifiziert wurde.
- `limitations` — Pflicht-Hinweis, dass „verifiziert" nur die
  implementierten Checks bedeutet (vgl. AGENTS.md §5.3: Replay
  rekonstruieren und vergleichen, keine Reparatur, keine
  Wahrheitsentscheidung).
- **Bewusst nicht enthalten:** keine Event-Inhalte, keine
  Projektion-Dumps, keine Check-Details bei Erfolg (Resultat ist
  binär: konsistent oder Fehler). `event_count` ist die einzige
  Kardinalitätsangabe — sie ist unkritisch (nur eine Zahl).

### 3.3 Fehler-Responses

Alle Fehler folgen `_error_document`
(`{"schema_version":1,"ok":false,"error":{code,contract_versions,message[,details]}}`):

| Szenario | Code | Quelle |
|---|---|---|
| Task existiert nicht | `TASK_NOT_FOUND` | `_map_storage_error` → `TaskNotFound` (`agent.py:2159-2160`) |
| Inkonsistenz erkannt (jeder Fall aus §2.4) | `INTEGRITY_VIOLATION` | `_map_storage_error` → `IntegrityViolation` (`agent.py:2163-2164`); `message` = Core-Message (z. B. `"item projection differs from replay"`) |
| Ungültiger Request (Schema, Typen, unbekannte Felder, leerer task_id) | `VALIDATION_ERROR` | Gateway-Validierung / `_parse_input` |
| `schema_version != 1` | `UNSUPPORTED_SCHEMA_VERSION` | Gateway-Validierung |
| Request > 1 MiB oder nicht-kanonisch | `REQUEST_TOO_LARGE` | `_parse_input` |
| SQLite besetzt | `STORAGE_BUSY` | `_map_storage_error` (`agent.py:2165-2166`) |
| Sonstiger Storage-Fehler | `STORAGE_ERROR` | `_map_storage_error` (`agent.py:2167-2168`) |
| Unerwartet | `INTERNAL_ERROR` mit `details.internal=true` | Outer-Catch-All (`agent.py:380-383`) |

**Wichtig:** `INTEGRITY_VIOLATION` ist ein *Ergebnis* der Verifikation,
kein Transport- oder Programmierfehler — das `error.message` darf die
Core-Diagnose (z. B. `"event sequence is not contiguous"`) tragen, da
sie keine sensiblen Daten enthüllt (nur Strukturfehler-Kategorien).

---

## 4. Snapshot- und Watermark-Semantik (verpflichtender Abschnitt)

Drei Ebenen sind zu unterscheiden:

| Ebene | Was | Wie zustande gekommen |
|---|---|---|
| **DB-Read-Snapshot** | Konsistenter Sicht auf alle Tabellen zum Transaktionsbeginn | `BEGIN` in `_read_transaction` (`storage.py:296`); erste `SELECT` fixiert den SQLite-Snapshot (WAL) |
| **Task-Event-Log-Watermark** | `task.last_event_seq` = Anzahl Events des Tasks | Innerhalb des Snapshots: `SELECT … ORDER BY event_seq`; `event_count = len(rows)` |
| **Verglichene Projektion** | `actual` (gespeicherte Tabellen) vs. `rebuilt` (aus Events) | Beide Lesarten im **selben** Snapshot und derselben Transaktion |
| **Replay-Ergebnis** | `ReplayResult(task_id, event_count, consistent)` | Ableitung aus dem Vergleich oben |

**Garantien (belegt):**

- Die gesamte Verifikation läuft in **einer** Transaktion → Projektion
  und Event Log stammen aus demselben konsistenten Snapshot.
  Belegt durch `test_replay_uses_one_consistent_read_snapshot`
  (`tests/test_rsm.py:401-420`).
- Bei Erfolg deckt die Verifikation lückenlos die Events `1..event_count`
  ab; `event_count` ist zugleich der Task-Watermark dieses Snapshots
  (§3.2-Begründung). Die Response behauptet **nur** diesen Bereich.
- Events, die nach dem Snapshot-Beginn committet wurden, sind unsichtbar
  und werden nicht behauptet. `evaluated_at_sequence` ist genau die
  Obergrenze des abgedeckten Bereichs.

**Limitierungen (zu dokumentieren, nicht kaschieren):**

- Kein globaler DB-Watermark: die Verifikation ist Task-scoped; andere
  Tasks sind irrelevant.
- Kein Cross-Call-Vergleich: zwei aufeinanderfolgende Calls können
  unterschiedliche Watermarks zeigen, wenn zwischen ihnen ein Commit
  erfolgte — das ist korrekt und kein Fehler.
- Kein Live-Bezug zur Antwortzeit des Clients: zwischen Response-Versand
  und Client-Verarbeitung kann der Task weiterwachsen.

**Keine Code-Änderung notwendig:** Die existierende Implementierung
liefert bereits die benötigte Single-Snapshot-Garantie. Ein separates
Watermark-Feld im `ReplayResult` ist **nicht** erforderlich, weil
`event_count` unter dem Erfolgspfad dem Watermark entspricht (§3.2).

---

## 5. Sicherheit und Autoritätsgrenzen

- **Strikt read-only:** nur SELECTs in `_read_transaction`. Keine
  Mutation an Tasks, Items, Evidence, Relationships, Events oder
  Idempotency-Records. Test-Nachweis erforderlich (§7).
- **Keine Autorität:** Die Response ist ein Diagnose-Befund, kein
  Approval, keine Transition-Freigabe, kein Execute-Vorbedingungsnachweis.
  `rsm_execute_change_request` prüft unabhängig von jeder
  Replay-Verifikation frisch gegen den Live-State.
- **Kein Wahrheitsnachweis:** `consistent: true` belegt nur, dass
  Event-Log und Projektion unter den implementierten Checks
  übereinstimmen. Es belegt **nicht**:
  - die inhaltliche Wahrheit von Items/Evidence,
  - die Korrektheit ursprünglicher Entscheidungen,
  - die externe Gültigkeit von Evidence-Referenzen,
  - Authentizität gegen böswillige, *konsistent* manipulierte DB-Inhalte
    (ein Angreifer mit direktem DB-Zugriff kann Events+Projektion
    konsistent fälschen; der Check erkennt nur *interne*
    Inkonsistenz).
- **MCP bleibt Transport:** `mcp_server.py` delegiert unverändert an
  genau eine Gateway-Methode; keine Fachlogik im Adapter.
- **Fehler-Offenlegung:** `INTEGRITY_VIOLATION`-Messages sind
  strukturelle Diagnosen ohne Payload-Inhalte — konsistent mit der
  bestehenden `_map_storage_error`-Konvention.

---

## 6. Test-Spezifikation

Unterschieden: **(A)** mit aktueller Architektur direkt testbar,
**(B)** erfordert kontrollierte Korruptions-Fixtures (Muster existiert:
`DROP TRIGGER events_no_update/no_delete` + direktes `UPDATE`/`DELETE`,
`tests/test_phase3.py:113-181`, `tests/test_phase4.py:139-315`).

### 6.1 Gateway-Ebene (`tests/test_agent.py`-Konvention)

| Test | Typ | Erwartung |
|---|---|---|
| Valider Task mit Events | A | `consistent:true`, `event_count` = tatsächliche Events, `evaluated_at_sequence` = `last_event_seq`, `kind=="REPLAY_VERIFICATION"` |
| Task mit nur TASK_CREATED (leerster Task) | A | `event_count==1`, `consistent:true` |
| Fehlender Task | A | `TASK_NOT_FOUND`, `ok:false` |
| `task_id` leer / non-str / fehlend | A | `VALIDATION_ERROR` |
| `schema_version` ≠ 1 | A | `UNSUPPORTED_SCHEMA_VERSION` |
| Unbekanntes Feld, Duplicate-Keys, NaN | A | `VALIDATION_ERROR` |
| Request > `max_request_bytes` | A | `REQUEST_TOO_LARGE` |
| Projektion manipuliert (`UPDATE items SET content=…`) | B (Muster `test_rsm.py:159-163`) | `INTEGRITY_VIOLATION` mit passender Message |
| Event-Payload manipuliert (`DROP TRIGGER` + `UPDATE payload_json`) | B (Muster `test_phase4.py:303-315`) | `INTEGRITY_VIOLATION` |
| Event-Sequenz manipuliert (`UPDATE event_seq`) | B | `INTEGRITY_VIOLATION` (`"event sequence is not contiguous"`) |
| Read-only-Nachweis: vollständiger DB-State (alle Tabellen) vor/nach identisch | A | State-Vergleich byte-/zeilenidentisch; keine Idempotency-Records |
| Determinismus: zweifach gleicher Request ⇒ identische Response | A | Dict-Gleichheit |
| Watermark-Bindung: nach Mutation Call ⇒ `evaluated_at_sequence` erhöht; `event_count` = `len(events)` | A | Werte konsistent zum Live-`get_events` |

### 6.2 MCP-Ebene (`tests/test_mcp_server.py`-Konvention)

| Test | Typ | Erwartung |
|---|---|---|
| Tool-Inventar: genau 5 Tools, `rsm_verify_replay` registriert | A | `list_tools` enthält neuen Namen; bestehende 4 unverändert |
| stdio-Dispatch: Tool über `ClientSession` aufrufen, valider Task | A | Erfolg-Response wie §3.2 |
| stdio-Dispatch: fehlender Task | A | Fehler-Envelope `TASK_NOT_FOUND` |
| Response-Parität: Gateway-Direktaufruf vs. MCP-Tool ⇒ identisch | A | Dict-Gleichheit (Muster bestehender Parity-Tests) |
| Resource-Inhalt: Contract-Doc enthält neue Tool-Sektion; `test_request_contract_resource_is_static_and_read_only` bleibt gültig | A | File-basiert, automatisch |
| Read-only über MCP: State vor/nach Tool-Call unverändert | A | Wie 6.1 |

### 6.3 Nicht erforderlich / bewusst weggelassen

- Kein Test für `consistent:false` — der Pfad existiert nicht.
- Kein Last-/Performance-Test — lineare Replay-Kosten sind
  dokumentiert, kein SLA.
- Kein Multi-Client-Konsistenztest — Single-Node SQLite, outside scope.

---

## 7. Implementierungsplan

Minimal-invasiv, ausschließlich additive Änderungen; **keine** Core- und
**keine** Gateway-Verhaltensänderung bestehender Pfade.

### 7.1 Geänderte Dateien (erwartet)

| Datei | Änderung | Umfang |
|---|---|---|
| `rsm/agent.py` | `AgentGateway.verify_replay(request)` (public, try/except → `_error_document` wie `get_context`, `agent.py:369-383`) + `_verify_replay(request)` (private: `_parse_input` → `_validate_verify_replay_request` → `manager.verify_replay` in try/except → `_map_storage_error` → Response-Montage) + `_validate_verify_replay_request` + `_VERIFY_REPLAY_REQUEST_FIELDS` + Response-Builder | ~80-120 Zeilen, Konventionen kopieren |
| `rsm/mcp_server.py` | `@server.tool() def rsm_verify_replay(request: str)` → `gateway.verify_replay(request)`; Docstring; Modul-Docstring „vier Tools" → „fünf Tools"; `main()`-Argparse-Beschreibung | ~40 Zeilen |
| `docs/rsm-mcp-request-contract.md` | Neue Tool-Sektion (Request/Response/Beispiele), Fehlertabelle um Reachability-Hinweis ergänzen, Tool-Inventar-Abschnitt aktualisieren | ~80-120 Zeilen |
| `tests/test_agent.py` | Gateway-Tests aus §6.1 | ~150 Zeilen |
| `tests/test_mcp_server.py` | MCP-Tests aus §6.2 | ~80 Zeilen |

### 7.2 Nicht geändert

- `rsm/core.py` — `verify_replay` wird unverändert aufgerufen.
- `rsm/storage.py`, `rsm/models.py`, `rsm/traversal.py` — keine neuen
  Typen nötig (`ReplayResult` reicht; Response wird aus
  `event_count`/`task_id`/`consistent` gebaut).
- Bestehende vier Tools, Resource-URI `rsm://docs/request-contract/v1`
  und MIME-Type — unverändert (nur Dokumentinhalt erweitert).
- Kein `list_tasks`, kein `analyze_item_graph` — spätere Phasen.

### 7.3 Reihenfolge

1. Gateway-Methode + Validierung (agent.py).
2. MCP-Tool-Registrierung (mcp_server.py).
3. Gateway-Tests (test_agent.py) — inkl. Korruptions-Fixtures.
4. MCP-Tests (test_mcp_server.py).
5. Contract-Doc (rsm-mcp-request-contract.md) — Tools-Inventar,
   Schema, Beispiele, Fehlersemantik, Read-only-Garantie,
   Snapshot-/Watermark-Hinweise, „verifiziert ≠ wahr"-Limitierung.
6. Volle Regression `pytest tests/`.

### 7.4 Wiederverwendung bestehender Muster (kein zweites Framework)

- `_parse_input`, `_check_fields`, `_require_int`, `_require_str`/
  `_require_id`, `_loads_strict`, `_scan_finite`, `_check_nesting_depth`
  — alle vorhanden undRequest-agnostisch.
- `_error_document` — direkt wiederverwendbar (Read-Tool-Kontext,
  nicht Execute-Envelope).
- `_map_storage_error` — deckt `TaskNotFound`/`ValidationError`/
  `IntegrityViolation`/`StorageBusy`/`StorageError` bereits ab
  (`agent.py:2157-2171`); `RSMError`-Rest → `INTERNAL_ERROR`.
- `ContextLimits.max_request_bytes` — gilt automatisch.
- Kein Idempotenz-Pfad, kein `based_on`-Freshness, keine Check-Matrix —
  read-only Tools haben keine Submit-Semantik.

### 7.5 Rückwärtskompatibilität

- Reine Tool-Addition: kein bestehender Request/Response geändert.
- Resource-URI und MIME stabil; Inhalt ist versionierter Text — neue
  Sektion, keine Änderung bestehender Abschnitte.
- `contract_versions`-Block der neuen Response: neues Element
  `replay_verification: 1`; bestehende Contracts unberührt.

---

## 8. Offene Fragen

Entschieden in dieser Spec (keine offenen Punkte):

- **Response-Diskriminator:** `kind: "REPLAY_VERIFICATION"` — Kontext-
  Dokument-Konvention (`kind`-Feld, `agent.py:477,521`). §3.2 entsprechend.
- **`consistent`-Feld:** explizit `true` tragen — literale Wiedergabe von
  `ReplayResult.consistent`, zukunftsoffen falls Core je einen
  `false`-Pfad ergänzt.
- **Gateway-Methodenname:** `verify_replay` — 1:1-Spiegelung des
  Core-Namens; die Request→Core-Abbildung ist trivial (`task_id`).

Verbleibende Konventionsfrage (nicht blockierend):

1. **`limitations`-Sprache:** Die öffentlichen MCP-Tool-Docstrings und
   der Contract sind englisch; vereinzelte Core-interne Texte sind
   deutsch. Vorschlag: `limitations`-Strings **englisch** (sie sind
   Teil der öffentlichen Response), Code-Kommentare deutsch.
   *Inkonsistenz-Frage gilt global für alle künftigen Read-Tools.*

Keine blockierenden Fragen — die Spec ist implementierbar.

---

## 9. Quellenlage

Verifiziert gegen `b2fabd4`:

- `rsm/core.py` — `verify_replay` (1018-1020), `_verify_replay`
  (1083-1103), `_replay_prefix` (1105-1183), `_validate_event_contract`
  (1185-1244+), `_task` (1542-1547), Task-Payload-/Watermark-Update
  (1526-1530), `analyze_conflicts` (1022-1035).
- `rsm/storage.py` — `_read_transaction` (293-309), WAL (250), Schema
  (19-221), Event-Immutabilitäts-Trigger (216-220).
- `rsm/models.py` — `ReplayResult` (199-203), `DependencyResult`/
  `ImpactResult` (176-188), `AnalysisResult` (191-196).
- `rsm/agent.py` — `get_context`-Konvention (369-383, 437-460),
  `_parse_input` (1163-1205), `_validate_context_request`
  (1211-1282), `_error_document` (2032-2046), `_map_storage_error`
  (2157-2171), `_map_execute_core_exception` (2130-2154),
  `_CORE_EXCEPTION_MAP` (169-179), `ContextLimits` (92-101),
  Kontext-Dokument-Builder (475-505), Handoff-Fingerprint-Recompute
  (1899-1909).
- `rsm/mcp_server.py` — `build_server` (36-240), Tool-Registrierung
  (80-238), Resource (66-78), `main` (243-273).
- `rsm/canonical.py` — `canonical_json`/`request_hash` (16-23).
- `tests/test_rsm.py` — Replay-Tampering (159-163),
  Read-Snapshot-Isolation (401-420), Append-only (152-157).
- `tests/test_agent.py` — `verify_replay`-Nutzung (1325-1328,
  1393-1395, 2652-2658).
- `tests/test_mcp_server.py` — `verify_replay`-Stateprobe (358),
  Tool-Inventar-/Parity-Muster.
- `tests/test_phase3.py` (113-181), `tests/test_phase4.py` (139-315) —
  Korruptions-Fixture-Muster (`DROP TRIGGER` + direkter Event-Zugriff).
- `tests/test_idempotent_replay.py` — `test_probe_is_read_only` (285).
- `docs/rsm-mcp-request-contract.md` — bestehender Wire-Vertrag.
- `docs/rsm-phase-10-draft.md` — Phase-10-Design (committed `b2fabd4`).
- `AGENTS.md` — §5.3 Replay-Pflichten, Prioritäten.

---

## 10. Fazit

**`SPECIFICATION READY WITH OPEN QUESTIONS`** — eine nicht-blockierende
Konventionsfrage bleibt (§8: Sprache der `limitations`-Strings); alle
strukturellen Entscheidungen sind in der Spec getroffen. Die Spezifikation
bildet das tatsächliche Verhalten von `verify_replay()` vollständig ab,
inklusive der wichtigen Korrektur, dass es keinen `consistent=false`-
Erfolgspfad gibt und dass `event_count` unter dem Erfolgspfad dem
Task-Watermark entspricht.
