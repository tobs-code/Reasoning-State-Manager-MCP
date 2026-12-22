# AGENTS.MD — Reasoning State Manager (RSM)

Diese Datei ist die verbindliche Arbeits- und Architekturleitlinie für
Coding-Agents, die am RSM-Repository arbeiten. Sie richtet sich ausschließlich
an Agents, die Code, Tests oder Dokumentation dieses Repositories
untersuchen, verändern oder erweitern.

Die Nutzung von RSM durch externe Agenten über MCP ist nicht Gegenstand
dieser Datei. Der entsprechende Vertrag steht in
`docs/rsm-mcp-request-contract.md`.

## 1. Projektidentität und aktueller Stand

RSM ist ein deterministischer State- und Kontrollkernel für
reasoning-basierte Workflows. Er verwaltet Tasks, Items (Fakten,
Hypothesen, Entscheidungen, Constraints, offene Punkte, Anforderungen,
Verifikationen), Evidence,
Evidence-Zuordnungen und typisierte Relationships in einer append-only
Ereignishistorie mit materialisierten Projektionen. Ein LLM oder externer
Agent darf Änderungen vorschlagen; ausschließlich der deterministische Core
entscheidet anhand expliziter Regeln, ob eine Änderung zulässig ist.

Grundlegende Architekturziele (Priorität absteigend):

1. State Integrity
2. Atomicity
3. Deterministic Behavior
4. Idempotency
5. Reconstructability
6. Minimal Complexity
7. Extensibility

Stand: Die Implementierung der Phasen 1 bis 10 ist abgeschlossen und stellt
einen stabilen Meilenstein dar (Meilenstein-Commit `62a079e`). Der
zuletzt verifizierte vollständige Testlauf meldet `1285 passed,
770 subtests` (`python -m pytest tests/`, Python 3.14). Es gibt keine
aktive Entwicklungsphase. Weitere Änderungen erfordern einen konkreten Auftrag,
reproduzierbare Fehler oder nachgewiesene Einschränkungen — keine
spekulative Feature-Erweiterung.

Implementierung, Tests und maßgebliche Spezifikationen sind gemeinsam zu
prüfen. Abweichungen sind als Befund zu behandeln und dürfen nicht durch
eine pauschale Quellenhierarchie aufgelöst werden. Architekturverträge und
explizite Invarianten dürfen nicht allein deshalb als überholt gelten,
weil der aktuelle Code davon abweicht.

## 2. Verbindliche Architekturprinzipien

Diese Invarianten sind im Code und in den Spezifikationen verankert. Sie
dürfen durch Änderungen nicht abgeschwächt werden.

- **Event Log ist die maßgebliche Historie.** `events` ist append-only
  (durch SQLite-Trigger erzwungen: kein UPDATE, kein DELETE). Die
  Reihenfolge ergibt sich ausschließlich aus `event_seq` pro Task,
  niemals aus Zeitstempeln.
- **Projectionen sind abgeleitete Zustände.** Tabellen `tasks`, `items`,
  `evidence`, `item_evidence`, `relationships` sind materialisierte
  Projektionen der Historie. `verify_replay` rekonstruiert den Zustand aus
  den Events und vergleicht ihn mit der gespeicherten Projektion.
- **Der Core kontrolliert alle persistenten Mutationen.**
  `ReasoningStateManager` (`rsm/core.py`) ist die einzige Stelle, die
  fachliche Schreibregeln implementiert. Storage (`rsm/storage.py`) ist ein
  Adapter ohne Domänenentscheidungen; der Gateway orchestriert, mutiert
  aber nie direkt.
- **Mutationen sind atomar.** Jede Schreiboperation läuft in einer
  `BEGIN IMMEDIATE`-Transaktion und committed Projektion, Events und
  Idempotency-Record gemeinsam — oder gar nicht.
- **Idempotenz ist Teil des Schreibvertrags.** Jede Mutation benötigt einen
  `idempotency_key`. Gleicher Key + gleicher kanonischer Request liefert
  die gespeicherte Response; gleicher Key + abweichender Request wirft
  `IdempotencyConflict`. Es entstehen keine doppelten Mutationen oder
  Events.
- **Replay und Idempotenz haben definierte Garantien.** Korrupte oder
  nicht unterstützte Idempotency-Records werden als `IntegrityViolation`
  behandelt, niemals als erfolgreicher Replay.
