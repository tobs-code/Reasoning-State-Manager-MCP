# RSM Phase 7.4 – Approval und Execution Handoff

## 1. Ziel und Abgrenzung

Phase 7.4 führt die Freigabe- und Übergabeschicht der Policy Engine ein. Sie definiert das `Approval`-Datenmodell, die deterministische `approval_id`-Bildung und `validate_approved_proposal` als **reine Validierungs- und Handoff-Funktion**: Sie prüft ein vom Aufrufer vorgelegtes Approval gegen ein ActionProposal und einen caller-beschafften Snapshot und gibt bei Erfolg das validierte `ActionProposal` zurück. Sie führt **keine** Mutation aus, öffnet keine eigene Transaktion, erzeugt keine Events und ruft keine schreibende Core-Operation auf.

**Status:** Konventionsentwurf — **Review abgeschlossen; Entscheidungen in Master Rev 1.24 integriert** (VR-2 → `ItemNotFound`, VR-3 → `approval_id`-Formel gepinnt, VR-4 → `approved_at`-Tiefe, O-7.4-1 → keine Factory, O-7.4-2 → kein `proposal_id`-Recompute, R-2 → Signatur `Snapshot` bestätigt). Die normative Grundlage bleibt `docs/rsm-phase-7-draft.md` Rev 1.24, insbesondere §12 (Approval-Modell, Bindungsvertrag, Sicherheitsgrenze, Freshness/TOCTOU), §13.1 (Fehler-Mapping), §16.2 (Teilphasenumfang), §19 (D5, D13–D15, D30, O4, O7). Dieser Entwurf bleibt als Entscheidungsgrundlage erhalten; maßgeblich ist der Master-Vertrag. **Phase 7.4: Konzeption abgeschlossen, Implementierung nicht begonnen.**

**Verbindliche Ausgangsbasis:**

- Master Rev 1.23: §10.4 (`proposal_fingerprint`/`proposal_id`), §10.5 (`proposal_basis`), §11.7 (Proposal-Integritätsprüfung inkl. `type is bool` für `requires_*`), §12 vollständig, §13.1/§13.2, §14, §15.
- Phase 7.2: `ActionProposal`-Feldvertrag, `_proposal_content`/`_finalize_proposal` (Fingerprint-/ID-Mechanik), `PROPOSAL_TEXT_VERSION`.
- Phase 7.3: `simulate_proposals`-Integritätsprüfung als Referenz für strukturelle Proposal-Validierung; `SimulationReport` als-optionale Vorstufe (kein Pflichtbestandteil des 7.4-Vertrags).
- Tatsächliche Implementierung: `rsm/models.py` (`ActionProposal`, `SupportingRule`), `rsm/policy.py` (`_load_snapshot`, `_proposal_content`, `_finalize_proposal`, `evaluate_policy`), `rsm/canonical.py` (`request_hash`, `canonical_json`), `rsm/transitions.py` (`validate_transition`), `rsm/core.py` (`get_snapshot`, `apply_transition` — referenzierte, nicht aufgerufene Verträge), `rsm/errors.py`.

### 1.1 Explizit nicht Bestandteil von 7.4

