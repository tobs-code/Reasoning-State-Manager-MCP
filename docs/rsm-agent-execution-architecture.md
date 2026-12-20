# RSM – Agent Execution Architecture: Validierung, Freigabe und Ausführung

Stand: **Design-Spezifikation (historisch) + Implementierungsstatus-Nachtrag
(§18).** Ursprünglicher Code-Stand bei Erstellung: `28565ab` (master).
Implementiert und committed: Pakete A (`e3993b0`…`7b6a64c`), B (`31f7bf3`),
C (`99c06c3`); aktueller HEAD `99c06c3`.
Grundlage: Capability-Audit, Agent-Lifecycle-Spezifikation und vier verbindliche
Korrekturrunden (Idempotenz-Replay-Reihenfolge, operationsbezogener TOCTOU-Nachweis,
`based_on`-Semantik, parallele Idempotenz/Race-Condition). Alle Aussagen sind auf
konkrete Codepfade zurückführbar.

> **Wichtiger Hinweis zur Lesart:** Die Abschnitte 1–17 dokumentieren den
> Design-Prozess und die Spezifikation zum Audit-Zeitpunkt. Aussagen der Form
> „fehlt", „nicht implementiert" oder „geplant" beziehen sich auf den
> damaligen Code-Stand `28565ab` und sind heute teilweise überholt. Der
> verbindliche Ist-Stand steht in §18; bei Abweichungen zwischen Spec-Text
> und Code ist der Code maßgeblich.

---

## 1. Executive Summary

Der Ist-Zustand ist zweigeteilt: **Validierung ist vollständig service-fähig**
(`submit_change_request` mit 12-stufiger Check-Matrix, Freshness, Handoff), aber
**kein Ausführungspfad existiert** — `execution_envelope` ist ein Dokument, keine
Brücke. Der Core besitzt jedoch nearly alle Ausführungsgarantien bereits
**innerhalb seiner Schreibtransaktionen**: Idempotenzprüfung als erste Operation,
autoritative Entities-/Versions-/Duplikat-/Evidence-Prüfungen, atomare Events.

Die zentrale Korrektur dieses Dokuments: **Ein Execute-Request darf niemals durch
eine vorangehende Gateway-Validierung blockiert werden, bevor die Core-Idempotenz
reagieren konnte — auch nicht im Parallelfall.** Der endgültige Entwurf verwendet
daher eine **Idempotenzklammer**: lesender Replay-Probe vor den Gates (schneller
Pfad), **Probe 2 bei jedem Abbruch zwischen Probe 1 und dem Core-Aufruf**
(Ablehnung, früher Return, Exception) und autoritatives `_idempotent`
innerhalb der Core-Schreibtransaktion. Nur eine neue Core-Fähigkeit
ist erforderlich — der lesende `idempotent_replay`-Probe; keine neue
Mutations-Transaktionslogik, kein Claim-Mechanismus.

**Empfehlung: Variante D (Idempotenzklammer)** — Execute = Probe →
Freshness/Validierung/Handoff-Gates → *bei jedem Abbruch: Probe 2* → autoritativer
Core-Aufruf (der seinerseits idempotent-first, validierend und atomar mutiert).
Die fünf Vorgänge (Erstellen/Vorschlagen/Validieren/Freigeben/Ausführen) bleiben
über getrennte Tools und Response-Flags sauber getrennt.

---

## 2. Tatsächlicher Ist-Zustand (verifiziert)

| Komponente | Status | Beleg |
|---|---|---|
| `submit_change_request` | implementiert, **validiert nur** | `rsm/agent.py:527-647` |
| `execution_envelope` | implementiert als Datenstruktur (operation, core_method, params, suggested_idempotency_key, requires_caller_idempotency_key) | `rsm/agent.py:1054-1069` |
| `validation_id` | berechnet aus request_hash+evaluated_at_sequence — **nicht persistiert, nicht referenzierbar** | `rsm/agent.py:617-625` |
| `_CORE_METHOD`-Mapping | 7 Operationen → Core-Methoden | `rsm/agent.py:115-123` |
| `validate_change` | read-only gegen caller-Snapshot, task-scoped `*_NOT_FOUND` | `rsm/core.py:657-687` |
| Core-Idempotenz | `(operation, idempotency_key)` + `request_hash`; **Replay → gespeicherte Response; Konflikt → `IdempotencyConflict`; atomar in Schreibtransaktion** | `rsm/core.py:1365-1376` |
| Idempotenz-Reihenfolge | **`_idempotent` ist in jeder Mutationsmethode die erste Anweisung innerhalb der Transaktion, vor jeder fachlichen Prüfung** | z. B. `core.py:622, 267, 298, 347, 378` |
| Versionsprüfung | `apply_transition`/`change_relationship`/`revoke_relationship`: `expected_version`-Vergleich + `UPDATE ... WHERE version=?`-Rowcount-Guard **innerhalb** `BEGIN IMMEDIATE` | `core.py:628-638, 355-367, 384-393` |
| `validate_approved_proposal` | 12-stufige **strukturelle** Konsistenzprüfung, keine Autorisierung | `rsm/approval.py:99-212` |
| MCP | 2 Tools, reine Weiterleitung, kein Storage-Zugriff | `rsm/mcp_server.py` |
| **Ausführungspfad** | **fehlt vollständig** — weder MCP noch Gateway exponiert eine Execute-Methode | — |

> **Historischer Stand:** Die Tabelle beschreibt den Ist-Zustand zum
> Design-Zeitpunkt (`28565ab`). Heute existieren `execute_change_request`
> (Gateway), `idempotent_replay` (Core), der versionierte Idempotenz-Wrapper
> und drei MCP-Tools — siehe §18.

**Kritisch (damaliger Stand):** Es gibt keinen alternativen Ausführungspfad
außerhalb von MCP — ein externer Agent kann heute nichts persistieren
(abgesehen von der noch nicht als Tool existierenden `create_task`-Capability).

### Idempotenz-Mechanismus im Detail (`core.py:1365-1376`)

```python
row = SELECT request_hash, response_json FROM idempotency_records
      WHERE operation = ? AND idempotency_key = ?
row is None            → None (weiter mit Validierung+Mutation)
request_hash mismatch  → IdempotencyConflict
sonst                  → gespeicherte Response (_loads)
```

- Gebunden an `(operation, idempotency_key)`; der `request_hash` deckt den
  **normalisierten** Request-Inhalt ab (die `request`-Dicts werden pro Operation
  in der jeweiligen Methode gebaut, z. B. `core.py:620, 345, 376`).
- `_save` schreibt Response + Hash **am Ende derselben Transaktion** —
  Mutation, Event und Idempotenz-Record sind atomar.
- `_require_key` verlangt nur nicht-leeren String (`core.py:1413-1415`) —
  kein Längen-/Formatlimit.

---

## 3. Variantenvergleich (final)

| Kriterium | A: Validate→Execute mit Referenz | B: Execute = Validate+Mutate | C: Claim/Lock vor Gates | D: Idempotenzklammer (empfohlen) |
|---|---|---|---|---|
| Konsistenz | schlecht — `validation_id` nicht persistiert | gut | gut | gut |
| Retry nach verlorener Response | nur mit neuem Validierungs-Store | **Defekt:** Pre-Gates können Replay blockieren | gut | **garantiert** — Dreiwert-Probe + Probe 2 + Core-`_idempotent` |
| Parallele identische Requests | offen | **Race (§4.1):** zweiter Request kann an Gates scheitern, bevor Core-Replay greift | serialisiert, aber neuer Lebenszyklus | **genau eine Mutation; Replay-sicher — Concurrent Request Coalescing nicht garantiert (§4.6.1)** |
| TOCTOU | offen | Core-Txn autoritativ | Core-Txn autoritativ | Core-Txn autoritativ + Matrix (§5) |
| Aufwand | hoch | niedrig | hoch (Claim-Tabelle, Lifecycle, Crash-Semantik) | niedrig (Dreiwert-Probe + Probe 2 + Builder-Extraktion) |
| Regressionrisiko | hoch | niedrig | mittel–hoch (neue Persistenzdomäne) | niedrig (keine neue Transaktionslogik) |
| Auditierbarkeit | gut | gut | gut | sehr gut (Replay/Gates/Execute unterscheidbar) |

**Variante A scheidetert** an fehlender Persistenz von `validation_id`.

**Variante B (rein) ist in zwei Schritten widerlegt:** (1) Ein einzelner
Retry nach verlorener Response kann an `based_on`/Handoff/Check-Matrix
scheitern, bevor die Core-Idempotenz reagiert. (2) Selbst mit Probe davor
bleibt die Parallel-Race aus §4.1 bestehen — die Probe allein garantiert keine
Retry-Sicherheit bei konkurrierenden Aufrufen.

**Variante C (Claim)** würde ein zweites Idempotenz-Regime neben
`idempotency_records` erzeugen: Claim-Status, Hash-Bindung, Timeout,
Prozessabbruch und Aufräumsemantik müssten neu spezifiziert und getestet
werden — ohne zusätzliche Garantie, da die atomare Einheit bereits die
Core-Schreibtransaktion ist. Aufwand und Risiko stehen in keinem Verhältnis.

**Variante D** schließt die Race mit der kleinsten Änderung: Der Probe ist
read-only und billig; die Probe 2 läuft auf jedem Abbruchpfad zwischen
Probe 1 und Core-Aufruf; die
autoritative Entscheidung bleibt im Core. Beweis in §4.

---

## 4. Korrektur 1 — Idempotenz: Replay vor Validierung, auch bei Parallelität

### 4.1 Problem 1 — Retry nach verlorener Response (sequentiell)

Der bestehende Core löst das Problem **intern bereits korrekt**: Jede
Mutationsmethode ruft `_idempotent` als erste Anweisung **innerhalb** ihrer
`BEGIN IMMEDIATE`-Transaktion auf — vor jeder Validierung. Ein direkt an die
Core-Methode gerichteter Retry liefert garantiert die Original-Response.

Der Defekt entsteht ausschließlich auf Gateway-Ebene: Führt `execute` vor dem
Core-Aufruf `based_on`-Freshness, `validate_change` oder die Handoff-Prüfung
aus, können diese Gates einen Replay blockieren, obwohl die Mutation längst
erfolgreich war — z. B. schlägt die Handoff-Prüfung fehl, weil
`approval.snapshot_sequence != task.last_event_seq` weitergerückt ist, oder
`based_on` ist stale. **Eine Idempotenzprüfung darf nie durch eine vorherige
fachliche Gate-Prüfung verdeckt werden.**

### 4.2 Problem 2 — Race bei parallelen identischen Requests

Konkret analysiertes Szenario (Variante A: Probe → unveränderte Gates → Core):

```
A und B: gleicher Task, gleiche Operation, gleicher Key, gleicher Request-Inhalt
1. A und B: idempotent_replay → beide NO_REPLAY
2. A: Gates bestehen → Core-Mutation committed (Record + Response persistiert)
3. B: based_on-Gate → STALE (Watermark durch A weitergerückt)
   → B bricht mit STALE_CONTEXT ab, BEVOR Core-Replay greift
```

Ergebnis: B erhält einen Validierungsfehler, obwohl derselbe Request erfolgreich
persistiert wurde. **Variante A ist damit nicht retry-sicher** und wird
abgelehnt — genau wie gefordert.

### 4.3 Entscheidende Code-Fakten