- **Analysen sind read-only und deterministisch.** Alle Analyse-,
  Rekonstruktions-, Validierungs- und Simulationspfade verändern keinen
  Zustand, schreiben keine Events und erzeugen keine Idempotency-Records.
- **RSM beurteilt keine Wahrheit.** `SUPPORTS`/`CONTRADICTS`/`CONTEXT` sind
  Beziehungen, keine Beweise. RSM verwaltet Status und Provenienz, nicht
  Korrektheit externer Aussagen.
- **Vorschlag, Approval und Ausführung sind getrennte Vorgänge.**
  `propose_transition` ist read-only; `apply_transition` vertraut keinem
  früheren Vorschlag und validiert vollständig erneut. `APPROVED_CONSISTENT`
  ist strukturelle Konsistenz von Handoff-Dokumenten — keine Autorisierung.
- **Keine impliziten Kaskaden.** Keine automatische Konfliktauflösung,
  keine versteckte Statusfortpflanzung, keine impliziten Schreibpfade
  außerhalb der Core-Operationen.

Weitere nachweisbare Invarianten:

- Transitionen sind zentral in `rsm/transitions.py` definiert
  (`TRANSITIONS`, `FINAL_REQUIRING_SUPPORT`, `validate_transition`). Kein
  anderes Modul implementiert eigene Übergangsregeln.
- Item-Content, Item-Metadaten, Evidence-Inhalt und Evidence-Provenance
  sind nach Erstellung unveränderlich (Schema erzwingt `content_revision = 1`).
- Cross-Task-Referenzen sind unzulässig: Compose-Keys und
  `CHECK`-Constraints im Schema plus typisierte Core-Fehler
  (`CrossTaskReferenceError`) sichern Task-Grenzen.
- Zeitstempel werden per injizierbarer `Clock` (`rsm/clock.py`) erzeugt;
  die fachliche Entscheidung darf nicht von Zeit oder Zufall abhängen.
- Fehler werden als typisierte `RSMError`-Subklassen (`rsm/errors.py`)
  propagiert; rohe SQLite-Fehler verlassen die öffentliche API nicht.
  Fehlgeschlagene Schreibvorgänge hinterlassen keinen Teilzustand.

## 3. Komponenten und Verantwortungsgrenzen

Alle Module liegen im Paket `rsm/`.

| Modul | Verantwortung |
|---|---|
| `rsm/core.py` | `ReasoningStateManager` — alle Fachregeln, Validierung, Transitionen, Idempotenz, Replay, Context-Reconstruction, Analyse-Orchestrierung. **Einzige persistente Mutationsinstanz.** |
| `rsm/storage.py` | `SQLiteStore` — Schema, Connection-Konfiguration (WAL, `synchronous=FULL`, `busy_timeout=5000`, Foreign Keys), `transaction()` (`BEGIN IMMEDIATE`), Read-Transaktionen. Keine Fachlogik. |
| `rsm/transitions.py` | Zentrale Transition-Matrix und `validate_transition`. |
| `rsm/models.py` | Datentypen, Enums, Result-Objekte (`Snapshot`, `ContextObject`, `AnalysisResult`, `ConflictReport`, `DecisionReport`, `SimulationReport`, `ReplayResult`, `ReplayRecord`, `TaskListPage`, …). |
| `rsm/errors.py` | Typisierte Fehlerhierarchie (`RSMError` und Subklassen). |
| `rsm/canonical.py` | Kanonische JSON-Serialisierung und Request-Hashing (dependency-frei). |
| `rsm/clock.py` | `Clock`-Protokoll, `SystemClock`, `iso_now`. |
| `rsm/traversal.py` | Reine, deterministische BFS-Graphdurchquerung (bounded, mit Truncation-Gründen). |
| `rsm/conflicts.py` | Read-only Konfliktanalyse über kanonische Snapshots und externe `ConflictRule`-Protokolle. Kein Storage-Zugriff. |
| `rsm/policy.py` | Read-only Policy-Evaluation (`evaluate_policy`) über aufrufergelieferte Snapshots → `DecisionReport` mit `ActionProposal`-Daten. Kein Storage-Zugriff, keine Ausführung. |
| `rsm/simulation.py` | Read-only Dry-Run (`simulate_changes`, `simulate_proposals`) → `SimulationReport`. Kein Storage-Zugriff, keine Freigabe. |
| `rsm/approval.py` | `validate_approved_proposal` — reine 12-Punkte-Handoff-Konsistenzprüfung. Read-only, keine Persistenz. |
| `rsm/agent.py` | `AgentGateway` — Validierungs-, Kontext- und Execute-Fassade für externe Agenten. Orchestriert Core-Methoden innerhalb der Idempotenzklammer; implementiert keine eigene Mutation. Enforcing von `ContextLimits` und Request-Größen. |
| `rsm/mcp_server.py` | Optionaler MCP-Adapter (stdio, FastMCP) — reine Transport-/Übersetzungsschicht zu `AgentGateway`. Keine Fachlogik. |