- jede persistente Zustandsänderung, jeder Event, jede Schreibtransaktion (Ausführung ist ausschließlich Aufrufer-Verantwortung über `apply_transition` & Co. mit eigenem `idempotency_key`, Master §12.3);
- Aufrufe von `apply_transition`, `propose_transition` oder anderen schreibenden Core-Fassaden;
- Snapshot-Beschaffung durch die Engine — `get_snapshot` wird ausschließlich vom Aufrufer aufgerufen (D30, Master §12.2/§12.4);
- Approval-Persistenz, Approval-Lifecycle-Verwaltung, Widerruf, Historisierung von Freigaben (Master §3.2: „Keine Approval-Persistenz") — die Approval ist ein flüchtiges, caller-held Datenobjekt;
- Authentifizierung, Signaturen, Berechtigungsprüfung, Identitätsnachweis — `approved_by` ist caller-deklarierte Freitext-Identität (Master §12.2 Sicherheitsgrenze, O4);
- Multi-Change-Sequenzen, Inter-Change-Abhängigkeiten, `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE` (Phase 7.5, Master §19 D19);
- erweiterte Operationen jenseits `TRANSITION_ITEM` (Phase 7.5, D8);
- Task-weite Freshness-Garantie (O7 — dokumentierte TOCTOU-Grenze bleibt);
- automatische Neu-Evaluation, Auto-Aktualisierung oder stille Neuerzeugung veralteter/historischer Proposals (Master §10.5);
- Konsum von `SimulationReport` als Pflichtvoraussetzung — Simulation ist eine optionale Analysevorstufe, kein Validierungsinput.

### 1.2 Zentraler Vertragsrahmen (unverändert aus dem Phase-7-Vertrag)

- **Vorschlag, Freigabe und Ausführung sind drei getrennte Vorgänge** (Master §1, §2.2): `Approval` autorisiert ausschließlich die abstrakte, fingerprint-gebundene Transition; `reason`/`evidence_refs` sind **kein** genehmigter Inhalt; die konkrete Ausführung erfolgt atomar in der Core-Schreibtransaktion.
- **Anforderungen ≠ Werte** (Master §12.2, 1.5): `validate_approved_proposal` prüft nur deklarierte Anforderungen (`requires_reason`/`requires_evidence` als Metadaten inkl. Typkorrektheit); konkrete Werte werden ausschließlich im Core-Ausführungspfad geprüft.
- **Core bleibt alleinige Autorität** (D6): die Engine re-validiert lesend gegen den übergebenen Snapshot; die atomare Finalprüfung bleibt `apply_transition` in `BEGIN IMMEDIATE`.
- **Keine stillen Fallbacks:** jeder Vertragsverstoß ist ein typisierter Fehler; es gibt keinen „Warnings-and-continue"-Pfad (Master §12.2).

## 2. Architekturprinzipien und Verantwortungsmatrix

### 2.1 Drei-Ebenen-Modell (zentraler Entwurf)

| Ebene | Artefakt/Funktion | Ort | Charakter |
|---|---|---|---|
| **Vorschlag** | `ActionProposal` aus `evaluate_policy` (7.2) | Policy Engine | deklarierte Anforderungen, keine konkreten Werte |
| **Simulation (optional)** | `SimulationReport` aus `simulate_*` (7.3) | Policy Engine | read-only Analyse, keine Freigabe |
| **Freigabe** | `Approval` (caller-held Datenobjekt) | Aufrufer | expliziter Akt außerhalb der Engine |
| **Übergabe** | `validate_approved_proposal` → `ActionProposal` | Policy Engine | reine Validierung + Handoff, keine Mutation |
| **Ausführung** | `apply_transition` & Co. mit eigenem `idempotency_key` | Aufrufer → Core | einzige Schreibautorisierung |

Der Handoff-Vertrag ist bewusst **dünn**: `validate_approved_proposal` gibt bei Erfolg dasselbe `ActionProposal`-Objekt zurück (kein Token, kein Wrapper, keine Berechtigung). Die Übergabe an den Core ist eine **Aufrufer-Konvention**, kein maschineller Mechanismus — die Engine liefert keinen serialisierbaren „Ausführungsauftrag" und keinen Nachweis, dass der Aufrufer das Ergebnis tatsächlich an `apply_transition` weiterreicht.

### 2.2 Verantwortungsmatrix (verbindlich)

| Verantwortlichkeit | 7.2 | 7.3 | **7.4** |
|---|---|---|---|
| `ActionProposal` erzeugen | ✓ | — | — |
| Proposal simulieren | — | ✓ | — |
| Approval-Objekt konstruieren | — | — | Aufrufer (expliziter Akt); ID-Bildung deterministisch (VR-3) |
| Approval↔Proposal↔Snapshot konsistent prüfen | — | — | ✓ (`validate_approved_proposal`, 12 Checks) |
| `proposal_basis`-Ausführbarkeitsgrenze | erzeugt Kennzeichnung | durchreicht | ✓ lehnt `HISTORICAL_CONTEXT` ab |
| Konkrete `reason`/`evidence_refs` | — | Simulationseingabe | Aufrufer bei Core-Ausführung |
| Version/Transition/Reason/Evidence atomar prüfen | — | simuliert (nicht autoritativ) | ✓ Core (`apply_transition`, Ebene 4) |
| Task-weite Freshness | — | `NOT_VERIFIED`-Befund | dokumentierte Grenze (O7), keine Garantie |
| Mutation/Events/Idempotenz | — | — | ausschließlich Core via Aufrufer |

### 2.3 Modulplatzierung (Vorschlag)

`validate_approved_proposal` und `Approval` sind konzeptionell Policy-Engine-Funktionalität (Master §12.2: „Sie gehört zur Policy Engine"). Empfohlene Platzierung: eigenes Modul `rsm/approval.py` — `policy.py` ist bereits Evaluations-/Proposal-dominiert; eine eigene Datei hält die 12.3-Grenze (kein Storage/Core-Import) lokal nachprüfbar. `StaleApprovalError` gehört in `rsm/errors.py` (analog `PolicyEvaluationError`/`SimulationError`). **Keine neue Architekturentscheidung über den Master hinaus** — die Platzierung ist Implementierungsdetail und wird im Master-Integrationsschritt nur dokumentiert, falls sie der Konvention widerspricht.

## 3. Datenmodelle

### 3.1 `Approval` (Master §12.1 — wortgetreu)

```python
@dataclass(frozen=True)
class Approval:
    approval_id: str                 # deterministisch: Hash über proposal_fingerprint + approved_by
    proposal_id: str
    proposal_fingerprint: str        # BINDET an den exakten Proposal-Inhalt (12.2)
    task_id: str
    snapshot_sequence: int
    approved_by: str                 # nicht-leerer String
    approved_at: str                 # ISO-Zeitstempel (Aufrufer-Angabe; kein Core-Fakt)
    scope: Literal["SINGLE_PROPOSAL"]
```

- `frozen=True` wie alle Phase-7-Dataclasses; keine Persistenz, keine Lifecycle-Methoden.
- `approval_id` ist **kein** kryptografischer Authentizitätsnachweis (Master §12.2 Sicherheitsgrenze) — Determinismus- und Bindungsmechanismus.

### 3.2 `approval_id`-Berechnung (VR-3 — Vorschlag zur Pinning)

Der Master legt die Formel fest (SHA-256 über kanonische Serialisierung von `(proposal_fingerprint, approved_by)`, `approved_at` ausgenommen), pinnt aber nicht die exakte Struktur. **Vorschlag (VR-3-Lösung, analog `simulation_id`/`proposal_id`/`report_id`):**

```python
approval_id = "approval:" + request_hash({
    "domain": "rsm.phase7.approval_id.v1",
    "proposal_fingerprint": proposal_fingerprint,
    "approved_by": approved_by,
})
```

- Domain-Präfix `rsm.phase7.approval_id.v1` verhindert Kollisionen mit anderen Hash-Domänen; Präfix `"approval:"` analog `"proposal:"`/`"simulation:"`/`"report:"`.
- Kanonisierung ausschließlich über `request_hash` (`canonical.py`: `sort_keys`, `separators`, `ensure_ascii=False`, UTF-8, SHA-256) — keine `repr()`-, Zeit- oder Reihenfolgeabhängigkeit.
- `approved_at`, `proposal_id`, `task_id`, `snapshot_sequence`, `scope` sind **nicht** Teil der ID — sie werden über die Felder 1–8 des Prüfvertrags abgedeckt.

### 3.3 `StaleApprovalError` (Master §13.1, D15 — neue Fehlerklasse)

```python
class StaleApprovalError(RSMError):
    """Approval-Snapshot-Wasserstand veraltet (Master §12.2 Check 10, D15).

    Ausschließlich für ``approval.snapshot_sequence != task["last_event_seq"]``
    des übergebenen Snapshots. Kein ``ValidationError``-Workaround, kein
    stiller Retry, keine Auto-Aktualisierung.
    """
```

Eigene Klasse (D15-Entscheidung), keine `ValidationError`-Subklasse — die Semantik „die Approval war einmal gültig, ist aber gegen diesen Snapshot-Stand veraltet" ist von einem strukturellen Eingabefehler zu unterscheiden. Optionale Kontextfelder (`approval_id`, `snapshot_sequence`, `current_watermark`) folgen der `SimulationError`-Konvention; Ursache via `raise ... from exc` nicht erforderlich (kein Wrapping-Fall — direkter Vertragsverstoß).

### 3.4 Approval-Erzeugung — offene Konzeptionsfrage (O-7.4-1)

Der Master spezifiziert `Approval` als **caller-held Datenobjekt** und die Freigabe als „expliziten Aufrufer-Akt außerhalb der Engine" (§12.1). Er spezifiziert **keine** Funktion, die `approval_id` berechnet. Zwei konsistente Optionen:

| Option | Beschreibung | Bewertung |
|---|---|---|
| **A: reine Hilfsfunktion in der Engine** | `issue_approval(*, proposal, approved_by, approved_at) -> Approval` — füllt `proposal_id`/`proposal_fingerprint`/`task_id`/`snapshot_sequence` aus dem Proposal, berechnet `approval_id`, scope=`"SINGLE_PROPOSAL"` | deterministisch, testbar, verhindert Caller-Rechenfehler; ist **kein** Autorisierungsakt (die „Entscheidung" bleibt der Aufrufer — die Funktion montiert nur das Datenobjekt) |
| **B: vollständig caller-seitig** | Aufrufer berechnet `approval_id` selbst nach der gepinnten Formel | Master-konform, aber dupliziert Kanonisierung in jedem Aufrufer; Fehlerquelle |

**Empfehlung: Option A** als dünne, pure Montagesfunktion — analog `_finalize_proposal` in Phase 7.2 (die ebenfalls „nur" deterministische IDs berechnet und keine Autorisierung darstellt). Die Freigabe-**Entscheidung** bleibt zwingend Aufrufer-Sache; die Funktion verändert daran nichts. Falls der Master-Integrationsschritt diesen Funktionszusatz nicht will, bleibt Option B vertragskonform — die `approval_id`-Formel ist in beiden Fällen identisch. **Dies ist ein zu entscheidender Punkt vor der Implementierung.**

## 4. Funktionsvertrag `validate_approved_proposal`

### 4.1 Signatur (Master §12.2 — wortgetreu)

```python
def validate_approved_proposal(
    *,
    approval: Approval,
    proposal: ActionProposal,
    snapshot: Snapshot,
) -> ActionProposal: ...
```

- **Rückgabe:** das validierte `ActionProposal`-Objekt selbst — kein Wrapper, kein Token, keine Berechtigung. Die Identität des Objekts ist die Handoff-Aussage: „dieses Proposal hat gegen diesen Snapshot alle 12 Prüfungen bestanden".
- **`snapshot: Snapshot`** — der Master pinnt den Typ auf `Snapshot` (nicht die 7.1-Union). Historische Kontexte sind als **Proposal**-Basis ohnehin abgelehnt (`proposal_basis`-Check); als **Snapshot**-Parameter ist nur der Live-Pfad vorgesehen. Kontext-Snapshots sind nicht Vertragsgegenstand dieser Funktion — §12.4 erwähnt „äquivalente kanonische Kontext-Snapshots" nur als Beschaffungsalternative für den Aufrufer, nicht als Signatur-Erweiterung. **Präzisierungsbedarf klären:** entweder Signatur bleibt `Snapshot` (empfohlen — einfachster Vertrag) oder Union analog 7.1/7.3 (nur falls ein Anwendungsfall es erfordert; kein stiller Vertragszuwachs).
- **Reinheit (Master §12.3):** keine Storage-/SQLite-Imports, kein `store.transaction`, kein `apply_transition`/`propose_transition`, keine Events, keine Mutation, **keine Snapshot-Beschaffung** — die Engine erhält das fertige Objekt und leitet daraus intern den Validierungskontext ab (Master §12.4 Punkt 5–6). Die lesende `get_snapshot`-Transaktion liegt vollständig auf Aufrufer-Seite und endet vor der Übergabe.

### 4.2 Interne Verarbeitung

1. **Parameter-Grundtypen:** `approval` ist `Approval`, `proposal` ist `ActionProposal`, `snapshot` ist `Snapshot` → sonst `ValidationError`.
2. **Snapshot-Aufbereitung:** `_load_snapshot(snapshot)`-Äquivalent → kanonische isolierte Kopie + `task_id`-Konsistenz (`approval.task_id`/`proposal.task_id` vs. `snapshot.task["task_id"]`, Master §12.2). Beschädigte Snapshot-Struktur → `IntegrityViolation` (Master §13.1). Hinweis: `_load_snapshot` liefert für `Snapshot`-Eingabe `snapshot_source="projection"` — für die Validierung relevant sind nur `task`/`items`/`item_evidence`/`relationships`/`evidence`; die Provenienzachse des Snapshots selbst ist **nicht** Teil des Prüfvertrags (sie ist über `proposal.snapshot_sequence`/Fingerprint abgedeckt).
3. **Proposal-Strukturprüfung (vor Fingerprint-Recompute):** dieselbe Disziplin wie `simulate_proposals` §11.7 — `type is str`/`type is int`-Exaktverträge, `supporting_rules` nicht leer aus `SupportingRule`, `requires_evidence`/`requires_reason` **`type is bool`** (Master Rev 1.23-Präzisierung gilt für die Proposal-Struktur allgemein; §12.2 fordert „Existenz und Typkorrektheit" als Teil der Strukturprüfung). Ein Fingerprint-Recompute über malformed Felder darf nicht crashen — strukturelle Prüfung steht zuerst. **Deduplication-Hinweis:** die Checkliste ist mit §11.7 weitgehend identisch; eine gemeinsame interne Hilfsfunktion (`_validate_action_proposal_structure`) vermeidet Divergenz — Implementierungsentscheidung, kein Vertragsunterschied.
4. **Prüfvertrag Checks 1–12** in der Master-Reihenfolge: Approval-Felder (1–8) → `proposal_basis` (9) → Snapshot-Frische (10) → Version + Transition (11–12). Jeder Verstoß terminiert sofort mit dem spezifizierten Fehler — kein sammeln von Teilbefunden.
5. **Rückgabe** des unveränderten `proposal`-Objekts.

### 4.3 Die 12 Checks — Umsetzungshinweise

| # | Check | Umsetzung |
|---|---|---|
| 1–4 | `proposal_id`/`fingerprint`/`task_id`/`snapshot_sequence`-Gleichheit | Feldvergleiche; `ValidationError` |
| 5 | `approval_id`-Recompute | `request_hash` über die gepinnte VR-3-Struktur; `ValidationError` |
| 6 | `approved_by`: `type is str`, `strip()` nicht leer | `ValidationError` |
| 7 | `approved_at`: `type is str` + ISO-8601-Prüftiefe (VR-4) | `ValidationError` |
| 8 | `scope == "SINGLE_PROPOSAL"` | `ValidationError` |
| 9 | `proposal_basis == "CURRENT_SNAPSHOT"` | `ValidationError` — Historie bleibt nicht ausführbar |
| 10 | `approval.snapshot_sequence == task["last_event_seq"]` | **`StaleApprovalError`** |
| 11 | `proposal.expected_version == item.version` | **`VersionConflict`** |
| 12 | `validate_transition(item_type, status, target_status)` | **`InvalidTransition`** → `MATRIX`-Verweigerung; andere interne Fehler → `IntegrityViolation` (analog 7.3-Behandlung) |

**Zusätzliche interne Konsistenz (Vorschlag, kein Master-Zwang):** Check 2 recomputet den Fingerprint; optional sollte auch `proposal.proposal_id` gegen die Ableitung aus dem Fingerprint geprüft werden (analog `simulate_proposals`). Der Master verlangt das nicht ausdrücklich — die `proposal_id` ist über Check 1 an die Approval gebunden und der Fingerprint ist die eigentliche Inhaltsidentität. **Entscheidung offen (O-7.4-2):** mitaufnehmen (billig, konsistent mit 7.3) oder Master wortgetreu lassen.

### 4.4 Was `validate_approved_proposal` nie prüft

- **Konkrete `reason`/`evidence_refs`** — nicht im Proposal enthalten, nicht im Aufruf; ausschließlich Core-Ausführungspfad (Master §12.2 „Anforderungen ≠ Werte", §13.1).
- **`idempotency_key`** — kein Teil des Vertrags; `IdempotencyConflict` entsteht nur im Core-Pfad.
- **Ob `requires_reason`/`requires_evidence` deklariert *und*betrieben erfüllt sind** — nur Deklaration + Typ; Handoff-Erfolg bedeutet „Anforderungen deklariert", nicht „Werte gültig".
- **Ob der Aufrufer den Snapshot unmittelbar zuvor beschafft hat** — dokumentierte Aufrufer-Verantwortung; die Engine prüft nur den Inhalt des übergebenen Objekts.
- **Ob der Aufrufer das Ergebnis tatsächlich ausführt** — Handoff ist keine Ausführungsautorisierung.
- **Task-weite Frische** — O7 bleibt offen; einzige garantierte Frische ist Item-Version in der Core-Transaktion.

## 5. Fehlersemantik

### 5.1 Fehler-Mapping (Master §13.1 — wortgetreu + Umsetzungshinweise)

| Situation | Fehler |
|---|---|
| `approval`/`proposal`/`snapshot` Grundtypen falsch, `task_id`-Inkonsistenz | `ValidationError` |
| Approval-Feldverstöße (Checks 1–8), `proposal_basis != "CURRENT_SNAPSHOT"` (9) | `ValidationError` |
| `approval.snapshot_sequence` ≠ `task["last_event_seq"]` (10) | **`StaleApprovalError`** |
| `proposal.expected_version` ≠ `item.version` (11) | **`VersionConflict`** |
| `validate_transition` verweigert (12) | **`InvalidTransition`** |
| Snapshot-Strukturbruch, technische Sicht inkonsistent | `IntegrityViolation` |
| `proposal.item_id` nicht im Validierungs-Snapshot | **VR-2 — offen, siehe 5.2** |
| Unbekannte Task | `TaskNotFound` (vom `get_snapshot`-Pfad des Aufrufers; die Funktion selbst erhält ein Snapshot-Objekt — bei `task_id`-Inkonsistenz → `ValidationError`) |
| Unerwartete interne Fehler | `ApprovalValidationError` **nicht** vorgesehen — analog `SimulationError`-Diskussion: Master führt keine eigene Fehlerklasse für 7.4 ein; interne unerwartete Fehler propagieren als ursprüngliche Exception oder `IntegrityViolation` (Snapshot-Ableitung). **Vorschlag (O-7.4-3):** kein neuer Fehlertyp, `raise ... from exc`-Disziplin; bei Bedarf analog `SimulationError` nachrüsten — kein stiller Wrapper. |

### 5.2 VR-2 — Vorschlag zur Klärung (verbindlich vor Implementierung)

`proposal.item_id` existiert nicht im Validierungs-Snapshot: Check 11 braucht `item.version`, Check 12 braucht `item.status`/`item_type`. Fehlerart nicht festgelegt (`ItemNotFound` vs. `ValidationError`).

**Empfehlung: `ItemNotFound`.** Begründung: Der Snapshot ist valide; das Proposal referenziert eine nicht-existente Entität — eine **Referenzintegritätsverletzung**, keine strukturelle Eingabeformatverletzung. `ItemNotFound` ist die etablierte Core-Fehlerklasse für genau diesen Fall (`apply_transition` auf unbekanntes Item → `ItemNotFound`). `ValidationError` würde einen Datenbefund (Item fehlt) mit einem Formatbefund (Aufruf falsch geformt) verwechseln. Gegenargument: `proposal` ist Caller-Eingabe — aber dasselbe gilt für `apply_transition`-Parameter, die ebenfalls `ItemNotFound` liefern. **Zu entscheiden vor Implementierung; Empfehlung `ItemNotFound`.**

### 5.3 VR-3 — siehe 3.2 (Vorschlag gepinnt).

### 5.4 VR-4 — Vorschlag zur Klärung

`approved_at`-Prüftiefe: Master verlangt „deklariertes Zeitstempelformat (ISO-8601-String, `type is str`) — Metadatenprüfung, kein Frische-Nachweis".

**Empfehlung: pragmatische Mitte** — `type is str` + `strip()` nicht leer + `datetime.fromisoformat()`-parsbar (Python ≥3.11 akzeptiert `Z` und die ISO-Formen; für 3.10-Kompatibilität `Z`→`+00:00`-Normalisierung oder `datetime.strptime` mit explizitem Format). **Nicht** erforderlich: strikte RFC-3339-Subset-Prüfung, Zeitzonen-Pflicht, Kalender-Semantik über Parsebarkeit hinaus. `approved_at` ist Metadaten ohne fachliche Entscheidung (D14) — die Prüftiefe soll Format-Korruption abfangen, nicht Kalenderpolitik erzwingen. **Zu entscheiden vor Implementierung.**

### 5.5 Ablehnungsreihenfolge (verbindlich, Master §12.2 „Reihenfolge")

Approval-Felder (1–8) → `proposal_basis` (9) → Frische (10) → Version/Transition (11–12). Ein Proposal, das die Approval-Prüfung nicht besteht, erreicht niemals eine Core-Operation. **Frühester Fehler gewinnt** — kein Fehler-Sammeln.

## 6. Determinismus, Identität, Provenienz

### 6.1 Determinismus

- `validate_approved_proposal` ist pure Funktion über `(approval, proposal, snapshot)` — gleiche Eingaben → gleiches Ergebnis (erfolgreiche Rückgabe oder identischer Fehler). Keine Zeit-, Zufalls- oder Umgebungsabhängigkeit; `approved_at` ist Eingabe, nicht intern erzeugt.
- `approval_id`/`proposal_fingerprint`/`proposal_id` sind inhalt-addressiert über `request_hash` — identische logische Freigaben (gleiches `(fingerprint, approved_by)`, anderes `approved_at`) → **dieselbe** `approval_id` (Master §12.1, dokumentierte Konsequenz).

### 6.2 Identitätsebenen (ehrlich getrennt)

| Ebene | Was sie beweist | Was sie **nicht** beweist |
|---|---|---|
| `proposal_fingerprint` | Inhaltsgleichheit des `ActionProposal` | Authentizität des Erzeugers |
| `approval_id` | Interne Konsistenz `(fingerprint, approved_by)` | Identität/Berechtigung des `approved_by` |
| `approved_by`/`approved_at` | caller-deklarierte Metadaten | verifizierte Identität/Zeit |
| Handoff-Rückgabe | „gegen diesen Snapshot bestanden" | Frische bis Ausführungszeitpunkt, Ausführungsabsicht |

### 6.3 Provenienz und Auditierbarkeit

- `ActionProposal.supporting_rules` trägt `(policy_id, policy_version, rule_id, rule_version, outcome, priority)`-Provenienz — über den Fingerprint an die Approval gebunden.
- `DecisionReport.report_id` (falls vorhanden) identifiziert den Evaluationskontext; die Approval referenziert den Proposal-Inhalt, nicht den Report — ein Proposal kann aus jedem Report mit identischem Inhalt stammen.
- **Keine Persistenz:** Die Approval existiert nur als Objekt; ihre Historie ist Aufrufer-Verantwortung (außerhalb des Kern-Scopes, Master §3.2). Provenienz innerhalb des Systems ist damit auf die Objekt-Lebensdauer des Aufrufs beschränkt — dokumentierte Grenze.
- `StaleApprovalError`/`VersionConflict`/`InvalidTransition` sind selbst die Audit-Spur: jede Ablehnung ist ein typisierter, reproduzierbarer Befund gegen einen konkreten Snapshot-Stand.

## 7. Abgrenzung zu Phase 7.5

| Thema | 7.4 | 7.5 (reserviert) |
|---|---|---|
| Operationen | nur `TRANSITION_ITEM` (D8) | erweiterte Operationen |
| Änderungen | ein Proposal = eine Transition | Multi-Change-Sequenzen, Abhängigkeiten |
| Befunde | — | `BLOCKED_BY_PREVIOUS_CHANGE`, `INVALID_SEQUENCE` (aus 7.3 reserviert, D19) |
| Ausführung | eine `apply_transition`-Aufruf je Proposal | Multi-Entity-Apply mit Teilfehler-Semantik (Master §3.2, §12.2 „Multi-Vorschlag-Ausführung") |
| Freshness | Item-Version + Task-Watermark (Snapshot) | ggf. Task-weite atomare Frische (O7 — eigene Core-Entscheidung) |

7.4 liefert **keine** Mechanik für Sequenzabhängigkeiten: Zwei genehmigte Proposals werden weiterhin als **unabhängige** Aufrufer-Ausführungen behandelt — ein Fehlschlag des ersten stoppt den zweiten nicht automatisch, es gibt keinen impliziten Rollback (Master §12.2, „Multi-Vorschlag-Ausführung").

## 8. Testmatrix (Phase 7.4 — Kernfälle, Master §17 + Entwurfsergänzungen)

| Bereich | Szenario | Erwartung |
|---|---|---|
| Approval-Modell | `approval_id`-Berechnung | deterministisch; `approved_at`-Variation → gleiche ID; Domain/Präfix korrekt |
| Check 1–8 | je ein Feld-Mismatch (`proposal_id`, `fingerprint`, `task_id`, `snapshot_sequence`, `approval_id`, `approved_by` leer/nicht-str, `approved_at` invalid, `scope`) | `ValidationError` |
| Check 9 | `proposal_basis="HISTORICAL_CONTEXT"` + gültige Approval | `ValidationError`; Approval macht Historie nicht ausführbar |
| Check 10 | `approval.snapshot_sequence` ≠ `last_event_seq` | **`StaleApprovalError`** |
| Check 11 | `expected_version` ≠ `item.version` | **`VersionConflict`** |
| Check 12 | Transition-Matrix-Verweigerung | **`InvalidTransition`** |
| VR-2 | `item_id` nicht im Snapshot | `ItemNotFound` (bei Annahme der Empfehlung) |
| Struktur | Proposal mit malformed Feldern + selbstkonsistentem Fingerprint | `ValidationError` vor Recompute-Crash |
| Struktur | `requires_evidence`/`requires_reason` Nicht-Bool (Rev-1.23-Vertrag) | `ValidationError` |
| Handoff | gültiges Proposal + aktuelle Approval + frischer Snapshot | Rückgabe = identisches `proposal`-Objekt; **kein** Storage-/Event-Nachweis nötig (read-only per Konstruktion) |
| Read-only | `verify_replay`/`get_events`/Snapshot-Zustand vor/nach | unverändert; keine Caller-Objekt-Mutation |
| Fehlergrenzen | `reason`/`evidence_refs`-Verstöße | **nie** aus `validate_approved_proposal` — nur Core-Pfad |
| Determinismus | gleiche Eingaben wiederholt | identisches Ergebnis; `approval_id` stabil |
| Idempotenz-Bezug | doppelter Validierungslauf | beide erfolgreich (pure Funktion); `idempotency_key` nicht im Vertrag |

## 9. Offene Entscheidungen (vor Implementierung zu klären)

| ID | Frage | Vorschlag |
|---|---|---|
| **O-7.4-1** | Approval-Erzeugungsfunktion (`issue_approval` o. ä.) ja/nein | **ja** — Option A (3.4); alternativ caller-seitig mit gepinnter Formel |
| **O-7.4-2** | `proposal_id`-Recompute zusätzlich zu Fingerprint in `validate_approved_proposal` | optional — Master wortgetreu lässt es weg; Aufnahme konsistent mit 7.3 |
| **VR-2** | `item_id`-Fehlen → Fehlerart | **`ItemNotFound`** (Empfehlung, 5.2) |
| **VR-3** | `approval_id`-Serialisierung | Domain `rsm.phase7.approval_id.v1` + `{domain, proposal_fingerprint, approved_by}` (3.2) |
| **VR-4** | `approved_at`-Prüftiefe | `type is str` + nicht leer + `fromisoformat`-parsbar (5.4) |
| **O-7.4-3** | eigener `ApprovalValidationError` nötig? | **nein** — Master führt keinen ein; `raise ... from exc`-Disziplin reicht |
| **O4 (Master)** | `approved_by` als freier String vs. Identitätsobjekt | bleibt offen — Master-Default beibehalten (caller-deklarierte Freitext-Identität) |
| **O7 (Master)** | Task-weite Freshness | bleibt offen — dokumentierte TOCTOU-Grenze, keine 7.4-Aufgabe |

## 10. Zusammenfassung der Konzeption

Phase 7.4 ist der **dünnste** Teil der Policy-Engine: ein Frozen-Dataclass (`Approval`), eine deterministische ID-Formel, eine Fehlerklasse (`StaleApprovalError`) und eine einzige pure Funktion (`validate_approved_proposal`) mit einem 12-stufigen, strikt geordneten Prüfvertrag. Der Großteil des Vertrags ist im Master Rev 1.23 bereits verbindlich fixiert; die Konzeption identifiziert **fünf konkrete Klärungspunkte** (VR-2, VR-3, VR-4 verbindlich; O-7.4-1/O-7.4-2 als Entwurfsentscheidungen), von denen drei eine Master-Präzisierung erfordern. Die Architektur bleibt innerhalb der etablierten Grenzen: keine Persistenz, keine Authentifizierung, keine Mutation, keine Snapshot-Beschaffung, keine versteckte Ausführungssemantik — die eigentliche Zustandsänderung bleibt ausschließlich Sache des Core über die Aufrufer-Facade `apply_transition`.