| Fakt | Beleg |
|---|---|
| Schreibtransaktionen sind `BEGIN IMMEDIATE` — ein Schreiber blockiert andere | `storage.py:275-277` |
| `busy_timeout = 5000` begrenzt Warten; `StorageBusy` bei Überschreitung | `storage.py:245` |
| `_idempotent` läuft als erste Anweisung **innerhalb** jeder Schreibtransaktion, vor jeder fachlichen Prüfung | `core.py:622, 267, 298, 347, 378` |
| `_save` persistiert Mutation + Event + Idempotenz-Record atomar am Transaktionsende | `core.py:1373-1376` |
| Lesende Probe (`_read_transaction`, deferred `BEGIN`) sieht alle committeten Records | `storage.py:293-296` |
| `request_hash` deckt den normalisierten Request-Inhalt ab | `core.py` je Methode |

**Konsequenz:** Ein Idempotenz-Record ist genau dann sichtbar, wenn die
zugehörige Mutation committet ist — beides geschieht atomar. Es gibt keinen
Zustand „Mutation committet, Record fehlt" oder umgekehrt.

### 4.4 Varianten im Detail

- **Variante A (Probe + unveränderter Ablauf):** widerlegt durch §4.2.
- **Variante B (atomarer Core-Ausführungspfad):** Würde bedeuten, die acht
  Mutationsmethoden entweder zu duplizieren oder in transaktions-interne
  Funktionen zu refaktorieren, damit Idempotenz → fachliche Validierung →
  Mutation in einem aufrufbaren Block liegen. `store.transaction()` ist nicht
  reentrant (`BEGIN IMMEDIATE` in bereits offener Transaktion würde fehlschlagen
  bzw. einen neuen Transaction-Kontext erfordern). Aufwand: hoch,
  Regressionsfläche: alle acht Operationen. **Nicht erforderlich**, weil die
  Komposition aus Probe + Probe 2 + `_idempotent`-first dieselben Garantien
  mit deutlich kleinerer Änderung erreicht.
- **Variante C (Claim/Lock):** Ein vor die Gates geschobener atomarer Claim auf
  `(operation, key)` müsste Statusmodell (CLAIMED/COMMITTED/FAILED),
  Hash-Bindung, Crash-Recovery (Claim ohne Commit → wem gehört er?), Timeout und
  bereinigte Freigabe definieren. Er würde `idempotency_records` duplizieren und
  eine zweite, komplexere Idempotenzdomäne erzeugen. Ein Claim darf niemals
  „ausgeführt" bedeuten, bevor die Mutation committet ist — damit bleibt der
  Claim immer hinter dem eigentlichen Commit zurück, und der Commit bleibt die
  autoritative Stelle. **Zusätzlicher Aufwand ohne Zusatzgarantie — abgelehnt.**
- **Variante D (Idempotenzklammer):** Dreiwert-Probe vor den Gates UND
  Probe 2 auf **jedem** Abbruchpfad zwischen Probe 1 und dem Core-Aufruf
  (Ablehnung, früher Return, Exception), plus autoritatives `_idempotent`
  im Core-Aufruf.
  Keine neue Transaktionslogik, keine Persistenzänderung, keine doppelte
  Implementierung. **Gewählt.**

### 4.5 Gewählte Architektur — Idempotenzklammer

Verbindlicher Kontrollfluss (normativ):

```text
rsm_execute_change_request(request: str)
  V   _parse_input + _validate_change_request     (Pfad A/B/C, deterministisch)
  V   core_params = _derive_core_fields(req)
  V   key = req["idempotency_key"] oder Server-Default (siehe §7)
      — zwischen Validierung und Probe 1 sind ausschließlich
        deterministische, state-unabhängige Schritte zulässig;
        state-abhängige Beschaffung (z. B. get_snapshot) erst nach Probe 1 —
  1. probe1 = manager.idempotent_replay(op, key, core_request)
       REPLAY_FOUND → Response {replayed:true, result: <stored core response>}
                     (KEINE Gates)
       PROBE_FAILED → Storage-Fehlerdokument; keine Gates, keine Mutation
       NO_REPLAY    → weiter
  2. Gateway-Gates: based_on → Check-Matrix (validate_change) → Handoff
       erfolgreich → 3. Core-Mutation
       Ablehnung oder Exception → Probe 2 (siehe unten)
  3. result = getattr(manager, _CORE_METHOD[op])(
           idempotency_key=key, **core_params)
       → Core-Methode: _idempotent (autoritativ, in Schreibtransaktion)
         → Validierung → Mutation → Event → _save
     Response {executed:true, result, evaluated_at_sequence,
               executed_at_sequence}

Probe 2 (für jeden Abbruch zwischen Probe 1 und dem Core-Aufruf, einheitlich):
  a. probe2 = manager.idempotent_replay(op, key, core_request)
       REPLAY_FOUND → Response {replayed:true, result: <stored>}
                     (statt der Gate-Ablehnung)
       PROBE_FAILED → Storage-Fehlerdokument (statt des Gate-Fehlers)
       NO_REPLAY    → ursprüngliche Gate-Ablehnung/-Exception zurückgeben
       Konflikt    → IdempotencyConflict-Fehlerdokument
```

**Ergebnissemantik der Replay-Probe (normativ):** `idempotent_replay`
unterscheidet genau drei Fälle — `REPLAY_FOUND` (passender Record mit
gleichem `request_hash`, gespeicherte Response vorhanden), `NO_REPLAY`
(kein Record für `(operation, key)`), `PROBE_FAILED` (Prüfung nicht
zuverlässig durchführbar: Storage-Fehler, `busy`, Integritätsfehler beim
Entlesen). Ein Hash-Mismatch bei vorhandenem Record ist **kein**
`NO_REPLAY`, sondern `IdempotencyConflict`. Regeln:

- `REPLAY_FOUND` beendet die Ausführung und liefert die gespeicherte
  Core-Response; es werden keine Gates ausgeführt.
- `NO_REPLAY` erlaubt die Fortsetzung der Gateway-Prüfung.
- `PROBE_FAILED` beendet die Ausführung mit einem strukturierten
  Storage-Fehler (`STORAGE_BUSY`/`STORAGE_ERROR`/`INTERNAL_ERROR`);
  nachgelagerte Gates und die Mutation werden **nicht** ausgeführt.
- `PROBE_FAILED` darf niemals als `NO_REPLAY` interpretiert werden —
  eine nicht durchgeführte Idempotenzprüfung ist kein Beweis für
  Abwesenheit eines Records.
- **Jeder** Abbruchpfad zwischen Probe 1 und dem Core-Aufruf durchläuft
  Probe 2: normale Ablehnungen, frühe Returns und unerwartete Exceptions
  innerhalb der Gate-Region. Ein Probe-Fehler darf nicht durch den
  ursprünglichen Gate-Fehler verdeckt werden.
- Probe 2 verwendet **dieselben** Parameter wie Probe 1: Operationsname,
  Idempotency-Key und Core-Request-Builder/Hash (§4.7).
- Nach Erreichen des Core-Aufrufs ist keine weitere Gateway-Probe
  erforderlich: `_idempotent` prüft innerhalb der Schreibtransaktion
  autoritativ. Nach dem Core-Aufruf können Gateway-Ablehnungen nicht mehr
  maskieren — alle Core-Fehler nach `_idempotent` setzen die Abwesenheit
  eines passenden Records voraus (ein committeter identischer Request
  hätte die gespeicherte Response geliefert, bevor eine fachliche
  Validierung greifen konnte).

### 4.6 Korrektheitsargument für die parallele Idempotenz

Sei R = identischer Request (gleicher operation/key/normalisierter Inhalt ⇒
gleicher Core-`request_hash`, §4.7). Zwei Aufrufe A, B durchlaufen die
Klammer.

- **Fall 1 — R wurde bereits committet, bevor A oder B die erste Probe
  ausführt:** Probe trifft → Replay. Beide erhalten die Original-Response.
- **Fall 2 — R committed während der Gate-Phase von B:** Bs Gates können
  legitimerweise fehlschlagen (Watermark/Approval weitergerückt). Der
  Abbruchpfad führt Probe 2 (`probe2`) aus — der Record ist committet und
  sichtbar → B erhält die Original-Response statt des Gate-Fehlers.
  **Race geschlossen.**
- **Fall 3 — R committed während Bs Gates, aber Bs Gates bestehen trotzdem**
  (z. B. kein `based_on`, Handoff unberührt): B erreicht den Core-Aufruf;
  `_idempotent` innerhalb der Schreibtransaktion findet den Record →
  Original-Response. Genau eine Mutation (die von A).
- **Fall 4 — R ist noch nicht committet, wenn B ablehnt:** Probe 2 →
  `NO_REPLAY` → B erhält den Gate-Fehler. Das ist korrekt: Zu Bs
  Entscheidungspunkt existiert
  keine erfolgreiche Ausführung. Linearisiert sich B am `probe2`-Zeitpunkt und
  A erst später auf seinem Commit, ist die Antwortmenge konsistent —
  Standard-Idempotenz-Semantik (Replay nur für persistierte Erfolge).
- **Fall 5 — Zwilling A schlägt fehl/rollt zurück:** Kein Record → B verhält
  sich wie Fall 4; ein späterer Retry von B führt den Request regulär aus.
  **Kein falscher Erfolgs-Replay.**
- **Fall 6 — Probe-Fehler:** `PROBE_FAILED` auf Probe 1 → Storage-Fehler,
  keine Gates, keine Mutation. `PROBE_FAILED` auf Probe 2 → Storage-Fehler
  **statt** der Gate-Ablehnung. Ein Probe-Fehler wird niemals als
  `NO_REPLAY` behandelt und kann keinen committeten Request verdecken,
  weil der Aufruf vor jeder fachlichen Entscheidung sicher abbricht.
- **Fall 7 — Exception in der Gate-Region** (unerwarteter Fehler →
  `INTERNAL_ERROR`): durchläuft Probe 2 wie jede andere vorzeitige
  Ablehnung. Nur wenn Probe 2 `NO_REPLAY` liefert, wird der ursprüngliche
  Fehler zurückgegeben.

**Warum keine claim-basierte Serialisierung nötig ist:** Die einzige Stelle,
an der „Erfolg" verbucht wird, ist der atomare Core-Commit. Solange jede
Gateway-Ablehnung vor der Rückgabe erneut probt und der Core-Aufruf
idempotent-first ist, kann kein Aufrufer einen Gate-Fehler erhalten, obwohl
der identische Request bereits committet war — es sei denn, der Commit liegt
nach seinem letzten Probe-Zeitpunkt (Fall 4), was linearisiert legitim ist.

### 4.6.1 Garantierte vs. nicht garantierte Semantik

- **Retry-Sicherheit (garantiert):** Eine bereits erfolgreich committete
  Operation wird durch Wiederholung mit demselben Key nicht erneut
  mutiert; der Aufrufer erhält die gespeicherte Original-Response —
  über Probe 1, Probe 2 oder `_idempotent` in der Schreibtransaktion.
- **Concurrent Request Coalescing (nicht garantiert):** Variant D
  garantiert **nicht**, dass alle zeitgleich eintreffenden identischen
  Requests unabhängig von ihrer Interleaving-Reihenfolge dieselbe
  Gateway-Antwort erhalten. Ein Request, der vor dem Commit des Zwillinges
  ablehnt und dessen Probe 2 `NO_REPLAY` liefert, erhält legitim den
  Gate-Fehler — sein späterer Retry liefert dann die gespeicherte
  Response. Das ist Standard-Idempotenz-Semantik, keine getroffene
  Stronger-Guarante. Es wird keine Coalescing-Zusage gemacht.