Write-Pfade (persistente Mutationen) ausschließlich über die Core-Methoden
`create_task`, `add_item`, `add_evidence`, `link_evidence`,
`create_relationship`, `change_relationship`, `revoke_relationship`,
`apply_transition`, `fork_task` — alle mit `idempotency_key`, alle in
`store.transaction()`.

Die Gateway-Methoden `create_task` und `execute_change_request` sind keine
eigenständigen Mutationspfade: sie orchestrieren ausschließlich diese
Core-Methoden innerhalb der Idempotenzklammer (Probe → Gates → Core-Aufruf
→ Read-Back) und enthalten keine eigene Schreiblogik.

Read-only-Pfade (keine Mutation, keine Events, keine Idempotency-Records):
alle übrigen Core-Methoden (`get_*`, `list_*`, `propose_transition`,
`verify_replay`, `reconstruct_*`, `analyze_*`, `validate_change`,
`idempotent_replay`, `get_snapshot`, `get_events`, `get_fork_provenance`)
sowie die
Gateway-Methoden `get_context`, `submit_change_request`, `verify_replay`,
`list_tasks`, `analyze_item_graph`, `analyze_coverage`,
`analyze_dependency_validity`, `analyze_coverage_completeness` und die freien, storage-freien
Funktionen `evaluate_policy`, `simulate_changes`, `simulate_proposals`,
`validate_approved_proposal`.

## 4. Technische Garantien und Grenzen

Dokumentiert ist nur, was Code und Tests belegen. Keine Garantie darf
stärker formuliert werden, als sie technisch nachgewiesen ist.

**Garantien:**

- Atomarität: Projektion + Events + Idempotency-Record committen gemeinsam
  oder gar nicht (getestet inkl. Crash-Szenarien auf Datei-SQLite).
- Idempotenz pro `(operation, idempotency_key)`: gleicher kanonischer
  Request → gespeicherte Response; abweichender Request →
  `IdempotencyConflict`. Der Request-Hash basiert auf dem kanonischen
  Core-Request (`_core_request_*`-Builder), nicht auf rohen JSON-Bytes.
- Determinismus der Übergänge: nur in `transitions.py` definierte
  Übergänge; `apply_transition` prüft `expected_version` und validiert
  vollständig neu.
- Append-only Events mit monotone `event_seq` pro Task, Eindeutigkeit
  `(task_id, event_seq)`, `schema_version` im Payload.
- `verify_replay` rekonstruiert aus dem Event Log und vergleicht mit der
  Projektion; Inkonsistenzen werden als `IntegrityViolation` geworfen
  (kein stilles `consistent: false`, keine Auto-Reparatur).
- Read-only-Pfade erzeugen keine Events und keine Idempotency-Records.

**Explizite Nicht-Garantien:**

- **Kein Concurrent Coalescing:** konkurrierende Core-Schreibtransaktionen
  werden durch SQLite `BEGIN IMMEDIATE` serialisiert. Daraus folgt kein
  Single-Flight- oder Concurrent-Coalescing-Verhalten auf Gateway-Ebene;
  beide Caller können `executed: true` sehen.
- **Keine Gateway-Linearizierbarkeit:** Snapshot-Lesevorgänge und
  Gate-Auswertung sind nicht gegen konkurrierende Commits linearisiert;
  Korrektheit entsteht über die Idempotenz-Probes und die atomaren
  Core-Prüfungen.
