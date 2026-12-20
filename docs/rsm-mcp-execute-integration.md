# RSM Paket C — MCP-Integration des Execute Gateway

**Implementierungs- und Verifikationsdokument.** Ursprünglich als Konzept
entstanden; zwischenzeitlich **implementiert, getestet, auditiert
(PASS) und committed** in `99c06c3` („Add MCP Execute Gateway integration").
Regression zum Konsolidierungszeitpunkt: **940 Tests, 541 Subtests**
(`pytest tests/`).

> **Wichtiger Hinweis zur Lesart:** Abschnitte mit Formulierungen wie
> „Entwurf", „Vorschlag" oder „noch nicht implementiert" beschreiben den
> Konzept-Zeitpunkt und bleiben als Entscheidungsnachweis erhalten. Der
> verbindliche Ist-Stand steht in §10–§12; bei Abweichungen ist der Code
> (`rsm/mcp_server.py`, `tests/test_mcp_server.py`) maßgeblich.

Grundlage: Pakete A und B abgeschlossen (`7b6a64c`, `31f7bf3`).

---

## 1. Ziel und Abgrenzung

### Ziel

Die MCP-Oberfläche erhält ein drittes Tool `rsm_execute_change_request`, das einen
bereits formulierten Change Request an `AgentGateway.execute_change_request`
weiterreicht. MCP ist Transport und Parameterübergabe; die Gateway-Implementierung
bleibt die einzige Kontrollinstanz für Execute.

### Abgrenzung (verbindlich)

| Komponente | Verantwortung im neuen Pfad |
|---|---|
| MCP-Server (`rsm/mcp_server.py`) | Tool-Schema, Argumentannahme als `str`, genau ein Gateway-Aufruf, unveränderte Response-Weitergabe |
| `AgentGateway.execute_change_request` | Parsing, Duplicate-Key-Erkennung, Schema-Validierung, Größenlimits, Idempotency-Key, Freshness, Handoff, Gate-Region, Core-Aufruf, Idempotenzklammer, Response-Envelope |
| Core (`ReasoningStateManager`) | Autoritative Validierung, atomare Mutation, Event-/Idempotenzpersistenz |
| Storage (`SQLiteStore`) | Transaktions- und Persistenzgarantien |

Verboten im MCP-Adapter (unverändert aus Auftrag §3): direkte Core-Mutationen,
direkter Storage-Zugriff für Execute, eigene Idempotenz, eigener Request-Hash,
eigene Approval-/Handoff-/Freshness-/Versions-Gates, semantische Umformung der
Execute-Responses.

---

## 2. MCP-Architektur (verifiziert, Ist-Stand)

Datei: `rsm/mcp_server.py`.

- `build_server(manager, *, limits=None)` importiert `FastMCP` lazy (optional
  Dependency, `requirements-mcp.txt`: `mcp==1.30.0`), erzeugt **genau eine**
  `AgentGateway(manager, limits=limits)`-Instanz und registriert **drei** Tools
  über `@server.tool()` — alle teilen dieselbe Gateway-Instanz.
- Alle drei Tools sind synchrone Funktionen mit identischer Signatur:
  `def rsm_<name>(request: str) -> dict` — jeweils ein
  `return gateway.<methode>(request)`.
- `main()` startet `server.run_stdio_async()`; argparse-Description nennt
  „genau drei Tools".
- Keine weiteren Dependencies, kein globaler Zustand, keine pro-Aufruf-Instanziierung.

> **Historischer Hinweis:** Zum Konzept-Zeitpunkt existierten nur zwei Tools
> (`rsm_get_context`, `rsm_submit_change_request`) und kein
> ClientSession-stdio-Test. Beides ist inzwischen umgesetzt (siehe §11/§12);
> `tests/test_mcp_server.py` enthält 21 Tests inkl.
> `MCPStdioIntegrationTests`.

---

## 3. Neue Tool-Signatur

```python
@server.tool()
def rsm_execute_change_request(request: str) -> dict:
    """Führt einen strukturierten Change Request autoritativ aus.

    `request` ist ein JSON-serialisiertes ChangeRequest-Dokument (Pfad A:
    Duplikat-Keys, NaN/Infinity und nicht-objektive Roots werden abgelehnt).
    Die Antwort ist das Gateway-Execute-Envelope: `executed`/`replayed`,
    `result`, `validation`, `error`. Fachliche Ablehnungen (VALIDATION_FAILED,
    STALE_CONTEXT, IDEMPOTENCY_CONFLICT, COMMIT_OUTCOME_UNKNOWN,
    POST_COMMIT_RESULT_UNAVAILABLE, INTEGRITY_VIOLATION, REQUEST_TOO_LARGE,
    INTERNAL_ERROR) sind Daten im Envelope, keine Transportfehler.
    """
    return gateway.execute_change_request(request)
```

**Entscheidung (begründet):** Dieselbe Übergabekonvention `request: str` wie
`rsm_submit_change_request`. Begründung:

- `execute_change_request` akzeptiert `Mapping | str | bytes` — identisch zu
  `get_context`/`submit_change_request`; `str` ist der kanonische Transportpfad.
- `_parse_input` (agent.py:1069) erledigt Größe (`max_request_bytes`), striktes
  JSON mit Duplicate-Key-Ablehnung (`_loads_strict`/`_object_pairs`), Tiefen-
  und Finite-Checks — alles Gateway-Verantwortung.
- `_validate_change_request` ist dieselbe Validierung wie bei `submit`; das
  Execute-Request-Dokument ist also formatgleich mit dem Submit-Dokument
  (inkl. optionaler `idempotency_key`, `based_on`, `handoff`).
- Der MCP-Adapter interpretiert den Request-Inhalt nicht.

**Annahme:** Keine zusätzlichen Argumente (kein `idempotency_key` als eigenes
Tool-Argument, kein `confirm`-Flag). Das Gateway-Dokument trägt den Key bereits
explizit; eine MCP-seitige Aufspaltung würde eine zweite Interpretationsschicht
erzeugen und ist durch die Architekturgrenzen verboten.

---

## 4. Gateway-Integrationspunkt

`build_server` legt bereits `gateway = AgentGateway(manager, limits=limits)` an
(mcp_server.py:52). Das neue Tool schließt sich derselben Closure an:

```python
gateway = AgentGateway(manager, limits=limits)   # unverändert, einmalig
server = FastMCP("rsm")
# ... bestehende Tools unverändert ...
@server.tool()
def rsm_execute_change_request(request: str) -> dict:
    return gateway.execute_change_request(request)
```

Erfüllt alle Vorgaben aus Auftrag §5: eine Instanz, `limits` durchgereicht,
keine zweite Konfiguration, kein globaler Zustand, kein pro-Aufruf-Neu-Create,
exakt ein Gateway-Aufruf pro Tool-Aufruf.

**Nicht geändert:** `AgentGateway`, Core, Storage, `models.py`. `build_server`-
Signatur bleibt `build_server(manager, *, limits=None)`.

---

## 5. Datenfluss

```
MCP Client (stdio)
  └─ tools/call rsm_execute_change_request {request: "<json-string>"}
       └─ FastMCP Tool.run
            └─ pydantic-Arg-Validierung (request: str)
                 └─ gateway.execute_change_request(request)   ← einziger Aufruf
                      └─ _parse_input (Größe, strict JSON, finite, root=object)
                      └─ _validate_change_request
                      └─ _resolve_idempotency_key (explizit oder agent:-Default)
                      └─ Probe 1 (Idempotenz) → REPLAY_FOUND | CONFLICT | PROBE_FAILED
                      └─ Gates: Snapshot, based_on/Freshness, Check-Matrix, Handoff
                      └─ Core-Methode (atomar) oder Probe-2-gesteuerte Abbrüche
                      └─ Envelope: executed/replayed/result/validation/error
       └─ Return dict → structuredContent + JSON-Text-Content, isError=False
```

Response-Transport: Der Gateway liefert `dict`; FastMCP serialisiert unverändert
(JSON, `structuredContent` + `TextContent`). Keine Kürzung, keine Umbenennung —
`json.dumps` des Lowlevel-Handlers ist die einzige Transformation und deckt sich
mit dem Verhalten der beiden bestehenden Tools.

---

## 6. Response- und Fehlersemantik

Verifiziert gegen `mcp==1.30.0` (installiert, `pip show mcp` → 1.30.0):

### A. Fachliche Execute-Ergebnisse → `isError=False`

`execute_change_request` fängt alle erwarteten Fehler selbst ab und liefert ein
Envelope-Dict (`_execute_error_document`/`_execute_response`, agent.py:1916).
Beispiele: `executed=true`, `replayed=true`, `error.code ∈ {VALIDATION_ERROR,
REQUEST_TOO_LARGE, IDEMPOTENCY_CONFLICT, STALE_CONTEXT, INVALID_TRANSITION,
VERSION_CONFLICT, CROSS_TASK_REFERENCE, MISSING_EVIDENCE_OR_REASON,
COMMIT_OUTCOME_UNKNOWN, POST_COMMIT_RESULT_UNAVAILABLE, INTEGRITY_VIOLATION,
INTERNAL_ERROR}`.

→ Transport als normales Tool-Result: `structuredContent` = Envelope,
`content[0].text` = `json.dumps(Envelope, indent=2)`.

### B. Transport-/Framework-Fehler → `isError=True`

- **Falsches Argumentformat** (z. B. `request` als Zahl/Objekt/fehlend):
  `call_fn_with_arg_validation` wirft vor dem Funktionsaufruf → `ToolError` →
  Lowlevel-Handler (`server.py:584`) baut `CallToolResult(isError=True)`.
  Der Gateway wird **nicht** aufgerufen (in Tests per Spy nachweisbar).
- **Unerwartete Exception im Tool-Body**: `Tool.run` wrappt jede Exception in
  `ToolError` → `isError=True`. Für den Gateway-Pfad praktisch unerreichbar,
  da `execute_change_request` selbst `Exception → INTERNAL_ERROR`-Envelope
  liefert; bleibt als Framework-Fallback bestehen.
- **Unbekanntes Tool / Server nicht erreichbar**: JSON-RPC-Fehler ebene, nicht
  `isError` — protokollbedingt von A/B getrennt.

**Konsequenz:** Fachliche Ablehnungen kommen dem Client als `isError=False` mit
vollständigem Envelope — identisch zur Direkt-Gateway-Semantik und zu den
bestehenden Tools. Keine Code-Umbenennung, keine Zusammenfassung nötig. Die
Trennung A/B ist durch die Framework-Semantik gegeben, nicht durch Adapter-Code.

**Wichtig (keine Annahme):** `server.call_tool` (die in Tests verwendete
High-Level-API) wirft `ToolError` als Exception; der Wire-Pfad über den
Lowlevel-Handler liefert `isError=True`. Tests müssen beide Ebenen unterscheiden:
`server.call_tool` für Paritäts-/Spy-Tests, `ClientSession` für `isError`.

---

## 7. Rückwärtskompatibilität

| Prüfpunkt | Bewertung |
|---|---|
| Tool-Namen | unverändert: `rsm_get_context`, `rsm_submit_change_request`; neu nur `rsm_execute_change_request` |
| Argumentnamen/-typen | identisches Schema `request: string, required` |
| Tool-Beschreibungen | unverändert für bestehende Tools; neue Description nur für das neue Tool |
| Rückgabeform | `dict` → `structuredContent` + JSON-Text, wie bisher |
| Fehlerverhalten | bestehende Tools unverändert (read-only bzw. Validierung ohne Mutation) |
| `main()`/stdio | unverändert; Helptext-Description „genau zwei Tools" → drei Tools **umgesetzt** (`99c06c3`) |
| ClientSession-Verhalten | bestehende Tools unverändert aufrufbar |

`test_tool_inventory_exactly_two` wird zur Drei-Tool-Variante; der AST-Test
(`tool_names`) wird um `rsm_execute_change_request` erweitert — die Invariante
„Tool-Body = genau ein `return gateway.<methode>(request)`" bleibt erzwungen.
`test_main_help_runs_without_server` asserted nur `rsm_get_context` — bleibt
grün; die Description soll dennoch korrigiert werden.

---

## 8. Testmatrix

Alle Tests in `tests/test_mcp_server.py` (bzw. ergänzende MCP-Testdatei).
`GW = rsm_execute_change_request`, `EM = execute_change_request` als Spy-Ziel.

| # | Test | Erwartung |
|---|---|---|
| T1 | Tool-Inventar | `list_tools()` = exakt `{rsm_get_context, rsm_submit_change_request, rsm_execute_change_request}`; Prompts/Resources leer |
| T2 | Bestehende Schemas unverändert | beide alten Tools: `required=["request"]`, `request.type=="string"`; GW-Schema identisch |
| T3 | GW-Arg-Schema | GW besitzt `request: string`, `required`, kein zusätzliches Argument |
| T4 | Unveränderte Übergabe | Spy auf `AgentGateway.execute_change_request`; übergebener Wert byte-identisch zum Input-String |
| T5 | Genau ein Gateway-Aufruf | Spy `call_count == 1` pro MCP-Aufruf |
| T6 | Response unverändert | `server.call_tool`-Ergebnis == `gw.execute_change_request(doc)` (Dict-Gleichheit) |
| T7 | Fachfehler als Response | ungültiger Request → `error.code=="VALIDATION_ERROR"`, Envelope vollständig, `executed=false`; IDEMPOTENCY_CONFLICT-Pfad analog |
| T8 | Transport- vs. Fachfehler | `request=123`/fehlend → `ToolError` (call_tool-Ebene) / `isError=True` (ClientSession); Spy nicht aufgerufen |
| T9 | Duplicate Keys → Gateway-Parser | roher String mit doppeltem Key → `VALIDATION_ERROR` mit „duplicate" im Message — beweist: Parsing bleibt im Gateway |
| T10 | Idempotency-Key nicht interpretiert | Request mit explizitem `idempotency_key` → Response `idempotency_key` unverändert; zweiter Aufruf → `replayed=true` statt Doppelmutation |
| T11 | Keine Zusatzmutation | `_persistent_state()` (Events, Snapshot, last_event_seq, idempotency_records) identisch vor/nach einem **abgelehnten** Execute-Aufruf; `verify_replay` konsistent |
| T12 | Keine zweite Idempotenzinstanz | nach MCP-Execute: `idempotency_records`-Anzahl = erwartete Core-Anzahl (Task + Operation), kein Record ohne Event; AST-Test bestätigt weiterhin nur `gateway.*`-Aufrufe im Tool-Body |
| T13 | **Integration stdio** | `ClientSession` über `stdio_client` mit `python -m rsm.mcp_server --db <tmp.sqlite>`: `list_tools` enthält 3 Tools; `call_tool` auf GW mit gültigem ADD_ITEM → `executed=true`; danach **unabhängig** per `SQLiteStore`/`ReasoningStateManager` auf derselben DB: Event vorhanden, Item in Snapshot, Idempotency-Record vorhanden |
| T14 | Regression bestehender Tools | `rsm_get_context` und `rsm_submit_change_request` liefern nach Gateway-Erweiterung unveränderte Ergebnisse (Paritätstest läuft weiter) |

Ergänzend (aus Auftrag §8 implizit): paralleler Doppelaufruf über MCP mit
gleichem `idempotency_key` → genau ein `executed`, ein `replayed` (Nutzt die
vorhandene Gateway-/Core-Idempotenz, kein neuer MCP-Test der eigenen Logik).

**Hinweis T13:** Erfordert eine temp. SQLite-Datei (nicht `:memory:` — separater
Prozess), Start via `sys.executable -m rsm.mcp_server --db ...`,
`mcp.client.stdio.stdio_client` + `ClientSession` aus `mcp==1.30.0`. Aufräumen
via `tempfile.TemporaryDirectory`.

---

## 9. Sicherheitsgrenzen

- **Größenlimits:** `max_request_bytes` greift in `_parse_input` vor jeder
  fachlichen Verarbeitung — MCP ändert nichts daran; der String wird unverändert
  durchgereicht.
- **Striktes JSON:** Duplicate-Keys, NaN/Infinity, nicht-objektive Roots,
  Tiefenlimit — alles im Gateway (`_loads_strict`, `_check_nesting_depth`,
  `_scan_finite`). MCP parst den Inhalt nie.
- **Idempotency-Key:** wird ausschließlich aus dem Request-Dokument abgeleitet
  (`_resolve_idempotency_key`); MCP sieht und verändert ihn nicht.
- **Gateway-Instanz:** dieselbe `limits`-Konfiguration für alle drei Tools; keine
  zweite Instanz möglich, da die Closure genau eine hält.
- **Keine direkten Core-/Storage-Zugriffe:** AST-Invariante in
  `test_adapter_has_no_storage_or_core_write_access` wird auf drei Tools
  erweitert und erzwingt weiterhin „ein Return, ein `gateway.<methode>(request)`".
- **Keine Umgehung:** Ein MCP-Client kann nur das Gateway-Dokument liefern; alle
  Kontrollentscheidungen (Gates, Handoff, Freshness, Version) bleiben im Gateway.
  Neue Angriffsfläche: nur der Execute-Endpunkt selbst — bereits auditiert.
- **Response-Integrität:** Dict → `json.dumps` durch Lowlevel-Handler; kein
  Truncation-Pfad in FastMCP für dict-Returns.

**Restrisiko:** `json.dumps` ohne `ensure_ascii=False` escaped Nicht-ASCII —
verändert nur die Text-Repräsentation in `content`, nicht `structuredContent`;
identisch zu bestehenden Tools, kein Handlungsbedarf.

---

## 10. Offene Architekturfragen — Nachtrag: alle entschieden/erledigt

1. **OQ-C1:** Tool-Description dokumentiert das Envelope
   (`executed`/`replayed`/`result`/`validation`/`error`) und weist darauf
   hin, dass fachliche Ablehnungen Daten sind, keine Transportfehler —
   **umgesetzt** wie vorgeschlagen.
2. **OQ-C2:** `main()`-Helptext auf „genau drei Tools" aktualisiert —
   **umgesetzt**; `prog`/`--db` unverändert.
3. **OQ-C3:** Kein expliziter Handoff-Hinweis in der Description — die
   Envelope-Fehlercodes decken den Fall ab; **nicht umgesetzt**
   (kosmetisch, bewusst weggelassen).
4. **OQ-C4:** `validate_input=False` ändert nichts an der pydantic-
   Arg-Validierung — verifiziert in mcp 1.30.0; **kein Handlungsbedarf**.

**Zusätzlich dokumentierte P3-Befunde aus dem Finalaudit (PASS):**

- Der stdio-Test prüft die Idempotenz-Tabelle nur für den erwarteten Key
  und die Event-Anzahl, nicht den Event-Inhalt (Snapshot-Item +
  `verify_replay` decken die Substanz).
- Fachliche Gateway-Fehler über die echte stdio-Verbindung
  (`isError=false` mit Fehler-Envelope) sind nicht explizit getestet —
  der Wire-Pfad ist inhaltlich identisch zum Erfolgspfad.
- `structuredContent=None` für `-> dict`-Tools ist FastMCP-1.30.0-
  Standardverhalten; Clients parsen `content[0].text` als JSON.
- Der Closure-Identitätstest nutzt private FastMCP-API
  (`_tool_manager`, `tool.fn.__closure__`) — an mcp 1.30.0 gebunden.

Keine offenen Fragen blockieren den aktuellen Stand.

---

## 11. Implementierung — Ist-Stand

Alle Schritte wurden in `99c06c3` umgesetzt:

1. `rsm/mcp_server.py`: Tool `rsm_execute_change_request` ergänzt
   (ein `return gateway.execute_change_request(request)` + Docstring);
   `build_server`- und `main()`-Texte von „zwei" auf „drei" Tools
   korrigiert.
2. `tests/test_mcp_server.py`: Inventar-/Schema-Tests auf drei Tools
   (`test_tool_inventory_exactly_three`), AST-Test um das neue Tool
   erweitert, Paritäts-/Spy-/Fehler-/Duplikat-Key-Tests, Side-Effect- und
   Idempotenz-Nachweise sowie `MCPStdioIntegrationTests` (stdio-
   ClientSession + unabhängige SQLite-Kontrolle).
3. Regression: `pytest tests/` → **940 passed, 541 subtests**
   (Baseline vor Paket C: 932/535; Delta +8 Tests, +6 Subtests — vollständig
   durch die neuen MCP-Tests erklärt).
4. Finalaudit: **PASS** (keine P0–P2-Befunde; vier P3-Hinweise oben).

---

## 12. Verifikationsnachweise

- **Tool-Inventar:** exakt drei Tools; `request: string`/`required` für alle.
- **Exakte Übergabe:** Spy auf `AgentGateway.execute_change_request`
  beweist byte-identischen Request-String und Response-Gleichheit; ein
  Doppelaufruf würde als Replay (`executed=false`) auffallen.
- **Gemeinsame Instanz:** `test_all_tools_share_single_gateway_instance`
  vergleicht die `gateway`-Closure-Zelle über `tool.fn.__closure__`
  (`assertIs`) — alle drei Tools teilen eine Instanz.
- **Fach- vs. Transportfehler:** `VALIDATION_ERROR`, `STALE_CONTEXT`,
  `IDEMPOTENCY_CONFLICT` als Envelope mit `isError=false`;
  `request:123` → `ToolError`/`isError=true`, Gateway nicht aufgerufen.
- **Wire-Semantik (mcp 1.30.0, verifiziert):** `-> dict` →
  `structuredContent=None`, JSON in `content[0].text`, `isError=false`;
  Exceptions → `ToolError` → `CallToolResult(isError=true)`.
- **stdio-Vollpfad:** `ClientSession` → `stdio_client` →
  `python -m rsm.mcp_server --db <tmp>` → Tool → Gateway → Core → SQLite;
  unabhängige Prüfung: +1 Event, +1 Item, genau 1 Idempotenz-Record,
  `verify_replay.consistent`.

---

## 13. Explizite Nicht-Ziele

- Keine Änderung an `rsm/core.py`, `rsm/storage.py`, `rsm/models.py`,
  `rsm/agent.py` oder der Execute-/Idempotenzarchitektur.
- Kein weiteres Tool (z. B. kein `rsm_get_status`, kein Cancel/Repair).
- Keine MCP-seitige Request-Interpretation, kein zweiter Parser, kein eigener
  Hash, keine eigene Idempotenz, kein Approval-Bypass.
- Keine Änderung an bestehenden Tool-Verträgen, am stdio-Transport oder an
  `requirements-mcp.txt` (mcp 1.30.0 bleibt).
- Keine HTTP/SSE-Transport-Erweiterung (stdio bleibt einziger Transport).
- Keine Versionierung der Tool-Namen.

---

## Verdict

**IMPLEMENTIERT — PASS** (Finalaudit). Das Konzept wurde in `99c06c3`
umgesetzt und verifiziert; die ursprüngliche Bewertung
`READY_FOR_IMPLEMENTATION` ist damit historisch. Verbleibende Punkte sind
die dokumentierten P3-Hinweise in §10 — keine Blocker.
