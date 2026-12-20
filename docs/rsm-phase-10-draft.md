# RSM Phase 10 — External Read-Only Capabilities: Design Draft

**Status:** Design-Vorschlag, nicht implementiert.
**Baseline:** Commit `f4e3deb` (Post-Acceptance-Audit).
**Scope:** Ausschließlich Design. Keine Code-, Test-, Schema- oder
Verhaltensänderungen. Dieses Dokument evaluiert, welche bestehenden
Core-Fähigkeiten eine externe, read-only MCP-Schnittstelle erhalten
sollten — und unter welchen expliziten Verträgen.

---

## 1. Ziel und Scope

Die MCP-Oberfläche exponiert heute vier Tools (`rsm_create_task`,
`rsm_get_context`, `rsm_submit_change_request`,
`rsm_execute_change_request`) und seven ChangeRequest-Operationen. Der
Black-Box-Acceptance-Test (20261220-A1) hat die Schnittstelle als
funktionsfähig bestätigt; die Bestandsaufnahme identifizierte drei
read-only Lücken mit klarem Agenten-Nutzen:

1. **Task-Discovery** — ein externer Agent kann nur mit bekannten
   `task_id`s arbeiten.
2. **Replay-Integritätsprüfung** — `verify_replay()` existiert im Core,
   ist aber nicht extern erreichbar.
3. **Graph-/Impact-Analyse** — deterministische Beziehungsanalysen
   existieren im Core, sind aber nicht extern erreichbar.

Explizit **nicht** Ziel: neue Mutationspfade, neue Persistenz, neue
Autorisierung, Query-Sprachen, Notification-Infrastruktur oder die
Exposition von Policy-/Conflict-/Simulation-Inputs, die als Python-Objekte
vorliegen und kein JSON-Vertragsäquivalent haben.

### Architektonische Invarianten (unverhandelbar)

Alle Vorschläge in diesem Dokument müssen erhalten:

1. Das Event Log bleibt die autoritative Historie; Projektionen sind
   abgeleitete Sichten.
2. Nur der Core entscheidet über Zustandsmutationen; der Storage-Adapter
   trifft keine fachlichen Entscheidungen.
3. Externe Agenten lesen und schlagen vor — sie validieren nie an
   Gateway/Core vorbei.
4. Read-only Operationen erzeugen keine Events, keine Mutationen, keine
   Idempotency-Records, keinen Cache.
5. Analyseergebnisse sind deterministisch und reproduzierbar für einen
   definierten Eingabezustand.
6. Kein implizites Approval, kein impliziter Transition-, Konflikt- oder
   Ausführungsnachweis.
7. MCP bleibt Transport-Adapter; keine zweite Fachlogik-Schicht.

---

## 2. Bestehende Architektur und relevante Core-APIs

Verifizierte Signaturen und Verhalten (Quelle: `rsm/core.py`,
`rsm/agent.py`, `rsm/mcp_server.py`, `rsm/models.py`,
`rsm/traversal.py`, `rsm/storage.py`, `rsm/canonical.py`,
`rsm/approval.py`, `rsm/policy.py`, `rsm/simulation.py`,
`rsm/conflicts.py`):

### 2.1 Read-Pfad-Infrastruktur

- `SQLiteStore._read_transaction()` (`storage.py:293-309`): eine
  einzelne `BEGIN`/`COMMIT`-Transaktion liefert einen konsistenten
  SQLite-Lesemoment über **alle** Tabellen hinweg. Read-only-Methoden
  nutzen durchgehend diesen Pfad.
- Fehlerabbildung: `TaskNotFound`, `ItemNotFound`,
  `IntegrityViolation`, `StorageBusy`, `StorageError` werden im Gateway
  bereits auf strukturierte Fehlerdokumente abgebildet.

### 2.2 `verify_replay` (`core.py:1018-1020`, `1083-1103`)

- Signatur: `verify_replay(task_id: str) -> ReplayResult`.
- `ReplayResult(task_id, event_count, consistent)`
  (`models.py:200-203`).
- **Verhalten (beobachtet, nicht angenommen):** Die Methode rekonstruiert
  die gesamte Projektion aus dem Event-Log (`_replay_prefix`,
  `core.py:1105-1183`) und vergleicht Task, Items, Evidence,
  Item-Evidence-Links und Relationships JSON-genau mit der gespeicherten
  Projektion. Inkonsistenzen — fehlende/duplizierte Events,
  nicht-kontinuierliche Sequenzen, manipulierte Payloads, abweichende
  Projektion — führen zu `IntegrityViolation`, **nicht** zu
  `consistent=False`. `consistent=True` ist der einzige erfolgreiche
  Rückgabewert.
- Task-scoped; läuft in einer einzigen Read-Transaktion (Test
  `test_replay_uses_one_consistent_read_snapshot`,
  `tests/test_rsm.py:401-420`, beweist die Snapshot-Isolation).
- Prüft u. a.: genau ein `TASK_CREATED` als erstes Event,
  Event-Contract pro Payload (`schema_version`, `_validate_event_contract`),
  Versionsfortschreibung bei `ITEM_TRANSITIONED`, Relationship-Lifecycle
  (`_apply_relationship_created/changed/revoked`), Append-only-Pfad.