- **`executed`/`replayed`-Semantik:** `replayed: true` bedeutet, dass die
  gespeicherte Response zurückgegeben wurde. `executed: true` bedeutet
  nicht zwingend, dass *dieser* Aufruf mutiert hat — ein paralleler
  identischer Request kann bereits committet haben. `executed: null` bei
  `COMMIT_OUTCOME_UNKNOWN` heißt: der Commit-Ausgang ist unbekannt; Retry
  nur mit demselben Key und identischem Request, niemals mit neuem Key.
- **`APPROVED_CONSISTENT` ist keine Autorisierung:** die Handoff-Prüfung
  belegt nur strukturelle Konsistenz der eingereichten Dokumente.
  Authentifizierung und Autorisierung liegen außerhalb von RSM.
- **MCP-Transport:** nur stdio, kein Netzwerk-Listener, keine
  Authentifizierung/Autorisierung auf Transportebene. Schutzmechanismen
  sind ausschließlich Gateway-Validierung und `ContextLimits`.
- **`list_tasks`-Pagination:** Keyset über `(created_at, task_id)`.
  Innerhalb jeder Seite gilt die Sortierung; über Seiten hinweg gibt es
  keinen stabilen Snapshot — Tasks können zwischen Seiten erscheinen oder
  fehlen.
  Der Cursor ist ein opaker Positionsmarker und muss unverändert
  zurückgegeben werden.
- **Graph-Analyse:** nur `ACTIVE`-Relationships; `DEPENDENCIES` folgt
  `DEPENDS_ON`/`REQUIRES` vorwärts, `IMPACT` folgt diesen rückwärts plus
  `RELATES_TO`/`CONTRADICTS` symmetrisch. `VERIFIES` ist ein gültiger
  Relationship-Typ (Storage, Events, Replay, Fork), wird aber in keiner
  generischen Graph-Analyse traversiert — nur die Core-Analyse
  `analyze_coverage_completeness` wertet es aus
  (`docs/rsm-coverage-completeness-spec.md`). Begrenzt durch `max_depth`/
  `max_nodes` (Gateway: `max_depth` ≤ 1000, Default 64; `max_nodes` ≤ 1000,
  Default 500); `complete: false` mit `incomplete_reasons` signalisiert
  Truncation. Ergebnisse sind strukturelle Erreichbarkeit, keine
  Kausal- oder Wahrheitsaussage.
- **`verify_replay`-Reichweite:** prüft Event-Kontiguität,
  Payload-Verträge, Aggregat-Lebenszyklen und Projektion-Gleichheit —
  keine inhaltliche Wahrheit, keine externen Evidenz-Validität.
- **Crash-Sicherheit:** getestet auf Prozess-Abbruch-Ebene mit
  datei-basierter SQLite (WAL, `synchronous=FULL`). Keine Garantien für
  OS-/Hardware-Ausfälle oder Power-Loss-Szenarien jenseits der
  SQLite-Semantik.
- **Unveränderliche Inhalte ohne Revisionsmodell:** Item-Content,
  Item-Metadaten, Evidence-Inhalt und Evidence-Provenance sind nach
  Erstellung unveränderlich (Schema erzwingt `content_revision = 1`). Ein
  eigenständiges Revisionsmodell für Inhaltsänderungen existiert nicht.
- **Keine Versionierungsgarantie für gespeicherte Legacy-Responses:** alte
  Idempotency-Records ohne versionierten Wrapper sind lesbar
  (`executed_at_sequence = None`), aber nicht erweiterbar.

## 5. Regeln für Coding-Agents

Verbindliche Arbeitsregeln:

1. Untersuche Repository, relevante Implementierung und Tests, bevor du
   etwas änderst. Verlasse dich nicht auf alte Dokumente oder Berichte.
2. Respektiere die bestehende Architektur und öffentliche Schnittstellen.
   Keine stillschweigenden Vertragsänderungen.
3. Halte Änderungen klein und zielgerichtet. Keine nicht beauftragten
   Features, keine Architekturumbauten, keine spekulativen Erweiterungen.
4. Sichere bestehende Invarianten durch gezielte Tests ab — ergänze oder
   schreibe Tests, wo sie fehlen.
5. Schreibe oder erweitere Tests bevorzugt vor oder zusammen mit der
   Implementierung (Red-Green-Refactor, wo praktikabel).
6. Entferne oder schwäche keine Tests, nur damit eine Implementierung
   grün wird. Ein erwarteter Negativpfad ist ein Feature.