### 4.7 Erforderliche Core-Änderung (minimal, mechanisch) — Request-Identität

Es existieren zwei verschiedene Hash-Domänen:

1. **Gateway-Request-Hash** — `request_hash(_canonical_request(req))`
   (agent.py:1032-1051): deckt `schema_version`, `operation`, `task_id`,
   `actor`, `fields`, `based_on`, `handoff` ab. Verwendung:
   `validation_id` und Default-Idempotency-Key.
2. **Core-Request-Hash** — `_request_hash(request)` über das
   normalisierte Operations-Request-Dict, das jede Mutationsmethode
   vor `_idempotent` baut (z. B. core.py:227, 296, 345, 376, 620). Er ist
   der in `idempotency_records.request_hash` persistierte Hash und die
   **einzige** für die Idempotenzprüfung relevante Domäne.

**Normative Invariante:** Der Core-Request, dessen Identität die
Replay-Probe prüft, muss strukturell und semantisch identisch mit dem
Core-Request sein, den die anschließende Mutation an `_idempotent`
übergibt. Ein eigener Gateway-Hash darf diese Prüfung nicht ersetzen;
`based_on` und `handoff` sind keine Bestandteile der Core-Request-
Identität und dürfen nicht in den Core-Request-Hash hineingemischt
werden (§8).

Daraus folgt verbindlich:

- Probe und Mutation verwenden **denselben** Core-Request-Builder; die
  Normalisierung wird an **keiner** von zwei Stellen unabhängig
  implementiert.
- Die Extraktion umfasst nicht nur das `request = {...}`-Literal, sondern
  die **vollständige** Param→Request-Pipeline: sämtliche Validierungen
  und Normalisierungen, die in den Methoden aktuell vor dem Request-Bau
  stehen, u. a. `_text`, `_item_type`/`ItemType`-Konvertierung,
  `_json_object`, `_evidence_relation`, `_evidence_locator`,
  `_relationship_text` (inkl. Strip-Verhalten), `_relationship_type`
  (inkl. `upper()`), `tuple(evidence_refs)`, `created_by`-Default aus
  `actor` (agent.py:1024-1028), optionale Felder sowie identische
  Typ- und Default-Semantik (`None`-Defaults, fehlende vs. explizit
  `null`-Felder).
- Die Extraktion bildet ab, welche Normalisierung **pro Operation** vor
  dem Request-Bau tatsächlich wirkt — z. B. hasht `apply_transition`
  `reason` ungestrippt (core.py:620, Validierung erst in
  `_validate_transition` core.py:1435-1444), während
  `create_relationship`/`change_relationship`/`revoke_relationship` die
  per `_relationship_text` gestrippten Werte hashen (core.py:293-296,
  342-345, 374-376). Der Builder gibt exakt das weiter, was die
  jeweilige Methode heute an `_idempotent` übergibt.

`idempotent_replay` ist read-only (`_read_transaction`) und dupliziert
weder Mutation noch Validierung noch eine eigene Normalisierung — es
baut den Core-Request ausschließlich über die geteilten Builder.
Aufwand: niedrig–mittel, Regressionrisiko: niedrig. **Keine neue
Mutationslogik, keine Schemaänderung.** Die bestehende
Idempotenz-Testabdeckung sichert die Extraktion ab; zusätzlich sind
Builder-Identitätstests (Probe-Hash == `_idempotent`-Hash für alle acht
Operationen) Pflicht (§13, Stufe 3).

## 5. Korrektur 2 — TOCTOU: Operationsbezogener Nachweis

### 5.1 Methodik

Drei getrennte Ebenen werden unterschieden:

1. **Gateway-Validierung** gegen gelesenen Snapshot (advisorisch, read-only);
2. **Core-Prüfung innerhalb der Schreibtransaktion** (autoritativ);
3. **Atomare Garantie** der Mutation (Transaktion + Event + Response atomar).

### 5.2 Nachweismatrix (aus Code abgeleitet)

| Kriterium | CREATE_TASK | ADD_ITEM | ADD_EVIDENCE | LINK_EVIDENCE | CREATE_RELATIONSHIP | CHANGE_REL | REVOKE_REL | TRANSITION_ITEM |
|---|---|---|---|---|---|---|---|---|
| Task-Existenz | n/a (erstellt) | `_task` in Txn (core.py:232) | `_task` in Txn (:253) | via item→task (:278) | via endpoints (:308) | via row (:362) | via row (:388) | via row (:632) |
| Task-Zugehörigkeit | n/a | n/a | n/a | `item.task_id==evidence.task_id` + CrossTask (:276) | `source.task_id==target.task_id` (:302) | geerbt aus Row | geerbt | `_validate_refs` task_id (:1438+) |
| Objekt-Existenz | n/a | n/a (erstellt) | n/a | item+evidence in Txn (:270-275) | beide items in Txn (:1283-1291) | row in Txn (:350) | row in Txn (:381) | item row in Txn (:625) |
| Lifecycle-Status | n/a | n/a | n/a | n/a | status='ACTIVE'-Filter in Duplikat-Query (:305) | `status=='ACTIVE'` + Richtungsklasse (:353-358) | `status=='ACTIVE'` (:386) | Matrix via `_validate_transition` (:630,1434+) |
| Erwartete Version | n/a | n/a | n/a | n/a | n/a | `relationship_version`-Vergleich + UPDATE-Guard (:355,365-367) | dto. (:384,391-393) | `version`-Vergleich + UPDATE-Guard (:628,636-638) |
| Duplikatbedingungen | n/a | n/a | n/a | `IntegrityError→DuplicateRelation` (:283-286) | SELECT-Duplikat in Txn (:305-307) | SELECT-Duplikat in Txn (:359-361) | n/a | n/a |
| Referenzierte Evidence | n/a | n/a | n/a | relation-Enum vor Txn (:264) | n/a | n/a | n/a | `_validate_refs`: Existenz+Task+Duplikate in Txn (:631,1427+) |
| Request-/Inhaltsvalidierung | `_require_key`,`_text` vor Txn | `_text`,`_item_type`,`_json_object` vor Txn | dto. + `_evidence_locator` | `_evidence_relation` vor Txn | `_relationship_text`,`_relationship_type` vor Txn | dto. | dto. | `_require_key` vor Txn; Matrix/Reason in Txn |
| **Abdeckung** | **vollständig** | **vollständig** | **vollständig** | **vollständig** | **vollständig** | **vollständig** | **vollständig** | **vollständig** |

### 5.3 Ergebnis

- **Alle acht Operationen sind für die mutationrelevanten Invarianten vollständig
  in der Schreibtransaktion abgesichert.** Es existiert **keine** Operation, für
  die eine autoritative Core-Prüfung fehlen würde.
- Die früher als „Restlücke" genannte Create-Perspektive ist gegenstandslos:
  Items, Evidence und Relationships sind unveränderlich/append-only — es gibt
  kein Löschen, das eine Gateway-Sicht zwischenzeitlich invalidieren könnte.
- **Gateway-Validierung bleibt advisorisch** (Check-Matrix, `based_on`,
  handoff): Sie steuert die *Entscheidung*, nicht die *Integrität*. Scheitert
  sie, wird nicht mutiert; besteht sie, garantiert die Core-Transaktion die
  fachliche Korrektheit unabhängig vom Snapshot-Alter. Die Idempotenzklammer
  (§4.5) stellt sicher, dass eine Advisory-Ablehnung nie einen bereits
  committeten identischen Request verdeckt.
- **`based_on`/Handoff sind Gateway-Semantik**, keine Dateninvarianten — ihre
  Durchsetzung vor der Mutation ist ausreichend, weil sie keine
  racesensitive Zustandsprüfung sind, sondern Provenienz-/Freshness-Policy.
- **Keine neue Core-Transaktionsmethode erforderlich.** Die einzigen
  Core-Änderungen sind der lesende Replay-Probe und die Builder-Extraktion
  (§4.7); Probe 2 ist Gateway-Logik auf demselben Probe-Vertrag.

---

## 6. Korrektur 3 — `based_on`: Fehlende vs. veraltete Referenz

### 6.1 Semantik (verbindlich)

| Fall | Bedingung | Verhalten |
|---|---|---|
| **A: fehlt** | kein `based_on` | Aktuellen Snapshot laden, frisch validieren, Core-Mutation mit autoritativen Prüfungen |
| **B: aktuell** | `kind ∈ {SNAPSHOT, CONTEXT}` und `sequence == evaluated_at_sequence` (task-Watermark) | wie A — explizite Bestätigung |
| **B′: HISTORICAL am Watermark** | `kind == HISTORICAL` und `sequence == watermark` | erlaubt — Zustand identisch zur Projektion; weiter wie A |
| **C: veraltet/unzulässig** | `sequence < watermark` (STALE), `sequence > watermark` (INVALID), oder `kind == HISTORICAL` mit `sequence < watermark` | **keine Ausführung**; strukturiertes RequestError `{code:"STALE_CONTEXT"}` mit `details.current_sequence = evaluated_at` |

### 6.2 Begründung

- **Task-Watermark (`last_event_seq`) reicht aus** als Freshness-Domäne: Er ist
  die einzige Sequence-Ordnung, in der `based_on.sequence` interpretiert wird.
  Weitere Snapshot-Merkmale sind für die Entscheidung nicht nötig.
- `context_id` bleibt **deklarativ** (`NOT_VERIFIABLE`, wie in
  `submit_change_request`): Er kann nicht inhaltlich gegen ein Dokument
  geprüft werden, das nicht gespeichert ist.
- `STALE_CONTEXT` ist ein **neuer Gateway-Error-Code** im RequestError-
  Dokument (`ok:false`) — kein Core-Eingriff. Er gilt nur für
  `execute_change_request`; `submit_change_request`behält seine
  Check-Matrix-Semantik (`STALE`/`NOT_VERIFIABLE` als Check-Ergebnis).
- Es findet **keine** stillschweigende Umdeutung statt: Veralteter `based_on`
  ist ein Fehler, kein „einfach auf aktuell ausführen".

---

## 7. Idempotency-Key-Policy (präzisiert)

| Regel | Semantik |
|---|---|
| Key-Auflösung | `idempotency_key` im Request optional; **Default = `agent:` + request_hash({domain:"rsm.phase8.idem_key.v1", request_hash})** (existierender Envelope-Mechanismus, agent.py:1061-1067) |
| Gleicher Request + gleicher Key | Replay der Original-Response (`_idempotent` → `_loads(response_json)`) |
| Geänderter Request + gleicher Key | `IdempotencyConflict` — kein stiller Override |
| Gleicher Request **ohne** Client-Key | deterministischer Default-Key → **behandelt als Wiederholung desselben Vorgangs** (dokumentiert und beabsichtigt) |
| Client-Key bewusst neu | neue Ausführung, sofern Request-Inhalt neu ist |
| Timeout nach erfolgreicher Mutation | Retry (jeder Key-Weg) liefert Original-Response — agent-sicher |
| Prozessneustart | `idempotency_records` persistiert — Replay funktioniert weiter |
| Parallele identische Requests | **Idempotenzklammer** (§4.5): Probe (REPLAY_FOUND/NO_REPLAY/PROBE_FAILED) + Probe 2 auf **jedem** Abbruchpfad + `_idempotent` in Txn; genau eine Mutation; Replay-sicher, aber **kein** Coalescing — ein Request mit Probe-2-`NO_REPLAY` kann legitim den Gate-Fehler erhalten (§4.6.1) |
| `idempotency_key` als Request-Feld | `_CHANGE_REQUEST_FIELDS` (agent.py:216-224) wird um `idempotency_key` (optional, `str`) ergänzt. Parsing, Validierung, Probe 1/Probe 2 und Core-Aufruf verwenden **denselben** aufgelösten Schlüssel; der Schlüssel wird durch keine Normalisierung verändert. Fehlt der Schlüssel → deterministischer Default (oben). Ein ungültiger Schlüssel wird deterministisch **vor** Probe 1 abgelehnt — ein committeter identischer Request kann dadurch nicht maskiert werden, weil ein erfolgreich committeter Request diesen Fehlerzustand nie hatte |
| Key-Format | `_require_key`: nicht-leerer String. **Empfehlung:** Gateway begrenzt optional auf z. B. 256 Zeichen — kosmetisch, nicht integrationskritisch |