- **Was es nicht beweist:** Die *Wahrheit* der aufgezeichneten Inhalte
  oder die Korrektheit der ursprünglichen fachlichen Entscheidungen. Es
  beweist ausschließlich: Event-Log und rekonstruierte Projektion sind
  unter den implementierten Checks konsistent.

### 2.3 Task-Modell und fehlende Discovery

- `tasks`-Tabelle (`storage.py:22-29`): `task_id` (PK), `title`,
  `status` — `CHECK (status IN ('ACTIVE'))`, d. h. heute existiert
  **nur** der Status `ACTIVE`; ein Task-Lifecycle existiert nicht.
- Es gibt **keine** Core-Methode zum Listen von Tasks (`list_tasks`
  existiert nicht; `rsm/core.py` enthält keine Task-Enumeration).
- Tasks werden ausschließlich per `INSERT` angelegt; es gibt keine
  Task-Updates außer `updated_at`/`last_event_seq`.

### 2.4 Graph- und Impact-Analyse (`core.py:455-500`)

| Methode | Signatur (Kernparameter) | Rückgabe |
|---|---|---|
| `get_potential_impact_candidates` | `(item_id, relation_types=None)` | `list[dict]` — direkte Kandidaten |
| `get_transitive_dependencies` | `(task_id, item_id, max_depth=None, max_nodes=None)` | `AnalysisResult("dependencies", …)` |
| `get_transitive_impact` | `(task_id, item_id, max_depth=None, max_nodes=None)` | `AnalysisResult("impact", …)` |
| `get_direct_dependencies` | `(task_id, item_id)` | `AnalysisResult`, `max_depth=1` |
| `analyze_historical_context` | `(context: HistoricalContextObject, item_id, analysis, …)` | diverse — **braucht `HistoricalContextObject`** |

- `AnalysisResult(analysis_id, start_item_id, results, complete)`
  (`models.py:191-196`); `results` sind `DependencyResult` bzw.
  `ImpactResult` mit `distance`, `path_item_ids`,
  `path_relationship_ids` (`models.py:176-188`).
- Traversal (`traversal.py`): level-synchrones BFS mit kanonischer
  Pfadauswahl (`min` über Pfad-Tupel), sortierte Adjazenz,
  deterministische Ergebnisreihenfolge (`distance`, `item_id`, Pfade).
  `complete=False` signalisiert Limit-Kappung oder nicht-expandierten
  Frontier-Nachbarn — das Ergebnis ist dann eine **Teilmenge**.
- Nur `ACTIVE`-Relationships sind Kanten (`_analysis_adjacency`,
  `core.py:163`); `REVOKED` und nicht-ACTIVE werden ausgeschlossen.
  Gerichtete Typen (`DEPENDS_ON`, `REQUIRES`) sind asymmetrisch,
  symmetrische (`RELATES_TO`, `CONTRADICTS`) bidirektional.
- Task-Scope erzwungen: `item` muss zur `task_id` gehören, sonst
  `ItemNotFound` (`core.py:489-491`); Relationship-Endpunkte werden gegen
  die Task-Menge validiert (`_validate_analysis_relationships`,
  `core.py:212-251`).
- `max_depth`/`max_nodes` sind **optional** (`None` = unbegrenzt,
  `_validate_analysis_limits`, `core.py:187-191`). Ohne Limits ist die
  Ergebnisgröße durch die Task-Größe begrenzt, aber nicht durch einen
  Vertrag gedeckelt.
- `analyze_historical_context` verlangt ein `HistoricalContextObject` —
  ein internes Python-Objekt, das über MCP nicht beschaffbar ist
  (`get_context` liefert ein serialisiertes Dokument, kein solches
  Objekt). **Nicht extern exponierbar** ohne neuen Vertrag.

### 2.5 Conflict-, Policy- und Simulationsschicht

- `analyze_conflicts(task_id, rules)` (`core.py:1022-1035`): `rules` ist
  ein Iterable von **Python-Objekten** mit `rule_id`, `rule_version`,
  `evaluate(snapshot)` (`conflicts.py:100-134`,
  `models.py:248-254`). Keine JSON-Repräsentation vorhanden.
- `evaluate_policy(task_id, snapshot, policies, …)`
  (`policy.py:1299`): `policies` sind `Policy`-Dataclass-Objekte mit
  `PolicyCondition`/`ActionTemplate`/`PolicyRule` (`models.py:287-323`).
  Reine Funktion, kein Storage-Zugriff — aber Caller muss Policy-Objekte
  liefern.
- `simulate_changes`/`simulate_proposals` (`simulation.py:75-139`):
  Inputs sind `SimulatedChange`/`SimulatedProposal`-Objekte plus
  `Policy`-Objekte und optional `conflict_rules`. Rein lesend
  („kein Storage-Zugriff, keine Events, keine Mutation",
  `simulation.py:82-87`), aber nicht JSON-serialisierbar.
- **Konsequenz:** Alle drei Fähigkeiten setzen Objekttypen voraus, die
  nicht über einen JSON-Request transportierbar sind. Ihre Exposition
  erforderte entweder einen Policy-/Rule-Serialisierungsvertrag
  (neue Architektur) oder eine serverseitige Registry (neue Persistenz).
  Beides ist Phase-10-Nicht-Ziel.

### 2.6 Handoff-/Approval-Pfad (Fingerprint-Analyse)

