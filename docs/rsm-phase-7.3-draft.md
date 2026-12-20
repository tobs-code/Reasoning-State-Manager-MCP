# RSM Phase 7.3 – Simulation / Dry-Run

## 1. Ziel und Abgrenzung

Phase 7.3 führt die read-only Simulationsebene der Policy Engine ein. Sie prüft hypothetische Zustandsänderungen gegen einen vom Aufrufer übergebenen kanonischen RSM-Zustand (Snapshot, Kontext oder historischer Kontext) und liefert strukturierte, deterministische Ergebnisse — ohne jede Mutation, ohne Events, ohne Persistenz und ohne jede Freigabe- oder Ausführungssemantik.

**Status:** Entwurf — **in Master Rev 1.22 übernommen** (§11.5–§11.7, §13.1, D39–D42; F-1-Klarstellung §11.2; Änderungsnachweis Master §21.22/§21.23). Revision 1.1 bleibt als Entscheidungsgrundlage erhalten; maßgeblich ist ab jetzt der Master-Vertrag.

**Verbindliche Ausgangsbasis:**

- Master-Spezifikation: `docs/rsm-phase-7-draft.md` Rev 1.20 — insbesondere §11 (Simulation, vier Prüfebenen, `SimulatedChange`, `NotVerifiedRecord`, `SIMULATION_CHECKS_KATALOG`/`SIMULATION_CHECKS_VERSION = 1`), §10 (`ActionProposal`-Vertrag aus Phase 7.2), §12 (Approval/Execution-Handoff = Phase 7.4), §13 (Fehler-Mapping), §14 (Determinismus), §16.2 (Teilphasentabelle), §19 (D6, D19, D21, D30, O2, O7).
- Phase 7.1: `evaluate_policy`-Vertrag, `DecisionReport`-Modell, Snapshot-/Kontext-Aufbereitung (`_load_snapshot`-Äquivalent), Fehlergrenzen.
- Phase 7.2: `docs/rsm-phase-7.2-draft.md` Rev 1.7 — `ActionProposal`-Feldvertrag, `proposal_basis`-Semantik, `proposal_fingerprint`/`proposal_id`-Mechanik, `PROPOSAL_TEXT_VERSION`, `preconditions = ()`-Vertragsstand (D38/VR-5).
- Tatsächliche Implementierung: `rsm/models.py`, `rsm/policy.py`, `rsm/transitions.py` (`TRANSITIONS`, `validate_transition`, `FINAL_REQUIRING_SUPPORT`), `rsm/core.py` (`_validate_transition`, `_validate_refs`, `apply_transition` — als referenzierter, nicht aufgerufener Vertrag), `rsm/errors.py`, `rsm/conflicts.py` (`validate_conflict_snapshot`, `canonical_from_historical`).

### 1.1 Explizit nicht Bestandteil von 7.3

- jede persistente oder hypothetisch persistierte Zustandsänderung (kein Schreibpfad, auch kein Dry-Run-Write);
- Events, Idempotenz-Records, Task-Watermark-Fortschreibung im reellen System;
- `Approval`-Objekte, `approval_status`-Verwaltung, Freigabeentscheidungen, Autorisierung (Phase 7.4);
- `validate_approved_proposal`, Ausführungs-Handoff, Aufrufer-Anweisungen zur Core-Ausführung (Phase 7.4);
- Aufrufe von `apply_transition`, `propose_transition` oder anderen Core-Fassaden;
- Agenten-, LLM-, Provider- oder externe Integrationen;
- persistente Speicherung von Simulationsergebnissen;
- automatische Konfliktauflösung, Statuskaskaden oder Hidden-State-Reparatur;
- Rekalkulation von Dependency-/Impact-Analysen oder Conflict-Findings auf dem hypothetischen Zustand (Master O2 — dokumentierte `limitations`-Einschränkung);
- Task-weite Freshness-Garantie (Master O7 — Phase 7.4/7.5-Thema).

### 1.2 Zentraler Vertragsrahmen (unverändert aus dem Phase-7-Vertrag)

- **Die vier Zustände bleiben getrennt** (Master §2.2): Ein Simulationsergebnis ist *weder* eine Policy-Empfehlung noch eine technische Ausführbarkeitszusage noch eine Freigabe noch eine Ausführung. `MATRIX_VALID` + `PRECONDITIONS_MET` bedeutet ausschließlich: „gegen den übergebenen Snapshot ist die Transition matrix-konform und die simulierten Vorbedingungen sind erfüllt" (Master §11.2, §11.4).
- **Core bleibt alleinige Autorität** (Master §2.1, §3.1, D6): Die Simulation verwendet `validate_transition` unverändert und spiegelt die Core-Vorbedingungsregeln als *Befunde* — sie dupliziert keine Transition-Matrix und implementiert keine abweichende Interpretation.
- **Keine stillen Fallbacks:** Strukturverletzungen sind `ValidationError`/`IntegrityViolation`; negative Simulationsergebnisse sind strukturierte Report-Daten, keine Exceptions.
- **Read-only ist Konstruktionsprinzip, kein Versprechen:** der gesamte Simulationspfad wird aus kanonischen Kopien und reinen Funktionen gebaut; der Nachweis ist in Abschnitt 10 spezifiziert.

## 2. Architekturprinzipien und Verantwortungsmatrix

### 2.1 Zwei-Ebenen-Modell (zentraler Entwurf)