**Keine zweite Idempotenzschicht:** Probe und Mutation nutzen denselben
`(operation, key, request_hash)`-Vertrag; der Server-Default ist deterministisch
und kollisionssicher je Request-Inhalt (request_hash deckt schema_version,
operation, task_id, actor, fields inkl. based_on/handoff ab —
`_canonical_request`, agent.py:1032-1051). **Zu unterscheiden:** Dieser
Gateway-Hash ist die Domäne für `validation_id` und den Default-Key; die
Idempotenzprüfung selbst läuft auf der **Core-Request-Hash**-Domäne
(normalisiertes Operations-Request-Dict, §4.7). `based_on` und `handoff`
sind keine Bestandteile der Core-Request-Identität — zwei Requests mit
gleichem Kernoperationsinhalt und gleichem Key können denselben
Idempotenz-Record treffen, auch wenn sie sich in `based_on`/`handoff`
unterscheiden. Diese Semantik ist beabsichtigt und im API-Vertrag
sichtbar (§8).

---

## 8. Execute-Response und Fehlerverhalten (vollständig)

```json
{
  "schema_version": 1,
  "contract_versions": {"change_request": 1, "execution": 1, "error_codes": 1},
  "validation_id": "validation:…",
  "request_hash": "…",
  "operation": "…", "task_id": "…",
  "executed": true|false,
  "replayed": true|false,
  "idempotency_key": "…",
  "evaluated_at_sequence": 123,
  "executed_at_sequence": 124,
  "result": { …Core-Response… } | null,
  "validation": { …Check-Matrix wie submit_change_request… } | null,
  "error": { "code": "…", "message": "…", "details": {} } | null
}
```

| Situation | `executed` | `replayed` | Fehlercode / Ergebnis | Retry-Verhalten |
|---|---|---|---|---|
| Syntaktisch ungültig (Pfad A) | false | false | RequestError `VALIDATION_ERROR`/`REQUEST_TOO_LARGE` | Request korrigieren |
| `based_on` fehlt, alles ok | true | false | Core-Response + Result | — |
| `based_on` aktuell | true | false | dto. | — |
| `based_on` veraltet/unzulässig | false | false* | `STALE_CONTEXT` + `current_sequence` | *vor Rückgabe Probe 2: bei inzwischen committetem Zwilling → `replayed:true` statt Fehler |
| Replay (Probe-1-Treffer) | false | **true** | Original-`result` unverändert | — |
| Replay (Probe-2-Treffer nach Gate-Ablehnung/Exception) | false | **true** | Original-`result` unverändert | — |
| Replay (Race in Core-Txn) | true | false* | identische Core-Response | *Flag-Einschränkung §4.6.1/§14.2 |
| Probe-Fehler (Probe 1 oder 2) | false | false | `STORAGE_BUSY`/`STORAGE_ERROR`/`INTERNAL_ERROR` — **niemals** `NO_REPLAY`-Behandlung, keine Gates/Mutation nach Probe-1-Fehler | retry mit gleichem Key — Replay-sicher |
| Idempotenzkonflikt (Key, anderer Request) | false | false | `IDEMPOTENCY_CONFLICT` | mit neuem Key |
| Fachlich ungültig (Check-Matrix FAIL) | false | false* | `validation.checks` + `valid:false` | *Probe 2 zuerst; nur bei `NO_REPLAY` der Check-Fehler |
| Handoff REJECTED | false | false* | `handoff_result:"REJECTED"` + error_code | *dto. (Probe 2 zuerst); Approval neu ausstellen |
| Core-Validierungsfehler (VersionConflict, InvalidTransition, Duplicate…) | false | false | gemapptes RequestError (`VERSION_CONFLICT`, …) | mit neuem Stand neu validieren |
| Storage-Fehler | false | false | `STORAGE_BUSY`/`STORAGE_ERROR` | retry mit gleichem Key — Replay-sicher |
| Interner Fehler | false | false | `INTERNAL_ERROR` | retry mit gleichem Key |

**Garantie:** Kein Fehlerfall hinterlässt Teilmutation — Core-Transaktionen sind
atomar; der Gateway mutiert nie direkt. `replayed:true` liefert die
gespeicherte Original-Response byte-identisch (durch `_loads` des
`response_json`-Blobs). Ein Replay ist die Rückgabe der **ursprünglichen
Core-Response**, keine neu berechnete Ausführung.

**Core-Identität vs. Gateway-Metadaten (normativ):** `based_on` und
`handoff` sind **keine** Bestandteile der Core-Request-Identität
(normalisiertes Operations-Request-Dict, §4.7). Zwei Requests mit
identischem Kernoperationsinhalt und identischem Idempotency-Key können
denselben Core-Idempotenz-Record treffen, auch wenn sie sich in
`based_on`/`handoff` unterscheiden — die gespeicherte Response wird dann
unverändert zurückgegeben. Gateway-Metadaten werden zu keinem Zeitpunkt
in den Core-Request-Hash hineingemischt.

**Trennung gespeicherte Core-Response vs. Gateway-Metadaten:** Der in
`idempotency_records.response_json` persistierte Blob ist die **unveränderliche
Core-Response** — er enthält weder `replayed`-Flag noch Gateway-Sequenzen.
`replayed`, `evaluated_at_sequence`, `executed_at_sequence` und das
Response-Envelope sind **Gateway-Metadaten**, die pro Aufruf frisch gesetzt
werden; die Gateway-Response muss daher nicht byte-identisch zur Core-Response
sein. Bei Replay ist `result` byte-identisch zur Original-Core-Response;
`executed_at_sequence` bezeichnet bei Replay die Sequenz des ursprünglichen
Commits, sofern sie aus der gespeicherten Response ableitbar ist — sonst den
damals aktuellen Watermark (Details: offener Punkt §14).

> **Umsetzungs-Klarstellung (nach Implementierung):** Die gewählte Lösung
> (§14.8, Plan OQ-1) ist der versionierte `response_json`-Wrapper
> (`rsm-idem-response` v2): v2-Records liefern die gespeicherte
> `executed_at_sequence`; **Legacy-Records ohne Wrapper liefern `null`**.
> Es gibt **keinen** Rückgriff auf den aktuellen Watermark — die obige
> Watermark-Formulierung ist historischer Spec-Text und wurde nicht
> implementiert.

---

## 9. Approval-Bewertung (unverändert gültig)

`validate_approved_proposal` prüft **ausschließlich strukturelle Konsistenz**
(Fingerprint, ID, Scope, Snapshot-Gleichheit, Transition-Matrix) — keine
Authentifizierung, keine Berechtigung, kein Persistenzbeleg. Ein Approval-Dokument
repräsentiert **keine echte Autorisierung**.

- **v1 (empfohlen):** alle 7 Operationen autonom ausführbar, kein Approval-Gate;
  fachliche Freigabe bleibt über Reason/Evidence und Change-Requests dokumentiert.
- **v1.1 (optional):** `TRANSITION_ITEM` in finale Status (`CONFIRMED`, `REJECTED`,
  `INVALIDATED`, `RESOLVED` — `FINAL_REQUIRING_SUPPORT`) approval-pflichtig
  konfigurierbar; Handoff-Struktur auf execute übertragbar.
- Echte Autorisierung erfordert externen Identitäts-/Policy-Layer — nicht
  implizierbar, nicht Teil des RSM.

---

## 10. Operations- und Ausführungsrechte-Matrix

| Operation | Core-Methode | Versionsprüfung (in Txn) | Idempotenz | Event | Approval v1 | Risiko |
|---|---|---|---|---|---|---|
| ADD_ITEM | `add_item` | n/a | ja | ITEM_CREATED | nein | niedrig |
| ADD_EVIDENCE | `add_evidence` | n/a | ja | EVIDENCE_CREATED | nein | niedrig |
| LINK_EVIDENCE | `link_evidence` | Duplikat in Txn | ja | ITEM_EVIDENCE_LINKED | nein | niedrig |
| CREATE_RELATIONSHIP | `create_relationship` | Duplikat in Txn | ja | RELATIONSHIP_CREATED | nein | niedrig |
| CHANGE_RELATIONSHIP | `change_relationship` | `expected_version` + Guard | ja | RELATIONSHIP_CHANGED | nein | mittel |
| REVOKE_RELATIONSHIP | `revoke_relationship` | `expected_version` + Guard | ja | RELATIONSHIP_REVOKED | nein | mittel |
| TRANSITION_ITEM | `apply_transition` | `expected_version` + Matrix + Evidence-Refs | ja | ITEM_TRANSITIONED | optional (finale Status) | hoch (fachlich) |
| CREATE_TASK | `create_task` | n/a | ja | TASK_CREATED | nein | niedrig — **eigene Operation außerhalb der 7**; MCP-Tool `rsm_create_task`, Gateway-Methode erforderlich |

---

## 11. Überarbeitete MCP-Tool-Matrix

| Tool | Zweck | Status | Zugriff | Request-Kern | Priorität / Stufe |
|---|---|---|---|---|---|
| `rsm_create_task` | Task anlegen | GW neu, Core ja | Mutation | `{title, idempotency_key}` | **P0 / S1** |
| `rsm_list_tasks` | Discovery | **Core+GW neu** | read-only | `{status?, limit?}` | **P0 / S1** |
| `rsm_get_context` | Kontext C/H | vorhanden | read-only | ContextRequest-Doc | **P0 / S1** |
| `rsm_get_snapshot` | Projektion | GW neu, Core ja | read-only | `{task_id}` | **P0 / S1** |
| `rsm_submit_change_request` | Validieren+Handoff | vorhanden | read-only | ChangeRequest-Doc | **P0 / S2** |
| `rsm_execute_change_request` | Kontrollierte Mutation | **GW neu + Core-Probe** (Idempotenzklammer §4.5) | Mutation | ChangeRequest-Doc + `idempotency_key?` + `based_on?` + `handoff?` | **P0 / S3** |
| `rsm_propose_transition` | Transition-Check | GW neu, Core ja | read-only | `{item_id, target_status, reason, evidence_refs?}` | P1 / S2 |
| `rsm_query_events` | Historie | GW neu, Core ja | read-only | `{task_id, item_id?, after_sequence?, limit?}` | P1 / S2 |
| `rsm_analyze` | Dependency/Impact | GW neu, Core ja | read-only | `{task_id, item_id, analysis, max_depth?, max_nodes?, as_of_sequence?}` | P1 / S4 |
| `rsm_verify_replay` | Integrität | GW neu, Core ja | read-only | `{task_id}` | P1 / S4 |
| `rsm_simulate` | Dry-Run | Fassade neu, pure ja | read-only | Policy-Input-Modell offen | P2 / S4 |
| `rsm_evaluate_policy` | Policy-Report | Fassade neu, pure ja | read-only | dto. | P2 / S4 |