- `handoff` in `TRANSITION_ITEM` akzeptiert `proposal` + `approval` als
  JSON-Objekte; der Gateway parst sie (`agent.py:_parse_handoff_documents`,
  `agent.py:1794-1957`) und **berechnet `proposal_fingerprint` und
  `proposal_id` neu** (`agent.py:1899-1909`) — aufgerufene Werte werden
  gegen den Recompute geprüft, nicht geglaubt.
- `request_hash` = SHA-256 über `canonical_json` (sortierte Keys,
  kompakte Separatoren, UTF-8, `canonical.py:16-23`).
- `_proposal_content` (`policy.py:1025-1054`) definiert den
  Fingerprint-Inhalt vollständig; alle Felder sind im Request
  agentenseitig bekannt oder setzbar.
- `validate_approved_proposal` (`approval.py:99-212`) prüft zusätzlich
  `approval_id` (deterministisch, `_approval_id`), `snapshot_sequence`
  gegen den Watermark und `expected_version`/Transition-Matrix gegen den
  Snapshot.
- **Wichtig (P0-1, `tests/test_agent.py:1784-…`):** Ein Agent kann ein
  formal konsistentes Proposal/Approval-Paar selbst konstruieren —
  `APPROVED_CONSISTENT` ist laut Vertrag **strukturelle Konsistenz,
  keine Autorisierung**. `supporting_rules`-Referenzen werden **nicht**
  gegen registrierte Policies geprüft; sie sind deklarative Strings.
- **Bewertung:** Der „Fingerprint-Blocker" ist kein kryptografisches
  Problem, sondern ein Dokumentationsproblem: Der Algorithmus ist im
  Quellcode deterministisch und für einen Agenten mit Code-Zugriff
  reproduzierbar, aber der öffentliche Vertrag delegiert ihn an den
  Policy-/Simulationsfluss. Ein externer Agent ohne Code-Zugriff kann
  ihn aus dem Vertrag allein nicht rekonstruieren (`_proposal_content`-
  Feldliste und Domain-Strings sind nicht Teil des Contracts).

---

## 3. Kandidaten-Analyse

### Kandidat A — `rsm_list_tasks` (Task Discovery)

**Nutzen:** Ohne Discovery ist jeder agentische Langzeitbetrieb auf
extern vergebene `task_id`s angewiesen. Höchster operativer Wert pro
Aufwand.

**Implementierungsbedarf:** Es existiert **keine** Core-Methode. Der
Vorschlag erfordert eine kleine, additive Core-Methode `list_tasks()`
(reines `SELECT` in `_read_transaction`), keine Schema-Änderung, kein
Event, keine Mutation. Alternativ könnte der Gateway direkt auf den
Store zugreifen — das verletzt die Schichtenregel (Storage ohne
Fachlogik ist OK für rohe Abfragen, aber ein Core-Read ist konsistenter
mit `get_snapshot`/`verify_replay` und testbarer).

**Feld-Auswahl:** `task_id`, `title`, `status`, `created_at`,
`updated_at`, `last_event_seq`. `title` ist Agenten-Input — der
Response sollte denselben Trust-Hinweis tragen wie Context-Dokumente
(`content_trust: UNVERIFIED_AGENT_INPUT`-Konzept; siehe §5).

**Status-Filter:** Nicht gerechtfertigt — `tasks.status` ist per
`CHECK`-Constraint auf `'ACTIVE'` beschränkt (`storage.py:25`); es gibt
keine anderen Werte. Filter würde tote Oberfläche erzeugen.

**Sortierung:** Deterministisch über `(created_at, task_id)` —
`created_at` kann bei gleicher Clock kollidieren, `task_id` ist der
eindeutige Tiebreak. `ORDER BY created_at, task_id` ist für einen
unveränderlichen Schlüsselsatz stabil.

**Pagination:** Ehrliche Einordnung — Tasks werden nur **angefügt**
(kein Löschen, keine Statusänderung, keine Umbefestigung von
`created_at`). Keyset-Pagination über `(created_at, task_id)` ist
**best-effort**, nicht stabil: ein parallel angelegter Task mit
früherem `created_at` kann vor dem Cursor einsortiert werden und wird
dann übersehen oder dupliziert. OFFSET hat dasselbe Problem plus
Drift. Empfehlung: **Limit + `has_more`/`next_offset`, ausdrücklich als
best-effort dokumentiert**; kein stabiler Cursor. Für Phase 10
minimal: `limit` (Default 100, Max 1000) + `offset` (≥0), kein Filter.
Eine leere Menge ist `{"tasks": [], "has_more": false}` —
eindeutig.

**Konsistenz:** Eine einzelne `_read_transaction` liefert einen
konsistenten SQLite-Snapshot über alle Tasks. Es gibt **keinen**
globalen Sequenz-Watermark; pro Task ist `last_event_seq` der jeweilige
Stand zum Lesemoment. Das Response-Dokument sollte das explizit
kennzeichnen (`snapshot` = single consistent read; kein globaler
Checkpoint).

**Erwartetes DB-Muster:** `SELECT … FROM tasks ORDER BY created_at,
task_id LIMIT ? OFFSET ?` — indexed nicht vorhanden, aber Task-Zahlen
sind klein; selbst tausende Zeilen sind trivial. Kein neuer Index
notwendig.

### Kandidat B — `rsm_verify_replay`