Der Master-Vertrag §11 spezifiziert `simulate_changes` auf der **Change-Ebene**: Ein `SimulatedChange` trägt konkrete Ausführungsparameter (`reason`, `evidence_refs`) und eine explizite `sequence`. Ein `ActionProposal` aus Phase 7.2 dagegen trägt **nur deklarierte Anforderungen** (`requires_reason`, `requires_evidence`) — keine konkreten Werte (Master D22/D25: „Anforderungen ≠ Werte").

Phase 7.3 trennt daher zwei Verträge:

| Ebene | Funktion | Input | Zweck |
|---|---|---|---|
| **Change-Ebene** | `simulate_changes` | `Iterable[SimulatedChange]` + `policies` | generische Dry-Run-Sequenz beliebiger Item-Transitionen — **Master §11 wortgetreu** |
| **Proposal-Ebene** | `simulate_proposals` | `Iterable[SimulatedProposal]` + `policies` | Proposal-gebundene Simulation mit Provenienz, `expected_version`-Konsistenz und Anforderungsabgleich — **Ergänzung dieses Entwurfs** (O-7.3-2) |

`simulate_proposals` ist eine **Facade**: Sie validiert die Proposal-Objekte, bildet sie deterministisch auf `SimulatedChange`-Objekte ab und delegiert an dieselbe Sequenz-Maschinerie wie `simulate_changes`. Es gibt **keine** zweite, abweichende Simulationssemantik — dieselben vier Prüfebenen, dieselbe Fortschreibungsregel, derselbe Report-Kern.

### 2.2 Verantwortungsmatrix (verbindlich, aus den tatsächlichen Verträgen abgeleitet)

| Verantwortlichkeit | 7.2 | 7.3 | 7.4 |
|---|---|---|---|
| Policy auswerten (`evaluate_policy`) | ✓ | optional (`post_evaluation`) | — |
| `ActionProposal` erzeugen | ✓ | — | — |
| Konkrete `reason`/`evidence_refs` bereitstellen | — | ✓ (Aufrufer via `SimulatedProposal`) | ✓ (Aufrufer bei Core-Ausführung) |
| Proposal simulieren | — | ✓ (`simulate_proposals`) | — |
| Generische Änderung simulieren | — | ✓ (`simulate_changes`) | — |
| Transition-Zulässigkeit (Matrix + simulierte Vorbedingungen) gegen Snapshot prüfen | — (bewusst nicht geprüft; `limitations`-Literal) | ✓ (Snapshot-Aussage) | ✓ (atomare Re-Validierung im Core) |
| `expected_version`-Konsistenz gegen Zustand prüfen | erzeugt `expected_version` aus technischer Sicht | ✓ (`expected_version_check`, Snapshot-/Hypothetisch-Aussage) | ✓ (`VersionConflict`, atomar) |
| `proposal_basis`-Ausführbarkeitsgrenze durchsetzen | setzt `CURRENT_SNAPSHOT`/`HISTORICAL_CONTEXT` | reicht `proposal_basis` durch, **simuliert beide Basen** | ✓ (lehnt `HISTORICAL_CONTEXT` ab, Check 9) |
| Freigabeentscheidung (`Approval`) | — | — | ✓ (Aufrufer-Akt) |
| `validate_approved_proposal` / Handoff | — | — | ✓ |
| Core-Mutation (`apply_transition` & Co.) | — | — | Aufrufer → Core |
| `NOT_VERIFIED`-Einschränkungen dokumentieren | — | ✓ (`SIMULATION_CHECKS_KATALOG`) | — |

**Grenzregel:** 7.3 liefert ausschließlich *beschreibende* Simulationsergebnisse. Es existiert in 7.3 **kein** Pfad, der aus einem `MATRIX_VALID`- oder `PRECONDITIONS_MET`-Ergebnis eine Freigabe, eine Autorisierung oder eine Ausführung ableitet.

### 2.3 Fehler- und Integritätsmodell (Überblick)

Drei disjunkte Fehlerklassen-Räume (Details in Abschnitt 8):

1. **Eingabevertragsverletzungen** (Caller-Daten, Snapshot-Referenzen, Sequenzmengen) → `ValidationError` vor Simulationsbeginn.
2. **Interne Inkonsistenzen** (Snapshot-Strukturbruch, Katalog-Verstoß, unerwartete Simulationsfehler) → `IntegrityViolation` / `SimulationError` (neu vorgeschlagen, O-7.3-4).
3. **Negative Simulationsergebnisse** (Matrix ungültig, Vorbedingung verletzt, nicht verifizierbar) → **keine** Exceptions, sondern strukturierte Report-Felder.

## 3. Datenmodelle

Alle neuen Typen sind `frozen=True`-Dataclasses, analog zum Konventionsstil von `models.py`/`policy.py`. Feldreihenfolge und Typen sind verbindlich.

### 3.1 `SimulatedChange` (Master §11.1 — wortgetreu)

```python
@dataclass(frozen=True)
class SimulatedChange:
    sequence: int                  # explizite Positionsnummer (1..n), keine implizite Ordnung
    operation: Literal["TRANSITION_ITEM"]
    item_id: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...] = ()
```

- `operation` ist auf `"TRANSITION_ITEM"` beschränkt (Master D8); weitere Operationen sind reserviert, nicht instanziierbar.
- `reason` ist ein Pflichtfeld — es sind **konkrete Ausführungsparameter**, keine Proposal-Deklaration.

### 3.2 `NotVerifiedRecord` und `SIMULATION_CHECKS_KATALOG` (Master §11.3 — wortgetreu)

```python
@dataclass(frozen=True)
class NotVerifiedRecord:
    check: str      # ausschließlich Werte aus SIMULATION_CHECKS_KATALOG (SIMULATION_CHECKS_VERSION = 1)
    detail: str     # Pflichtfeld; leerer String = keine zusätzliche Erläuterung; darf den check-Wert niemals ersetzen
```

`SIMULATION_CHECKS_VERSION = 1` mit exakt drei `check`-Werten — **immer, je simulierter Änderung** (Master §11.3, D21):

| `check` | Bedeutung |
|---|---|
| `version_freshness` | Item-Version zum realen Ausführungszeitpunkt kann von der simulierten abweichen |
| `idempotency_collision` | `idempotency_key`-Kollision/Already-run nicht prüfbar (Key unbekannt) |
| `concurrent_transaction` | konkurrierende Schreibtransaktion blockiert/serialisiert nicht vorhersagbar |

Ein `check`-Wert außerhalb des Katalogs ist ein Vertragsverstoß → `IntegrityViolation`. Katalog-Erweiterungen erfordern einen Versionssprung (analog `POLICY_PREDICATES_VERSION`/`PROPOSAL_TEXT_VERSION`).

### 3.3 `SimulatedChangeResult` (neu in diesem Entwurf — Master überlässt die Feldliste)

Der Master (§11.3) verlangt pro Änderung: `sequence`, die vier Ebenen-Ergebnisse, `state_advanced`, `not_verified`-Liste und die Änderung selbst als Provenienz. Dieses Modell pinnt die konkrete Feldliste:

```python
@dataclass(frozen=True)
class SimulatedChangeResult:
    sequence: int
    operation: str                          # "TRANSITION_ITEM" (aus SimulatedChange übernommen)
    item_id: str
    target_status: str
    reason: str
    evidence_refs: tuple[str, ...]
    matrix_result: Literal["MATRIX_VALID", "MATRIX_INVALID"]
    precondition_result: Literal["PRECONDITIONS_MET", "PRECONDITION_VIOLATION", "NOT_VERIFIABLE"]
    matrix_detail: str                      # deterministischer Befundtext; "" bei MATRIX_VALID
    precondition_detail: str                # deterministischer Befundtext; "" bei PRECONDITIONS_MET
    state_advanced: bool
    not_verified: tuple[NotVerifiedRecord, ...]
    proposal: ProposalSimulationRecord | None = None
```

- `reason`/`evidence_refs` werden vollständig übernommen — sie sind Teil der simulierten Änderung und für die 7.4-Nachvollziehbarkeit erforderlich (Master §11.3 „Änderungsliste").
- `matrix_detail`/`precondition_detail` tragen die „Matrix-Befunde"/„Vorbedingungs-Befunde" aus der Master-Fortschreibungstabelle (11.3). Die Werte sind **deterministische Literale** (Abschnitt 6.4), keine Exception-Messages — sie bleiben bei identischen Eingaben byte-identisch.
- `state_advanced` ist das verbindliche Fortschreibungsflag (Master D19).
- `proposal` ist `None` für `simulate_changes`-Ergebnisse; für `simulate_proposals` trägt es den optionalen Proposal-Record (Abschnitt 3.5). **Ein einziges Ergebnis- und Report-Modell für beide Funktionen** — keine Parallelarchitektur.
- Die vierte Ebene („abschließende technische Validierung") ist **kein** Ergebnisfeld — sie ist ausdrücklich nicht Teil der Simulation (Master §11.2) und erscheint als `limitations`-Eintrag.

### 3.4 `ProposalSimulationRecord` (Proposal-Provenienz, optional)

```python
@dataclass(frozen=True)
class ProposalSimulationRecord:
    proposal_id: str
    proposal_fingerprint: str
    proposal_basis: str                           # "CURRENT_SNAPSHOT" | "HISTORICAL_CONTEXT"
    proposal_snapshot_sequence: int
    expected_version_check: Literal["MATCH", "MISMATCH"]
    requirements_check: Literal["MET", "VIOLATION"]
```

- `expected_version_check` ist der prüfbare Snapshot-/Hypothetisch-Befund zur Proposal-Version (Abschnitt 5.4); `requirements_check` ist der Abgleich der deklarierten Proposal-Anforderungen gegen die gelieferten Werte (Abschnitt 5.5). Beide sind **zusätzliche** Proposal-Befunde — sie verändern `matrix_result`/`precondition_result`/`state_advanced` nicht.
- Die Record-Felder sind Teil des kanonischen Ergebnisinhalts (Fingerprint-/`simulation_id`-Einbeziehung, Abschnitt 9).

### 3.5 `SimulationReport` — einziger Report-Typ für beide Funktionen (Master §11.3 — Feldliste von diesem Entwurf ergänzt)

```python
@dataclass(frozen=True)
class SimulationReport:
    simulation_id: str                     # deterministisch abgeleitet (Abschnitt 9)
    task_id: str                           # Task des übergebenen Snapshots
    snapshot_source: str                   # "projection" | "event_log" (der übergebene Snapshot)
    snapshot_sequence: int
    simulation_checks_version: int         # = SIMULATION_CHECKS_VERSION (= 1)
    results: tuple[SimulatedChangeResult, ...]
    post_evaluation: DecisionReport | None
    limitations: tuple[str, ...]
```

- `results` ist nach `sequence` aufsteigend sortiert (entspricht der Ausführungsreihenfolge, Master §11.3).
- `post_evaluation` ist `None`, wenn `policies` leer ist; sonst ein `DecisionReport` über den **finalen hypothetischen Zustand** (Abschnitt 7.3).
- `limitations` ist eine sortiert-dedupizierte Literals-Menge (Abschnitt 7.4).
- `simulation_checks_version` ist die Reproduzierbarkeitsachse der Simulationsprüfung — analog `predicate_catalog_version` im `DecisionReport`.
- `task_id` ist Report-Provenienz analog `DecisionReport.task_id` — es ist Teil des kanonischen Identitätsinhalts (Abschnitt 9.2).
- `simulate_changes` und `simulate_proposals` liefern **denselben** `SimulationReport`-Typ; der Unterschied liegt ausschließlich in `results[*].proposal` (`None` vs. `ProposalSimulationRecord`) und den daraus abgeleiteten `limitations`-Literalen.

### 3.6 Proposal-Eingabe: `SimulatedProposal` (Input-Typ, nur `simulate_proposals`)

```python
@dataclass(frozen=True)
class SimulatedProposal:
    proposal: ActionProposal
    reason: str
    evidence_refs: tuple[str, ...] = ()
```

- `SimulatedProposal` koppelt das Proposal mit den konkreten Ausführungsparametern, die das Proposal bewusst nicht enthält (Master D22/D25). `reason` ist Pflichtfeld, `evidence_refs` default `()` — exakt der `SimulatedChange`-Parametervertrag.
- `simulate_proposals` bildet jedes `SimulatedProposal` deterministisch auf ein `SimulatedChange` ab (Abschnitt 4.3) und reichert das resultierende `SimulatedChangeResult` um den `ProposalSimulationRecord` an — **keine** zweite Ergebnissemantik, keine abweichende Matrix oder Fortschreibungsregel.

## 4. Input-Vertrag

### 4.1 Signaturen

```python
def simulate_changes(
    *,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    changes: Iterable[SimulatedChange],
    policies: Iterable[Policy] = (),
) -> SimulationReport: ...

def simulate_proposals(
    *,
    snapshot: Snapshot | ContextObject | HistoricalContextObject,
    proposals: Iterable[SimulatedProposal],
    policies: Iterable[Policy] = (),
) -> SimulationReport: ...
```

- Beide Funktionen liefern denselben `SimulationReport`-Typ; `simulate_proposals` unterscheidet sich nur durch `results[*].proposal != None` und die resultierenden `limitations`-Literale (kein eigener Report-Typ — keine Parallelarchitektur).

- Beide Funktionen sind **reine Funktionen**: kein `self`, kein Storage-Zugriff, keine Transaktion, kein DB-Import.
- `snapshot` ist caller-beschafft (Master D30 — gleiche Architektur wie `evaluate_policy`/`validate_approved_proposal`): Die Engine verwendet ausschließlich das übergebene Objekt und leitet daraus den kanonischen Zustand ab.
- `changes`/`proposals` werden **genau einmal** vollständig materialisiert (`tuple(...)`); Materialisierungsfehler (Iterator wirft) → `ValidationError` vor Simulationsbeginn (Master §11.1). Die Materialisierung ersetzt keine implizite Sortierung.
- `policies` wird analog `evaluate_policy` materialisiert und nur für `post_evaluation` verwendet; leere Policies → `post_evaluation=None`.

### 4.2 Snapshot-Aufbereitung und Isolationsvertrag

- Der übergebene Snapshot wird nach dem **identischen Kanonisierungspfad** wie in `evaluate_policy` aufbereitet: `_load_snapshot`-Äquivalent (Snapshot → `_canonical_from_snapshot`; ContextObject → `_canonical_from_context_object`; HistoricalContextObject → `canonical_from_historical` + vollständiges Deepcopy), danach `validate_conflict_snapshot`.
- `snapshot_source`/`snapshot_sequence` werden aus demselben Kanonisierungsakt abgeleitet (`"projection"`/`"event_log"`, `last_event_seq`/`as_of_sequence`) — keine zweite, abweichende Ableitung.
- Strukturverletzungen des Snapshots → `IntegrityViolation` (gleiche Fehlergrenze wie `evaluate_policy`; `validate_conflict_snapshot` wirft bereits `IntegrityViolation`).
- Der **hypothetische Zustand** ist ein `copy.deepcopy` der kanonischen Struktur; die Caller-Objekte werden niemals mutiert oder referenziert (Isolationsvertrag identisch zu `evaluate_policy`, Master §15).
- Es gibt **keine** zweite Snapshot-Beschaffung, keinen `get_snapshot`-Aufruf, keinen Storage-Import in der Simulationsschicht.

### 4.3 `SimulatedProposal`-Materialisierung (Facade)

- `proposals` wird einmal materialisiert; Iterator-Fehler → `ValidationError`.
- **Reihenfolge = Sequenz:** Die Position jedes `SimulatedProposal` in der materialisierten Eingabereihenfolge bestimmt seine `sequence` (1..n). Die Eingabereihenfolge ist damit die **explizite Simulationsreihenfolge** — der Aufrufer steuert sie durch die Reihenfolge seiner Eingabe (z. B. kanonische `DecisionReport.proposals`-Reihenfolge). Es gibt keine implizite Sortierung und keine Umordnung.
- Jede Position erzeugt genau ein `SimulatedChange` mit `operation="TRANSITION_ITEM"`, `item_id=proposal.item_id`, `target_status=proposal.target_status`, `reason`/`evidence_refs` aus dem `SimulatedProposal`.

## 5. Simulationsablauf

### 5.1 Pipeline (verbindliche Reihenfolge)

1. **Materialisierung:** `changes`/`proposals` → `tuple`, `policies` → `tuple`; Fehler → `ValidationError`.
2. **Snapshot-Aufbereitung:** Kanonisierung + `validate_conflict_snapshot` → `IntegrityViolation` bei Strukturbruch; `snapshot_source`/`snapshot_sequence` ableiten.
3. **Eingangsvalidierung (vor Simulationsbeginn):** Sequenzmengenprüfung, Typ-/Vokabular-/Existenzprüfungen aller Änderungen (Abschnitt 5.2). **Jeglicher Verstoß → `ValidationError`, kein Report.**
4. **Hypothetischer Zustand:** Deepcopy des kanonischen Snapshots; Item-Index für O(1)-Zugriff.
5. **Sequenzsimulation:** für `sequence = 1..n` aufsteigend: Matrixprüfung → Vorbedingungsprüfung → `NOT_VERIFIED`-Befund → Fortschreibungsentscheidung → `SimulatedChangeResult`.
6. **Proposal-Zusatzprüfungen (nur Facade):** `expected_version_check` + `requirements_check` gegen den Zustand **zum Zeitpunkt des jeweiligen Changes** (nach eventuellen Fortschreibungen vorheriger Änderungen) — Ergebnis landet in `results[i].proposal`.
7. **`post_evaluation`:** bei nicht-leeren `policies`: `evaluate_policy` über den finalen hypothetischen Zustand (Abschnitt 7.3).
8. **Report-Montage:** `results` sortiert nach `sequence`, `limitations`, `simulation_id`, Rückgabe.

### 5.2 Eingangsvalidierung von `SimulatedChange` (Master §11.3 — wortgetreu, präzisiert)

Vor jeder Sequenzmengenprüfung gilt für jedes `change.sequence`: **`type(change.sequence) is int`** — `bool`, `float`, `str` und alle anderen Typen → `ValidationError`. Die Typprüfung erfolgt ausdrücklich **vor** der Mengenprüfung.

Die Sequenzmenge muss **exakt** `{1, 2, ..., n}` sein — lückenlos, bei 1 beginnend. Doppelte, fehlende oder außerhalb liegende Sequenzen (≤ 0 oder > n) → jeweils `ValidationError`. **Keine implizite Sortierung** als Ersatz für ungültige Sequenzwerte.

Zusätzlich pro Änderung:

| Prüfung | Vertrag | Verstoß |
|---|---|---|
| `item_id` | existiert als Item im übergebenen Snapshot (task-implizit) | `ValidationError` |
| `operation` | `== "TRANSITION_ITEM"` | `ValidationError` |
| `target_status` | im `ItemStatus`-Vokabular (`type is str`, Wert in `ItemStatus`) | `ValidationError` |
| `reason` | `type is str` (Struktur); **Inhaltsleere ist Vorbedingungsbefund, kein Eingabefehler** (Abschnitt 6.2, O-7.3-1) | `ValidationError` bei Typverstoß |
| `evidence_refs` | exakt `tuple`; Einträge `type is str`, nach `strip()` nicht leer; keine Duplikate; jede ID existiert in `snapshot.evidence` | `ValidationError` |

`changes=()` ist zulässig: `n=0`, keine Ergebnisse, hypothetischer Zustand unverändert, `post_evaluation` nach Optionalitätsregel, **keine** `NOT_VERIFIED`-Einträge (Master §11.3).

### 5.3 Hypothetischer Zustand und Fortschreibungsregel (Master §11.3/D19 — wortgetreu)

- Jede `SimulatedChange` wird gegen den **letzten gültigen hypothetischen Zustand** geprüft.
- Der Zustand wird **nur** fortgeschrieben, wenn `matrix_result == "MATRIX_VALID"` **und** `precondition_result == "PRECONDITIONS_MET"`: `status → target_status`, `version → version + 1` (analog Core-Vertrag). `updated_at` und alle übrigen Felder bleiben **unverändert** — die Simulation führt keinen Zeit-Fakt ein (Determinismus).
- `task.last_event_seq` und Task-Felder werden **nicht** fortgeschrieben — keine Events, keine Watermark-Änderung.
- `MATRIX_INVALID`, `PRECONDITION_VIOLATION`, `NOT_VERIFIABLE` → kein Update; `NOT_VERIFIED`-Einträge blockieren **nicht**.
- Folgeänderungen prüfen immer gegen den letzten gültigen Zustand; eine abgelehnte Änderung hinterlässt keinen partiellen Zustand.
- `state_advanced` wird exakt nach der Master-Tabelle gesetzt und ist aus dem Report rekonstruktionsfähig.

### 5.4 `expected_version_check` (Proposal-Ebene, neu in diesem Entwurf)

Pro `ProposalSimulationRecord` wird `proposal.expected_version` mit `version` des Ziel-Items **im hypothetischen Zustand zum Zeitpunkt des Changes** verglichen (nach Fortschreibungen vorheriger Änderungen):

| Ergebnis | Bedeutung |
|---|---|
| `"MATCH"` | die deklarierte Version stimmt mit dem simulierten Zustand überein |
| `"MISMATCH"` | das Proposal ist gegen diesen Zustand veraltet (z. B. andere Version zur Generierung, oder eine vorherige simulierte Änderung hat `version+1` erzeugt) |

- `MISMATCH` ist ein **Befund, kein Abbruch**: Die Transition selbst wird weiterhin simuliert (Matrix + Vorbedingungen sind versionsunabhängig); `state_advanced` folgt unverändert der Master-Regel. Begründung: Die Simulation beantwortet „wäre die Transition gültig" — die Versionsabweichung ist eine orthogonale, prüfbare Proposal-Tatsache, die 7.4 als `VersionConflict`-Äquivalent benötigt (Master §12.2 Check 11). Die Simulation behauptet nicht, ein `MISMATCH`-Proposal sei ausführbar.
- `expected_version_check` ist **nicht** mit `version_freshness` (`NOT_VERIFIED`-Katalog) zu verwechseln: ersteres prüft die deklarierte Proposal-Version gegen den **Simulationszustand**, letzteres die reale Version zum **Ausführungszeitpunkt** — verschiedene Achsen, beide sichtbar.

### 5.5 `requirements_check` (Proposal-Ebene, neu in diesem Entwurf)

`ActionProposal` deklariert `requires_reason`/`requires_evidence` (Master D25: Anforderungen ≠ Werte). Die Facade gleicht die Deklaration gegen die tatsächlich gelieferten `SimulatedProposal`-Parameter ab:

| Ergebnis | Bedingung |
|---|---|
| `"VIOLATION"` | `proposal.requires_reason` und `reason` leer **oder** `proposal.requires_evidence` und `evidence_refs` leer |
| `"MET"` | sonst |

- `requirements_check` ist ein **zusätzlicher** Proposal-Befund: Er ändert `precondition_result`/`state_advanced` nicht. Die Core-Vorbedingungen (reason-Pflicht, `FINAL_REQUIRING_SUPPORT`) bleiben die alleinige Basis für `PRECONDITIONS_MET`/`PRECONDITION_VIOLATION`; `requirements_check` dokumentiert die **Proposal-seitige** Anforderungstreue für die 7.4-Nachvollziehbarkeit.
- `requires_reason=true` + leere `reason` schlägt zusätzlich als `PRECONDITION_VIOLATION` durch (Core reason-Pflicht ist universal) — beide Befunde sind konsistent und werden beide reported.
- **Leer-Definition:** „leer" bedeutet `not value.strip()` für `reason` und `len(evidence_refs) == 0` für Referenzen — identisch zur Core-/`SimulatedChange`-Semantik.
- **`proposal.preconditions`/`limitations`/`explanation` sind kein Simulationsinput:** Diese Felder sind beschreibende, nicht ausführbare Proposal-Daten (Master D38, §10.2/§10.6.7). Die Simulation interpretiert sie **nicht** als Prüfliste, leitet daraus keine Bedingungen ab und verändert ihr Ergebnis nicht. `preconditions` ist in 7.2 stets `()`; eine spätere Phase mit maschinellen Vorbedingungen benötigt einen eigenen Vertragsrahmen (Master §10.6.7). Ebenso fließen `proposal.limitations` (z. B. „statusübergang nicht geprüft") nicht in die Simulation ein — die Simulation *ist* die Statusübergangsprüfung und reported ihr Ergebnis eigenständig.

## 6. Transition- und Integritätsprüfung

### 6.1 Vier Prüfebenen (Master §11.2 — wortgetreu)

| Ebene | Prüfung | Ergebnis |
|---|---|---|
| **Matrix-Zulässigkeit** | `validate_transition(item_type, current_status, target_status)` aus `rsm/transitions.py` — **unverändert aufgerufen**, `item_type`/`current_status` aus dem hypothetischen Zustand | `MATRIX_VALID` / `MATRIX_INVALID` |
| **Simulierte Vorbedingungen** | Core-Vorbedingungsregeln gegen Snapshot-Daten (Abschnitt 6.2) | `PRECONDITIONS_MET` / `PRECONDITION_VIOLATION` / `NOT_VERIFIABLE` |
| **Nicht prüfbare Core-Voraussetzungen** | `version_freshness`, `idempotency_collision`, `concurrent_transaction` — `SIMULATION_CHECKS_KATALOG`, immer `NOT_VERIFIED`, je Änderung | `not_verified`-Liste |
| **Abschließende technische Validierung** | `apply_transition` bei Ausführung — **nicht Teil der Simulation** | als `limitations`-Eintrag, nicht als Ergebnisfeld |

### 6.2 Simulierte Vorbedingungen — Regelreferenz statt Duplikation (Master §3.1, D6)

Die Simulation **verwendet** die Core-Regeln, statt sie neu zu erfinden:

- **Transition-Matrix:** `validate_transition()` wird direkt aufgerufen — `InvalidTransition` wird gefangen und als `matrix_result="MATRIX_INVALID"` + `matrix_detail`-Literal gemappt. Unerwartete Fehler aus `validate_transition` (z. B. unbekannter `item_type` — durch `validate_conflict_snapshot` ausgeschlossen) → `IntegrityViolation`.
- **`FINAL_REQUIRING_SUPPORT`:** die Menge wird aus `rsm/transitions.py` **importiert**, nicht kopiert. Regel (Spiegelung von `core.py::_validate_transition`, Zeile 1124): `target_status ∈ FINAL_REQUIRING_SUPPORT` und keine `evidence_refs` und `reason` leer → Vorbedingungsverletzung.
- **Reason-Semantik — vier getrennte Fälle (O-7.3-1, verbindlich):**

  | `reason`-Fall | Ergebnis | Begründung |
  |---|---|---|
  | `type(reason) is not str` (z. B. `None`, `int`) | `ValidationError` | strukturell ungültige Eingabe — kein Simulationsgegenstand |
  | `type is str`, aber `not reason.strip()` (leer oder nur Whitespace) | `PRECONDITION_VIOLATION` + `precondition_detail="REASON_EMPTY"` | **fehlende fachliche Voraussetzung** — reguläres negatives Simulationsergebnis, keine Exception |
  | `reason` nicht leer, `target ∈ FINAL_REQUIRING_SUPPORT`, keine `evidence_refs` | `PRECONDITIONS_MET` | Core-Regel ist `not refs and not reason.strip()` — nicht-leerer reason erfüllt sie bereits |
  | `reason` leer **und** `target ∈ FINAL_REQUIRING_SUPPORT` **und** keine `evidence_refs` | `PRECONDITION_VIOLATION` | beide Regeln verletzt; `precondition_detail="REASON_EMPTY"` (kanonische Vorang vor FINAL-Literal, das in 7.3 faktisch nicht emittiert wird) |
  | `reason` nicht leer, übrige Regeln erfüllt | `PRECONDITIONS_MET` | — |

  Die Trennung ist eindeutig: **Typ-/Vokabular-/Existenzverstöße sind `ValidationError`** (technische Eingabefehler vor Simulationsbeginn); **fachlich nicht erfüllte Core-Voraussetzungen sind `precondition_result`-Befunde** (keine Exceptions). Ein `PRECONDITION_VIOLATION` wird niemals zu `ValidationError` und ein `ValidationError` niemals zu einem Report-Befund „heruntergestuft" — die Fehlergrenze ist eine Zuordnung, keine Umdeutung. Andernfalls wäre `PRECONDITION_VIOLATION` faktisch unerreichbar und die Vier-Ebenen-Trennung degeneriert — die Master-Tabelle §11.2 führt „reason-Pflicht" ausdrücklich unter *simulierte Vorbedingungen*, nicht unter Eingabeverträge.
- **Evidence-Existenz:** `evidence_refs`-Existenz im Snapshot ist **Eingangsvalidierung** (`ValidationError`, Master §11.3) — nicht Vorbedingungsergebnis. Die Core-`_validate_refs`-Prüfung (Task-Zugehörigkeit) ist im Snapshot-Kontext durch die Existenzprüfung abgedeckt; `CrossTaskReferenceError`/`EvidenceNotFound` sind ausschließlich Core-Ausführungsfehler.

**Ehrliche Grenzdokumentation:** Die Core-Regel `target ∈ FINAL_REQUIRING_SUPPORT and not refs and not reason.strip()` ist im Core faktisch redundant (reason-Pflicht wird zuvor erzwungen). Die Simulation spiegelt sie **getreu** — die Redundanz ist Core-Vertrag, keine Simulationslücke. `precondition_detail` dokumentiert den konkreten Verletzungsgrund.

### 6.3 `precondition_detail`/`matrix_detail` — deterministische Literale

| Feld | Wert bei Verstoß |
|---|---|
| `matrix_detail` | `"TRANSITION_NOT_ALLOWED"` (Matrix-Eintrag fehlt); `""` bei `MATRIX_VALID` |
| `precondition_detail` | `"REASON_EMPTY"` (reason-Pflicht); `"FINAL_TRANSITION_REQUIRES_EVIDENCE_OR_REASON"` (FINAL-Regel — in 7.3 faktisch nicht emittiert, da sie `reason`-Leerheit voraussetzt und `REASON_EMPTY` Vorrang hat); `""` bei `PRECONDITIONS_MET` |

`NOT_VERIFIABLE` (als `precondition_result`) wird in 7.3 **nicht emittiert** — mit den zwei Core-Vorbedingungen (reason, FINAL-Regel) ist jede Vorbedingung gegen den Snapshot vollständig prüfbar; der Enum-Wert bleibt für spätere Erweiterungen reserviert (analog `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE`, Master D19). Die Unterscheidung `NOT_VERIFIABLE` (Vorbedingungsstatus) vs. `NOT_VERIFIED` (Einschränkungsbefund) bleibt technisch disjunkt (Master §11.3, D21).

### 6.4 Integritätsprüfung

- `validate_conflict_snapshot` garantiert Item-/Evidence-/Relationship-Struktur (inkl. `version: int ≥ 1`, `item_type`/`status` im Vokabular, Task-Konsistenz) — Strukturbruch → `IntegrityViolation` vor Simulationsbeginn.
- `item_type`/`status` für die Matrixprüfung stammen aus dem **kanonischen, validierten** hypothetischen Zustand; nach Fortschreibung ist `status` ein `target_status` (Vokabular-geprüft), `version` ein `int`.
- `SimulatedChangeResult`-Montage gegen einen `check`-Wert außerhalb des Katalogs → `IntegrityViolation` (Master §11.3).
- Interne Index-/Lookup-Fehler (Item in Sequenz fehlt im hypothetischen Zustand trotz Eingangsvalidierung — z. B. durch unentdeckte Strukturmanipulation) → `SimulationError` (O-7.3-4), nicht stiller Fallback.

### 6.5 Proposal-Integritätsprüfung (Facade, vor Delegation)

Pro `SimulatedProposal` — nach Materialisierung, vor Sequenz-Maschinerie:

| Prüfung | Vertrag | Verstoß |
|---|---|---|
| `proposal`-Typ | `isinstance(ActionProposal)` | `ValidationError` |
| `proposal_id`/`proposal_fingerprint` | **Recompute** über den vollständigen kanonischen Inhalt (Master §10.4, `_proposal_content`-Äquivalent) — muss mit den gespeicherten Werten übereinstimmen | `ValidationError` (manipuliertes/inkonsistentes Proposal) |
| `proposal.task_id` | `== snapshot.task["task_id"]` | `ValidationError` |
| `proposal.operation` | `== "TRANSITION_ITEM"` | `ValidationError` |
| `proposal.target_status` | im `ItemStatus`-Vokabular | `ValidationError` |
| `proposal.expected_version` | `type is int`, `≥ 1` | `ValidationError` |
| `proposal.snapshot_source` | `∈ {"projection","event_log"}` | `ValidationError` |
| `proposal.snapshot_sequence` | `type is int`, `≥ 1` (Event-Sequenz-Domäne) | `ValidationError` |
| `proposal.proposal_text_version` | `type is int`, `≥ 1` | `ValidationError` |
| `proposal.preconditions`/`limitations` | `type is tuple`, alle Einträge `type is str` (beschreibende Daten, werden nicht interpretiert — §5.5) | `ValidationError` |
| `proposal.supporting_rules` | nicht-leer (`len ≥ 1`), jeder Eintrag `isinstance(SupportingRule)` | `ValidationError` |
| `proposal.explanation` | `type is str` | `ValidationError` |
| `proposal.proposal_basis` | `∈ {"CURRENT_SNAPSHOT","HISTORICAL_CONTEXT"}` | `ValidationError` |
| `proposal.approval_status` | `== "PENDING"` | `ValidationError` |
| `reason` | `type is str` | `ValidationError` |
| `evidence_refs` | `SimulatedChange`-Vertrag (tuple/str/non-empty/no-dup/Existenz) | `ValidationError` |

**Fingerprint-Recompute-Begründung:** Die Simulation reported `proposal_id`/`proposal_fingerprint` als Provenienz; ein Proposal mit falschem Fingerprint würde eine falsche Identität in den Report tragen und 7.4-Ergebnisse vergiften. Die Prüfung ist eine Caller-Eingabekonsistenzprüfung — `ValidationError`, nicht `IntegrityViolation` (kein Snapshot-Problem). `proposal.snapshot_sequence` wird **nicht** an `snapshot_sequence` gebunden — historische Proposals dürfen gegen jeden Snapshot simuliert werden (Analysezweck); die Sequenzen bleiben als getrennte Provenanzfelder sichtbar.

**Umfangsgrenze (verbindlich):** Die Integritätsprüfung validiert **ausschließlich Struktur, Selbstkonsistenz und Provenienz** des Proposal-Objekts — sie führt **keine** Policy-Evaluation, Outcome-Auflösung, Template-Prüfung oder Snapshot-Bindungsanalyse wiederhol. Ein self-konsistentes Proposal mit inhaltlich „sinnvollen", aber nicht evaluationsgestützten Werten (z. B. `snapshot_sequence` einer anderen Task-Epoche) ist simulierbar — die Simulation ist Analyse, keine Authentizitätsprüfung des Generierungsakts.

**`proposal_basis`-Behandlung:** Beide Basen sind simulierbar — die Simulation ist Analyse, keine Ausführungsautorisierung; `HISTORICAL_CONTEXT` wird im Ergebnis weitergereicht, nicht „aktualisiert" und nicht abgelehnt (Master §10.5: nur `validate_approved_proposal` lehnt historische ab, Check 9). `CURRENT_SNAPSHOT`-Proposals bleiben nicht automatisch „ausführbar" — `MATRIX_VALID` ist keine Freigabe.

## 7. Ergebnis- und Provenienzmodell

### 7.1 Was der Report behauptet — und was nicht

- `MATRIX_VALID` + `PRECONDITIONS_MET` + `state_advanced=true` = „gegen den übergebenen Snapshot (bzw. den fortgeschriebenen hypothetischen Zustand) ist die Transition matrix- und vorbedingungskonform" — **keine** Aussage über reale Ausführbarkeit (Master §11.2, §11.4).
- `expected_version_check="MATCH"` = „die deklarierte Version passt zum Simulationszustand" — **keine** Freshness-Aussage zum Ausführungszeitpunkt (dafür ist `version_freshness`/`NOT_VERIFIED` zuständig).
- `requirements_check="MET"` = „die gelieferten Parameter decken die deklarierten Anforderungen" — **keine** inhaltliche Qualitätsprüfung der Werte.
- `post_evaluation` = Policy-Bewertung des **finalen hypothetischen Zustands** — sie ist ein `DecisionReport` mit eigener `report_id` und eigenen `limitations`; sie behauptet nicht, der Zustand sei erreichbar oder persistiert worden.

### 7.2 Provenienzfelder

| Ebene | Felder |
|---|---|
| Report | `simulation_id`, `task_id`, `snapshot_source`, `snapshot_sequence`, `simulation_checks_version`, `post_evaluation`, `limitations` |
| Change-Ergebnis | vollständige `SimulatedChange`-Daten (`sequence`, `operation`, `item_id`, `target_status`, `reason`, `evidence_refs`) + vier Ebenen + `state_advanced` + `not_verified` |
| Proposal-Record (`results[*].proposal`, nur `simulate_proposals`) | `proposal_id`, `proposal_fingerprint`, `proposal_basis`, `proposal_snapshot_sequence`, `expected_version_check`, `requirements_check` |

`proposal_snapshot_sequence` (aus dem Proposal) und `snapshot_sequence` (des Simulations-Snapshots) bleiben **getrennte** Felder — ihr Verhältnis ist selbst eine Provenanzinformation (gleiche Sequenz ≠ gleiche Basis; `proposal_basis` entscheidet, Master §10.5).

### 7.3 `post_evaluation` (Master §11.3 — optional)

- `policies` nicht-leer → `evaluate_policy(task_id=snapshot.task["task_id"], snapshot=<Snapshot aus finalem hypothetischem Zustand>, policies=policies)` — **ohne** `conflict_report`/`analysis_bindings` (sie sind an den Original-Snapshot gebunden; ihre Findings/Results wurden nicht auf dem hypothetischen Zustand berechnet — Mitgabe würde eine falsche Provenienz vortäuschen; die resultierenden `NOT_EVALUABLE`-Prädikate sind ehrlich).
- Der hypothetische Zustand wird als `Snapshot`-Objekt übergeben (`Snapshot` ist ein `frozen`-Dataclass mit `dict`-Feldern — direkte Konstruktion aus der kanonischen Struktur möglich).
- **Ehrlichkeitsklausel (O-7.3-5, verbindlich):** `post_evaluation.snapshot_source == "projection"` ist ein **Typ-Pfad-Artefakt** — `evaluate_policy` liest den `Snapshot`-Objekttyp als projection-Pfad, **unabhängig** vom Ursprung der Simulation. Es ist **keine** Frische-, Provenienz- oder Genauigkeitsaussage: Für `event_log`-Simulationen behauptet `post_evaluation` **nicht**, der hypothetische Zustand sei aktuell oder live gewesen. Die **einzige** Provenienzautorität ist `SimulationReport.task_id`/`snapshot_source`/`snapshot_sequence`; `post_evaluation` bewertet ausschließlich den hypothetischen Endzustand als solchen. Konsumenten dürfen die `snapshot_source`/`snapshot_sequence`-Felder von `post_evaluation` **nicht** als Herkunftsnachweis der Simulation lesen. Eine `ContextObject`-Rekonstruktion für `event_log`-Semantik ist nicht Teil von 7.3.
- Fehler aus `evaluate_policy` propagieren unverändert (`ValidationError`/`IntegrityViolation`/`PolicyEvaluationError`) — kein Wrapper, keine Abschwächung.

### 7.4 `limitations`-Literale

`SimulationReport.limitations` enthält **immer** (sortiert-dedupizierte Literale):

| Literal | Begründung |
|---|---|
| `"downstream analyses not recomputed"` | Master §11.3/O2 — Dependency/Impact/Conflict werden auf dem hypothetischen Zustand nicht neu berechnet |
| `"keine ausführbarkeits- oder freigabegarantie"` | Master §11.2/§11.4 — die vierte Ebene (abschließende technische Validierung) ist nicht Teil der Simulation |

Zusätzlich für `SimulationReport` — **genau dann, wenn** mindestens ein `results[*].proposal` nicht `None` ist (also bei `simulate_proposals` mit nicht-leeren `proposals`; für `simulate_changes` und für `proposals=()` **nie**):

| Literal | Begründung |
|---|---|
| `"vorschlagsbasis ist keine freigabe"` | `proposal_basis`/`approval_status` werden durchgereicht, nicht bewertet; `HISTORICAL_CONTEXT` bleibt nicht ausführbar (Master §10.5) |

Die Literal-Regel ist **inhaltsbasiert und deterministisch**: `simulate_proposals(proposals=())` und `simulate_changes(changes=())` auf demselben Snapshot erzeugen identische Reports und identische `simulation_id`s — sie sind inhaltlich nicht unterscheidbar, was der Content-Adressierung entspricht. Keine weiteren Literale; keine Findings-Literale (Befunde sind strukturierte Felder, keine Textliterals).

## 8. Fehlersemantik

### 8.1 Fehler-Mapping (verbindlich)

| Fall | Fehler | Zeitpunkt |
|---|---|---|
| `changes`/`proposals`/`policies`-Iterator wirft | `ValidationError` | Schritt 1 (vor allem) |
| `snapshot` falscher Typ | `ValidationError` | vor allem |
| Snapshot-Strukturbruch (`validate_conflict_snapshot`, Kanonisierung) | `IntegrityViolation` | Schritt 2 |
| `sequence`-Typ/-Menge verletzt | `ValidationError` | Schritt 3 |
| `item_id`/`operation`/`target_status`/`reason`-Typ/`evidence_refs`-Vertrag verletzt | `ValidationError` | Schritt 3 |
| `evidence_refs`-ID nicht im Snapshot | `ValidationError` | Schritt 3 |
| `SimulatedProposal`-Struktur/Fingerprint/task_id/etc. verletzt | `ValidationError` | Schritt 3 (Facade) |
| `check`-Wert außerhalb `SIMULATION_CHECKS_KATALOG` | `IntegrityViolation` | Report-Montage |
| `validate_transition`-unerwarteter Fehler (unbekannter `item_type`) | `IntegrityViolation` | Schritt 5 |
| Interner Lookup-/Montagefehler während Sequenzverarbeitung | `SimulationError` (neu, O-7.3-4) | Schritt 5/8 |
| `post_evaluation`-Fehler (`evaluate_policy`) | `ValidationError`/`IntegrityViolation`/`PolicyEvaluationError` (via `evaluate_policy`) | Schritt 7 |

### 8.2 `SimulationError` (neu vorgeschlagen, O-7.3-4)

```python
class SimulationError(RSMError):
    """Unerwarteter Fehler innerhalb der Simulationsverarbeitung (Phase 7.3).

    Trägt optional den Change-Kontext (sequence, item_id); beide Felder sind
    ``None``, wenn der Fehler keinem einzelnen Change zuordenbar ist
    (z. B. Report-Montage). Die ursprüngliche Exception bleibt über
    ``raise ... from exc`` als Ursache erhalten."""
    def __init__(self, sequence: int | None, item_id: str | None) -> None: ...
```

**Abgrenzung (verbindlich):** `SimulationError` ist **nur** für unerwartete interne Fehler reserviert — Fehler in der Simulationslogik selbst (Lookup-Fehler trotz Validierung, Typfehler in der Ergebnis-Montage, Bugs in der kanonischen Serialisierung). Es ist **niemals** das Ergebnis einer regulären negativen Simulation (`MATRIX_INVALID`/`PRECONDITION_VIOLATION`/`NOT_VERIFIABLE`/`NOT_VERIFIED`/`MISMATCH`/`requirements_check="VIOLATION"` sind Report-Daten), **niemals** ein Eingabevertrag (`ValidationError`) und **niemals** eine Datenintegritätsverletzung (`IntegrityViolation`).

**Begründung:** Der Master (§3.1) verbietet keine neue Fehlerklasse für Simulations-interne Fehler — er verlangt nur, dass Core-Vertragsverletzungen keine neue Klasse erhalten (`ValidationError`/`IntegrityViolation`/Core-Klassen). AGENTS.md §8 verlangt typisierte Fehler statt roher Exceptions. `SimulationError` ist das Analogon zu `PolicyEvaluationError` für die Simulationsdomäne — mit Change-Kontext statt Policy-IDs. **Alternativ** (falls der Reviewer eine neue Klasse ablehnt): `IntegrityViolation` für interne Inkonsistenzen + rohe Exceptions für Bugs — dokumentiert als verworfene Option, weil sie die Fehlerdisziplin aufweicht.

### 8.3 Was **kein** Fehler ist

- `MATRIX_INVALID`, `PRECONDITION_VIOLATION`, `NOT_VERIFIABLE`, `NOT_VERIFIED`, `MISMATCH`, `requirements_check="VIOLATION"` → **Report-Daten**, keine Exceptions. Die Simulation ist ein Messinstrument, kein Gate.
- `proposal_basis="HISTORICAL_CONTEXT"` → **kein** Fehler; nur `validate_approved_proposal` (7.4) lehnt historische Proposals ab.
- `changes=()` → valider Report mit leeren `results`.
- `policies=()` → `post_evaluation=None`, kein Fehler.

### 8.4 Fehlerprovenienz

- `ValidationError`/`IntegrityViolation`/`SimulationError` propagieren ohne Report — es gibt **keinen** Teilreport (analog `evaluate_policy`: Fehler → kein DecisionReport).
- `SimulationError` trägt `sequence`/`item_id` des betroffenen Changes; `PolicyEvaluationError` (via `post_evaluation`) trägt Policy-/Rule-IDs — die Fehleridentität bleibt für die Fehlerursache erhalten (`raise ... from exc`).

## 9. Determinismus und Identität

### 9.1 Determinismusgarantie

- `simulate_changes`: Identische `(snapshot-Inhalt, changes-Sequenzmenge, policies-Menge)` → identischer `SimulationReport`. Die **Reihenfolge** der `changes` im Iterable ist irrelevant — `sequence` definiert die Ausführungsreihenfolge; `results` sind nach `sequence` sortiert. Die Reihenfolge der `policies` ist irrelevant (`evaluate_policy` registriert deterministisch).
- `simulate_proposals`: Identische `(snapshot, SimulatedProposal-Liste in gleicher Reihenfolge, policies)` → identischer `SimulationReport`. Die Eingabereihenfolge **ist** hier signifikant (sie definiert `sequence`) — das ist dokumentiertes Verhalten, kein Nichtdeterminismus: gleiche Eingabe → gleiches Ergebnis.
- Die Item-/Evidence-Reihenfolge des übergebenen Snapshots ist Teil der Eingabeidentität — der Simulationspfad behandelt sie über Sets/Dicts (Existenz-, Versions-, Status-Lookups), aber es wird **keine** kanonische Sortierung des Snapshots behauptet; „identische Eingaben" schließt die Tupel-Reihenfolge ein.
- Keine Zeitstempel, keine Zufallswerte, keine Hash-Iteration ohne Sortierung in Ergebnisfeldern.

### 9.2 `simulation_id` (neu vorgeschlagen, O-7.3-3)

```text
simulation_id = "simulation:" + SHA256_hex(
    canonical_json({
        "domain": "rsm.phase7.simulation_id.v1",
        "task_id": ...,
        "snapshot_source": ...,
        "snapshot_sequence": ...,
        "simulation_checks_version": ...,
        "results": [...],          # vollständige kanonische Felder aller Ergebnisse (inkl. proposal-Record)
        "post_evaluation_report_id": ..., # report_id des post_evaluation oder null
        "limitations": [...],
    })
)
```

- **Mechanismus:** identisch zu `report_id`/`proposal_id` — `json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)` über die kanonische Struktur, UTF-8, SHA-256, Domain-Präfix `"rsm.phase7.simulation_id.v1"` verhindert Kollisionen.
- **Inhalt:** `task_id`, `snapshot_source`, `snapshot_sequence`, `simulation_checks_version`, **alle** Ergebnisfelder (inkl. `proposal`-Record-Felder bei Proposal-Simulationen) und `post_evaluation.report_id` (nicht der gesamte DecisionReport-Inhalt — seine Identität ist bereits durch `report_id` abgedeckt; Doppelzählung vermeiden). `simulation_id` selbst ist ausgeschlossen (kein zirkulärer Hash).
- **Identitätsgrenze (ehrlich):** `simulation_id` identifiziert den **kanonischen Report-Inhalt plus Provenienzachsen** — nicht den vollständigen Snapshot-Blob. Zwei Snapshots mit gleichem `task_id`/`snapshot_source`/`snapshot_sequence`, aber abweichendem, für die Simulation irrelevantem Inhalt können identische Reports und IDs liefern; der Snapshot-Einfluss geht über die Ergebnisse ein (analog der `report_id`-Philosophie, Master §14.3). Es gibt **keine** Abhängigkeit von Uhrzeit, Zufall oder `repr()`-Darstellungen — ausschließlich kanonisches JSON.
- **Begründung:** konsistent mit `report_id`/`proposal_id`/`approval_id`-Muster; gibt 7.4 und Aufrufern einen deterministischen Referenzanker für „dieses Simulationsergebnis"; deterministisch reproduzierbar.
- **Nicht-Zweck:** `simulation_id` ist **kein** Genehmigungsobjekt, kein Authentifizierungsnachweis, keine Persistenz-ID — Simulationsergebnisse werden nicht persistiert; die ID ist ein Reproduzierbarkeits-/Referenzwert innerhalb des Aufrufs.

### 9.3 Versionsachsen

| Konstante | Bedeutung | Änderung erfordert |
|---|---|---|
| `SIMULATION_CHECKS_VERSION = 1` | `check`-Katalog der `NotVerifiedRecord`s | Versionssprung + Katalog-Erweiterung |
| `PROPOSAL_TEXT_VERSION` (aus 7.2) | Proposal-Generierungsregeln | unberührt — fließt über `proposal_fingerprint` in Simulationsergebnisse |
| `POLICY_PREDICATES_VERSION` (aus 7.1) | Prädikatenkatalog für `post_evaluation` | unberührt |

`simulation_checks_version` steht im Report als Reproduzierbarkeitsachse — analog `predicate_catalog_version` im `DecisionReport`.

## 10. Read-only-Garantie

### 10.1 Konstruktionsprinzip

- **Kein Schreibpfad:** Die Simulationsschicht importiert weder `rsm.core`-Schreibfassaden noch `rsm.storage`; sie ruft `validate_transition` (reine Funktion), `FINAL_REQUIRING_SUPPORT`/`ItemStatus` (Daten), `evaluate_policy` (selbst read-only) und die Kanonisierungshelfer auf.
- **Hypothetischer Zustand = lokale Deepcopy:** Status-/Versionsänderungen gelten nur innerhalb der lokalen kopierten Dicts; sie werden nach Report-Montage verworfen. Es gibt keine persistente oder geteilte mutable Struktur.
- **Keine Events, keine Idempotenz-Records, keine Task-Watermark-Änderung** — `last_event_seq` bleibt im hypothetischen Zustand unverändert.
- **Caller-Isolation:** `snapshot`, `changes`, `policies`, `proposals` werden nicht mutiert (Deepcopy-Isolation wie `evaluate_policy`); `frozen`-Dataclasses sind unveränderlich.
- **`post_evaluation` ist read-only** (`evaluate_policy` garantiert das) — verschachtelte Read-only-Pfade bleiben read-only.

### 10.2 Nachweis

- `verify_replay(task_id)` vor und nach `simulate_changes`/`simulate_proposals` liefert identische `ReplayResult`s (keine Events, keine Projektionänderung).
- Storage-Layer wird nicht importiert → kein `store.transaction`, kein `BEGIN IMMEDIATE`, keine Writes möglich.
- `get_snapshot` wird von der Engine **nicht** aufgerufen — der Snapshot kommt als Parameter (D30).

### 10.3 Grenzaussage

Read-only bezieht sich auf den **RSM-Core und die Policy-Engine**. Die Engine kann nicht kontrollieren, was der Aufrufer mit dem Report tut — aber sie liefert keine Persistenz-API und keinen Ausführungspfad. Die Simulation ist ein Messinstrument, kein Aktuator.

## 11. Testmatrix (Phase 7.3 — Kernfälle)

| Bereich | Szenario | Erwartete Invariante |
|---|---|---|
| Materialisierung | `changes`-Iterator wirft | `ValidationError`, kein Report |
| Sequenz | `sequence` als `bool`/`float`/`str` | `ValidationError` (Typ vor Mengenprüfung) |
| Sequenz | doppelte/fehlende/`≤0`/`>n` Sequenzen | `ValidationError` jeweils |
| Sequenz | `changes=()` | leere `results`, kein `NOT_VERIFIED`, `post_evaluation` nach Regel |
| Sequenz | gleiche Sequenzmenge, andere Iterable-Reihenfolge | identischer Report |
| Input | `item_id` nicht im Snapshot | `ValidationError` |
| Input | `operation != "TRANSITION_ITEM"` | `ValidationError` |
| Input | `target_status` außerhalb Vokabular | `ValidationError` |
| Input | `reason` nicht `str` | `ValidationError` |
| Input | `evidence_refs` nicht `tuple`/Eintrag nicht `str`/leer nach strip/Duplikat/ID nicht im Snapshot | `ValidationError` jeweils |
| Matrix | gültiger Übergang (z. B. FACT ACTIVE→UNDER_REVIEW) | `MATRIX_VALID`, `state_advanced=true` (wenn Preconditions met) |
| Matrix | ungültiger Übergang (z. B. FACT ACTIVE→CONFIRMED) | `MATRIX_INVALID`, `state_advanced=false`, `matrix_detail="TRANSITION_NOT_ALLOWED"` |
| Matrix | `item_type`-spezifische Matrix (HYPOTHESIS vs. FACT) | `validate_transition`-Semantik exakt |
| Preconditions | `reason=""` (leerer str) | `PRECONDITION_VIOLATION`, `precondition_detail="REASON_EMPTY"`, `state_advanced=false` |
| Preconditions | `target=CONFIRMED`, keine refs, `reason` nicht leer | `PRECONDITIONS_MET` (Core-Redundanz getreu) |
| Preconditions | `target=CONFIRMED`, keine refs, `reason=""` | `PRECONDITION_VIOLATION` (FINAL-Regel + reason-Pflicht) |
| Fortschreibung | zwei Changes auf dasselbe Item, erster gültig | zweiter prüft gegen `status`/`version` nach Advancement |
| Fortschreibung | erster Change abgelehnt, zweiter gültig gegen Originalzustand | zweiter `state_advanced` wie gegen unveränderten Zustand |
| Fortschreibung | `version` nach Advancement | `version+1` im hypothetischen Zustand; `updated_at`/`last_event_seq` unverändert |
| NOT_VERIFIED | jeder simulierte Change | exakt 3 `NotVerifiedRecord`s mit Katalog-`check`-Werten; blockiert nicht |
| NOT_VERIFIED | `check`-Wert außerhalb Katalog (manipuliert) | `IntegrityViolation` |
| post_evaluation | `policies=()` | `post_evaluation=None` |
| post_evaluation | `policies` nicht-leer | `DecisionReport` über Endzustand; `snapshot_source="projection"` (dokumentiert) |
| post_evaluation | `policies`-Iterator wirft | `ValidationError` |
| Determinismus | gleiche Eingaben zweimal | identische `simulation_id`/`results` |
| Identität | `simulation_id`-Recompute | deterministisch; Änderung an Ergebnisfeldern → andere ID |
| Snapshot | `HistoricalContextObject` | `snapshot_source="event_log"`, `snapshot_sequence=as_of_sequence` |
| Snapshot | `ContextObject` | `snapshot_source="projection"`, `snapshot_sequence=last_event_seq` |
| Snapshot | strukturell manipulierter Snapshot | `IntegrityViolation` |
| Read-only | `verify_replay` vor/nach | identisch; keine Writes/Events |
| Isolation | Caller mutiert `changes`/`policies` nach Übergabe | Ergebnis unverändert |
| Fehler | `validate_transition`-unerwarteter Fehler (manipuliert) | `IntegrityViolation` |

### Proposal-Ebene (zusätzlich)

| Bereich | Szenario | Erwartete Invariante |
|---|---|---|
| Facade | `proposal` falscher Typ / `SimulatedProposal` falsch | `ValidationError` |
| Facade | `proposal_fingerprint`-Mismatch (manipulierter Inhalt) | `ValidationError` |
| Facade | `proposal.task_id` ≠ Snapshot-Task | `ValidationError` |
| Facade | `supporting_rules == ()` | `ValidationError` |
| Facade | `approval_status != "PENDING"` | `ValidationError` |
| Facade | `proposal_basis="HISTORICAL_CONTEXT"` | Simulation läuft; `proposal_basis` im Ergebnis; `limitations` enthält `"vorschlagsbasis ist keine freigabe"` |
| Sequenz | `proposal.snapshot_sequence` ≠ `snapshot_sequence` | **kein** Fehler — getrennte Provenanzfelder |
| Version | `expected_version` = Item-Version zum Change-Zeitpunkt | `expected_version_check="MATCH"` |
| Version | `expected_version` ≠ Version (stale oder nach Advancement) | `expected_version_check="MISMATCH"`; `state_advanced` unverändert |
| Version | zwei Proposals gleiches Item, erster accepted | zweiter `expected_version_check="MISMATCH"` (version+1) |
| Anforderungen | `requires_reason=true`, `reason=""` | `requirements_check="VIOLATION"` **und** `PRECONDITION_VIOLATION` |
| Anforderungen | `requires_evidence=true`, `evidence_refs=()` | `requirements_check="VIOLATION"`; `PRECONDITIONS_MET` möglich (Core erzwingt nicht) |
| Anforderungen | `requires_*=false`, leere Werte | `requirements_check="MET"` |
| Reihenfolge | gleiche Proposals, andere Eingabereihenfolge | **andere** `sequence`-Zuordnung → anderes Ergebnis (dokumentiert) |
| Provenienz | Ergebnisfelder | `proposal_id`/`proposal_fingerprint`/`proposal_basis`/`proposal_snapshot_sequence` vollständig |
| Read-only | `verify_replay` vor/nach `simulate_proposals` | identisch |

## 12. Abnahmekriterien

1. **Master-Konformität:** `simulate_changes` erfüllt Master §11 wortgetreu — `SimulatedChange`-Felder, vier Prüfebenen, `SIMULATION_CHECKS_KATALOG`/`VERSION`, Fortschreibungsregel, `changes=()`-Erlaubnis, `post_evaluation`-Optionalität.
2. **Keine Mutationspfade:** kein Storage-/Core-Import, kein `store.transaction`, keine Events, `verify_replay` identisch vor/nach — in beiden Funktionen.
3. **Kein Rule-Duplikat:** `validate_transition` wird aufgerufen (nicht kopiert); `FINAL_REQUIRING_SUPPORT` wird importiert; keine zweite Transition-Matrix existiert.
4. **Keine 7.4-Vorwegnahme:** kein `Approval`-Objekt, keine `approval_status`-Verwaltung, kein `validate_approved_proposal`, kein Ausführungspfad, keine `idempotency_key`-Verarbeitung.
5. **Proposal-Facade-Konsistenz:** `simulate_proposals` bildet auf dieselbe Maschinerie ab; `results[*].proposal` ist ein optionaler `ProposalSimulationRecord` auf dem unveränderten `SimulatedChangeResult` — keine abweichende Ergebnissemantik, kein paralleler Report-Typ.
6. **Versionssemantik getrennt:** `expected_version_check` (Proposal-Snapshot) und `version_freshness` (`NOT_VERIFIED`) sind disjunkte Achsen — beide sichtbar, keine Vermischung.
7. **Determinismus:** identische Eingaben → identische Reports und `simulation_id`s; `sequence` definiert die Ordnung unabhängig von Iterable-Reihenfolge.
8. **Fehlerdisziplin:** `ValidationError`/`IntegrityViolation`/`SimulationError`/`PolicyEvaluationError` nach der Fehlergrenze; keine stillen Fallbacks, keine Teilreports.
9. **Read-only-Nachweis:** `verify_replay` unverändert; Caller-Objekte unverändert; hypothetischer Zustand verworfen.
10. **Rückwärtskompatibilität:** keine Änderung an Phase-1–7.2-Verträgen; `evaluate_policy`-Signatur unverändert; bestehende Tests bleiben grün.

## 13. Nicht-Ziele

Explizit **nicht** in Phase 7.3:

- persistente Simulationsergebnisse oder Simulations-Events;
- `Approval`-Objekte, Freigabeentscheidungen, Autorisierung, `approved_by`/`approved_at`-Semantik;
- `validate_approved_proposal`, Handoff-Logik, `idempotency_key`-Vertrag;
- Aufrufe von `apply_transition`/`propose_transition` oder irgendeiner schreibenden Core-Fassade;
- Task-weite Freshness-Garantie (Master O7 — Phase 7.4/7.5);
- Rekalkulation von `AnalysisResult`/`ConflictReport` auf dem hypothetischen Zustand (Master O2 — `limitations`-Einschränkung);
- `BLOCKED_BY_PREVIOUS_CHANGE`/`INVALID_SEQUENCE`-Ergebnisse (für 7.5 reserviert, Master D19);
- `NOT_VERIFIABLE`-Emission (in 7.3 nicht erreichbar, Enum reserviert);
- Agenten-, LLM-, Provider-Integration;
- Multi-Entity-Operationen (`CREATE_RELATIONSHIP` etc. — `operation`-Vokabular bleibt `TRANSITION_ITEM`);
- Änderungen an `ActionProposal`/`DecisionReport`-Modellen aus 7.2.

## 14. Offene Architekturentscheidungen

### 14.1 Entschieden in Revision 1.1 (nach Entscheidungsreview)

| ID | Endgültige Entscheidung |
|---|---|
| **O-7.3-1** | **`reason`-Semantik vierteilig (verbindlich):** `type is not str` → `ValidationError`; `str` aber `not strip()`-leer → `PRECONDITION_VIOLATION`+`"REASON_EMPTY"`; FINAL-Regel nur bei gleichzeitig leerem reason relevant, `"REASON_EMPTY"` hat kanonische Vorang, FINAL-Literal in 7.3 faktisch nicht emittiert; sonst `PRECONDITIONS_MET`. Begründung: Master §11.2 führt reason-Pflicht unter *simulierte Vorbedingungen*; `PRECONDITION_VIOLATION` wäre sonst unerreichbar. **Master-Klarstellung empfohlen** (Grundlage §11.3 „reason-Struktur" vs. §11.2-Vorbedingungen). |
| **O-7.3-2** | **`simulate_proposals` als neue öffentliche Funktion — mit gemeinsamem `SimulationReport`** (keine `ProposalSimulationReport`-Parallelarchitektur): Proposal-Provenienz und die zwei Zusatzprüfungen liegen in `SimulatedChangeResult.proposal: ProposalSimulationRecord \| None`. `simulate_proposals`-Rückgabetyp = `SimulationReport`. **Master-Ergänzung erforderlich** (siehe 14.2). |
| **O-7.3-3** | **`simulation_id` aufgenommen:** SHA-256 über kanonisches JSON `{domain: "rsm.phase7.simulation_id.v1", task_id, snapshot_source, snapshot_sequence, simulation_checks_version, results (vollständig), post_evaluation_report_id, limitations}`; kein zirkuläres Feld; keine Zeit-/Zufalls-/`repr()`-Abhängigkeit; identifiziert Report-Inhalt + Provenienzachsen, nicht den Snapshot-Blob (report_id-Philosophie). **Master-Ergänzung erforderlich.** |
| **O-7.3-4** | **`SimulationError` aufgenommen:** `sequence: int \| None`, `item_id: str \| None` (`None` = keinem Change zuordenbar); ausschließlich für unerwartete interne Fehler — niemals für reguläre negative Ergebnisse, `ValidationError` oder `IntegrityViolation`. **Master-Ergänzung erforderlich** (`errors.py`). |
| **O-7.3-5** | **`post_evaluation.snapshot_source="projection"` beibehalten + Ehrlichkeitsklausel:** Typ-Pfad-Artefakt, keine Frische-/Provenienzbehauptung; `SimulationReport.task_id`/`snapshot_source`/`snapshot_sequence` sind die alleinige Provenienzautorität (§7.3). |
| **O-7.3-6** | **Proposal-Integritätsprüfung erweitert:** zusätzlich zu Typ/Fingerprint-Recompute/task_id/operation/target_status/expected_version/snapshot_sequence/proposal_text_version/vocab-/tuple-Feldprüfungen für `snapshot_source`, `preconditions`/`limitations` (tuple[str]), `supporting_rules`-Eintragstypen, `explanation`-Typ, `approval_status`. **Keine** Policy-Evaluation-Wiederholung — nur Struktur, Selbstkonsistenz, Provenienz (§6.5). |

### 14.2 Erforderliche Master-Ergänzungen (Rev 1.21-Kandidaten)

Damit der Master-Vertrag und dieser Entwurf deckungsgleich sind, sind folgende Ergänzungen des Master-Textes erforderlich — **kein** Widerspruch zu bestehenden Festlegungen, sondern Ergänzung:

1. **§11.1/§11.3:** `simulate_proposals`-Signatur, `SimulatedProposal`, `ProposalSimulationRecord`, `SimulatedChangeResult.proposal`-Feld, `SimulationReport`-Feldliste (`task_id`, `simulation_id`, `simulation_checks_version`, `results`, `post_evaluation`, `limitations`) und die `expected_version_check`/`requirements_check`-Semantik.
2. **§11.2/§11.3 Klarstellung:** `reason`-Leerheit ist `PRECONDITION_VIOLATION` (nicht `ValidationError`) — die Typprüfung (`type is str`) ist Eingangsvalidierung; die Inhaltsleere ist simulierte Vorbedingung (O-7.3-1).
3. **§13.1/`errors.py`:** `SimulationError`-Klasse mit optionalem Change-Kontext.
4. **§9/§14:** `simulation_id`-Mechanismus (Domain `rsm.phase7.simulation_id.v1`) als Reproduzierbarkeitsachse.
5. **`NOT_VERIFIABLE`-Nicht-Emission in 7.3** und **FINAL-Literal-Nicht-Emission** explizit festhalten (bisher nur implizit).

### 14.3 Aus dem Master übernommene offene Punkte (nicht 7.3-blockierend)

| ID | Punkt | Status |
|---|---|---|
| **O2** | Hypothetische Analyse-Rekalculation (`AnalysisResult`/`ConflictReport` auf hypothetischem Zustand) | offen — `limitations`-Literal dokumentiert; keine stille Wiederholung |
| **O7** | Task-weite Freshness als Mutationsvorbedingung (`task["last_event_seq"]` atomar) | offen — 7.4/7.5-Thema; `version_freshness` bleibt `NOT_VERIFIED` |
| **O1** | `POLICY_PREDICATES_VERSION`-Erweiterbarkeit | offen — unberührt |
| **O4** | `approved_by`-Identitätsmodell | offen — 7.4-Thema; 7.3 hat keine Approval-Semantik |
| **O6** | `AnalysisResult`-Provenienzfelder | offen — kein 7.3-Bedarf |

### 14.4 Ausdrücklich keine offenen Punkte

- `operation`-Vokabular: geschlossen auf `"TRANSITION_ITEM"` (Master D8).
- Vier Prüfebenen und Fortschreibungsregel: vollständig durch Master §11.2/§11.3/D19.
- `SIMULATION_CHECKS_KATALOG`/`VERSION`: vollständig durch Master §11.3/D21.
- Snapshot-Input-Typen: `Snapshot | ContextObject | HistoricalContextObject` — identisch zu `evaluate_policy`.
- `changes=()`/`proposals=()`-Erlaubnis: leerer Report ist valides Ergebnis.

## 15. Revisionshistorie

| Revision | Änderung |
|---|---|
| 1.0 | Erster Entwurf: vollständige 7.3-Spezifikation auf Basis Master Rev 1.20 (§11 wortgetreu übernommen), Phase 7.1/7.2-Verträgen und Core-Implementierung (`transitions.py`, `core.py::_validate_transition`/`_validate_refs`, `models.py`-Snapshot-Typen). Zwei-Ebenen-Modell (`simulate_changes` + `simulate_proposals`-Facade), vollständige Datenmodelle (`SimulatedChangeResult`, `SimulationReport`, `SimulatedProposal`, `ProposalSimulationResult`, `ProposalSimulationReport`), `expected_version_check`/`requirements_check` als Proposal-Befunde, `simulation_id`-Vorschlag, `SimulationError`-Vorschlag, Fehler-Mapping, Testmatrix, Verantwortungsmatrix, offene Entscheidungen O-7.3-1 bis O-7.3-6. |
| 1.1 | **Entscheidungsreview (alle sechs O-7.3-Punkte entschieden):** (1) O-7.3-1 — `reason`-Semantik vierteilig verbindlich (§6.2-Tabelle); FINAL-Regel-Präzedenzfall korrigiert (`"REASON_EMPTY"` Vorrang, FINAL-Literal in 7.3 faktisch nicht emittiert); (2) O-7.3-2 — **Parallelarchitektur entfernt:** `ProposalSimulationReport`/`ProposalSimulationResult` gestrichen, gemeinsamer `SimulationReport` für beide Funktionen, Proposal-Provenienz als optionales `ProposalSimulationRecord` in `SimulatedChangeResult.proposal`; `simulate_proposals`-Rückgabetyp vereinheitlicht; (3) O-7.3-3 — `SimulationReport.task_id` ergänzt, `simulation_id`-Inhalt/IP-Grenze präzisiert; (4) O-7.3-4 — `SimulationError` mit optionalem Change-Kontext (`sequence`/`item_id` dürfen `None` sein) + Abgrenzungstabelle; (5) O-7.3-5 — `post_evaluation.snapshot_source="projection"` als Typ-Pfad-Artefakt mit verbindlicher Ehrlichkeitsklausel; (6) O-7.3-6 — Proposal-Integritätsprüfung um `snapshot_source`/`snapshot_sequence`/`proposal_text_version`/`preconditions`/`limitations`/`supporting_rules`-Eintragstypen/`explanation`-Typ erweitert + Umfangsgrenze „keine Evaluation-Wiederholung". §14 umstrukturiert: O-7.3-1–6 als entschieden, neue Sektion 14.2 mit expliziten Master-Ergänzungen. Mehrfachsimulations-Semantik gegen Master §11.3/D19 verifiziert (Fortschreibung nur bei `MATRIX_VALID`+`PRECONDITIONS_MET`, `version+1`, `updated_at`/`last_event_seq` unverändert). |