**Execute-Response:** siehe §8. MCP bleibt reiner Adapter (`request: str` →
Gateway-Methode → serialisierte Antwort); alle fachlichen Gates liegen im
Gateway, alle autoritativen Prüfungen im Core.

> **Ist-Stand:** `rsm_execute_change_request` ist implementiert
> (`99c06c3`); `rsm_get_context` und `rsm_submit_change_request` existieren
> seit Phase 8. Alle übrigen gelisteten Tools sind **nicht** implementiert.
> Die drei vorhandenen MCP-Tools sind in §18.1/§18.3 dokumentiert.

---

## 12. Agent-Autonomie-Modell

- **Autonom (v1):** Task erstellen, Tasks listen, Kontext/Snapshot/Events lesen,
  alle 7 Änderungen vorschlagen + validieren + **ausführen**, Transitionen
  prüfen, Historie/Replay prüfen — ohne manuelle Task-ID-Vorgabe.
- **Mit Freigabe (optional v1.1):** finale Transitionen approval-pflichtig.
- **Extern zu autorisieren:** keine — Single-Tenant-stdio; echte
  Rollenverwaltung außerhalb des RSM.
- **Nicht unterstützt (Nicht-Ziele):** Task-Lifecycle jenseits ACTIVE,
  Task-Metadaten, Policy-Registry, Auth-Layer.

---

## 13. Implementierungsroadmap (abhängigkeitsbasiert)

- **Stufe 1 – Kennenlernen & beginnen:** `rsm_create_task` (GW), `list_tasks`
  (neue Core-Lesemethode + GW), `rsm_list_tasks`, `rsm_get_context` (vorh.),
  `rsm_get_snapshot` (GW). *Voraussetzung für alles Weitere.*
- **Stufe 2 – Vorschlagen & validieren:** `rsm_submit_change_request` (vorh.),
  `rsm_propose_transition` (GW), `rsm_query_events` (GW).
- **Stufe 3 – Kontrolliert arbeiten:** `rsm_execute_change_request`
  (GW-Orchestrierung §4.5) inkl. Idempotenzklammer, `STALE_CONTEXT`-Gate
  (§6). **Status: implementiert, getestet, auditiert, committed**
  (`7b6a64c` Gateway, `31f7bf3` Race/Retry-Tests, `99c06c3` MCP-Tool) —
  Details §18. Historische Reihenfolge und Invarianten (normativ,
  Umsetzung in einem separaten Implementierungsplan):

  1. **Gemeinsame Core-Request-Builder/Normalisierungspipeline extrahieren**
     (§4.7). *Invarianten:* Probe- und Migrationspfad liefern für gleiche
     Eingabe dasselbe `request`-Dict; keine Normalisierung an zwei Stellen.
     *Tests:* bestehende Idempotenz-Suite unverändert grün; Builder-Output
     für alle 8 Operationen gegen die bisherigen Inline-Konstruktionen
     verglichen (Charakteristik: identischer `_request_hash`).
  2. **Read-only `idempotent_replay`-Probe definieren** auf Basis der
     Core-Request-Identität (Domäne 2, §4.7). *Invarianten:* kein
     Schreibzugriff, keine Transaktion außer `_read_transaction`.
     *Tests:* REPLAY_FOUND/NO_REPLAY/PROBE_FAILED je Operation; Hash-Mismatch
     → `IdempotencyConflict`.
  3. **Ergebnissemantik inkl. `PROBE_FAILED`** implementieren (§4.5).
     *Invarianten:* `PROBE_FAILED` ≠ `NO_REPLAY`; nie stiller Erfolg.
     *Tests:* simulierte Storage-Fehler an beiden Probe-Positionen.
  4. **Gateway-Schema um `idempotency_key` ergänzen** (§7).
     *Invarianten:* gleicher Schlüssel in Parsing, Validierung, Probe
     1/2 und Core-Aufruf; Default-Key unverändert.
     *Tests:* expliziter Key, Default-Key, ungültiger Key (Ablehnung vor
     Probe 1), Key-Konflikt.
  5. **Probe 1 + Probe 2 in den Execute-Kontrollfluss integrieren** (§4.5).
     *Invarianten:* Probe 1 vor allen Gates; Probe 2 auf **jedem** Abbruch
     zwischen Probe 1 und Core-Aufruf (Ablehnung, früher Return,
     Exception); keine state-abhängige Operation vor Probe 1.
     *Tests:* STALE_CONTEXT→Replay-Treffer; Check-FAIL→Replay-Treffer;
     Handoff-REJECTED→Replay-Treffer; Exception in Gate-Region→Probe 2.
  6. **Alle Abbruchpfade und Exceptions testen** (§4.5, §8-Tabelle).
     *Tests:* jede Gate-Ablehnung × {Record vorhanden, kein Record,
     Probe-Fehler}.
  7. **Race-, Retry- und Fehlerfälle testen** (§4.6, §4.6.1).
     *Tests:* parallele identische Requests (File-DB, zwei Stores);
     Commit zwischen Probe 1 und Probe 2; Retry nach verlorener Response;
     gleicher Key + anderer Request → `IdempotencyConflict`.
  8. **MCP-Adapter um `rsm_execute_change_request` erweitern** — erst
     nach 1–7; reine Weiterleitung wie bestehende Tools.
     *Tests:* AST-Grenze (kein direkter Storage-Zugriff), Serialisierung.
- **Stufe 4 – Analysieren:** `rsm_analyze`, `rsm_verify_replay`,
  `rsm_simulate`, `rsm_evaluate_policy` (Policy-Input-Modell nötig).

---

## 14. Offene Architekturentscheidungen

> **Status-Stand nach Implementierung (siehe §18):** Punkte 2, 5, 7 und 8
> sind entschieden/umgesetzt; Punkt 1 ist bewusst vertagt (v1.1); Punkte
> 3, 4 und 6 bleiben offen und unimplementiert.

1. **Approval-Gate für finale Transitionen** (v1.1): ja/nein, Statusumfang.
   **Offen** — in v1 nicht implementiert; alle 7 Operationen autonom
   ausführbar.
2. **Replay-Marker in Core-Response** (Race-Fenster Core-Txn → Gateway):
   optionale Signatur-Erweiterung, damit `replayed:true` auch im Fall 3 von
   §4.6 gesetzt werden kann; alternativ dokumentierte Flag-Einschränkung
   (`result` bleibt byte-identisch, nur Flag unscharf).
   **Entschieden: Flag-Einschränkung akzeptiert** (Plan OQ-9) —
   `replayed=false` bei Core-internem Replay ist dokumentiertes Verhalten.
3. **`actor` bei `create_task`** (Event-Provenienz heute `None`). **Offen.**
4. **`list_tasks`-Signatur** (Filter, Limit-Pflicht) — neue Core-Lesemethode.
   **Offen** — Tool nicht implementiert.
5. **`idempotency_key`-Längenlimit** im Gateway (kosmetisch).
   **Entschieden: kein Limit in v1** (Plan OQ-8).
6. **Policy-/Rule-Zuführung** für Stufe-4-Tools. **Offen.**
7. **`contract_versions`-Bump** für execute-Response (`execution: 1`).
   **Umgesetzt** — `_EXECUTION_CONTRACT_VERSIONS` in `rsm/agent.py`.
8. **`executed_at_sequence` bei Replay** — Quelle (aus gespeicherter Response
   ableitbar vs. aktueller Watermark); siehe §8.
   **Entschieden: versionierter Wrapper + Read-Back** (Plan OQ-1,
   `response_json`-Format `rsm-idem-response` v2); Legacy-Records ohne
   Wrapper liefern `null`.

**Durch den Audit (§17) entschieden und in die Normativtexte
übernommen:** Dreiwert-Ergebnis der Replay-Probe (`REPLAY_FOUND`/
`NO_REPLAY`/`PROBE_FAILED`, §4.5); `PROBE_FAILED`-Semantik (nie
`NO_REPLAY`, kein Gate/Mutation danach); Probe 2 auf **jedem** Abbruch
zwischen Probe 1 und Core-Aufruf inkl. Exceptions (§4.5); geteilte
Core-Request-Builder mit vollständiger Normalisierungspipeline und
Domänen-Trennung Gateway-Hash vs. Core-Request-Hash (§4.7); Integration
von `idempotency_key` in das Request-Schema (§7); explizite Abgrenzung
`based_on`/`handoff` von der Core-Request-Identität (§7, §8); Unterscheidung
Retry-Sicherheit vs. Concurrent Request Coalescing (§4.6.1).

---

## 15. Sicherheitsinvarianten — Einhaltungsnachweis

| # | Invariante | Status |
|---|---|---|
| 1 | Kein direkter MCP→Storage | gewahrt — Adapter bleibt Weiterleitung; AST-Test existiert |
| 2 | Keine Mutation durch MCP-Adapter | gewahrt — nur Gateway→Core-Methoden |
| 3 | Mutation nur via Core-Operationen | gewahrt — `_CORE_METHOD`-Mapping |
| 4 | Keine Doppelmutation bei Wiederholung, auch parallel | **garantiert** — Idempotenzklammer: Dreiwert-Probe (REPLAY_FOUND/NO_REPLAY/PROBE_FAILED) + Probe 2 auf **jedem** Abbruchpfad zwischen Probe 1 und Core-Aufruf + `_idempotent` in Txn (§4.5–4.6) |
| 5 | Validierung/Ausführung gegen veraltete Zustände abgesichert | **operationsbezogen nachgewiesen** — §5.2, alle 8 vollständig |
| 6 | `valid=true` ist keine Ausführungserlaubnis | gewahrt — execute ist eigener expliziter Call |
| 7 | Approval ≠ Authentifizierung | gewahrt — dokumentiert, keine implizite Berechtigung |
| 8 | Keine Teilmutation | gewahrt — Core-Transaktionen atomar |
| 9 | Event Log autoritativ | gewahrt — alle Mutationen erzeugen Events in derselben Txn |
| 10 | Replay/Determinismus | gewahrt — Probe und Mutation teilen dieselben Core-Request-Builder inkl. vollständiger Normalisierungspipeline; zwei Hash-Domänen (Gateway vs. Core-Request) sind getrennt (§4.7); `based_on`/`handoff` sind nicht Teil der Core-Identität (§8) |

**Einzige neue Core-API:** `idempotent_replay` (lesend) + extrahierte
Request-Builder (mechanisch). **Keine neue Mutations-Transaktion.**

---

## 16. Gesamturteil

**`EXECUTION_RETRY_ARCHITECTURE_COMPLETE_WITH_OPEN_DECISIONS`**
*(Spec-Audit-Zeitpunkt; der implementierte Stand ist in §18 dokumentiert —
das Verdict oben bezieht sich auf die Spezifikation, nicht auf den Code.)*

Nach der Abschlusskorrektur der konkurrierenden Idempotenz ist die Spezifikation
technisch belastbar:

1. **Retry nach erfolgreicher Mutation:** garantiert — Replay-Probe vor allen
   Gates; identische Requests ohne neuen Key sind dokumentiert als Wiederholung.