**Nutzen:** DerAcceptance-Test musste Replay-Konsistenz indirekt über
HISTORICAL-Kontext prüfen. Direkte, deterministische Integritätsaussage
pro Task — hoher Wert, minimale Komplexität (reine Exposition).

**Read-only:** Verifiziert — `_read_transaction`, nur `SELECT`
(`core.py:1019`, `1085`). Keine Events, keine Records.

**Was die Response sagen darf:** `consistent: true` +
`event_count` + `task_id` + Watermark. Bei Inkonsistenz wirft der Core
`IntegrityViolation` → strukturierter Fehler `INTEGRITY_VIOLATION`
(analog `get_context`-Fehlerdokument). **Kein** `consistent: false`-
Pfad existiert — das Response-Schema darf das nicht erfinden; das
Dokument muss klarstellen: Erfolg = Konsistenz unter den
implementierten Checks; Misserfolg = Fehlerdokument.

**Was es nicht beweist (vertraglich festzuhalten):** Keine
Wahrheitsgarantie der Inhalte, keine Korrektheit der Entscheidungsgeschichte,
kein Schutz vor böswillig *konsistent* gefälschten Events (ein Angreifer
mit Schreibzugriff auf die DB kann Events+Projektion konsistent
fälschen — der Check erkennt nur interne Inkonsistenz, keine
Authentizität). Keine Hash-Chain (laut AGENTS.md bewusst nicht in
Phase 1).

**Konsistenzgarantie:** Ein einzelner Lesemoment; nach dem Response kann
sich der Zustand ändern — das Ergebnis ist an den `event_count`/
Watermark des Lesemoments gebunden und muss im Dokument so
gekennzeichnet werden.

**Performance:** O(Event-History-Länge) pro Aufruf — vollständige
Replay-Rekonstruktion. Kein Pagination- oder Teil-Verifikations-Vertrag
möglich, ohne die Kernzusage zu verwässern. Dokumentieren: Kosten
linear in der Task-History; für sehr große Tasks teuer, aber korrekt.

**Fehlersemantik:** `TASK_NOT_FOUND` (Task existiert nicht),
`INTEGRITY_VIOLATION` (jede erkannte Inkonsistenz), `STORAGE_BUSY`/
`STORAGE_ERROR`, `INTERNAL_ERROR`.

### Kandidat C — Graph- und Impact-Analyse

**Nutzen differenziert:**