7. Teste Fehlerzustände und negative Pfade ausdrücklich: ungültige
   Transitionen, veraltete Versionen, fehlende/unbekannte Evidence,
   Cross-Task-Referenzen, Idempotency-Konflikte, fehlerhafte Payloads,
   konkurrierende Requests.
8. Erhalte Determinismus, Atomarität und Read-only-Garantien. Keine
   versteckten Seiteneffekte, keine alternativen Mutationspfade, keine
   direkten SQL- oder Connection-Zugriffe außerhalb der
   `SQLiteStore`-Abstraktion. Fachliche Schreibentscheidungen werden
   ausschließlich im Core getroffen.
9. Lass externe Agenten/LLMs nicht direkt mit Core-Mutationen umgehen —
   alle Agent-Zugriffe laufen über `AgentGateway` und den Request-Vertrag.
10. Keine Performance-Optimierung ohne Messung (siehe `benchmarks/`) und
    nachvollziehbare Begründung.
11. Keine unnötigen Abhängigkeiten. Der Core hat bewusst keine
    Drittanbieter-Abhängigkeiten (Standardbibliothek, Python 3.11+).
12. Synchronisiere Dokumentation bei tatsächlichen Vertragsänderungen
    (`README.md`, `docs/rsm-mcp-request-contract.md`,
    `docs/rsm-agent-execution-architecture.md` und betroffene
    Phasenspezifikationen). Historische Phase-Dokumente werden nicht
    stillschweigend umgeschrieben.
13. Übernimm keine historisch dokumentierten Garantien, die der aktuelle
    Code nicht mehr oder noch nicht einlöst — prüfe immer den Ist-Stand.

## 6. Test- und Verifikationspflichten

Bei jeder Änderung ist zu prüfen:

- **Gezielte Tests** für den geänderten Bereich (nächster Test-Lauf nach
  der Änderung).
- **Relevante Regressionstests** der benachbarten Funktionalität.
- **Vollständige Suite** `python -m pytest tests/` — zuletzt verifizierter
  Lauf: `1285 passed, 770 subtests` (Python 3.14) — soweit Umfang und
  Umgebung es zulassen.
  `benchmarks/test_datasets.py` (68 Tests) ist eine separate Suite für
  Benchmark-Generatoren.
- **`git diff --check`** auf das Ergebnis.
- **Review des finalen Diffs** auf unbeabsichtigte Änderungen.
- **Konsistenzprüfung** Dokumentation ↔ Implementierung bei
  Vertragsänderungen.

Berichtspflicht: Testergebnisse sind exakt so wiederzugeben, wie sie
ausgeführt wurden. Ein Test, der nicht gelaufen ist, darf nicht als
bestanden dargestellt werden. Teilverifikation ist als solche zu
deklarieren, nicht als vollständiger Audit.

## 7. Abschlussbericht

Nach Abschluss eines Arbeitsschritts ist ein knapper, nachvollziehbarer
Bericht zu liefern:

1. Geänderte Dateien.
2. Inhaltliche Änderungen.
3. Ausgeführte Tests und tatsächliche Ergebnisse (inkl. Messwerten, wo
   relevant).
4. Nicht ausgeführte Prüfungen.
5. Verbleibende Einschränkungen oder Unsicherheiten.
6. Commit-Hash, falls ein Commit erstellt wurde.

Ein Commit darf nur erstellt werden, wenn der konkrete Auftrag dies
erlaubt oder ausdrücklich verlangt. Ohne Auftrag: keine Commits, kein
Push.

## 8. Referenzen

- `README.md` — Projektüberblick, Anwendungsfälle, Fähigkeiten, Einstieg
- `docs/rsm-agent-execution-architecture.md` — Gateway-, Idempotenz- und
  Execute-Architektur
- `docs/rsm-mcp-request-contract.md` — verbindlicher Request-/Response-
  Vertrag für externe MCP-Nutzer (nicht Gegenstand dieser Datei)
- `docs/rsm-mcp-execute-integration.md` — MCP-Adapter-Vertrag
- `docs/rsm-phase-*-draft.md`, `docs/rsm-phase-*-final.md` —
  Phasenspezifikationen (historisch, wo sie der aktuellen Implementierung
  widersprechen, gilt der Code)
- `benchmarks/README.md` — Performance-Mess-Harness