2. **Idempotenz vor ablehnender Validierung:** sichergestellt — Probe ist
   read-only und liegt vor `based_on`/Check-Matrix/Handoff.
3. **Parallele identische Requests:** nachgewiesen genau eine Mutation —
   Idempotenzklammer (§4.5): Dreiwert-Probe → Gates → **Probe 2 auf jedem
   Abbruchpfad** (Ablehnung, früher Return, Exception; `PROBE_FAILED`
   fail-safe) → autoritatives `_idempotent` innerhalb der
   Schreibtransaktion. Fallanalyse §4.6/§4.6.1 deckt alle
   Commit-Zeitpunkte ab; linearisierbar auf Probe-/Commit-Grenzen.
   **Retry-Sicherheit** ist garantiert; **Concurrent Request
   Coalescing** wird nicht behauptet. Keine claim-basierte
   Serialisierung nötig.
4. **TOCTOU:** für alle 8 Operationen aus dem Code nachgewiesen — jede
   mutationrelevante Invariante wird innerhalb der Schreibtransaktion erneut
   geprüft; keine pauschale Garantie behauptet.
5. **`based_on`:** eindeutige Drei-Fälle-Semantik mit `STALE_CONTEXT`; Task-
   Watermark als ausreichende Freshness-Domäne.
6. **Fehler/Replay:** vollständiges Response-Modell mit `executed`/`replayed`/
   `validation`/`result`/Sequenzen; alle Fälle zugeordnet; Trennung aus
   gespeicherter Core-Response und Gateway-Metadaten definiert.
7. **Keine erfundenen Garantien:** einzige neue Core-Fähigkeit ist ein
   lesender Probe; Request-Builder-Extraktion ist Pflichtvoraussetzung für
   Hash-Identität und wird als solche markiert; keine neue
   Mutations-Transaktionslogik.

**Offen (nicht blockierend):** Approval-Gate-Umfang, Replay-Marker-Option
(Fall 3 §4.6), `executed_at_sequence`-Quelle bei Replay, `actor`-Provenienz,
`list_tasks`-Signatur, Key-Längenlimit, Policy-Input, `contract_versions`-Bump —
alle dokumentiert, keine blockiert Stufe 1–3.

---

## 17. Unabhängiger adversarialer Audit — Idempotenzklammer (Variante D)

> **Historischer Abschnitt:** Der Audit wurde vor der Implementierung
> durchgeführt (Code-Stand `28565ab`). „Nicht implementiert"-
> Aussagen in §17.1 beziehen sich auf diesen Zeitpunkt; der Ist-Stand
> steht in §18.

Separater Korrektheitsnachweis der Klammer aus §4.5, unabhängig vom bisherigen
Bericht. Geprüft wurde ausschließlich Korrektheit, nicht Implementierung.

### 17.1 Tatsächlicher Codezustand vs. Spezifikation

| Komponente | Codezustand | Beleg |
|---|---|---|
| `AgentGateway.execute_change_request` | **nicht implementiert** — nur `get_context` (agent.py:331) und `submit_change_request` (agent.py:347) existieren; MCP exponiert genau diese zwei Tools (mcp_server.py:55-76) | Ist-Zustand = Design |
| Replay-Probe (`idempotent_replay`) | **nicht implementiert** | geplante Core-Lesemethode |
| `_idempotent` | implementiert; erste Anweisung in jeder Schreibtransaktion, vor jeder fachlichen Prüfung | core.py:212, 229, 250, 267, 298, 347, 378, 622; Rumpf 1365-1371 |
| `_save` | implementiert; schreibt `request_hash` + `response_json` in derselben Transaktion wie Mutation/Event | core.py:1373-1375 |
| Request-Builder | **nicht existieren als geteilte Funktion** — `request`-Dicts werden inline pro Methode gebaut, teilweise nach Normalisierung | core.py:210, 227, 248, 265, 296, 345, 376, 620 |
| `storage.transaction` | `BEGIN IMMEDIATE` + `COMMIT`, `busy_timeout=5000`, `synchronous=FULL`, WAL für File-DBs | storage.py:243-250, 274-290 |
| `_read_transaction` | deferred `BEGIN` auf derselben Connection, `COMMIT` am Ende | storage.py:292-309 |
| Gateway-Gates | `based_on`/Freshness, Check-Matrix via `validate_change`, Handoff — alles in `_submit_change_request`-Logik (agent.py:542-614) vorhanden und für Execute übernehmbar | agent.py:527-647 |
| `idempotency_key` im Request-Schema | **nicht vorhanden** — `_CHANGE_REQUEST_FIELDS` (agent.py:216-224) enthält kein solches Feld; §7 setzt es voraus → Schema-Erweiterung nötig | agent.py:216-224 |

**Keine Produktionsdatei wurde verändert; kein Code wurde implementiert.**

### 17.2 Kontrollflussanalyse: Vollständigkeit der zweiten Probe

Legende: „deterministisch" = hängt nur vom Request-Inhalt ab, nicht vom State.

| Pfad | Tritt nach Probe 1 auf? | Probe 2 nötig/garantiert? | Ergebnis |
|---|---|---|---|
| `_parse_input` (Pfad A/B/C, Limits, JSON-Strictness, Tiefe) agent.py:653-695 | Nein — liegt vor Probe 1 | — | **sicher**: deterministisch; ein committeter identischer Zwilling wäre an derselben Stelle gescheitert → kein Replay nötig |
| `_validate_change_request` inkl. `_validate_op_fields`, `_validate_based_on`, `_validate_handoff` (Blockform) agent.py:774-812, 906-927 | Nein — vor Probe 1 | — | **sicher**: deterministisch, state-unabhängig |
| `_derive_core_fields` agent.py:1015-1029 | Nein — reine Funktion | — | sicher |
| Key-Auflösung (`idempotency_key` oder Default) §7 | Nein — deterministisch aus Request-Hash | — | sicher; ungültiger Key ist deterministisch → identischer Zwilling unmöglich |
| `get_snapshot` (State-beschaffung für Gates) | **Ja, wenn vor Gates** | Spec-Reihenfolge §4.5 sieht Probe 1 (Schritt 1) vor den Gates (Schritt 2) → Snapshot gehört dahinter | **bedingungslos**: `TaskNotFound` nach Commit unmöglich (Task existiert); `StorageBusy`/`StorageError` sind transient → Retry erreicht Probe. **Pflicht:** kein state-abhängiger Aufruf vor Probe 1 |
| `based_on`-Gate (STALE/INVALID) §6 | Ja | ja — Ablehnungspfad §4.5a | abgedeckt |
| `validate_change` → Check-Matrix FAIL agent.py:557-570, 1104-1177 | Ja | ja — Ablehnungspfad | abgedeckt; alle Core-Ausnahmen sind via `_CORE_EXCEPTION_MAP` (agent.py:162-172) gemappt, `ValidationError`→CORE_RULES (agent.py:1109-1110) |
| Handoff `_parse_handoff_documents` `_Reject` agent.py:584-586, 1213-1229 | Ja (innerhalb Gate-Region) | über Ablehnungspfad, wenn Gate-Region Exceptions mit einbezieht | **Präzisierung nötig**: `_Reject` aus der Handoff-Parse ist deterministisch (Request-Inhalt), kein committeter Zwilling möglich → auch ohne Probe 2 sicher; mit Probe 2 ebenfalls korrekt |
| Handoff `REJECTED` agent.py:587-602 | Ja | ja — Ablehnungspfad | abgedeckt |
| Unerwartete Exception in Gate-Region → `INTERNAL_ERROR` | Ja | **nicht spezifiziert** | **Lücke**: transient-Klasse; Probe 2 empfohlen, mindestens dokumentieren (§17.4) |
| Fehler beim Core-Aufruf nach `_idempotent` (VersionConflict, InvalidTransition, Duplicate*, CrossTask, TaskNotFound, MissingEvidenceOrReason, IdempotencyConflict, Storage-Fehler) | Ja — aber **nicht als Maskierungsrisiko** | nicht nötig | **sicher**: `_idempotent` läuft vor jeder fachlichen Prüfung in derselben Txn; ein committeter identischer Request hätte dort die Response geliefert, bevor irgendein Core-Fehler entstehen kann (core.py:212-642 jeweils Zeile `_idempotent` vor Validierung) |
| Fehler in Probe 1 / Probe 2 selbst (StorageBusy, IntegrityViolation aus `_loads`, unerwartet) | Ja | **nicht spezifiziert** | **Lücke**: `PROBE_FAILED` darf niemals als `NO_REPLAY` gelten (§17.4, verbindliche Regel) |

**Kein `return`-Pfad ohne Probe 2 gefunden, der einen committeten identischen
Request maskieren könnte** — mit zwei präzisierungsbedürftigen Ausnahmefeldern:
unerwartete Gate-Exceptions und Probe-Fehler.

### 17.3 Identität und Hash-Gleichheit

**Kritischer Befund — zwei getrennte Hash-Domänen:**

1. Gateway-Hash: `request_hash(_canonical_request(req))` — deckt
   `schema_version, operation, task_id, actor, fields, based_on, handoff`
   ab (agent.py:617, 1032-1051). dient `validation_id` und Default-Key.
2. Core-Hash: `_request_hash(request)` über das **normalisierte
   Operations-Request-Dict** (core.py:1369, 1374), gebaut in den Methoden
   nach Validierung/Normalisierung.

`idempotent_records.request_hash` speichert Domäne 2. Die Probe muss
`(operation, key)` + Domäne-2-Hash prüfen — ein versehentlicher Vergleich
gegen Domäne 1 erzeugt systematische `IdempotencyConflict`-Fehlalarme oder
übersehene Replays. **Dies ist die zentrale Implementierungsfalle; §4.7
(Builder-Extraktion) ist mandatory, nicht optional.**

Vergleichsmatrix (Domäne 2 = Core-`request`-Dict, Quelle: jeweilige
Methodenzeile):

| Operation | Core-Methode | Request-Felder (normalisiert) | Gateway-Quelle | Hash-Identität Probe↔Mutation |
|---|---|---|---|---|
| ADD_ITEM | `add_item` core.py:222 | task_id, item_type, content, metadata | fields direkt; `item_type`/`metadata` validiert (agent.py:939-941, 980-988) | nur via geteiltem Builder — `_item_type`, `_text`, `_json_object` (core.py:224-226) |
| ADD_EVIDENCE | `add_evidence` core.py:241 | task_id, kind, content, locator, provenance, metadata | fields direkt | dto.; Normalisierung core.py:243-247 (`_evidence_locator` :1277-1280) |
| LINK_EVIDENCE | `link_evidence` core.py:262 | item_id, evidence_id, relation, created_by | fields + `created_by`-Default = actor (agent.py:1024-1028) | dto.; `_evidence_relation` (core.py:264) normalisiert z. B. case |
| CREATE_RELATIONSHIP | `create_relationship` core.py:291 | source, target, relation_type, reason, actor | fields + `actor` aus Request (agent.py:1018-1023) | dto.; `_relationship_text` **strippt** reason/actor (core.py:1232-1239), `_relationship_type` upperct |
| CHANGE_RELATIONSHIP | `change_relationship` core.py:340 | relationship_id, expected_version, relation_type, reason, actor | dto. | dto. |
| REVOKE_RELATIONSHIP | `revoke_relationship` core.py:372 | relationship_id, expected_version, reason, actor | dto. | dto. |
| TRANSITION_ITEM | `apply_transition` core.py:617 | item_id, expected_version, target_status, reason, evidence_refs | fields direkt; `refs = tuple(evidence_refs)` (core.py:619) | dto.; **Achtung:** `reason`/`target_status` werden im Request **unstripped** gespeichert (core.py:620), da Normalisierung erst in `_validate_transition` (core.py:1435-1444) greift — Builder muss exakt dieses Verhalten abbilden |
| CREATE_TASK | `create_task` core.py:207 | title | eigenes Tool, keine Gateway-Gates | **Klammer nicht erforderlich** — direkter Core-Aufruf ohne Pre-Gates |