- `transitive_dependencies` („wovon hängt X ab") und
  `transitive_impact` („was impacted X") haben **klare, verschiedene**
  Agenten-Anwendungsfälle — Routing- und Auswirkungsanalyse vor
  `TRANSITION_ITEM`-Vorschlägen.
- `get_potential_impact_candidates` ist die direkte, flache Variante —
  deckt sich weitgehend mit `transitive_impact` bei `max_depth=1`
  (beachte: `impact`-Traversal folgt nur ACTIVE-Edges und liefert
  Pfade; `candidates` liefert eine andere Struktur mit
  `changed_item_role`). **Empfehlung: nicht separat exponieren** —
  `transitive_impact` mit `max_depth=1` deckt den praktischen Fall;
  die Kandidaten-Struktur kann später ergänzt werden, falls Bedarf
  entsteht (YAGNI).
- `get_direct_dependencies` ist `max_depth=1`-Spezialfall — über
  `max_depth` abgedeckt, nicht separat nötig.
- `analyze_historical_context` — **ausschließen**: erfordert ein
  `HistoricalContextObject`, das über MCP nicht konstruiert werden
  kann. Historische Analyse bleibt Core-intern.

**Ein oder zwei Tools?** Empfehlung: **ein** Tool
`rsm_analyze_item_graph` mit `analysis: "DEPENDENCIES" | "IMPACT"` —
gemeinsame Request-/Response-Hülle, gleiche Semantik, gleiche
Limits. Kein zweites paralleles Schema.

**Determinismus:** BFS mit kanonischer Pfadauswahl und sortierter
Adjazenz → für denselben Task-Zustand bit-identisches Ergebnis.
Task-Scope erzwungen; `ItemNotFound` für fremde/fehlende Items.

**Bounds — kritisch:** `max_depth`/`max_nodes` sind optional; ohne
Vertrag-Limit ist die Response theoretisch durch die Task-Größe
begrenzt, aber nicht kapituliert. Empfehlung: im Vertrag **obere
Schranken** definieren (z. B. `max_depth ≤ 64`, `max_nodes ≤ 1000`)
und `complete=false` semantisch als „Ergebnis ist Teilmenge"
dokumentieren — exakt das, was `traversal.py` liefert. Optional:
Default-Limit (z. B. `max_nodes=500`) wenn nicht angegeben —
entschieden werden muss, ob fehlende Limits `VALIDATION_ERROR` oder
einen Default erzeugen; Empfehlung: **Defaults**, damit der Aufruf
ohne Limits wohldefiniert bleibt, plus explizite Caps.

**Response:** `analysis`, `task_id`, `item_id`, `results[]`
(`item_id`/`affected_item_id`, `distance`, `path_item_ids`,
`path_relationship_ids`), `complete`, `evaluated_at_sequence`.
`results` enthält **nur IDs und Pfade** — kein Item-Content (Content
ist Agenten-Input; Analysis-Response sollte schlank bleiben und
Trust-Grenzen nicht verwischen; Content kann via `rsm_get_context`
abgerufen werden).

### Kandidat D — Conflict/Policy/Simulation/Handoff

**Befund:** Nicht exponierbar ohne neue Architektur:

- `analyze_conflicts`: `rules` sind Python-Callables — kein JSON-
  Vertrag, keine Serialisierung möglich, keine serverseitige Registry
  vorgesehen. **Deferred / internal.**
- `evaluate_policy`: `policies` sind `Policy`-Dataclass-Objekte mit
  deklarativen Prädikaten (`PolicyCondition`) und `ActionTemplate`.
  Ein JSON-Serialisierungsvertrag wäre prinzipiell denkbar (Prädikate
  sind enumeriert, `params` sind JSON-Daten — D1-Design), aber es ist
  ein **neuer Vertrag mit eigener Validierungsarchitektur** und
  Fingerprint-/Versionssemantik (`POLICY_PREDICATES_VERSION`,
  `PROPOSAL_TEXT_VERSION`). Zu groß für „kleine read-only Ergänzung".
  **Deferred.**
- `simulate_changes`/`simulate_proposals`: gleiche Objekttyp-Barriere
  plus `Snapshot|ContextObject|HistoricalContextObject`-Input, der
  als MCP-Dokument nicht direkt übergebbar ist. **Deferred.**
- `handoff`/Approval: Der Fingerprint ist **technisch reproduzierbar**
  (deterministischer `request_hash`, alle Inhaltsfelder bekannt), aber
  der öffentliche Vertrag dokumentiert den Algorithmus nicht —
  `_proposal_content`-Feldmenge und Domain-Strings sind nur im Code
  definiert. Zwei saubere Wege, beide Phase-10-Nicht-Ziel:
  (a) dokumentierten Proposal-Builder-Dienst (RSM generiert Proposal +
  Fingerprint für agentenseitig gewählte Felder), oder (b)
  Serialisierungs-/Fingerprintspezifikation im Vertrag. Empfehlung:
  **offene Frage** — Handoff bleibt wie dokumentiert „optional,
  nur aus Policy-/Simulationsfluss"; ein dediziertes Proposal-Tool
  wäre ein eigenes Mini-Projekt mit eigenen Integritätsfragen
  (Wer generiert `supporting_rules`? Ungültige Referenzen werden nicht
  geprüft — `APPROVED_CONSISTENT` ist strukturell, nicht inhaltlich).

**Wichtig festzuhalten:** `APPROVED_CONSISTENT` ist und bleibt
strukturelle Konsistenz, keine Autorisierung (P0-1-Test beweist, dass
ein Agent ein konsistentes Paar selbst bauen kann). Jede externe
Proposal-Erzeugung darf daran nichts ändern.

---

## 4. Vorgeschlagene MCP-Verträge (Phase-10-Empfehlung)

Konventionen gelten unverändert: ein `request: str`-Parameter,
striktes JSON-Parsing (keine Duplikat-Keys, kein NaN),
`schema_version: 1`, strukturierte Antworten, `error`-Dokumente im
`get_context`-Stil (`{"schema_version":1,"ok":false,"error":{…}}`),
keine Idempotenz (read-only), keine Events.

### 4.1 `rsm_list_tasks`

**Request** (`ListTasksRequest`, `schema_version: 1`):

| Feld | Required | Typ | Constraint |
|---|---|---|---|
| `schema_version` | ja | int | `1` |
| `limit` | nein | int | ≥1, Default 100, Max 1000 |
| `offset` | nein | int | ≥0, Default 0 |

**Response:**

```json
{
  "schema_version": 1,
  "ok": true,
  "tasks": [
    {"task_id": "…", "title": "…", "status": "ACTIVE",
     "created_at": "…", "updated_at": "…", "last_event_seq": 15}
  ],
  "has_more": false,
  "next_offset": null,
  "consistency": "single_read_snapshot",
  "trust": {"content_trust": "UNVERIFIED_AGENT_INPUT",
            "untrusted_scope": "title"}
}
```

- Sortierung: `(created_at, task_id)` aufsteigend, deterministisch.
- `has_more`: `true` wenn weitere Tasks existieren; `next_offset` =
  `offset + limit` (nur informativ, **best-effort** unter
  Parallel-Erstellung — dokumentiert, nicht garantiert).
- Fehler: `VALIDATION_ERROR` (Schema/Limits), `REQUEST_TOO_LARGE`,
  `UNSUPPORTED_SCHEMA_VERSION`, `UNKNOWN_FIELD`, `STORAGE_BUSY`,
  `STORAGE_ERROR`, `INTERNAL_ERROR`. Kein `TASK_NOT_FOUND` (kein
  Task-Argument).

### 4.2 `rsm_verify_replay`

**Request** (`VerifyReplayRequest`, `schema_version: 1`):

| Feld | Required | Typ |
|---|---|---|
| `schema_version` | ja | int `1` |
| `task_id` | ja | str non-empty |

**Response (Erfolg):**

```json
{
  "schema_version": 1,
  "ok": true,
  "task_id": "…",
  "consistent": true,
  "event_count": 15,
  "evaluated_at_sequence": 15,
  "verification_scope": "event_log_vs_projection",
  "limitations": [
    "beweist Konsistenz zwischen Event-Log und rekonstruierter Projektion unter den implementierten Checks; keine Wahrheits- oder Entscheidungsgarantie"
  ]
}
```

- `evaluated_at_sequence` = `last_event_seq` des Tasks zum
  Lesemoment (= `event_count`, sofern lückenlos — Core garantiert
  Kontiguität oder wirft `IntegrityViolation`).
- Fehler: `TASK_NOT_FOUND`, `INTEGRITY_VIOLATION` (jede erkannte
  Inkonsistenz — Details bleiben im `error.message`/`details`, keine
  interne Stack-Information), `STORAGE_BUSY`, `STORAGE_ERROR`,
  `INTERNAL_ERROR`.
- **Explizit:** Es gibt keinen `consistent: false`-Erfolgspfad —
  Inkonsistenz ist ein Fehlerdokument. Die Semantik „verifiziert ≠
  wahr" ist im Response (`limitations`) und im Vertrag zu führen.

### 4.3 `rsm_analyze_item_graph`

**Request** (`AnalyzeItemGraphRequest`, `schema_version: 1`):

| Feld | Required | Typ | Constraint |
|---|---|---|---|
| `schema_version` | ja | int `1` |
| `task_id` | ja | str non-empty |
| `item_id` | ja | str non-empty; muss zur Task gehören |
| `analysis` | ja | str | `"DEPENDENCIES"` oder `"IMPACT"` |
| `max_depth` | nein | int | ≥0; Contract-Cap (z. B. 64); Default unbegrenzt-auf-Cap begrenzt |
| `max_nodes` | nein | int | ≥1; Contract-Cap (z. B. 1000); Default = Cap |

**Response:**

```json
{
  "schema_version": 1,
  "ok": true,
  "analysis": "IMPACT",
  "task_id": "…",
  "item_id": "…",
  "results": [
    {"item_id": "…", "distance": 1,
     "path_item_ids": ["…", "…"],
     "path_relationship_ids": ["…"]}
  ],
  "complete": true,
  "evaluated_at_sequence": 15
}
```

- `DEPENDENCIES` → `get_transitive_dependencies`;
  `IMPACT` → `get_transitive_impact`. `results`-Feldname für IMPACT:
  `affected_item_id` statt `item_id` (Core-Shape erhalten, nicht
  umbiegen — oder bewusst vereinheitlichen? **Entscheidung:**
  Core-Shape unverändert lassen, da `DependencyResult`/`ImpactResult`
  sich nur im ID-Feldnamen unterscheiden; Dokumentation führt beide
  Varianten auf).
- `complete=false` ⇒ `results` ist eine **Teilmenge** (Limit-Kappung
  oder nicht-expandierter Frontier) — dokumentiert, kein Fehler.
- Nur ACTIVE-Edges; REVOKED-Beziehungen unsichtbar (Core-Semantik,
  zu dokumentieren).
- Fehler: `TASK_NOT_FOUND`, `ITEM_NOT_FOUND` (Item fehlt oder gehört
  zu anderer Task), `VALIDATION_ERROR` (Limits/Enums), `STORAGE_*`,
  `INTERNAL_ERROR`.

---

## 5. Read-only- und Snapshot-Garantien (alle drei Tools)

- **Read-only:** Alle drei Calls laufen ausschließlich in
  `_read_transaction`; keine `INSERT`/`UPDATE`/`DELETE`, keine Events,
  keine Idempotency-Records. Testpflicht: State-Snapshot vor/nach muss
  identisch sein (Muster: `test_probe_is_read_only`,
  `tests/test_idempotent_replay.py:285-295`).
- **Snapshot:** Jeder Call = ein konsistenter SQLite-Lesemoment
  (`BEGIN`/`COMMIT`, `storage.py:293-309`). `evaluated_at_sequence`
  bindet Task-spezifische Responses an den Watermark des Moments.
  `rsm_list_tasks` hat keinen globalen Watermark — Response trägt
  `consistency: "single_read_snapshot"` als explizite Zusage.
- **Determinismus:** `list_tasks` (Sortierung `(created_at, task_id)`),
  `verify_replay` (vollständig deterministisch), `analyze_item_graph`
  (kanonische BFS-Pfade). Gleiche DB + gleicher Request ⇒ identische
  Response (modulo Zeitstempel-freier Felder — Read-Tools liefern keine
  `created_at`-Generierung).
- **Größenlimits:** `REQUEST_TOO_LARGE` (1 MiB wie bestehend);
  Response-Größen durch `limit`/`max_nodes`-Caps begrenzt.
  `rsm_verify_replay` hat kein Größenlimit — linear in Events,
  dokumentiert.

---

## 6. Fehlersemantik

Wiederverwendung des bestehenden Katalogs — **keine neuen Codes**:

| Tool | Erwartete Codes |
|---|---|
| `rsm_list_tasks` | `VALIDATION_ERROR`, `UNKNOWN_FIELD`, `UNSUPPORTED_SCHEMA_VERSION`, `REQUEST_TOO_LARGE`, `STORAGE_BUSY`, `STORAGE_ERROR`, `INTERNAL_ERROR` |
| `rsm_verify_replay` | + `TASK_NOT_FOUND`, `INTEGRITY_VIOLATION` |
| `rsm_analyze_item_graph` | + `TASK_NOT_FOUND`, `ITEM_NOT_FOUND` |

Read-Tools liefern Fehler als strukturierte Dokumente (Konvention von
`rsm_get_context`), nicht als Transport-Exceptions. `valid`/`checks`-
Matrix ist **nicht** Teil der Read-Responses — sie gehört zum
Submit/Execute-Vertrag.

---

## 7. Performance und Skalierbarkeit

| Tool | Komplexität | Engpass |
|---|---|---|
| `rsm_list_tasks` | O(#Tasks) Scan + Sort | Task-Tabelle ohne `created_at`-Index — bei sehr großen Task-Zahlen (`>10⁴`) Sortierkost; akzeptabel für Phase-10-Umfang, Index optional später |
| `rsm_verify_replay` | O(#Events) + O(#Projektion) | Vollständige History-Replay pro Aufruf; kein Incremental-Vertrag — bewusst einfach |
| `rsm_analyze_item_graph` | O(#Relationships Task) + O(erreichbare Knoten) | Durch `max_nodes`-Cap begrenzt; Adjazenz-Aufbau lädt alle Task-Relationships — bei sehr dichten Tasks memory-bound, aber durch Cap gedeckelt |

Keine Background-Jobs, keine Caches, keine asynchronen Ergebnisse —
alle drei sind synchron im MCP-Request/Response-Zyklus.

---

## 8. Sicherheit und Autoritätsgrenzen

- **Keine neuen Autorisierungen:** Read-Tools gewähren keine
  Schreibrechte; `APPROVED_CONSISTENT`-Semantik unverändert.
- **Information Disclosure:** `list_tasks` exposed `title` und
  Watermarks — im Ein-Agenten-Szenario unkritisch; `trust`-Block
  dokumentiert Agenten-Input. Ein Multi-Tenant-Szenario ist nicht
  vorgesehen (kein Auth-Konzept in RSM).
- **Analyse-Offenlegung:** Graph-Pfade enthalten `relationship_id`s —
  nur Task-interne Referenzen, kein Cross-Task-Leak (Task-Scope
  erzwungen).
- **Replay-Result:** `INTEGRITY_VIOLATION`-Details dürfen keine rohen
  SQLite-Fehler durchreichen (bestehende `_map_storage_error`-
  Konvention einhalten).
- **Keine Vertrauensaufwertung:** Analyse-Ergebnisse sind
  beschreibende Daten, keine Empfehlungen und keine Genehmigungen —
  `limitations`-Hinweise in Responses wo sinnvoll.

---

## 9. Kompatibilität

- **Rückwärtskompatibel:** drei neue Tools, null Änderungen an
  bestehenden vier Tools, am Resource (`rsm://docs/request-contract/v1`
  bleibt URI+MIME stabil; **Inhalt** wird um drei Tool-Sektionen
  erweitert — bestehende Abschnitte unverändert), am Request-/Error-
  Modell, an Core-Mutationen.
- **Contract-Versionen:** `schema_version: 1` für alle neuen Requests;
  `contract_versions`-Block in Responses erhält neue Einträge
  (`list_tasks_request`, `verify_replay_request`,
  `analyze_item_graph_request`), bestehende Keys unverändert.
- **Core-Addition:** `list_tasks()` ist die einzige neue Core-Methode —
  additiv, kein bestehender Pfad berührt. `verify_replay` und
  Graph-Methoden werden unverändert aufgerufen.
- **Agent-Gateway:** drei neue Gateway-Methoden (Read-Pfad analog
  `get_context`: Snapshot laden → Core-Call → Response-Montage),
  kein Validate-/Idempotenz-Pfad.
- **Tests:** neue Suites analog `test_mcp_server.py`/`test_agent.py`;
  Read-only-Nachweis nach `test_probe_is_read_only`-Muster;
  Resource-Content-Test bleibt gültig (File-basiert).

---

## 10. Priorisierte Empfehlung

| Rang | Tool | Wert | Aufwand | Risiko | Phase-10? |
|---|---|---|---|---|---|
| 1 | `rsm_verify_replay` | Hoch (Integritäts-Sichtbarkeit) | Sehr klein (reine Exposition) | Minimal | **Ja** |
| 2 | `rsm_list_tasks` | Hoch (Discovery-Lücke) | Klein (eine additive Core-Methode + Gateway) | Gering | **Ja** |
| 3 | `rsm_analyze_item_graph` | Mittel-Hoch (Analyse vor Transition) | Mittel (Vertragsdesign Limits/Response-Shape) | Gering-mittel (Bounds-Semantik) | **Ja, nach B+A** |
| — | `analyze_conflicts` | — | — | — | **Nein** (Python-Rule-Objekte) |
| — | `evaluate_policy` | — | — | — | **Nein** (Policy-Objekte, eigener Vertrag nötig) |
| — | `simulate_*` | — | — | — | **Nein** (Objekt-Inputs + Snapshot-Typen) |
| — | `analyze_historical_context` | — | — | — | **Nein** (`HistoricalContextObject` nicht MCP-beschaffbar) |
| — | `get_potential_impact_candidates` | — | — | — | **Nein** (durch `IMPACT`+`max_depth=1` abgedeckt; YAGNI) |
| — | Handoff/Proposal-Tool | — | — | — | **Offene Frage** (§3.D) |

**Phase-10-Scope:** `rsm_verify_replay`, `rsm_list_tasks`,
`rsm_analyze_item_graph` — drei kleine, unabhängig testbare
Read-Tools. Implementierung in dieser Reihenfolge (steigende
Vertragskomplexität: B am einfachsten, dann A, dann C).

**Explizit deferred:** Conflict/Policy/Simulation (Objekt-Inputs ohne
JSON-Vertrag), Historical-Context-Analyse, Impact-Candidates,
Task-Lifecycle, Item/Evidence-Revisionsmodell, Authentifizierung,
Notifications.

**Bereits ausreichend exponiert:** Task-Create, Context (CURRENT +
HISTORICAL + Events), Submit/Execute mit allen 7 Operationen,
Idempotenz, `based_on`-Freshness — keine Ergänzung nötig.

---

## 11. Offene Fragen und nicht garantierbare Zusagen

1. **`list_tasks`-Pagination:** Keyset ist best-effort unter
   Parallel-Erstellung — akzeptabel für Ein-Agenten-Szenario?
   Alternative: verzicht auf Pagination v1 (`limit`+`has_more`
   reicht)? **Entscheidung offen.**
2. **`analyze_item_graph`-Defaults:** Sollen fehlende `max_depth`/
   `max_nodes` auf Contract-Defaults oder auf Core-`None` (unbegrenzt)
   abbilden? Empfehlung: Defaults + Caps; **endgültige Werte offen**.
3. **`verify_replay`-Granularität:** Reicht Task-Scope, oder wird
   database-weite Verifikation gewünscht? Task-Scope entspricht dem
   Core-Vertrag; DB-weit wäre neue Core-Funktion. **Task-Scope
   empfohlen.**
4. **Handoff-Externalisierung:** Soll ein dediziertes Proposal-Builder-
   Tool Phase 11+ werden? Erfordert Definition, wer `supporting_rules`
   autorisiert (aktuell: niemand — strukturelle Konsistenz nur).
   **Explizit nicht in Phase 10.**
5. **`title`-Exposure in `list_tasks`:** Agenten-Input ohne
   Längenlimit im Task-Create-Vertrag? `title` ist `str` non-empty —
   faktisch unbegrenzt (Request-Limit 1 MiB deckt es). Trusted-Input-
   Kennzeichnung ausreichend? **Vermutlich ja, dokumentieren.**
6. **Response-`limitations`-Sprache:** Deutsch (Phase-7/8-Konvention)
   oder Englisch (MCP-Contract-Konvention)? **Inkonsistenz im Bestand;
   für neue Read-Tools Englisch empfohlen, Konsistenzfrage global offen.**

**Nicht garantierbar (unabhängig von Phase 10):** Wahrheit von
Inhalten, Korrektheit von Entscheidungen, Authentizität von Events
gegen DB-Schreibzugriffe, Linearisierbarkeit paralleler Requests,
KV-Konsistenz über Tasks hinweg zu einem historischen Zeitpunkt
(nur Single-Read-Snapshot pro Call).

---

## 12. Quellenlage

Alle Aussagen verifiziert gegen:

- `rsm/core.py` — `verify_replay` (1018-1020), `_verify_replay`
  (1083-1103), `_replay_prefix` (1105-1183), Graph-Methoden
  (455-500), `_analysis_adjacency` (160-178), `analyze_conflicts`
  (1022-1035), `reconstruct_historical_context` (1047-1073),
  `_snapshot` (1075-1081), `_read_transaction`-Nutzung.
- `rsm/storage.py` — Schema (19-221), `_read_transaction` (293-309),
  Task-Status-Constraint (25).
- `rsm/traversal.py` — BFS-Kanonik (21-88).
- `rsm/models.py` — `AnalysisResult` (191), `ReplayResult` (200),
  `DependencyResult`/`ImpactResult` (176-188), `ConflictRule` (248),
  `Policy`/`PolicyCondition`/`ActionTemplate` (287-323),
  `SimulatedChange`/`SimulationReport` (507-584), `Approval` (602-615).
- `rsm/agent.py` — Handoff-Parsing und Fingerprint-Recompute
  (1794-1957), `_CORE_EXCEPTION_MAP` (169-179), Check-Matrix.
- `rsm/approval.py` — `validate_approved_proposal` (99-212),
  `_approval_id` (32-46).
- `rsm/policy.py` — `_proposal_content` (1025-1054),
  `_finalize_proposal` (1057-1071), `evaluate_policy` (1299-1343).
- `rsm/canonical.py` — `canonical_json`/`request_hash` (16-23).
- `rsm/simulation.py` — `simulate_changes`/`simulate_proposals`
  (75-139), Read-only-Deklaration (82-87).
- `rsm/conflicts.py` — `prepare_rules` (100-134).
- `tests/test_rsm.py` — Replay-Tampering (159-163),
  Read-Snapshot-Isolation (401-420), Append-only (152-157).
- `tests/test_idempotent_replay.py` — Read-only-Probe (285-315).
- `tests/test_agent.py` — Handoff/P0-1 (1757-1799+).
- `docs/rsm-mcp-request-contract.md` — bestehender Wire-Vertrag.
- `AGENTS.md` — Architekturprinzipien und Nicht-Phase-1-Umfang.

**Verifikationsstatus:** Design-Dokument; keine Implementierung,
keine Codeänderung, keine Commits. Alle zitierten Signaturen und
Verhalten gegen den aktuellen Stand `f4e3deb` geprüft.