Antworten auf die Prüffragen:

- `_derive_core_fields` ergänzt `actor`/`created_by` deterministisch —
  identisch für Probe und Mutation, **sofern** die abgeleiteten Werte in
  beide Pfade fließen (agent.py:1015-1029).
- Defaults (`created_by=None→actor`, `evidence_refs=()`, `locator=None` usw.)
  werden in den Core-Methoden selbst gesetzt; extrahierte Builder müssen die
  **volle** Param→Request-Pipeline inkl. Normalisierung teilen, nicht nur
  das `request = {...}`-Literal. Sonst Drift → Fehlalarme.
- `based_on`/`handoff` sind **nicht** Teil des Core-Requests → beeinflussen
  den Idempotenz-Hash nicht. Zwei Requests, die sich nur in `based_on`
  unterscheiden, sind Core-seitig identisch: bei gleichem expliziten Key
  erfolgt Replay. Semantisch korrekt (Mutation identisch), aber in §8 nicht
  explizit dokumentiert — siehe §17.5.
- Mapping-Reihenfolge/Typen: `canonical_json` sortiert Keys
  (canonical.py:16-18); `tuple` vs. `list` serialisiert identisch; strikte
  Typchecks in `_check_field_value` (agent.py:930-1007) schließen
  `bool`/`float`-Mehrdeutigkeiten vor Probe aus.

### 17.4 Adversariale Race-Analyse

Kontext: Writer-Serialisierung erfolgt über `BEGIN IMMEDIATE` auf
unterschiedlichen `SQLiteStore`-Instanzen/Prozessen (storage.py:277;
In-Process-Threads teilen eine Connection — `check_same_thread`-Default;
Concurrency-Tests nutzen File-DB + je Store, test_rsm.py:235-268). Reader
(Probe) laufen in deferred `BEGIN` und sehen nur committete Daten
(storage.py:296).

| Fall | Ablauf | Ergebnis unter Klammer |
|---|---|---|
| A Normal | Probe1→Gates→Core-Commit | korrekt |
| B Commit vor Probe2 | B: Gates failen; A committed zwischenzeitlich | **Probe2 sieht Record → Original-Response.** Race geschlossen — *vorausgesetzt* Probe2 läuft auf demselben `(operation,key,request_hash)`-Vertrag |
| C Ablehnung vor Commit | B: probe2→none→Gate-Fehler; A committed danach | linearisiert an probe2-Zeitpunkt; Gate-Fehler legitim. Retry von B → Probe1-Treffer |
| D Commit unmittelbar nach Probe2 | wie C, minimaler Abstand | gleiche Semantik; Retry-sicher, da Probe1 des Retries trifft |
| E Beide im Core | identische Requests, gleicher Key | `BEGIN IMMEDIATE` serialisiert; der zweite `_idempotent` sieht den Record → Replay. **Genau eine Mutation** — durch Core garantiert, nicht durch Gateway |
| F gleicher Key, anderer Request | Hash-Mismatch | `IdempotencyConflict` — in Probe1, Probe2 **und** `_idempotent` abgedeckt; niemals stilles Replay |
| G Fehler während Probe | StorageBusy/DB-Fehler/`_loads`-IntegrityViolation | **Spec-Lücke.** Verbindliche Regel: `PROBE_FAILED` ≠ `NO_REPLAY`. Probe1-Fehler → Storage-Fehlerdokument, Gates **nicht** ausführen (Gates könnten maskieren). Probe2-Fehler auf Ablehnungspfad → Storage-Fehlerdokument **statt** Gate-Fehler |
| H Fehler nach Commit | Mutation+Record committed, Response geht verloren | Retry: Probe1 → `REPLAY_FOUND` (Record atomar mit Mutation, core.py:1373-1375 + storage.py:279). Garantiert |

Zusätzliche geprüfte Szenarien:

- **A committed, B identical, B Gates bestehen trotzdem** → B erreicht Core,
  `_idempotent` liefert Replay (Fall 3 §4.6). `replayed`-Flag bleibt false —
  dokumentierte Einschränkung §14.2, `result` byte-identisch.
- **Probe2 → `IdempotencyConflict`** (Key-Missbrauch): Spec §4.5a deckt ab.
- **StorageBusy beim Core-`BEGIN IMMEDIATE`** (>5 s Writer): `StorageBusy`,
  Rollback, kein Teilzustand (storage.py:280-284); Retry → Probe1.
- **Prozessabbruch vor Commit**: Transaktion rollt zurück, kein Record →
  sauber. **Nach Commit**: Record+Mutation+Event atomar sichtbar → Replay.
- **`idempotency_records`-Record ohne Mutation** unmöglich: `_save` ist
  einzige Insert-Stelle und liegt innerhalb derselben Transaktion.

### 17.5 Gateway- vs. Core-Response

Bestätigt und präzisiert:

- `response_json` = rohe Core-Response (Item-/Relationship-Dict), ohne
  Gateway-Metadaten. `replayed`, Sequenzen, `validation`, Envelope werden
  pro Aufruf frisch gesetzt — die Gateway-Response ist **nicht**
  byte-identisch zur Core-Response; nur `result` ist es (Spec §8 korrekt).
- Bei Replay bleiben `result` und die fachlichen Inhalte unverändert;
  `evaluated_at_sequence`/`executed_at_sequence` sind Gateway-Metadaten
  des *aktuellen* Aufrufs — `executed_at_sequence`-Quelle bei Replay ist
  offener Punkt §14.8.
- **Zu ergänzen (Semantik, nicht Blocker):** `based_on`/`handoff` sind nicht
  Teil der Core-Request-Identität. Expliziter gleicher Key + nur in
  `based_on`/`handoff` abweichende Requests → Replay der Original-Response.
  Das ist konsistent (Mutation identisch), sollte aber im Vertrag
  explizit stehen, damit Aufrufer `based_on` nicht als
  Idempotenz-Diskriminator missverstehen.

### 17.6 Gegenbeweis-Suche

Gesucht wurde ein Ablauf: Commit existiert + identischer Retry + Retry endet
vor Core-Idempotenzprüfung mit anderem Fehler. **Keiner gefunden**, unter
der Voraussetzung der drei nachfolgenden verbindlichen Präzisierungen:

1. **Builder-Getreue (§4.7 verschärft):** Probe und Mutation teilen die
   **vollständige** Param→Request-Pipeline inkl. aller Normalisierungen
   (`_item_type`, `_text`, `_json_object`, `_evidence_relation`,
   `_evidence_locator`, `_relationship_text`-Strip, `_relationship_type`,
   `tuple(evidence_refs)`, `created_by`/`actor`-Defaults). Der Hash ist
   Domäne 2 (Core-Request-Dict), nicht `_canonical_request`.
2. **Probe-Fehler-Semantik (neu, verbindlich):** `idempotent_replay` liefert
   `REPLAY_FOUND | NO_REPLAY | PROBE_FAILED`. `PROBE_FAILED` → Storage-
   Fehlerdokument; Gates werden nicht ausgeführt (Probe 1) bzw. der
   Storage-Fehler ersetzt den Gate-Fehler (Probe 2). `PROBE_FAILED` darf
   niemals wie `NO_REPLAY` behandelt werden.
3. **Re-Probe-Abdeckung:** Probe 2 läuft auf **jedem** Abbruch zwischen
   Probe 1 und dem Core-Aufruf — einschließlich unerwarteter Exceptions in
   der Gate-Region (die sonst als `INTERNAL_ERROR` maskieren könnten;
   transient, aber prinzipiell dieselbe Lücke). Nach dem Core-Aufruf ist
   keine Probe nötig: `_idempotent` hat dort bereits autoritativ entschieden.

Begründung der Sicherheitsargumente:

- **Deterministische Pre-Probe-Ablehnungen** (Parsing, Schema, Key) können
  keinen committeten identischen Request maskieren: Der identische Request
  wäre deterministisch genauso gescheitert → kein Record möglich.
- **State-abhängige Gates** (based_on, Check-Matrix, Handoff) sind genau die
  Pfade, auf denen Zwillinge divergieren können → dort steht Probe 2.
- **Post-`_idempotent`-Core-Fehler** können nicht maskieren: Existierte ein
  Record mit gleichem `(operation,key,request_hash)`, hätte `_idempotent`
  die Response vor jeder Validierung zurückgegeben.
- **Linearisierbarkeit:** Jede Antwort ist linearisierbar auf den Zeitpunkt
  der jeweils letzten Probe (`probe2` bei Ablehnung, `_idempotent`-SELECT in
  der Schreibtransaktion bei Core-Pfad, Probe 1 beim Replay-Treffer).
  Gate-Fehler ohne vorherigen Probe-Treffer bedeutet: zum Probe-Zeitpunkt
  existierte kein committeter identischer Request — legitim.

### 17.7 Abschlussurteil

**`IDEMPOTENCY_BRACKET_PROVEN_WITH_LIMITATIONS`**

| Prüfgegenstand | Ergebnis |
|---|---|
| Retry nach abgeschlossenem Commit | **bewiesen** — Probe 1 bzw. `_idempotent` in Txn; Record+Mutation atomar (core.py:1373-1375, storage.py:277-279) |
| Konkurrierender Request vor dem Commit (Gate-Ablehnung während A-Commit) | **bewiesen** — Probe 2 schließt die Race, sofern dieselbe Request-Identität (Präzisierung 1+2) |
| Paralleler Core-Aufruf (beide passieren Gates) | **bewiesen** — `BEGIN IMMEDIATE` + `_idempotent`-first; genau eine Mutation, zweiter erhält Replay |
| Fehler während der Replay-Probe | **nicht bewiesen — Spec-Lücke**; mit verbindlicher Regel §17.6.2 geschlossen |
| Fehler nach Commit (verlorene Response) | **bewiesen** — atomare Sichtbarkeit von Record+Mutation |
| Gleicher Key, anderer Request | **bewiesen** — `IdempotencyConflict` auf allen drei Prüfstellen |

**Grenzen und Auflagen vor Implementierung:**

- Die drei Präzisierungen aus §17.6 sind **verbindlich**, keine
  Implementierungsfreigabe ohne sie. Insbesondere: kein Probe-Code, der
  Hash-Domäne 1 (`_canonical_request`) mit Domäne 2 (Core-Request) verwechselt.
- `idempotency_key`-Feld, `idempotent_replay` und Builder-Extraktion sind
  noch nicht implementiert; der Audit bewertet die Architektur, nicht
  existierenden Code.
- `PROBE_FAILED`-Behandlung ist eine neue Spezifikationsforderung; bis sie im
  Vertrag steht, ist das Verdict „with limitations", nicht „proven".
- Der Replay-Marker im Core-Txn-Fall (§14.2) bleibt offener Punkt —
  Flag-Unschärfe, kein Korrektheitsdefekt.
- Ein-Connection-`SQLiteStore` serialisiert In-Process-Zugriffe auf dem
  Default-Thread; echte Parallelität entsteht über getrennte Stores/
  Prozesse auf File-DBs — die Klammer-Garantie gilt für dieses Modell
  (deckt die spezifizierten Fälle ab).

**Nachträgliche Integration (verbindlich):** Die drei Präzisierungen aus
§17.6 wurden anschließend normativ in die Spezifikation übernommen:
Dreiwert-Ergebnis und `PROBE_FAILED`-Semantik in §4.5, geteilte
Core-Request-Builder mit vollständiger Normalisierungspipeline und
Hash-Domänen-Trennung in §4.7, `idempotency_key`-Schema in §7,
`based_on`/`handoff`-Abgrenzung in §7/§8, Retry-Sicherheit vs.
Coalescing in §4.6.1, Implementierungsreihenfolge in §13 Stufe 3.
Damit sind die auditseitigen Auflagen im Vertrag verankert; das
Verdict „with limitations" bezieht sich auf den Audit-Zeitpunkt vor
dieser Integration — die verbleibenden Grenzen sind die oben genannten
Implementierungsbedingungen, keine offenen Designfragen.

---

## 18. Implementierungs- und Verifikationsstatus (Ist-Stand)

Dieser Abschnitt dokumentiert den **tatsächlich implementierten, getesteten
und auditierten** Stand. Er ist die maßgebliche Brücke zwischen der
Design-Spezifikation (Abschnitte 1–17) und dem Code. Code-Stand: `99c06c3`
(master). Regression zum Zeitpunkt der Konsolidierung: **940 Tests bestanden,
541 Subtests** (`pytest tests/`; `unittest discover`: 940 Tests OK).

### 18.1 Paket- und Commit-Übersicht

| Paket | Commits | Inhalt | Status |
|---|---|---|---|
| A Teil 1 | `e3993b0` | Geteilte Core-Request-Builder (`_CORE_REQUEST_BUILDERS`, `_core_request`) | implementiert, getestet, committed |
| A Teil 1 | `998b587` | Read-only `idempotent_replay`-Probe + `ReplayRecord` (zusätzlich: öffentliche Exporte in `rsm/__init__.py`) | implementiert, getestet, committed |
| A Teil 1 | `f83cee4` | Versionierter Idempotenz-Response-Wrapper (`rsm-idem-response` v2, `executed_at_sequence`, 4 Parser-Kategorien) | implementiert, getestet, committed |
| A Teil 1 | `521f796` | `idempotency_key` als optionales Request-Feld (OQ-7: submit akzeptiert und ignoriert ihn) | implementiert, getestet, committed |
| A Teil 2 | `7b6a64c` | `AgentGateway.execute_change_request` — Idempotenzklammer §4.5 inkl. Probe 1/Probe 2, Gates, Post-Commit-Read-Back (§4.1.3/§4.1.4/§4.1.5) | implementiert, getestet, auditiert (**PASS_WITH_WARNINGS**, s. §12 des Implementierungsplans), committed |
| B | `31f7bf3` | Race-, Retry- und Robustheitstests (12 Tests in `tests/test_execute_race.py`) | implementiert, getestet, committed |
| C | `99c06c3` | MCP-Tool `rsm_execute_change_request` — reine Delegation an `gateway.execute_change_request` | implementiert, getestet, auditiert (**PASS**), committed |

### 18.2 Umgesetzte Spezifikationselemente (verifiziert)

| Spec-Element | Umsetzung | Beleg |
|---|---|---|
| Idempotenzklammer §4.5 | `AgentGateway._execute_change_request`: `_parse_input` → `_validate_change_request` → `_resolve_idempotency_key` → Probe 1 (`_idempotent_probe`) → Gates (`_evaluate_execute_gates`) → Probe 2 auf jedem Abbruch (`_gate_abort_response`) → Core-Aufruf → `_post_commit_response` | `rsm/agent.py:691-751` |
| Dreiwert-Probe + `PROBE_FAILED` | `_idempotent_probe`; `PROBE_FAILED` → `STORAGE_BUSY`/`STORAGE_ERROR`/`INTERNAL_ERROR`, niemals `NO_REPLAY`-Behandlung | `rsm/agent.py:888-907`, `core.py:701` |
| Geteilte Core-Request-Builder §4.7 | `_CORE_REQUEST_BUILDERS` + `_core_request`; Probe und Mutation nutzen identische Builder | `rsm/core.py:75, 1451-1504` |
| Hash-Domänen-Trennung | Gateway-Hash (`_canonical_request`) für `validation_id`/Default-Key; Core-Request-Hash für `idempotency_records` | `rsm/agent.py:1456-1494` |
| `STALE_CONTEXT` §6 | Gateway-Fehlercode bei `based_on`-Verletzung (sequence ≠ Watermark) | `rsm/agent.py:776-782, 859-864` |
| Response-Envelope §8 | `_execute_response` mit allen Feldern explizit (nie weggelassen); `executed` dreiwertig (`null` bei `COMMIT_OUTCOME_UNKNOWN`) | `rsm/agent.py:1916-1934` |
| Post-Commit-Fehler §4.1.4/§4.1.5 | `POST_COMMIT_RESULT_UNAVAILABLE`, `INTEGRITY_VIOLATION`, `COMMIT_OUTCOME_UNKNOWN` | `rsm/agent.py:963-1067` |
| Wrapper-Persistenz OQ-1 | `response_json` = `{"format":"rsm-idem-response","version":2,"executed_at_sequence":N,"response":{…}}`; Parser mit 4 Kategorien; Read-Back nach Core-Return | `rsm/core.py:1506-1514`, `rsm/test_idempotency_response_wrapper.py` |
| `idempotency_key` im Schema | `_CHANGE_REQUEST_FIELDS` enthält das Feld; Default `agent:`+request_hash | `rsm/agent.py` |
| MCP-Execute-Tool | `rsm_execute_change_request(request: str)` → `return gateway.execute_change_request(request)`; gleiche `AgentGateway`-Instanz wie die anderen Tools | `rsm/mcp_server.py` |

### 18.3 Testabdeckung (Ist-Stand)

| Testdatei | Umfang | Pakete |
|---|---|---|
| `tests/test_core_request_builders.py` | Golden-Charakterisierung der Request-Identität (Hash-Literale) | A1 |
| `tests/test_idempotent_replay.py` | Replay-Probe: REPLAY_FOUND/NO_REPLAY/PROBE_FAILED, Read-only-Nachweise | A1 |
| `tests/test_idempotency_response_wrapper.py` | Wrapper-Parser: 4 Kategorien, `executed_at_sequence`, Legacy-Records | A1 |
| `tests/test_execute_gateway.py` | 43 Tests: Envelope, Outcome-Matrix, Probe-Pfade, Post-Commit | A2 |
| `tests/test_execute_race.py` | 12 Tests: parallele identische Requests (File-DB, getrennte Stores), Retry, Storage-Fehler-Injektion, Race-Fenster via `threading.Event`/Patch | B |
| `tests/test_mcp_server.py` | 21 Tests: 3 Tools, Schemas, Parität, Spy/AST-Grenzen, **stdio-ClientSession-Vollpfad mit unabhängiger SQLite-Kontrolle** | C |
| `tests/test_context_isolation.py` | Context-Isolation (ergänzend) | — |

### 18.4 Garantien — was gilt und was nicht

**Garantiert (durch Code + Tests belegt):**

- Retry-Sicherheit: ein committeter Request wird bei Wiederholung mit
  demselben Key nicht erneut mutiert; der Aufrufer erhält die gespeicherte
  Original-Response (Probe 1, Probe 2 oder `_idempotent` in der
  Schreibtransaktion).
- Genau eine Mutation bei identischem Request: `_idempotent` ist erste
  Anweisung in jeder Schreibtransaktion; `BEGIN IMMEDIATE` serialisiert
  Schreiber.
- Kein masking-Gate: Probe 2 läuft auf **jedem** Abbruch zwischen Probe 1
  und Core-Aufruf inkl. Exceptions; `PROBE_FAILED` ist fail-safe.
- Atomarität: Mutation + Event + Idempotenz-Record in einer Transaktion.
- MCP ist reine Transportschicht; AST-Test erzwingt „ein Return = ein
  `gateway.<methode>(request)`" pro Tool.

**Nicht garantiert (bewusst, dokumentiert):**

- **Concurrent Request Coalescing:** Ein Request, dessen Probe 2
  `NO_REPLAY` liefert, kann legitim den Gate-Fehler erhalten, obwohl der
  Zwilling später committed. Sein Retry liefert dann die gespeicherte
  Response. Keine Stronger-Guarante (§4.6.1).
- **Legacy-Idempotenz-Records** (vor dem v2-Wrapper) liefern
  `executed_at_sequence=null` und `result` aus dem Legacy-Parser.
- **Prozessabbruch/Client-Abbruch mitten im Commit** wurde nicht als
  vollständiger End-to-End-Crash-Test nachgewiesen; die Atomarität der
  Transaktion deckt den Persistenzteil ab, der Gateway-externe
  Fehlerpfad (verlorene Response) ist über Replay abgesichert.

### 18.5 Verbleibende Einschränkungen und Audit-Befunde

- **W1 (Plan §12):** Bei gleichzeitig veraltetem `based_on` und
  handoff-Parse-Fehler kann `VALIDATION_ERROR` statt `STALE_CONTEXT`
  zurückgegeben werden — Priorität bei Mehrfachverstößen ist nicht normiert;
  per Vertragstest `test_stale_based_on_and_handoff_error_priority` fixiert.
- **W2 (Plan §12):** `validation.valid=true` kann mit `error=STALE_CONTEXT`
  auftreten — `validation` beschreibt die Core-Check-Matrix, Freshness ist
  ein separates Gate.
- **W3 (Plan §12):** Execute- vs. Submit-`validation_id` können sich
  unterscheiden (unterschiedliche `contract_versions`-Payloads).
- **P3 (MCP-Audit):** Der stdio-Test prüft die Idempotenz-Tabelle nur für
  den erwarteten Key und die Event-Anzahl, nicht den Event-Inhalt
  (Snapshot-Item + `verify_replay` decken die Substanz).
- **P3 (MCP-Audit):** Fachliche Fehler über die echte stdio-Verbindung
  (`isError=false` mit Fehler-Envelope) sind nicht explizit getestet — der
  Wire-Pfad ist inhaltlich identisch zum Erfolgspfad.
- **P3 (MCP-Audit):** `structuredContent=None` für `-> dict`-Tools ist
  FastMCP-1.30.0-Standardverhalten; Clients parsen `content[0].text`.
- **P3 (MCP-Audit):** Closure-Identitätstest nutzt private FastMCP-API
  (`_tool_manager`, `tool.fn.__closure__`) — an mcp 1.30.0 gebunden.

### 18.6 Nicht implementiert (bewusst offen)

- Stufe-1/2/4-Tools der §11-Matrix (`rsm_create_task`, `rsm_list_tasks`,
  `rsm_get_snapshot`, `rsm_propose_transition`, `rsm_query_events`,
  `rsm_analyze`, `rsm_verify_replay`, `rsm_simulate`, `rsm_evaluate_policy`).
- Approval-Gate für finale Transitionen (v1.1, §14.1).
- `actor`-Provenienz bei `create_task`, `list_tasks`-Signatur,
  Policy-Input-Modell (§14.3/4/6).
