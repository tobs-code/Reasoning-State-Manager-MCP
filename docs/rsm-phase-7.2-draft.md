# RSM Phase 7.2 – Action Proposals

## 1. Ziel und Abgrenzung

Phase 7.2 ist die zweite Teilphase der Phase-7-Gesamtspezifikation (`docs/rsm-phase-7-draft.md`, Revision 1.20, im Folgenden „Phase-7-Vertrag"). Sie ergänzt die Phase-7.1-Policy-Evaluation um die **deterministische Erzeugung von Action Proposals**: deklarative `ActionTemplate`-Definitionen an Regeln, das autoritative Outcome→Aktions-Mapping, die Gruppierung mehrerer unterstützender Regeln zu einem Proposal, die Provenienz- und Identitätsverträge (`proposal_fingerprint`/`proposal_id`) sowie die Report-Erweiterung um `proposals`.

**Status:** Designentwurf, nicht freigegeben. **Revision 1.7** (O-7.2-4/VR-5 entschieden; Re-Baseline auf Mastervertrag Rev 1.20; redaktionelle Korrekturen nach Vertragsaudit; Änderungsnachweis: Abschnitt 16).

Dieses Dokument ist der eigenständige, prüfbare Vertrag für 7.2. Es übernimmt die Phase-7-Festlegungen für den 7.2-Umfang **wortgleich inhaltlich** und konkretisiert nur dort, wo der Phase-7-Vertrag sie der Teilphasenspezifikation überlässt (z. B. die konkreten Generierungsregeln für `preconditions`/`limitations`, die Report-Sortierung, die Validierungsreihenfolge im Code-Kontext). Es werden keine neuen Architekturentscheidungen getroffen, die dem Phase-7-Vertrag widersprechen; die verbleibenden offenen Punkte sind in Abschnitt 15 explizit markiert.

### 1.1 Explizit nicht Bestandteil von 7.2

- `simulate_changes`, `SimulatedChange`, `SimulationReport`, `NotVerifiedRecord` — **Phase 7.3**.
- `Approval`, `validate_approved_proposal`, `StaleApprovalError`, Ausführungs-Handoff — **Phase 7.4**.
- Erweiterte Operationen (`CREATE_RELATIONSHIP`, `REVOKE_RELATIONSHIP`, `LINK_EVIDENCE`, `ADD_ITEM`, `ADD_EVIDENCE`) — reserviert, **nicht instanziierbar** (D8).
- Erweiterte Multi-Policy-Kombinationssemantik und Konfliktauflösungsstrategien — **Phase 7.5**.
- Jede Schreiboperation, jede Core-Transition, jedes Event, jede persistente Policy- oder Proposal-Speicherung.
- Maschinell auswertbare `preconditions` (eigener Daten-/Aggregationsvertrag einer späteren Phase, 10.2).
- LLM-, Agenten-, Provider-Integration; freie Regelcode-Ausführung; DSL/Interpreter.
- Änderungen an Phase-1–6-Verträgen und am Phase-7.1-Öffentlichkeitsvertrag (Rückwärtskompatibilität, Abschnitt 12).

### 1.2 Zentraler Vertragsrahmen (unverändert aus dem Phase-7-Vertrag)

- **Vorschlag ≠ Ausführungserlaubnis.** Ein `ActionProposal` ist ausschließlich eine Beschreibung: kein Token, keine Berechtigung, kein persistierter Zustand (10.1, 2.2). Es erfolgt keine Core-Mutation, kein Event, kein Schreibpfad.
- **Outcome ist die einzige fachliche Autorität.** `ActionTemplate` enthält **kein** `target_status`-Feld und kann keine konkurrierende Zielstatus-Definition bilden (10.3).
- **Outcome-Aggregation ≠ Proposal-Erzeugung.** Zuerst wird das Outcome nach §7.4 des Phase-7-Vertrags aufgelöst; erst bei **eindeutigem** Outcome werden `SATISFIED`-Regeln mit `action_template` gruppiert (10.2). `AMBIGUOUS_RULE_SET` geht der Aktions-Gruppierung immer vor (10.6.5).
- **`priority` ist ein Datenfeld** und löst weder Outcome- noch Aktionsmehrdeutigkeit auf — es gibt keine implizite Gewinnerregel.
- **`proposal_basis` ist die verbindliche Ausführbarkeitsmarke** (10.5): nur der direkte Live-`Snapshot`-Pfad erzeugt `CURRENT_SNAPSHOT`-Proposals; `ContextObject`- und `HistoricalContextObject`-Pfade erzeugen ausschließlich `HISTORICAL_CONTEXT`-Proposals. `snapshot_sequence`-Gleichheit ist kein Freibrief.
- **Keine stille Auswahl.** Es gibt kein „bestes Template", keine implizite Rangfolge, keinen stillen Fallback: Mehrdeutigkeit wird als `AMBIGUOUS_RULE_SET` reported, Vertragsverstöße als typisierte Fehler.

## 2. Begriffe und Verantwortlichkeiten

| Begriff | Definition |
|---|---|
| `ActionTemplate` | Deklarativer, versionierter Bestandteil einer `PolicyRule` (Phase-7-Vertrag §10.1); definiert `operation`, `item_id`, `requires_evidence`, `requires_reason`. Enthält **kein** `target_status`, **kein** `outcome`, **keine** freigegebenen Werte. |
| `ActionProposal` | Unveränderliches Ergebnisobjekt der Proposal-Erzeugung; genau eine Aktionsparameter-Menge; vollständige Provenienz über `supporting_rules`. |
| `SupportingRule` | Provenienz-Eintrag: `(policy_id, policy_version, rule_id, rule_version, outcome, priority)` einer Regel, die ein Proposal mit trägt. |
| Aktionsparameter-Menge | `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)` — die Gruppierungsidentität eines Proposals (10.6.1). |
| `proposal_basis` | `CURRENT_SNAPSHOT` \\| `HISTORICAL_CONTEXT` — Ausführbarkeitsmarke aus dem tatsächlich verwendeten Evaluationspfad (10.5). |
| `proposal_fingerprint` | SHA-256 über den vollständigen kanonischen Proposal-Inhalt ohne `proposal_id`, `proposal_fingerprint`, `approval_status` (10.4). |
| `proposal_id` | `"proposal:" + SHA-256` über `{"domain": "rsm.phase7.proposal_id.v1", "proposal_fingerprint": <fingerprint>}` — deterministisch aus dem Fingerprint abgeleitet (10.4). |
| Predicate-Sicht | `PolicyAnalysisInput` — einzige für Prädikate sichtbare Datenebene (Phase-7-Vertrag §6.1). |
| Technische Sicht | `_TechnicalView` — interne, nicht public sichtbare Projektion mit `version`/`last_event_seq`-Daten; einzige Quelle von `expected_version` (Phase-7-Vertrag §6.2). |

**Verantwortungsgrenzen (unverändert, Phase-7-Vertrag §2.1/§3):** Die Policy Engine bleibt SQLite-unabhängig, rein und read-only; sie erzeugt nur Objekte. Beschaffung des Snapshots liegt beim Aufrufer (D30). Freigabe (7.4) und Ausführung (Aufrufer via Core-Fassaden) liegen außerhalb der Engine.

## 3. Datenmodelle und Feldverträge

### 3.1 `ActionTemplate` und `ActionProposal`

`ActionTemplate` ist wortgleich aus Phase-7-Vertrag §10.1. `ActionProposal` übernimmt die §10.1-Feldliste **inklusive** `proposal_text_version` — das Feld ist seit Mastervertrag **Rev 1.18** Bestandteil der verbindlichen Master-Feldliste (D34) und damit kein additives 7.2-Eigengewicht mehr; es ist ein öffentliches Datenmodellfeld, Teil des kanonischen Proposal-Inhalts (§10.4), des Fingerprints, der Approval-Bindung und der `report_id`-Eingabe (Begründung in Abschnitt 8.3/9):

```python
@dataclass(frozen=True)
class ActionTemplate:      # Teil der Policy-Definition (nur in 7.2 instanziierbar)
    operation: Literal["TRANSITION_ITEM"]   # einzige Operation in Phase 7.2
    item_id: str                            # konkretes Ziel-Item (kein optional, keine Variablen)
    requires_evidence: bool = False
    requires_reason: bool = True

@dataclass(frozen=True)
class SupportingRule:
    """Provenienz einer Regel, die ein Proposal mit trägt (10.6)."""
    policy_id: str
    policy_version: int
    rule_id: str
    rule_version: int
    outcome: str                     # Outcome der unterstützenden Regel (immer identisch je Proposal)
    priority: int | None             # offengelegt, nie Auswahlkriterium

@dataclass(frozen=True)
class ActionProposal:
    proposal_id: str                        # deterministisch (Abschnitt 9)
    proposal_fingerprint: str               # kanonischer Inhalts-Hash (Abschnitt 9)
    task_id: str
    snapshot_source: str
    snapshot_sequence: int
    supporting_rules: tuple[SupportingRule, ...]   # sortiert, nicht leer — vollständige Provenienz
    operation: str
    item_id: str
    target_status: str                      # aus Outcome-Mapping (Abschnitt 5) — einzige Quelle
    expected_version: int                   # aus technischer Sicht, nicht aus Predicate-Sicht
    requires_evidence: bool
    requires_reason: bool
    preconditions: tuple[str, ...]
    limitations: tuple[str, ...]
    explanation: str
    proposal_basis: Literal["CURRENT_SNAPSHOT", "HISTORICAL_CONTEXT"]
    proposal_text_version: int               # PROPOSAL_TEXT_VERSION (8.3); type is int ≥ 1
    approval_status: Literal["PENDING"] = "PENDING"
```

### 3.2 Erweiterung von `PolicyRule` (Kompatibilitätsvertrag, 10.1)

`PolicyRule` erhält das optionale Feld:

```python
@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    rule_version: int
    description: str
    conditions: tuple[PolicyCondition, ...]
    outcome: str
    priority: int | None            # optional, explizites Datenfeld; nie Sortierkriterium
                                    # (exakt die Master-Feldliste §4.1 — kein Default)
    action_template: ActionTemplate | None = None   # NEU in 7.2; Default None
```

- `None` bedeutet „reine Bewertung, niemals Proposal". Es gibt **kein** implizites Template und keine Migration bestehender Regeln.
- `PolicyRule`-Definitionen nach dem 7.1-Vertrag bleiben gültig (optional, Default `None` — keine Signaturänderung bestehender Aufrufer).
- `action_template` ist Teil der kanonischen Policy-Registrierung: es wird wie alle anderen Regel-Felder einmalig gelesen, strukturell validiert und in die isolierte interne Form übernommen (Phase-7-Vertrag §15). Mutation des Aufrufer-Objekts nach Registrierung ist wirkungslos.

### 3.3 Erweiterung von `DecisionReport` — Report-Vertragsänderung (verbindlich)

`DecisionReport` erhält das Feld:

```python
    proposals: tuple[ActionProposal, ...] = ()   # sortiert nach Aktionsparameter-Menge; leer bei keiner Proposal-Erzeugung
```

**Das ist eine bewusste Änderung des öffentlichen Ergebnisvertrags, kein „bit-identisches" Verhalten:**

- **Fachliche Evaluation unverändert:** die 7.1-Bewertungssemantik (Condition-Zustände, Regel-/Policy-Outcomes, `matched_outcomes`, Ambiguitäten) ist bit-identisch; was sich ändert, ist die **Report-Struktur**.
- **Konstruktions-Kompatibilität (ausschließlich):** `proposals` erhält **bewusst ein Default `()`**, damit bestehende Aufrufer, die `DecisionReport`-Instanzen per Konstruktor (positional oder per Keyword) erzeugen, ohne das neue Feld weiterhin gültige Objekte konstruieren können. Die engine-seitige Konstruktion übergibt den Wert immer explizit. *Einschränkung:* Instanzen, die positional mit allen bisherigen Feldern plus Keyword-Argumenten gebaut wurden, bleiben gültig.
- **Ausdrücklich nicht abgedeckt:** Die Default-Wahl garantiert **keine** allgemeine Serialisierungskompatibilität. Bestehende Serializer, strikte JSON-Schemata, Deserialisierer und Consumer, die eine exakte Feldmenge erwarten (z. B. Iteration über `dataclasses.fields`, strikte Schema-Validierung beim Lesen), sehen das neue Feld und können brechen — das ist Teil der dokumentierten Vertragsänderung und wird hier nicht als kompatibel behauptet. Ob und wie serialisierte 7.1-Reports weiterverarbeitet werden, ist ein Consumer-Vertrags-Thema außerhalb dieses Entwurfs.
- **`limitations` ändert sich bewusst:** das 7.1-Literal `"keine aktionsvorschlagende Komponente in 7.1"` ist phasenbezogen und entfällt in 7.2; der neue Bestand steht in 6.4. Ein 7.1-Report und ein 7.2-Report mit identischen fachlichen Eingaben sind **nicht** inhaltlich identisch — das ist beabsichtigt und wird hiermit als Report-Vertragsänderung deklariert.
- **`report_id` ändert sich bewusst:** `proposals` ist Report-Inhalt und geht automatisch in das kanonische `report_id`-Eingabedokument ein (§9.3: „vollständiger Report-Inhalt OHNE `report_id`"). Für identische fachliche Eingaben weicht die 7.2-`report_id` von der 7.1-`report_id` ab (neues Feld + geänderte `limitations`). Es gibt keine Anforderung, `report_id`-Werte über Teilphasen hinweg stabil zu halten — die ID identifiziert den kanonischen Inhalt der jeweiligen Berichtsform. Innerhalb von 7.2 gilt Determinismus unverändert.
- **Versionskennzeichnung:** Die Report-Form der 7.2 ist implizit über `proposals`-Feld und `limitations`-Bestand unterscheidbar; ein explizites Report-Schema-Versionsfeld wird **nicht** eingeführt (kein spekulatives Feld ohne Vertragbedarf — die Unterscheidbarkeit ist über die Feldmenge gegeben).

## 4. Template-Validierung

Die Validierung erfolgt in **zwei zeitlich getrennten Stufen** (Phase-7-Vertrag §10.1, §13.2) — eine Existenzprüfung ist bei Registrierung nicht möglich und wird nicht vorgetäuscht.

### 4.1 Stufe 1 — bei Policy-Registrierung (vor Snapshot-Laden)

Nur **Struktur** wird geprüft; jeder Verstoß → `ValidationError` vor jeder Evaluation:

| Feld | Vertrag |
|---|---|
| `action_template` | `None` oder Instanz vom exakten Typ `ActionTemplate` (nach Normalisierung); andere Typen → `ValidationError` |
| `operation` | `type is str`; exakt `"TRANSITION_ITEM"` — alle anderen Werte (inkl. reservierter Operationen wie `"CREATE_RELATIONSHIP"`) → `ValidationError`, da sie in 7.2 nicht instanziierbar sind |
| `item_id` | `type is str`, `strip()` nicht leer — **loser Referenzvertrag** wie andere ID-Parameter (Phase-7-Vertrag §8.1/1.15, `policy.py::_is_nonempty_str`); die strikte ID-Regel `x == x.strip()` gilt ausschließlich für `policy_id`/`rule_id` (`_is_id_str`) und **nicht** für `ActionTemplate.item_id`. Der übergebene Wert wird **unverändert** gegen den Snapshot geprüft — keine implizite Normalisierung, kein automatisches `strip()`, keine Änderung des gespeicherten Werts. Ob ein Wert mit Whitespace-Rand in einem Snapshot vorkommen kann, ist nicht Gegenstand dieser Prüfung: der Core generiert IDs als UUID (`_new_id`), aber der Snapshot-Vertrag selbst garantiert kein ID-Format — ein abweichender Wert scheitert ledigleich in Stufe 2, falls er im Snapshot nicht exakt existiert |
| `requires_evidence` | `type is bool` (exakt; `int`/`str`/`None` → `ValidationError`) |
| `requires_reason` | `type is bool` (exakt) |

Zusätzlich gelten die allgemeinen Policy-/Rule-Registrierungsregeln aus Phase 7.1 unverändert (exakte Typen, JSON-Invarianten, Eindeutigkeit, Outcome-Vokabular). `ActionTemplate` enthält keine `dict`/`list`-Felder — die rekursive JSON-Invariantenprüfung ist für das Template eine reine Typprüfung.

### 4.2 Stufe 2 — nach Snapshot-Laden, vor Evaluation und Proposal-Erzeugung

Für jedes `action_template` einer **`ACTIVE`**-Policy wird geprüft:

- das Item gehört zur evaluierten Task → durch die Single-Task-Snapshot-Struktur implizit (Nichtexistenz im Snapshot = für die Engine nicht unterscheidbar von Task-Fremdheit); es wird **kein** fremder Task-Zustand geladen;
- die Existenz im Snapshot und die Konsistenz der abgeleiteten technischen Sicht nach folgender Fehlergrenze.

Fehlergrenze (verbindlicher Vertrag, präzisiert die Master-Formulierung — die technische Sicht ist eine **interne Ableitung** des übergebenen Snapshots, keine caller-seitige Eingabe):

| Situation | Fehler |
|---|---|
| `item_id` existiert nicht als Item im kanonischen Snapshot | `ValidationError` (caller-seitige Referenz auf ein nicht vorhandenes Ziel) |
| `item_id` existiert im Snapshot, fehlt aber in der daraus abgeleiteten technischen Sicht | `IntegrityViolation` (interne Ableitungsinkonsistenz — Snapshot-/Projektionsebene, kein Caller-Eingabefehler) |
| Technische Sicht enthält für das Item kein gültiges `version`-Feld (`type is int` ≥ 1, kein `bool`) | `IntegrityViolation` |

**Umfang der Stufe-2-Prüfung (verbindlicher Vertrag, O-7.2-3 entschieden):** Die Existenzprüfung gilt **ausschließlich für `action_template`s von `ACTIVE`-Policies**. `RETIRED`-Policies unterliegen weiterhin der vollständigen strukturellen Registrierung (Abschnitt 4.1, D32), aber ein **ungültiges Ziel-Item in einer `RETIRED`-Policy blockiert den Evaluationslauf nicht** — `RETIRED`-Regeln werden nie evaluiert und können nie Proposals erzeugen; die Existenzprüfung ist eine Evaluationsvoraussetzung, keine Registry-Integritätsprüfung. Trennung: Konfigurationsintegrität (alle Policies, strukturell) vs. Evaluationsvoraussetzung (nur ACTIVE, Existenz).

### 4.3 Fehlergrenze (unverändert aus Phase-7-Vertrag §13.1)

- Strukturell inkonsistente caller-deklarierte Template-/Policy-Daten → `ValidationError`.
- Beschädigter übergebener Snapshot selbst → `IntegrityViolation`.
- Es gibt **keinen** stillen Fallback: ein ungültiges Template verhindert den gesamten Evaluationslauf (kein partieller Report).

## 5. Outcome-to-Action-Mapping (einzige Autorität)

Verbindlich aus Phase-7-Vertrag §10.3 — das `outcome` ist die fachliche Entscheidung; die Abbildung `outcome → (operation, target_status)` ist die **einzige** Quelle für die resultierende Aktion:

| `outcome` | `operation` | `target_status` |
|---|---|---|
| `REVIEW_SUGGESTED` | `TRANSITION_ITEM` | `UNDER_REVIEW` |
| `CONFIRM_SUGGESTED` | `TRANSITION_ITEM` | `CONFIRMED` |
| `REJECT_SUGGESTED` | `TRANSITION_ITEM` | `REJECTED` |
| `INVALIDATE_SUGGESTED` | `TRANSITION_ITEM` | `INVALIDATED` |
| `RESOLVE_SUGGESTED` | `TRANSITION_ITEM` | `RESOLVED` |
| `NO_ACTION` | — (kein Proposal) | — |

Regeln:

1. **`target_status` stammt ausschließlich aus dieser Tabelle** — niemals aus dem Template, niemals aus `params`, niemals aus Regelbeschreibungen.
2. **`operation` des Proposals** ist das `operation` des `ActionTemplate`; bei Eindeutigkeit des Outcomes ist dies zwangsläufig `"TRANSITION_ITEM"` (einzige erlaubte Template-Operation; alle Aktions-Outcomes mappen auf `TRANSITION_ITEM`). Die Aktionsparameter-Menge enthält beide Felder, damit eine spätere Operations-Erweiterung ohne Vertragsbruch gruppierbar bleibt.
3. **Statusgültigkeit ist in 7.2 nicht geprüft:** ob `item.status → target_status` matrix-konform ist, wird in 7.2 **nicht** geprüft und nicht behauptet. Die Prüfung ist den späteren Phasen zugeordnet: die **Simulation** (`validate_transition`, Phase 7.3, Phase-7-Vertrag §11) und die finale Core-Validierung bei der Ausführung bleiben die Autoritäten (Phase-7-Vertrag §10.3). Eine nicht durchgeführte Prüfung darf nicht als festgestellte Unmöglichkeit beschrieben werden — in 7.2 wird der ungeprüfte Zustand ausschließlich als `limitations`-Eintrag dokumentiert (Abschnitt 8.3).
4. **Reservierte Operationen** (`CREATE_RELATIONSHIP`, `REVOKE_RELATIONSHIP`, `LINK_EVIDENCE`, `ADD_ITEM`, `ADD_EVIDENCE`) sind im Vokabular reserviert, aber in 7.2 nicht instanziierbar — eine Template-Definition mit diesen Werten ist `ValidationError` (Abschnitt 4.1).
5. **`NO_ACTION`:** gilt als Outcome-Kandidat wie jeder andere (nimmt an der Outcome-Auflösung teil und kann `AMBIGUOUS_RULE_SET` auslösen), erzeugt aber **nie** ein Proposal — mit oder ohne `action_template` (10.6.4).

## 6. Proposal-Erzeugung

### 6.1 Reihenfolge (verbindlich)

Die Proposal-Erzeugung ist ein **eigener Schritt nach der Outcome-Auflösung** und vor der Report-Montage:

1. Evaluation wie in Phase 7.1 (unverändert): Policies/Regeln → Condition-Zustände → Regel-Ergebnisse → Policy-Level-Outcomes → `matched_outcomes`/`ambiguities`.
2. **Outcome-Eindeutigkeit prüfen:** Aus der Menge der `outcome`-Werte **aller `SATISFIED`-Regeln der `ACTIVE`-Policies** (identisch zur `matched_outcomes`-Grundlage und zur Report-Ambiguitätsregel, Phase-7-Vertrag §9/1.17):
   - `|outcomes| = 0` → keine Proposals (alle Policies `NO_MATCHING_RULE` oder keine SATISFIED-Regel);
   - `|outcomes| ≥ 2` → **kein Proposal** — Report-Ambiguität (`AMBIGUOUS_RULE_SET`) geht der Aktions-Gruppierung immer vor (10.6.5); die Ambiguität ist bereits über `ambiguities` reported;
   - `|outcomes| = 1` und `outcome = "NO_ACTION"` → keine Proposals;
   - `|outcomes| = 1` und `outcome ∈ Aktions-Vokabular` → **Proposal-Erzeugung wird nur eingeleitet, wenn mindestens eine `SATISFIED`-Regel der `ACTIVE`-Policies ein `action_template` besitzt** (Schritt 3); das eindeutige Aktions-Outcome allein erzeugt **kein** Proposal.
3. **Gruppierung** der `SATISFIED`-Regeln **mit `action_template`** (Abschnitt 7) zum Outcome `(operation, target_status)` aus Abschnitt 5. **Explizit: wenn keine `SATISFIED`-Regel für das eindeutige Aktions-Outcome ein `action_template` besitzt, gilt `proposals = ()`** — es wird kein künstliches oder unvollständiges Proposal erzeugt; `DecisionReport.limitations` enthält dann ausschließlich das Basis-Literal `"keine automatische Konfliktauflösung"` (das bedingte Literal `"vorschläge sind nicht freigegeben"` entfällt, da die Proposal-Liste leer ist — 6.4).
4. **Proposal-Montage** (Abschnitt 8): Felder, Aggregation, Provenienz, Fingerprint/ID.
5. **Report-Montage:** `proposals`-Feld setzen, `limitations` nach 6.4, `report_id` über das kanonische Dokument (enthält `proposals` automatisch, §9.3-Mechanik unverändert).

**Wichtig — Template-losigkeit ändert die Ambiguität nicht:** Eine `SATISFIED`-Regel **ohne** `action_template` trägt ihr `outcome` weiterhin in `matched_outcomes` ein und nimmt an der Outcome-Eindeutigkeitsprüfung teil. Beispiel: Regel A (`CONFIRM_SUGGESTED`, mit Template) + Regel B (`REVIEW_SUGGESTED`, ohne Template) → `|outcomes| = 2` → `AMBIGUOUS_RULE_SET` → **kein** Proposal, obwohl nur eine Regel ein Template besitzt. Die Outcome-Bewertung (7.1) kennt Templates nicht; die Trennung von Bewertung und Vorschlag bleibt gewahrt.

### 6.2 `expected_version`-Quelle

`expected_version` stammt **ausschließlich** aus der internen technischen Sicht (Phase-7-Vertrag §6.2), die in Phase 7.1 bereits aufgebaut und auf Konsistenz geprüft wird:

- `Snapshot`-Pfad: `version` des Item-Dicts im kanonischen Snapshot;
- `ContextObject`/`HistoricalContextObject`-Pfad: `version` aus dem `.data`-Dict des `ContextItem`-Wrappers (revidierte Projektion; die fachliche Aussagekraft historischer `version`-Werte entspricht der Replay-Semantik der Phasen 3/4 — keine neue Zusicherung, §6.3);
- fehlt `version` oder ist es kein `type is int` ≥ 1 → `IntegrityViolation` (Snapshot-Daten), nicht `ValidationError`;
- `expected_version` ist in der Predicate-Sicht **nicht vorhanden** und kann von `params` nicht gelesen werden — es gibt keinen Pfad von Prädikat-Parametern in die technische Sicht.

### 6.3 `preconditions`, `limitations`, `explanation` — Beitragsquellen und Semantik

Die Felder werden nach dem Aggregationsvertrag des Phase-7-Vertrags §10.6.7 aus den **Beiträgen der unterstützenden Regeln** bzw. dem Evaluationskontext gebildet. **Verbindliche Semantik-Trennung (Reviewer-Klärung):** `preconditions` beschreibt **erforderliche Bedingungen**, nicht deren aktuellen Erfüllungszustand; `limitations` dokumentiert **ausschließlich relevante, nicht durchgeführte Prüfungen beziehungsweise Einschränkungen der Evaluation**; `explanation` ist eine **aggregierte Beschreibung der unterstützenden Regeln**, keine vom Engine geprüfte Begründung der fachlichen Richtigkeit der Aktion. Die Felder sind ausschließlich beschreibend, nicht ausführbar und werden weder geparst noch interpretiert (Phase-7-Vertrag §10.2). Ein Proposal behauptet **weder**, dass seine Voraussetzungen erfüllt sind, **noch**, dass die Aktion zulässig oder ausführbar ist.

- **`explanation` (VR-1, entschieden — O-7.2-1):** Der Beitrag jeder unterstützenden Regel ist ihre **`description`** (`PolicyRule.description` — Pflichtfeld, nicht-leer, `type is str`, `strip()` nicht leer; Phase-7-Vertrag §4.1/§4.2). `explanation` ist damit die **aggregierte, deklarative Beschreibung der Regeln**, die das Proposal tragen — sie kann die Regelbedingung beschreiben („Item besitzt Evidenzverknüpfung") und nicht zwingend die abgeleitete Aktion („Überprüfung wird vorgeschlagen"); das ist vertragsgemäß, weil `description` ein deklarativer Regelbeitrag ist und keine Engine-geprüfte Aktionsbegründung. Die Aggregation folgt §10.6.7 wortgleich: Verkettung der Beiträge in kanonischer `supporting_rules`-Reihenfolge, Duplikate entfernt (erste Occurrence), Separator `" | "`. Da `description` nicht leer ist, ist `explanation` bei nicht-leerer `supporting_rules` ebenfalls nicht leer.
  - *Alternative (nicht gewählt, dokumentiert):* ein neues optionales `explanation`-Feld auf `ActionTemplate` — erforderte eine Änderung des Feldvertrags im Phase-7-Vertrag §10.1 und vermischt Aktions- mit Regel-Dokumentation.
- **`preconditions`/`limitations`:** Generierungsregeln in Abschnitt 8.3, versionsgebunden über `PROPOSAL_TEXT_VERSION` (das als `proposal_text_version`-Feld am Proposal gespeichert und in den Fingerprint aufgenommen wird). **Entschieden (1.6):** `preconditions` hat in 7.2 **keine** Beitragsregeln — das Feld ist stets `()` (O-7.2-4); `limitations` folgt den 8.3-Beiträgen.

### 6.4 `DecisionReport.limitations` in 7.2

Das 7.1-Literal `"keine aktionsvorschlagende Komponente in 7.1"` ist hinfällig. Verbindlicher 7.2-Bestand (Reihenfolge fixiert):

| Bedingung | `limitations`-Inhalt |
|---|---|
| immer | `("keine automatische Konfliktauflösung",)` |
| `proposals` nicht leer | `("keine automatische Konfliktauflösung", "vorschläge sind nicht freigegeben")` |

Keine weiteren Einträge; keine freiformulierten Begründungen. Die proposal-bezogenen `limitations`-Einträge jedes `ActionProposal` sind davon **unabhängig** und folgen Abschnitt 8.3.

## 7. Gruppierung und Deduplizierung

Verbindlich aus Phase-7-Vertrag §10.6, hier auf den 7.2-Datenbestand konkretisiert:

1. **Gruppierungsschlüssel (Aktionsparameter-Menge):** `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)`. Zwei Regeln gehören genau dann zur selben Aktionsgruppe, wenn **alle sechs** Werte übereinstimmen.
2. **Identität zweier Aktionen:** Zwei Aktionen sind genau dann identisch, wenn ihre Aktionsparameter-Mengen identisch sind. `outcome` ist **kein** primärer Gruppierungsschlüssel, aber implizit konstant innerhalb einer Evaluierung mit Proposal-Erzeugung (`|outcomes| = 1`); `target_status` deckt die Outcome-Aktion-Zuordnung in der Menge ab.
3. **Trennschärfe:** Unterschiedliche `item_id`s, `requires_evidence`/`requires_reason`, `expected_version` (kann nur bei unterschiedlichem Ziel-Item variieren — `expected_version` ist eine Funktion von `item_id` im Snapshot) oder `operation`/`target_status` erzeugen **stets** eigenständige Proposals — auch bei gleichem Outcome und gleicher Regel-Herkunft. Eine bloß gleiche `outcome`-Bezeichnung führt **nie** zur Zusammenführung unterschiedlicher Aktionen.
4. **`supporting_rules`:** Alle `SATISFIED`-Regeln der Gruppe (über **alle** `ACTIVE`-Policies hinweg — `supporting_rules` trägt `policy_id`/`policy_version` und kann cross-policy sein) werden als `SupportingRule`-Einträge übernommen: sortiert nach `(policy_id, policy_version, rule_id, rule_version)`, dedupliziert über diese Identität (innerhalb einer `policy_version` ist `(rule_id, rule_version)` eindeutig; dieselbe Regel kann nicht doppelt in `matched_outcomes` stehen). `outcome` ist je Proposal konstant (Eindeutigkeitsvoraussetzung), `priority` wird offengelegt, ist aber kein Auswahlkriterium.
5. **Regeln ohne `action_template` oder mit `outcome="NO_ACTION"`** nehmen an keiner Aktionsgruppe teil; sie bleiben reine `RuleEvaluation`-/`matched_outcomes`-Einträge.
6. **`AMBIGUOUS_RULE_SET`:** kein Proposal — die Outcome-Mehrdeitigkeit geht der Gruppierung immer vor. `priority` löst nichts auf.
7. **Deterministische Ergebnisreihenfolge:** `proposals` wird nach der kanonischen Aktionsparameter-Menge sortiert — `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)`. Die Menge ist pro Proposal eindeutig (Gruppierungsschlüssel), also ist die Sortierung eine totale Ordnung ohne Zusatzkriterium.
8. **Feld-Aggregation (§10.6.7, wortgleich):**
   - `snapshot_source`, `snapshot_sequence`, `proposal_basis`: evaluations-level Konstanten — identisch über alle unterstützenden Regeln (eine Evaluation, ein Snapshot-Pfad); Übernahme unverändert. Ein abweichender Wert innerhalb einer Gruppe ist strukturell ausgeschlossen.
   - `preconditions`, `limitations`: sortierte, deduplizierte Vereinigung der Beiträge aller unterstützenden Regeln (lexikografisch sortierte eindeutige Strings) — siehe Generierungsregeln in 8.3.
   - `explanation`: deterministische Verkettung der `description`-Beiträge in kanonischer `supporting_rules`-Reihenfolge, Duplikate entfernt (erste Occurrence), Separator `" | "`.
   - **Nicht aggregierbar:** Ein Fall, in dem die Vereinigung/Verkettung nicht eindeutig oder nicht sicher wäre, ist ein Vertragsverstoß — kein stilles Auswählen.
   - Alle aggregierten Felder sind Teil des Proposal-Fingerprints (Abschnitt 9): abweichende Beitragsmengen ergeben abweichende Fingerprints/IDs — keine stillschweigende Äquivalenz.

## 8. Proposal-Montage

### 8.1 Feldherkunft im Überblick

| Feld | Quelle |
|---|---|
| `proposal_id`, `proposal_fingerprint` | berechnet (Abschnitt 9) |
| `task_id`, `snapshot_source`, `snapshot_sequence` | Evaluationskontext (wie `DecisionReport`) |
| `supporting_rules` | gruppierte Regeln (Abschnitt 7) |
| `operation` | `ActionTemplate.operation` der Gruppenmitglieder (konstant `"TRANSITION_ITEM"`) |
| `item_id` | `ActionTemplate.item_id` der Gruppenmitglieder |
| `target_status` | Outcome-Mapping (Abschnitt 5) — einzige Quelle |
| `expected_version` | technische Sicht, `version` des Ziel-Items (Abschnitt 6.2) |
| `requires_evidence`, `requires_reason` | `ActionTemplate` der Gruppenmitglieder |
| `preconditions`, `limitations` | Generierungsregeln 8.3, aggregiert nach 7.8 |
| `explanation` | `description`-Beiträge, aggregiert nach 7.8 |
| `proposal_basis` | Evaluationspfad (Abschnitt 8.2) |
| `proposal_text_version` | Konstante `PROPOSAL_TEXT_VERSION` (Abschnitt 8.3) |
| `approval_status` | Konstante `"PENDING"` — Metadaten, kein Fingerprint-Bestandteil |

### 8.2 `proposal_basis` (verbindlich, Phase-7-Vertrag §10.5)

| Eingabe-Typ | `snapshot_source` | `proposal_basis` |
|---|---|---|
| `Snapshot` (direkter Live-Pfad) | `"projection"` | `"CURRENT_SNAPSHOT"` |
| `ContextObject` | `"projection"` | `"HISTORICAL_CONTEXT"` |
| `HistoricalContextObject` | `"event_log"` | `"HISTORICAL_CONTEXT"` |

- Entscheidend ist der **Eingabe-Typ**, nicht nur `snapshot_source`: der `ContextObject`-Pfad liefert `snapshot_source="projection"`, bleibt aber Provenienz-seitig ein caller-übergebener Kontext — `HISTORICAL_CONTEXT`, weil die Engine die Frische nicht gegen den Live-Wassermark garantieren kann, ohne eine neue Abfrage zu starten.
- Ein historischer Vorschlag ist **nicht ausführbar** — diese Eigenschaft wird in 7.4 (`validate_approved_proposal` → `ValidationError`) erzwungen; 7.2 erzeugt und markiert sie nur.
- Es gibt keine automatische Aktualisierung, keine Neu-Evaluation im Hintergrund, keine stille Neuerzeugung veralteter Proposals.

### 8.3 Generierungsregeln für `preconditions`/`limitations` (Mechanik verbindlich; `preconditions`-Inhalt entschieden — O-7.2-4 geschlossen)

Die Beiträge werden **pro unterstützender Regel** aus dem Evaluationskontext abgeleitet — deterministisch, versionsgebunden über die Konstante `PROPOSAL_TEXT_VERSION = 2`. Künftige Änderungen der Generierungslogik erfordern einen Versionssprung (analog `POLICY_PREDICATES_VERSION`/`SIMULATION_CHECKS_VERSION`). **Provenienz (Reviewer-Anforderung):** `PROPOSAL_TEXT_VERSION` wird als `proposal_text_version`-Feld am `ActionProposal` gespeichert, in den `proposal_fingerprint`/`proposal_id`-Inhalt aufgenommen und geht damit automatisch in `report_id` ein — es ist ein echter Provenienzbestandteil, keine Implementierungskonvention. Zwei Generatorversionen, die zufällig identische Literale produzieren, ergeben trotzdem unterschiedliche Fingerprints (unterschiedlicher Feldwert). Da die Generierungsregeln evaluationsweit konstant sind, liefern alle unterstützenden Regeln identische Beitrag-Mengen; die §10.6.7-Aggregation (sortiert-dedup-Vereinigung) ist damit wohldefiniert und reihenfolgeunabhängig. **Versionsentscheidung (1.6):** Die fachliche Entscheidung O-7.2-4 ändert die generierte Regelmenge (keine `detection_basis`-Literale) — nach der Versionsregel dieses Dokuments („abweichende Auswahl erfordert Versionssprung", korrespondierend Master §10.2) wird `PROPOSAL_TEXT_VERSION` auf **2** erhöht; die Fingerprint-/ID-Domains bleiben unverändert; die geänderten Feldinhalte machen die neuen IDs ohnehin inhaltlich unterscheidbar.

**Semantik-Festlegung (verbindlich):**

- **`preconditions` = erforderliche Bedingungen, nicht Erfüllungszustand.** Ein Preconditions-Eintrag ist eine *Anforderung*, die vor einer späteren fachlichen Ausführung gelten muss — er behauptet **nicht**, dass die Bedingung aktuell erfüllt oder verletzt ist. **Entschieden (1.6, O-7.2-4/VR-5):** Phase 7.2 erzeugt **keine** `preconditions`-Literale für Conflict-Findings — `ActionProposal.preconditions` ist **immer das leere Tupel `()`**. Die Liste bleibt als beschreibendes Datenmodellfeld erhalten (Future-Contract); die leere Liste bedeutet **weder**, dass keine fachlichen Bedingungen existieren, **noch**, dass ein Vorschlag sicher, geprüft oder ausführbar ist. Die drei früheren `detection_basis`-Literale (`CONTRADICTS_EVIDENCE_LINK`/`CONTRADICTS_RELATIONSHIP`/`EXTERNAL_RULE`) sind **verworfen** — Conflict-Findings sind Detektionssignale (deklarierte Relationen, teils nur `POTENTIAL_INCOMPATIBILITY`), keine universellen Verbote von Statusübergängen; ihre fachliche Relevanz ist outcome-/policy-spezifisch und wird ausschließlich über `conflict_finding_exists`-Prädikate in der Policy-Evaluation abgebildet (Abschnitt 8.3.1).
- **`limitations` = ausschließlich relevante, nicht durchgeführte Prüfungen beziehungsweise Einschränkungen der Evaluation.** Diese Liste ist per Definition zustands-/evaluationsabhängig (fehlende Inputs, nicht auswertbare Bedingungen, Historie) — hier ist die Abhängigkeit vom Ist-Zustand korrekt, weil das Feld genau das dokumentiert.
- **`explanation` = aggregierte Regelbeschreibung** (6.3), keine geprüfte Begründung.

**`limitations`-Beiträge (je Vorschlag, aus dem Evaluationskontext — sortiert, dedupliziert):**

| Regel | Literal |
|---|---|
| `conflict_report is None` | `"kein conflict_report übergeben"` |
| `analysis_bindings` leer | `"keine analyse-bindings übergeben"` |
| mindestens eine Regel der Evaluation (ACTIVE-Policies) ist `NOT_EVALUABLE` | `"nicht alle regelbedingungen waren auswertbar"` |
| mindestens eine Regel der Evaluation (ACTIVE-Policies) ist `CONFLICTING` | `"konfliktbehaftete regelbedingungen vorhanden"` |
| `proposal_basis = "HISTORICAL_CONTEXT"` | `"historischer kontext — nicht ausführbar"` |
| immer — `item.status → target_status` wurde in 7.2 nicht geprüft (Abschnitt 5, Regel 3) | `"statusübergang nicht geprüft"` |
| immer | `"vorschlag ist nicht freigegeben und nicht ausgeführt"` |

**`preconditions`-Beiträge (je Vorschlag — entschieden 1.6):**

**Keine.** `ActionProposal.preconditions` ist in Phase 7.2 **stets `()`** — es gibt keine Generierungsbeiträge. Die drei `detection_basis`-Literale aus Revision ≤ 1.5 sind verworfen (O-7.2-4, Master D38/VR-5).

**Begründung der Entscheidung (verbindlich):** Conflict-Findings sind Detektionssignale — `EXPLICIT_CONTRADICTION_MARKER` belegt nur die Existenz deklarierter `CONTRADICTS`-Relationen („Kein Beweis für tatsächlichen Widerspruch", Phase-6-Vertrag), `EXTERNAL_RULE` umfasst auch `POTENTIAL_INCOMPATIBILITY` (nur potenzielle Unverträglichkeit). Ihre Abwesenheit ist **keine** notwendige Bedingung für einen Statusübergang; ob ein Finding einen Vorschlag fachlich einschränkt, hängt vom Outcome und der jeweiligen Policy ab — das ist bereits über `conflict_finding_exists`-Prädikate in der Evaluation abgebildet (siehe 8.3.1). Eine universelle Literal-Liste würde eine Vollständigkeits- und Sicherheitsbehauptung suggerieren, die der Konfliktvertrag nicht trägt.

**Delegation (verbindlich):** Die fachliche Prüfung von Konfliktbedingungen vor Ausführung ist ausdrücklich an spätere Phasen delegiert:

- **Phase 7.3** kann eigene simulationsbezogene Prüfbedingungen definieren (unter `SIMULATION_CHECKS_VERSION`, soweit im Mastervertrag definiert);
- **Phase 7.4** kann eigene Approval-/Execution-Prüfbedingungen definieren (eigener Prüfvertrag);
- beide benötigen einen **eigenen fachlichen Vertrag und eine geeignete Versionsbindung**; die verworfenen Literale werden **nicht** automatisch in spätere Phasen übernommen; eine spätere Prüfung darf **nicht** als bereits durch 7.2 erfolgt dargestellt werden.

`preconditions` bleibt beschreibender, nicht ausführbarer Text (Phase-7-Vertrag §10.2); leere Tupel sind zulässig. Eine spätere Belegung des Felds erfordert eine neue `PROPOSAL_TEXT_VERSION` und damit neue Fingerprints/IDs — keine stille Semantikänderung.

**Finding-Provenienz — ausdrücklich nicht vorhanden:** Kein Feld des `ActionProposal` (inkl. `supporting_rules`) referenziert konkrete `ConflictFinding`s; `limitations` dokumentiert fehlende Eingaben, nicht Finding-Identitäten; `preconditions` ist leer. Konkrete Befunde beeinflussen die Evaluation ausschließlich über die Prädikate (`conflict_finding_exists` → Condition-Zustände in `evaluations`) und gehen in die `report_id`-Eingabe ein (§9.3: vollständiger `conflict_report`-Inhalt). Eine proposal-bezogene Finding-Provenienz existiert in 7.2 **nicht** und wird hier nicht eingeführt — sie ist für 7.2 nicht erforderlich; falls eine spätere Phase sie benötigt, ist das ein eigener Vertragsentwurf.

### 8.3.1 Conflict-Findings und Policy-Evaluation (Abgrenzung, verbindlich — 1.6)

- Conflict-Findings können durch `conflict_finding_exists`-Prädikate in die **Policy-Evaluation** einfließen; ihre fachliche Relevanz ergibt sich aus den jeweils definierten Policies und Outcomes.
- **Nicht jedes Finding muss durch eine Policy ausgewertet werden** — eine fehlende Policy-Auswertung ist **kein** Nachweis dafür, dass keine Konflikte existieren.
- Phase 7.2 führt **keine** zusätzliche Conflict-Detection und **keine** fachliche Konfliktbewertung durch; es wird **nicht** behauptet, dass alle Findings vollständig ausgewertet wurden.
- Die Proposal-Erzeugung bleibt read-only und beschreibend: sie erzeugt keine Prüfung, Sperre oder Ausführungsautorisierung.

### 8.4 Fehler innerhalb der Proposal-Erzeugung

Unerwartete Exceptions in reinen internen Funktionen der Proposal-Erzeugung → `PolicyEvaluationError` (analog Phase 7.1 — trägt `policy_id`/`policy_version`/`rule_id`/`rule_version`, `raise ... from exc`); die Gesamtevaluation bricht ab, es entsteht **kein** Teilreport. Vertragsverstöße sind ausschließlich `ValidationError` (caller-Eingaben) bzw. `IntegrityViolation` (Snapshot-Daten).

## 9. Identitäts- und Fingerprint-Verträge

Verbindlich aus Phase-7-Vertrag §10.4 — `proposal_id` und `proposal_fingerprint` leiten sich aus **derselben** vollständigen Inhaltsidentität ab:

1. **Vollständiger kanonischer Inhalt:** alle Felder des `ActionProposal` **ohne** `proposal_id`, `proposal_fingerprint` und `approval_status`:
   `task_id`, `snapshot_source`, `snapshot_sequence`, `supporting_rules` (kanonisch sortierte Menge), `operation`, `item_id`, `target_status`, `expected_version`, `requires_evidence`, `requires_reason`, `preconditions`, `limitations`, `explanation`, `proposal_basis`, **`proposal_text_version`**.
2. **Serialisierungsstruktur (verbindlich):**

   ```python
   proposal_content = {
       "task_id": ..., "snapshot_source": ..., "snapshot_sequence": ...,
       "supporting_rules": [
           {"policy_id": ..., "policy_version": ..., "rule_id": ...,
            "rule_version": ..., "outcome": ..., "priority": ...}, ...
       ],   # sortiert nach (policy_id, policy_version, rule_id, rule_version)
       "operation": ..., "item_id": ..., "target_status": ...,
       "expected_version": ..., "requires_evidence": ..., "requires_reason": ...,
       "preconditions": [...],   # sortiert, dedupliziert
       "limitations": [...],     # sortiert, dedupliziert
       "explanation": ..., "proposal_basis": ...,
       "proposal_text_version": ...,
   }
   proposal_fingerprint = sha256_hex(canonical_json(proposal_content))
   proposal_id = "proposal:" + sha256_hex(canonical_json({
       "domain": "rsm.phase7.proposal_id.v1",
       "proposal_fingerprint": proposal_fingerprint,
   }))
   ```

   `canonical_json`/`request_hash`-Mechanik ist der verifizierte Phase-5/6-Mechanismus (`json.dumps(sort_keys=True, separators=(",",":"), ensure_ascii=False)` über die kanonische Struktur, SHA-256 über UTF-8, Hex-Digest — implementiert in `rsm/canonical.py`, von `rsm/core.py` und `rsm/policy.py` gemeinsam genutzt). `priority=None` wird kanonisch als `null` serialisiert; `supporting_rules`-Elemente sind Dicts mit `sort_keys`-Mechanik; Tuples werden zu Listen.
3. **`approval_status` ist Metadaten** und fließt in **keine** der beiden Berechnungen ein (auch nicht in 7.4-relevante Ableitungen — es ist konstant `"PENDING"`).
4. **Konsequenz (1.5):** identischer vollständiger Proposal-Inhalt → identische `proposal_id` **und** identischer `proposal_fingerprint`; abweichender Inhalt (inkl. `preconditions`/`limitations`/`explanation`/`supporting_rules`-Menge) → abweichender Fingerprint **und** abweichende `proposal_id`. Beide Werte können nicht unterschiedliche Inhaltsidentitäten repräsentieren.
5. **Reproduzierbarkeit (drei Achsen, verbindlich):** Die Reproduzierbarkeit bezieht sich auf die **vollständigen kanonischen Eingabeinhalte**, nicht nur auf IDs und Versionsnummern — Felder wie `description`, `priority` und `action_template` fließen unmittelbar in `explanation`, `supporting_rules` und die Aktionsparameter ein.
   - *Fachliche Evaluation:* gleiche Snapshot-/Kontext-Eingaben, **vollständige Policy-/Rule-Definitionen** (insbesondere `conditions`, `outcome`, `description`, `priority` — nicht nur `(policy_id, policy_version)`-Referenzen), Analyse-Inputs mit identischer Provenienz und `POLICY_PREDICATES_VERSION` → identische Condition-Zustände, Regel-/Policy-Outcomes, `matched_outcomes`, Ambiguitäten.
   - *Proposal-Generierung (7.2):* zusätzlich die **vollständigen `ActionTemplate`-Inhalte** (`operation`, `item_id`, `requires_evidence`, `requires_reason`), `PolicyRule.description` und `PolicyRule.priority` der unterstützenden Regeln, `PROPOSAL_TEXT_VERSION` (als `proposal_text_version`-Feld am Proposal, Teil des Fingerprints) sowie alle evaluationsrelevanten Resultate und Provenienzangaben → identische `preconditions`/`limitations`/`explanation`-Literale, identische Proposal-Felder, Fingerprints und IDs. `POLICY_PREDICATES_VERSION` allein reicht für die Proposal-Reproduzierbarkeit **nicht** — die Textgenerierung ist eine eigene versionsierte Achse.
   - *Vollständiger `DecisionReport`:* beide Ebenen samt aller reportrelevanten Eingaben → identische `proposals` und identischer `report_id` (deckt die Proposals automatisch über das Report-Dokument ab, §9.3). Eine Änderung an `preconditions`/`limitations`/`explanation`/`supporting_rules` ändert sowohl `proposal_id` als auch `report_id`.
   - *Versionsgarantie (verbindlich, Mastervertrag §4.2/§14.3):* `(policy_id, policy_version)` identifiziert einen unveränderlichen Policy-Inhalt — „eine Änderung erzeugt eine neue `policy_version`" (Unveränderlichkeit veröffentlichter Versionen). Diese Garantie ist eine **Caller-/Registrierungsvertragsregel**: die Engine besitzt keine Registry und kann eine semantische Wiederverwendung einer `policy_version` für abweichende Inhalte nicht erkennen — sie validiert nur die Struktur. Reproduzierbarkeit setzt daher voraus, dass der Aufrufer die identischen Policy-Objekte (bzw. inhaltlich identische Definitionen) übergibt; innerhalb eines Aufrufs ist `(policy_id, policy_version)` eindeutig erzwungen.
6. **Bestehende Verträge:** `report_id`-Mechanik, `POLICY_PREDICATES_VERSION`, kanonische JSON-/Hash-Funktionen und alle Phase-1–7.1-Identitätsverträge bleiben unverändert; 7.2 fügt nur neue, eigene Hash-Domänen hinzu (`rsm.phase7.proposal_id.v1`).

## 10. Fehlerverhalten

### 10.1 Fehlerklassen-Mapping (7.2-Ausschnitt, ergänzend zu Phase-7-Vertrag §13.1)

| Situation | Fehler |
|---|---|
| `policies` nicht iterierbar / Materialisierung schlägt fehl | `ValidationError` (unverändert aus 7.1) |
| Policy/Rule-Vertragsverletzung inkl. `action_template`-Strukturverletzung (`operation` ungültig/reserviert, `item_id` nicht `str`/leer, `requires_*` nicht `bool`, Template falschen Typs) | `ValidationError` **bei Registrierung**, vor Snapshot-Laden |
| `ActionTemplate.item_id` ohne existierendes Item im kanonischen Snapshot (nach Snapshot-Laden, vor Evaluation/Proposal-Erzeugung) | `ValidationError` |
| `item_id` im Snapshot vorhanden, aber fehlend in der abgeleiteten technischen Sicht | `IntegrityViolation` (interne Ableitungsinkonsistenz — kein Caller-Eingabefehler) |
| `version`-Feld des Ziel-Items in der technischen Sicht fehlt oder ist kein `int` ≥ 1 | `IntegrityViolation` (beschädigte Snapshot-/Ableitungsdaten) |
| `AnalysisBinding`-/`ConflictReport`-Inkonsistenz | `ValidationError` (unverändert aus 7.1) |
| Beschädigter Snapshot/Context | `IntegrityViolation` (unverändert) |
| `task_id`/Parameter falschen Typs, `snapshot` nicht `Snapshot`/`ContextObject`/`HistoricalContextObject` | `ValidationError` (unverändert) |
| Unbekannte Task | `TaskNotFound` (unverändert) |
| Unerwartete Exception innerhalb der Proposal-Erzeugung | `PolicyEvaluationError` — Gesamtabbruch, kein Teilreport |
| Storage-/SQLite-Fehler | nicht erreichbar — die Engine führt keine Storage-Zugriffe aus |

### 10.2 Kein stiller Fallback

- Fehlende Templates (`action_template=None`) sind **kein** Fehler — die Regel bleibt reine Bewertung.
- `NO_ACTION` und `AMBIGUOUS_RULE_SET` sind **keine** Fehler — sie sind dokumentierte Outcome-Zustände ohne Proposal.
- Es gibt keine implizite Auswahl eines „besten" Templates, keine Rangfolge, keinen Default-Vorschlag.
- Eine fehlerhafte Template-Definition oder ein ungültiges Ziel-Item verhindert den **gesamten** Evaluationslauf (`ValidationError` vor Evaluation) — es gibt keinen partiellen Report mit unvollständigen Proposals.

### 10.3 Validierungs- und Erzeugungsreihenfolge (Ergänzung zu Phase-7-Vertrag §13.2)

Die Pipeline folgt der Master-Vertragsreihenfolge §13.2; **[7.1]** = unverändert aus Phase 7.1 übernommen, **[7.2]** = in 7.2 ergänzt. Es werden keine neuen Validierungsstufen erfunden — die 7.2-Schritte sind die vom Mastervertrag §13.2 vorgesehenen Template-Existenzprüfung und der Proposal-Schritt:

| # | Schritt | Herkunft |
|---|---|---|
| 1 | Parameter-Grundtypen (`task_id`, `snapshot`-Typ, `policies`-Iterierbarkeit) | [7.1] unverändert |
| 2 | `policies` vollständig und genau einmal materialisieren | [7.1] unverändert |
| 3 | Registrierung/Strukturvalidierung aller Policies und Regeln — **einschließlich** der 7.2-`action_template`-Strukturprüfung (Abschnitt 4.1) | [7.1] Basis + [7.2]-Ergänzung im selben Schritt |
| 4 | Snapshot/Context validieren und Predicate-Sicht + technische Sicht ableiten | [7.1] unverändert |
| 5 | `ActionTemplate`-Ziel-Items gegen kanonischen Snapshot und technische Sicht prüfen (Abschnitt 4.2 — ACTIVE-only, Fehlergrenze §4.2/§10.1) | [7.2] neu (Master §13.2 Schritt 5) |
| 6 | `conflict_report`/`analysis_bindings` auf Provenienz und Struktur prüfen | [7.1] unverändert |
| 7 | Evaluation: Condition-Zustände → Regel-Ergebnisse → Policy-Outcomes → `matched_outcomes`/Ambiguitäten (Outcome-Auflösung) | [7.1] unverändert |
| 8 | Proposal-Erzeugung: Gruppierung, Montage, Fingerprints/IDs (Abschnitt 6.1) — nur bei `|outcomes| = 1` und `outcome ≠ "NO_ACTION"` | [7.2] neu |
| 9 | Report-Montage: `proposals`-Feld setzen, `DecisionReport.limitations` nach 6.4, `report_id` über das kanonische Dokument (enthält `proposals` automatisch) | [7.1] Mechanik + [7.2]-Feldergänzung |

Reihenfolge-Invarianten (unverändert verbindlich): Strukturvalidierung (Schritt 3) vor Snapshot-Existenzprüfung (Schritt 5); beides vor Analyse-Input-Validierung (Schritt 6), Evaluation (Schritt 7) und Proposal-Erzeugung (Schritt 8); `AMBIGUOUS_RULE_SET` geht der Proposal-Erzeugung immer vor (6.1).

## 11. Determinismus und Reproduzierbarkeit

- **Determinismus:** gleiche Eingaben → identische Proposals in identischer Reihenfolge, identische Fingerprints/IDs, identischer `report_id`. Alle Generierungsregeln sind pure Funktionen über dem kanonischen Evaluationskontext; keine Zeit, kein Zustand, keine I/O.
- **Reihenfolgeunabhängigkeit der Eingabe:** die Reihenfolge von `policies`/`rules` in der Eingabe beeinflusst das Ergebnis nicht (kanonische Sortierung wie in 7.1); die Reihenfolge der `conditions` beeinflusst nicht die Proposal-Felder.
- **Reproduzierbarkeit (drei Achsen, wie 9.5):** (a) die **fachliche Evaluation** ist reproduzierbar bei Vorliegen von Snapshot, **vollständigen Policy-/Rule-Definitionen** (nicht nur `(policy_id, policy_version)`-Referenzen — die Versionsgarantie §4.2/§14.3 ist eine Caller-Vertragsregel ohne Engine-Registry), Analyse-Inputs mit identischer Provenienz und `POLICY_PREDICATES_VERSION`; (b) die **Proposal-Generierung** erfordert zusätzlich die vollständigen `ActionTemplate`-Inhalte, `description`/`priority` der unterstützenden Regeln, `PROPOSAL_TEXT_VERSION` (gespeichert als `proposal_text_version`, im Fingerprint) sowie die evaluationsrelevanten Resultate — `POLICY_PREDICATES_VERSION` deckt die Textgenerierung nicht ab; (c) der **vollständige `DecisionReport`** (inkl. `proposals` und `report_id`) ist reproduzierbar, wenn beide Achsen samt aller reportrelevanten Eingaben vorliegen — die `report_id` deckt die Proposals automatisch über das Report-Dokument ab.
- **`report_id`-Konsequenz (dokumentiert):** `proposals` ist Report-Inhalt → die 7.2-`report_id` unterscheidet sich für identische fachliche Eingaben von der 7.1-`report_id` (Report-Struktur hat ein neues Feld). Es besteht **keine** Anforderung, `report_id`-Werte über Teilphasen hinweg stabil zu halten — die ID identifiziert den kanonischen Inhalt der jeweiligen Berichtsform. Innerhalb von 7.2 gilt: gleiche entscheidungsrelevante Eingaben → gleiche `report_id`.
- **Read-only:** wiederholte Evaluation liefert identische Reports; `verify_replay` bleibt unberührt; keine Writes, keine Events, keine Caches.
- **Isolation:** `ActionTemplate` enthält ausschließlich immutable skalare Felder; die defensive Policy-Normalisierung (Phase-7-Vertrag §15) gilt unverändert — Aufrufer-Mutation nach Registrierung ist wirkungslos.

## 12. Architekturgrenzen

- **Keine Datenbankzugriffe:** die Engine bleibt SQLite-unabhängig; Snapshot-Beschaffung liegt beim Aufrufer (D30); `rsm/policy.py` importiert weder `core`-Schreibpfade noch `storage`.
- **Keine Core-Aufrufe zur Mutation:** kein `apply_transition`, keine schreibenden Core-Fassaden, keine Events, keine persistenten Objekte.
- **Keine automatische Statusänderung:** Proposals beschreiben nur; `approval_status="PENDING"` ist Konstante.
- **Keine Simulation** von Zustandsfolgen (7.3), **keine** Approval-/Autorisierungslogik (7.4), **keine** Ausführung.
- **Keine Agenten-/LLM-Integration.**
- **Phase-7.1-Rückwärtskommetibilität (präzisiert):** `evaluate_policy`-Signatur unverändert; `PolicyRule`-Erweiterung optional mit Default `None`; die **fachliche Bewertungssemantik** ohne `action_template` ist identisch zu 7.1 (leere `proposals`-Tuple). Die **Ergebnisstruktur** ist dagegen eine dokumentierte Vertragsänderung: neues `proposals`-Feld (mit Default `()` für Konstruktions-Kompatibilität), geänderte `limitations`-Literale und dadurch geänderte `report_id` — siehe 3.3. „Ohne Template" bedeutet also: gleiche Bewertungen, kein Vorschlag — nicht „identischer Report".
- **Keine Änderungen an Phase 1–6.**
- **`expected_version` nur aus technischer Sicht** — kein Pfad von `params`/Predicate-Sicht in technische Daten.

## 13. Testmatrix (Phase 7.2 — Kernfälle)

| Bereich | Szenario | Erwartete Invariante |
|---|---|---|
| Registrierung | `action_template.operation = "CREATE_RELATIONSHIP"` (reserviert) | `ValidationError` bei Registrierung |
| Registrierung | `operation` nicht `str` / `item_id` leer oder nicht `str` / `requires_evidence=1` / `requires_reason=None` | `ValidationError` bei Registrierung |
| Registrierung | `action_template` falschen Typs (z. B. `dict`, `str`) | `ValidationError` bei Registrierung |
| Registrierung | `action_template=None` | akzeptiert; Regel ist reine Bewertung |
| Registrierung | `item_id` mit Whitespace-Rand (z. B. `" item "`) | **akzeptiert** — loser Referenzvertrag (`_is_nonempty_str`), keine `strip()`-Normalisierung; Wert bleibt unverändert (4.1) |
| Snapshot-Check | `item_id` mit Whitespace-Rand, nicht exakt im Snapshot vorhanden | `ValidationError` in Stufe 2 — Vergleich ist exakt, keine Normalisierung |
| Registrierung | RETIRED-Policy mit strukturell ungültigem Template | `ValidationError` (vollständige Strukturvalidierung auch für RETIRED, D32) |
| Snapshot-Check | Template-`item_id` existiert nicht im Snapshot | `ValidationError` nach Snapshot-Laden, vor Evaluation |
| Snapshot-Check | Template-`item_id` ist ID einer anderen Task | `ValidationError` (über Snapshot-Nichtexistenz; kein Task-Nachladen) |
| Snapshot-Check | `version` des Ziel-Items fehlt/nicht `int` | `IntegrityViolation` |
| Proposal | eine SATISFIED-Regel mit Template, eindeutiges Outcome | genau ein Proposal; alle Felder korrekt |
| Proposal | `expected_version` | entspricht `version` des Items in der technischen Sicht |
| Proposal | `proposal_basis` je Pfad: `Snapshot` → `CURRENT_SNAPSHOT`; `ContextObject` → `HISTORICAL_CONTEXT`; `HistoricalContextObject` → `HISTORICAL_CONTEXT` | jeweilige Marke; `ContextObject` trotz `snapshot_source="projection"` → `HISTORICAL_CONTEXT` |
| Proposal | `target_status` | exakt aus Mapping (z. B. `CONFIRM_SUGGESTED` → `CONFIRMED`); kein anderer Wert möglich |
| Gruppierung | zwei Regeln gleiches Outcome, identische Aktionsparameter (gleiches `item_id`, gleiche `requires_*`) | **ein** Proposal; `supporting_rules` enthält beide Provenanzen sortiert |
| Gruppierung | zwei Regeln gleiches Outcome, verschiedene `item_id`-Templates | **zwei** eigenständige Proposals |
| Gruppierung | zwei Regeln gleiches Outcome, abweichende `requires_evidence`/`requires_reason` | zwei Proposals |
| Gruppierung | zwei Policies (cross-policy), gleiches Outcome, identische Aktionsparameter | ein Proposal; `supporting_rules` enthält `(policy_id, policy_version)`-Provenienz beider Policies |
| Gruppierung | Regel ohne `action_template` + Regel mit Template, gleiches Outcome | Template-Regel trägt Proposal; template-lose Regel erscheint **nicht** in `supporting_rules`, bleibt `RuleEvaluation`/`matched_outcomes`-Eintrag |
| Ambiguität | zwei SATISFIED-Regeln, verschiedene Outcomes, Templates vorhanden | `AMBIGUOUS_RULE_SET`; **kein** Proposal |
| Ambiguität | `NO_ACTION` + Aktions-Outcome (auch über Policies) | `AMBIGUOUS_RULE_SET`; kein Proposal |
| Ambiguität | eine SATISFIED-Regel mit Aktions-Outcome **ohne** Template + eine mit anderem Outcome **mit** Template | `AMBIGUOUS_RULE_SET`; kein Proposal (Template-losigkeit ändert Outcome-Menge nicht) |
| NO_ACTION | eindeutiges `NO_ACTION`-Outcome, Templates vorhanden | keine Proposals; `matched_outcomes` enthält Outcome |
| Proposal | eindeutiges Aktions-Outcome (`CONFIRM_SUGGESTED`), **alle** SATISFIED-Regeln **ohne** `action_template` | `proposals == ()` — kein künstliches/unvollständiges Proposal; `DecisionReport.limitations == ("keine automatische Konfliktauflösung",)` — das bedingte Literal entfällt (6.1, 6.4) |
| Fingerprint | identische Eingaben zweimal | identische `proposal_id`/`proposal_fingerprint` |
| Fingerprint | Änderung an `preconditions`/`limitations`/`explanation`/`supporting_rules`-Menge (über Policy-/Regel-/Snapshot-Variante) | abweichender Fingerprint **und** abweichende `proposal_id` |
| Fingerprint | `approval_status`-Feld | nicht Teil des Fingerprints (konstant `"PENDING"`) |
| Aggregation | zwei unterstützende Regeln mit identischem `description` | `explanation` enthält Beitrag nur einmal (erste Occurrence, `" | "`-Separator) |
| Aggregation | `preconditions`/`limitations` aus mehreren unterstützenden Regeln | sortiert-dedup-Vereinigung; identische Beiträge → gleiche Menge |
| Report | `proposals`-Sortierung | aufsteigend nach `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)` |
| Report | `proposals` leer (kein Outcome / NO_ACTION / Ambiguität) | `DecisionReport.limitations == ("keine automatische Konfliktauflösung",)` — genau ein Literal (§6.4) |
| Report | `proposals` nicht leer | `DecisionReport.limitations == ("keine automatische Konfliktauflösung", "vorschläge sind nicht freigegeben")` — genau zwei Literale in dieser Reihenfolge (§6.4) |
| Report | `DecisionReport.limitations` vs. `ActionProposal.limitations` | zwei getrennte Verträge: Report-Literale ausschließlich aus 6.4, Proposal-Literale ausschließlich aus 8.3 — keine Vermischung, keine weiteren Report-Literale |
| Report | `report_id`-Sensitivität | geänderte Template-/Proposal-relevante Eingabe → andere `report_id`; `proposals` ist Teil des kanonischen Dokuments |
| Determinismus | gleiche Eingaben, andere `policies`-Reihenfolge | identische Proposals und `report_id` |
| Isolation | Aufrufer „mutiert" Template/Policy nach Übergabe | Proposal-Ergebnis unverändert (Registrierung isoliert) |
| Read-only | wiederholte Evaluation; `verify_replay` danach | identische Reports; Replay konsistent; keine Writes |
| Fehler | `action_template.item_id` unbekannt **und** gleichzeitig ungültige Policy | `ValidationError` — Fehlerreihenfolge: Registrierung (Struktur) vor Snapshot-Check |
| Fehler | Unerwartete Exception in Proposal-Erzeugung (simuliert) | `PolicyEvaluationError`; kein Report |
| Proposal-Basis | `HistoricalContextObject` mit `as_of_sequence == current_watermark` | `proposal_basis="HISTORICAL_CONTEXT"` — Sequenzgleichheit ist kein Freibrief |
| Gruppierung | gleiche Aktion, **unterschiedliche** `description`s der unterstützenden Regeln | ein Proposal; beide Provenanzen in `supporting_rules`; `explanation` = `"desc-A | desc-B"` in kanonischer Reihenfolge |
| Gruppierung | gleiche Aktion, **unterschiedliche** `priority`-Werte | ein Proposal; beide `SupportingRule`-Einträge mit jeweiligem `priority` |
| RETIRED | RETIRED-Policy mit `action_template.item_id` ohne existierendes Item | **kein** `ValidationError` — Stufe-2-Prüfung gilt nur ACTIVE; Evaluationslauf läuft normal |
| Snapshot-Check | ACTIVE-Policy mit unbekanntem `item_id`, aber Regel ist `NOT_SATISFIED`/`NOT_EVALUABLE` (kein Proposal möglich) | `ValidationError` — Stufe-2-Prüfung ist evaluationsweit, nicht outcome-abhängig |
| Preconditions | `conflict_report` ohne Findings vs. mit `CONTRADICTS_EVIDENCE_LINK`-/`CONTRADICTS_RELATIONSHIP`-/`EXTERNAL_RULE`-Findings auf `item_id` | `preconditions == ()` in **allen** Fällen — identisch leer; Findings lösen **keine** zusätzliche Konfliktbewertung in der Preconditions-Erzeugung aus (8.3, 8.3.1) |
| Preconditions | `conflict_report=None` vs. vorhanden (beliebige Findings) | `preconditions == ()` in beiden Fällen; nur `limitations` unterscheidet sich (`"kein conflict_report übergeben"`) |
| Preconditions | Inhalt von `preconditions` insgesamt | **stets leer** — keine `detection_basis`-Literale, keine anderen Beiträge in 7.2 (O-7.2-4 entschieden) |
| Limitations | jedes erzeugte Proposal | `limitations` enthält `"statusübergang nicht geprüft"` — Statusmatrix wird in 7.2 nicht geprüft (5, 8.3) |
| Snapshot-Check | `item_id` im kanonischen Snapshot vorhanden, aber fehlend in der abgeleiteten technischen Sicht | `IntegrityViolation` — interne Ableitungsinkonsistenz, kein `ValidationError` |
| Textversion | `PROPOSAL_TEXT_VERSION` geändert (z. B. 2→3), gleiche Literale | `proposal_text_version`-Feldwert unterscheidet sich → anderer Fingerprint/ID trotz gleicher Literale |
| Aggregation | zwei Regeln mit **gleicher** `description`, unterschiedliche `(policy_id, rule_id)` | ein Proposal; `explanation` enthält den Text einmal (erste Occurrence); `supporting_rules` enthält beide Provenanzen vollständig |
| Sortierung | mehrere Proposals mit unterschiedlichen `item_id`s und `expected_version`s | `proposals` aufsteigend nach `(operation, item_id, target_status, expected_version, requires_evidence, requires_reason)`; Fingerprints unabhängig korrekt |
| Kompatibilität | `DecisionReport`-Konstruktion ohne `proposals`-Argument | gültig (`Default ()`); mit Argument ebenfalls gültig |

## 14. Akzeptanzkriterien

1. **Rückführbarkeit:** jedes `ActionProposal` trägt vollständige `supporting_rules`-Provenienz `(policy_id, policy_version, rule_id, rule_version, outcome, priority)`; `matched_outcomes`/`evaluations` bleiben unverändert vollständig.
2. **Outcome-Autorität:** `target_status`/`operation` stammen ausschließlich aus dem Outcome-Mapping (Abschnitt 5); `ActionTemplate` kann keine konkurrierende Zieldefinition bilden (kein `target_status`-Feld).
3. **Eindeutigkeitsgrenze:** Proposals entstehen nur bei `|outcomes| = 1` und `outcome ≠ "NO_ACTION"`; `AMBIGUOUS_RULE_SET` geht immer vor; `priority` hat keine Auflösungswirkung.
4. **Eine Aktion = ein Proposal:** die Aktionsparameter-Menge ist die Gruppierungsidentität; gleiche Outcome-Bezeichnung allein führt nie zur Zusammenführung unterschiedlicher Aktionen.
5. **Vollständige Provenienz:** alle unterstützenden Regeln (auch cross-policy) in `supporting_rules`, sortiert und dedupliziert; nichts verworfen.
6. **Identität:** `proposal_id`/`proposal_fingerprint` aus derselben vollständigen Inhaltsidentität; `approval_status` ausgenommen; deterministisch reproduzierbar.
7. **`proposal_basis`:** nur direkter `Snapshot`-Pfad → `CURRENT_SNAPSHOT`; Kontext-Pfade → `HISTORICAL_CONTEXT`; `snapshot_sequence`-Gleichheit genügt nicht.
8. **Zwei-Phasen-Validierung:** Template-Struktur bei Registrierung, Item-Existenz nach Snapshot-Laden vor Evaluation — keine vorgetäuschte Existenzprüfung.
9. **`expected_version` nur aus technischer Sicht** — kein `params`-Pfad.
10. **Read-only:** keine DB-Zugriffe, keine Core-Mutationen, keine Events, keine Persistenz; `evaluate_policy`-Signatur unverändert.
11. **Determinismus:** gleiche Eingaben → gleiche Proposals, gleiche IDs, gleicher `report_id`; `proposals`-Sortierung und Feld-Aggregation reihenfolgeunabhängig.
12. **Fehlerdisziplin:** kein stiller Fallback, keine Teilreports; `ValidationError`/`IntegrityViolation`/`PolicyEvaluationError` nach der Fehlergrenze.
13. **Rückwärtskompatibilität 7.1 (präzisiert):** `evaluate_policy`-Signatur unverändert; `PolicyRule`-Erweiterung optional mit Default `None`; die fachliche Bewertungssemantik ohne `action_template` ist identisch zu 7.1 — die Ergebnisstruktur ist eine dokumentierte Vertragsänderung (neues `proposals`-Feld mit Default `()`, geänderte `limitations`, geänderte `report_id`); alle 89 Phase-7.1-Tests bleiben grün.
14. **Keine Phase-1–6-Änderungen.**
15. **Keine vorgezogene 7.3–7.5-Arbeit:** keine Simulation, kein Approval, keine weiteren Operationen.
16. **`preconditions`/`limitations`/`explanation`-Semantik:** `preconditions` beschreibt **erforderliche Bedingungen, nicht deren aktuellen Erfüllungszustand** — in 7.2 ist die Liste **stets leer** (`()`), enthält keine `detection_basis`-Literale und wird nicht als Sicherheits- oder Ausführungsprüfung interpretiert; spätere Prüfbedingungen werden durch 7.3/7.4 mit eigenem Vertrag festgelegt (O-7.2-4 entschieden, 8.3.1); `limitations` dokumentiert **ausschließlich relevante, nicht durchgeführte Prüfungen beziehungsweise Einschränkungen der Evaluation** — einschließlich des obligatorischen `"statusübergang nicht geprüft"`-Eintrags, da 7.2 die Statusmatrix nicht prüft; `explanation` ist die **aggregierte deklarative Beschreibung der unterstützenden Regeln**, keine geprüfte Aktionsbegründung.
17. **Textversion-Provenienz:** `proposal_text_version` ist am Proposal gespeichert, im Fingerprint-/ID-Inhalt enthalten und in `report_id` einbezogen — Generatorversion ist identitätsbestimmend.
18. **Outcome ohne Template:** ein eindeutiges Nicht-`NO_ACTION`-Aktions-Outcome erzeugt **nur dann** Proposals, wenn mindestens eine `SATISFIED`-Regel der `ACTIVE`-Policies ein `action_template` besitzt; ohne Template trägt das Outcome weiterhin `matched_outcomes`/Outcome-Auflösung, aber `proposals` bleibt leer und `limitations` enthält nur das Basis-Literal (6.1, 6.4).

## 15. Offene Entscheidungen

### VR-Bewertung (Phase-7-Vertrag §19)

| Punkt | Termin | 7.2-Betroffenheit | Bewertung |
|---|---|---|---|
| **VR-1** (B-01): Quelle von `ActionProposal.explanation` undefiniert — `PolicyRule` hat `description`, `ActionTemplate` kein `explanation`-Feld; §10.6.7 referenziert nicht-existierendes Feld | **vor 7.2** | **verbindlich** | **Geschlossen durch Mastervertrag Rev 1.18 (D33):** Beitragsquelle = `PolicyRule.description`; deklarativ, keine verifizierte Aktionsbegründung, keine LLM-Generierung — identisch mit O-7.2-1 (§6.3) |
| **VR-2** (B-06): Fehlerart bei `proposal.item_id`-Nichtexistenz im Validierungs-Snapshot (`ItemNotFound` vs. `ValidationError`) | vor 7.4 | nicht betroffen — `validate_approved_proposal` existiert in 7.2 nicht | bleibt offen für 7.4 |
| **VR-3** (B-07): kanonische Serialisierungsform für `approval_id` (Struktur, Domain-Präfix) | vor 7.4 | nicht betroffen — `approval_id`-Berechnung ist 7.4 | bleibt offen für 7.4; Hinweis: die 7.2-Fingerprint-/ID-Serialisierung (Abschnitt 9) liefert das Muster, das VR-3 aufgreifen kann |
| **VR-4** (B-15): Prüftiefe des `approved_at`-ISO-8601-Formats | vor 7.4 | nicht betroffen | bleibt offen für 7.4 |
| **VR-5** (O-7.2-4, delegiert): fachliche Erforderlichkeit der `preconditions`-Literale | vor 7.2-Freigabe | **verbindlich** | **Geschlossen (1.6, Master D38):** entschieden — Phase 7.2 erzeugt keine `detection_basis`-Preconditions; `preconditions = ()`; Conflict-Findings sind Detektionssignale, keine universellen Verbote; Prüfbedingungen an 7.3/7.4 delegiert (§8.3, 8.3.1) |

### Offene Entscheidungen dieses Entwurfs

**Entschieden in Revision 1.1, durch Mastervertrag Rev 1.18 bestätigt (D33–D36):**

- **O-7.2-1 (entspricht VR-1, bestätigt durch Master D33):** `explanation`-Beiträge = `PolicyRule.description` der unterstützenden Regeln — als **deklarativer Regelbeitrag** definiert; `explanation` ist die aggregierte Beschreibung der Regeln, **keine** engine-geprüfte Begründung der Aktionskorrektheit (6.3). *Nicht gewählt:* `ActionTemplate`-Feld oder freie Generierung. Master §10.6.7 trägt die identische Festlegung.
- **O-7.2-2 (bestätigt durch Master D34/D37, aktualisiert 1.6):** `preconditions`/`limitations` = engine-abgeleitete, versionsgebundene Literale (`PROPOSAL_TEXT_VERSION = 2`, als `proposal_text_version`-Feld am Proposal + im Fingerprint, 8.3/9). **Semantik festgelegt:** `preconditions` = erforderliche Bedingungen (in 7.2 **stets leer** — O-7.2-4 entschieden), `limitations` = ausschließlich relevante, nicht durchgeführte Prüfungen/Einschränkungen der Evaluation (evaluationsabhängig), `explanation` = aggregierte Regelbeschreibung. `proposal_text_version` ist seit Rev 1.18 verbindlicher Bestandteil der Master-`ActionProposal`-Feldliste und des kanonischen Inhalts. Die Auswahl der `preconditions`-Inhalte ist seit 1.6 entschieden: leer (8.3, 8.3.1).
- **O-7.2-3 (bestätigt durch Master D36):** Stufe-2-Existenzprüfung **nur für `ACTIVE`-Policies** — verbindlich formuliert in 4.2 und Master §10.1/§13.2 Schritt 5: ungültiges Ziel-Item in `RETIRED`-Policy blockiert nicht; Trennung Konfigurationsintegrität (alle, strukturell) vs. Evaluationsvoraussetzung (nur ACTIVE, Existenz).

**Entschieden (1.6 — O-7.2-4/VR-5 geschlossen, Master D38):**

- **O-7.2-4:** **Inhaltliche Auswahl der `preconditions`-Literale — entschieden (Option C+D).** Phase 7.2 erzeugt **keine** `detection_basis`-Preconditions; `ActionProposal.preconditions` ist **stets das leere Tupel `()`**. Begründung: Conflict-Findings sind Detektionssignale (deklarierte Relationen, teils nur `POTENTIAL_INCOMPATIBILITY`), keine universellen Verbote von Statusübergängen; ihre fachliche Relevanz ist outcome-/policy-spezifisch und über `conflict_finding_exists`-Prädikate in der Policy-Evaluation abgebildet (8.3.1). Die fachliche Prüfung von Konfliktbedingungen ist an Phase 7.3 (Simulation, `SIMULATION_CHECKS_VERSION` als vorgesehene Achse) bzw. Phase 7.4 (Approval/Execution, eigener Prüfvertrag) **delegiert**; die verworfenen Literale werden nicht automatisch übernommen und eine spätere Prüfung wird nicht als durch 7.2 erfolgt dargestellt. Die leere Liste bedeutet weder „keine fachlichen Bedingungen" noch „sicher/geprüft/ausführbar" (§8.3).

**Durch Mastervertrag Rev 1.18 erledigt (keine offenen Freigabevoraussetzungen mehr):**

- **`proposal_text_version`-Felderweiterung — erfüllt:** Das Feld ist seit Rev 1.18 Bestandteil der verbindlichen Master-`ActionProposal`-Feldliste (§10.1), des kanonischen Inhalts (§10.4), der Approval-Bindung (§12.2) und der `PROPOSAL_TEXT_VERSION`-Reproduzierbarkeitsachse (§14.3) — Entscheidungen D34/D37. Die frühere Freigabevoraussetzung „Mastervertrags-Update" ist damit **erfüllt**; dieses Dokument referenziert jetzt Rev 1.20 (D33–D38).
- **`DecisionReport.proposals` — in Master verankert:** `proposals: tuple[ActionProposal, ...] = ()` ist seit Rev 1.18 Master-`DecisionReport`-Feld (§9) mit Sortiervertrag und `report_id`-Einbeziehung (§9.3). Die Default-Wahl `()` gewährt **Konstruktions**-Kompatibilität externer `DecisionReport`-Instanziierungen; Serialisierungs-/Schema-/Deserialisierungs-Kompatibilität ist weiterhin ausdrücklich **nicht** beansprucht (3.3). Die Engine setzt den Wert immer explizit.
- **Fehlergrenzen-Präzisierung — entschieden (Master D35):** Rev 1.18 hat die in §4.2/§10.1 dokumentierte Differenzierung verbindlich übernommen — Snapshot-Nichtexistenz → `ValidationError`, fehlende technische Sicht bzw. ungültiges `version` → `IntegrityViolation` (begründet als interne Ableitungsinkonsistenz, keine Caller-Eingabe). Kein offener Bestätigungspunkt mehr.

**Verbleibend zur Bestätigung:**

- **Übernommen, nicht neu entschieden:** O1 (Prädikatenkatalog-Erweiterbarkeit), O6 (`AnalysisResult`-Provenienz — kein 7.2-Bedarf), O7 (Task-weite Freshness — 7.4/7.5-Thema). **Im Master weiterhin offen, aber nicht 7.2-blockierend:** O2 (hypothetische Analyse-Rekalculation — 7.3-Thema) und O4 (Approval-Identität — 7.4-Thema). **Entschieden:** O5 (gemeinsamer Report mit Provenienz — Master D16).

### Ausdrücklich keine offenen Punkte

- `operation`-Vokabular: geschlossen auf `TRANSITION_ITEM` (D8).
- Outcome-Mapping: vollständig durch Tabelle in Abschnitt 5.
- `proposal_id`/`proposal_fingerprint`: vollständig in Abschnitt 9.
- `proposal_basis`-Zuordnung: vollständig in Abschnitt 8.2.
- Gruppierungsschlüssel und -semantik: vollständig in Abschnitt 7.
- `evaluate_policy`-Signatur: **unverändert** — kein neuer Parameter nötig; `action_template` reist innerhalb von `PolicyRule`.

## 16. Untersuchungsnachweis und Änderungsnachweis

**Verifiziert gegen Quellcode (`rsm/`):**
- `rsm/models.py`: `PolicyCondition`/`PolicyRule`/`Policy`/`AnalysisBinding`/`PolicyAnalysisInput` (Phase-7.1-Felder, kein `action_template`); `DecisionReport` ohne `proposals`-Feld; `ContextItem`/`Snapshot`-Strukturen.
- `rsm/policy.py`: `evaluate_policy`-Signatur (unverändert), `_register_policies`/`_normalize_rule`-Registrierungspipeline, `_build_technical_view` (in 7.1 aufgebaut, ungenutzt — direkter 7.2-Anknüpfungspunkt für `expected_version`), `_LIMITATIONS_71`-Literale, `request_hash`-Nutzung für `report_id`, kanonischer `_canon`-Pfad.
- `rsm/canonical.py`: `canonical_json`/`request_hash` — der für Fingerprint/ID zu nutzende Mechanismus.
- `rsm/policy.py::_is_id_str`/`_is_nonempty_str`: strikte ID-Regel (`type is str`, nicht leer, `x == x.strip()`) nur für `policy_id`/`rule_id`; **lockere** Regel (`type is str`, nach `strip()` nicht leer) für ID-Parameter inkl. `ActionTemplate.item_id` — Grundlage der §4.1-Korrektur in Revision 1.3.
- `rsm/core.py::_new_id`: Item-/Task-/Evidence-/Relationship-IDs werden als UUID generiert — Implementierungsbeobachtung, **kein** ID-Formatvertrag des Snapshots (Caller-konstruierte Snapshots sind nicht gegen Alternativformate geschützt).
- `rsm/core.py`: Item-Dicts tragen `version` (`UPDATE ... version = version+1`-Vertrag); `ContextItem.data` enthält die revidierten Item-Projektionen inkl. `version` → `expected_version` auf allen drei Eingabepfaden verfügbar.
- `docs/rsm-phase-7-draft.md` Rev 1.20: §4.1 (`PolicyRule` ohne `action_template` in 7.1), §6.2/6.3 (technische Sicht, Pfad-Provenienz), §9 (`DecisionReport` inkl. `proposals`-Feld, `report_id`-Dokument, `limitations`-Regel 7.1/7.2), §10 (`ActionProposal` inkl. `proposal_text_version`, `PROPOSAL_TEXT_VERSION`-Bindung, Fingerprint, `explanation`-Quelle = `description`, `preconditions` als beschreibendes Feld), §12.2 (Approval-Bindung auf §10.4-Katalog), §13 (Fehler-Mapping inkl. technischer-Sicht-`IntegrityViolation`, ACTIVE-only-Existenzprüfung), §14.3 (drei Reproduzierbarkeitsachsen), §16.2 (Teilphasentabelle), §17 (Testmatrix-Vorstufe), §19 (VR-1 geschlossen/D33, VR-2 bis VR-4, **VR-5 geschlossen/D38** = O-7.2-4 entschieden: keine `detection_basis`-Preconditions, `preconditions = ()`, Delegation an 7.3/7.4, D33–D38), §21.20/§21.21 (Änderungsnachweise).
- `docs/rsm-phase-7.1-draft.md`: 7.1-Umfang und -Abgrenzung; Hinweis: dieses Dokument ist der frühere Designentwurf (Rev 1.0, Phase-7-Vertrag Rev 1.6-Basis) — maßgeblich für die 7.1-Implementierung war der Master-Vertrag Rev 1.17; der 7.2-Entwurf bezieht sich auf den aktuellen Code- und Spec-Stand.

**Implementierungs-Anknüpfungspunkte (keine Codeänderung in diesem Auftrag):** `PolicyRule.action_template` (models.py), `_normalize_rule` (Template-Normalisierung), `_build_technical_view`-Nutzung für `expected_version`, Proposal-Pipeline nach Outcome-Auflösung in `evaluate_policy`, `DecisionReport.proposals`-Feld, `limitations`-Literale, `proposal_fingerprint`/`proposal_id` via `rsm.canonical`.

**Änderungsnachweis:**

| Revision | Änderung |
|---|---|
| 1.0 | Erster Entwurf: vollständige 7.2-Spezifikation auf Basis des Phase-7-Vertrags Rev 1.17 — Datenmodelle (`ActionTemplate`/`SupportingRule`/`ActionProposal` wortgleich, `PolicyRule.action_template`, `DecisionReport.proposals`), Zwei-Phasen-Template-Validierung, Outcome→Action-Mapping, Proposal-Erzeugung mit Eindeutigkeitsregel, Gruppierung/Deduplizierung inkl. cross-policy `supporting_rules`, Feld-Aggregation, `proposal_basis`-Zuordnung, `proposal_fingerprint`/`proposal_id`-Vertrag inkl. Serialisierungsstruktur, Fehler-Mapping, `limitations`-Neudefinition, Testmatrix, Abnahmekriterien, VR-Bewertung (VR-1 entschieden als O-7.2-1, VR-2/3/4 bleiben 7.4-Voraussetzungen), offene Punkte O-7.2-1 bis O-7.2-3 |
| 1.1 | **Reviewer-Korrekturrunde (PASS WITH REQUIRED CORRECTIONS → umgesetzt):** (1) BLOCKER — Kompatibilitätsaussage „bit-identisch" korrigiert: 3.3/12/14 dokumentieren die Report-Vertragsänderung ausdrücklich (`proposals`-Default `()` für Konstruktions-Kompatibilität, `limitations`-/`report_id`-Änderung als bewusst deklariert); (2) MAJOR — `preconditions`-Semantik festgelegt: erforderliche Bedingungen, nicht Erfüllungszustand; Generierung zustandsunabhängig (immer drei detection_basis-Literale); `limitations` = Nicht-Geprüftes; `explanation` = aggregierte Regelbeschreibung ohne Qualitätsbehauptung; (3) MAJOR — `proposal_text_version` als explizites Provenienzfeld am `ActionProposal`, im Fingerprint-/ID-Inhalt und in `report_id` (kein Implementierungsdetail mehr); (4) O-7.2-1 — `description` als deklarativer Regelbeitrag semantisch abgegrenzt; (5) O-7.2-3 — ACTIVE-only-Existenzprüfung als verbindlicher Vertrag formuliert (RETIRED blockiert nicht); (6) Testmatrix +10 Fälle (description/priority-Aggregation, RETIRED-Blockade, Snapshot-Check ohne Proposal, Preconditions-Zustandsunabhängigkeit, Textversion-Fingerprint, Deduplizierung, Sortierung, Kompatibilitätskonstruktion); Akzeptanzkriterien +2 (16/17); §15 auf entschiedene/restant-Offene-Punkte umstrukturiert. **Zweite Korrekturrunde (sieben Befunde, Revision bleibt 1.1):** (1) `preconditions`-Literale als beschreibende Prüfkandidaten umetikettiert — universelle Erforderlichkeit der drei `detection_basis`-Klassen ist nicht mastergedeckt → neue offene Entscheidung O-7.2-4; (2) Statusübergang-Prüfung Zustand „in 7.2 nicht geprüft" korrigiert (§5 Regel 3, Zuständigkeit 7.3-Simulation), `limitations` erhält immer-Literal `"statusübergang nicht geprüft"`; (3) unbelegte Finding-Provenienz-Behauptung gestrichen — Proposal-Felder referenzieren keine Findings; (4) Reproduzierbarkeit in drei Achsen gegliedert (Evaluation/`POLICY_PREDICATES_VERSION`, Proposal-Generierung/`PROPOSAL_TEXT_VERSION`, Gesamtreport); (5) Fehlergrenze technische Sicht synchronisiert (§4.2/§10.1: Snapshot-Nichtexistenz → `ValidationError`, technische-Sicht-Inkonsistenz → `IntegrityViolation`); (6) Kompatibilitätsaussage auf Konstruktions-Kompatibilität begrenzt — Serialisierungs-/Schema-Kompatibilität ausdrücklich nicht beansprucht; (7) Revisionsmetadaten auf 1.1 synchronisiert; Testmatrix +3 Fälle, Akzeptanzkriterium 16 präzisiert, §15 um O-7.2-4 und Bestätigungspunkte ergänzt |
| 1.2 | **Dritte Korrekturrunde (fünf Befunde A–E):** (A) §8.3 — technische Generierungsmechanik vs. fachliche Gültigkeit der `preconditions`-Literale explizit getrennt; O-7.2-4 als fachlich offene Erforderlichkeit bestätigt, Literale bleiben Prüfkandidaten; (B) §9.5/§11 — Reproduzierbarkeit auf vollständige kanonische Eingabeinhalte umgestellt (nicht nur `(policy_id, policy_version)`-Referenzen); Versionsgarantie §4.2/§14.3 als Caller-Vertragsregel ohne Engine-Registry dokumentiert; `description`/`priority`/Template-Inhalte/`PROPOSAL_TEXT_VERSION` als explizite Achsen; (C) §13 — Testfälle auf exakte `DecisionReport.limitations`-Literale aus 6.4 korrigiert, Vertragstrennung Report vs. Proposal-Limitations als eigener Fall; (D) §3.1/§15 — `proposal_text_version` als öffentliches additives Datenmodellfeld gekennzeichnet, Mastervertrags-Update (Rev 1.17 enthält es nicht) als verbindliche Freigabevoraussetzung dokumentiert; (E) §10.3 — Pipeline als 9 Schritte mit [7.1]/[7.2]-Herkunftsmarkierung neu formuliert, konsistent zu §4/§6/§10.1 und Master §13.2 |
| 1.3 | **Vierte Korrekturrunde (Audit-Befund §4.1):** ungenaue Whitespace-Behauptung zu `ActionTemplate.item_id` korrigiert — der tatsächliche ID-Vertrag ist die **lockere** Regel `_is_nonempty_str` (`type is str`, nach `strip()` nicht leer; `policy.py`), die strikte `x == x.strip()`-Regel `_is_id_str` gilt nur für `policy_id`/`rule_id`; der Wert wird unverändert gegen den Snapshot geprüft (keine Normalisierung, kein `strip()`); die Behauptung „gepolsterter Wert kann im Snapshot nie existieren" entfernt — Core-UUID-Generierung (`_new_id`) ist eine Implementierungsbeobachtung, kein Formatvertrag des Snapshots; Testmatrix +2 Fälle (Whitespace-`item_id` bei Registrierung akzeptiert, Stufe-2-Vergleich exakt). O-7.2-4, `proposal_text_version`-Freigabevoraussetzung und alle übrigen Revision-1.2-Verträge unverändert |
| 1.4 | **Fünfte Korrekturrunde (Audit-Befunde Semantik/Release-Gates):** (1) Akzeptanzkriterium 16 präzisiert — `limitations` dokumentiert **ausschließlich relevante, nicht durchgeführte Prüfungen/Einschränkungen der Evaluation** (nicht „Geprüft/Nicht-Geprüft" im weiteren Sinn); kanonische Formulierung auf §6.3, §8.3 und O-7.2-2 synchronisiert; `"statusübergang nicht geprüft"` bleibt obligatorisch; (2) O-7.2-4 um verbindlichen Freigabevorbehalt ergänzt — technische Mechanik implementierbar, Literale bleiben Prüfkandidaten, gemeinsame Vertragsfreigabe erst nach fachlicher Entscheidung, keine Ableitung automatischer Prüfung/Ausführungssperre aus den Literalen; (3) Release-Gates O-7.2-4 und `proposal_text_version`-Mastervertragsabhängigkeit unverändert bestätigt |
| 1.5 | **Audit-Korrekturrunde gegen Master Rev 1.18 (Befunde B-1/B-2/B-3):** (B-1) Re-Baseline auf Mastervertrag Rev 1.18 — Dokumentkopf, §3.1 (`proposal_text_version` ist jetzt Master-Feldlisten-Bestandteil, kein additives Feld mehr), §15 (VR-1 als durch D33 geschlossen markiert, VR-5/O-7.2-4 neu als delegiertes Release-Gate geführt, Master-Erledigungen D33–D36 statt offener Freigabevoraussetzungen), §16 Untersuchungsnachweis; (B-2) §6.1 präzisiert — eindeutiges Aktions-Outcome ohne `action_template` erzeugt `proposals = ()` und nur das Basis-`limitations`-Literal; Testfall + Akzeptanzkriterium 18; (B-3) §3.2 `priority`-Default `= None` entfernt — exakt die Master-Feldliste §4.1 (`priority: int | None` ohne Default). O-7.2-4/VR-5 bleibt ausdrücklich offen; keine weiteren Entscheidungen geschlossen |
| 1.6 | **Entscheidung O-7.2-4/VR-5 umgesetzt (Option C+D, Master Rev 1.19/D38):** §8.3 — die drei `detection_basis`-`preconditions`-Literale (`CONTRADICTS_EVIDENCE_LINK`/`CONTRADICTS_RELATIONSHIP`/`EXTERNAL_RULE`) verworfen; `ActionProposal.preconditions` ist in 7.2 **stets das leere Tupel `()`** — Conflict-Findings sind Detektionssignale (deklarierte Relationen, teils nur `POTENTIAL_INCOMPATIBILITY`), keine universellen Verbote; fachliche Relevanz outcome-/policy-spezifisch via `conflict_finding_exists`-Prädikate; neue Sektion §8.3.1 dokumentiert die Abgrenzung (fehlende Policy-Auswertung != keine Konflikte; keine zusätzliche Conflict-Detection/-bewertung in 7.2); Delegation an 7.3 (`SIMULATION_CHECKS_VERSION`) bzw. 7.4 (eigener Prüfvertrag) mit eigenen Verträgen/Versionen — verworfene Literale werden nicht übernommen, spätere Prüfung wird nicht als durch 7.2 erfolgt dargestellt; `PROPOSAL_TEXT_VERSION` 1 → **2** (Versionsregel: geänderte Generierungsregeln erfordern Versionssprung — Fingerprint-/ID-Domains unverändert); §13 — drei Literal-erwartende Testfälle ersetzt durch leere-`preconditions`-Fälle (mit/ohne Findings, `conflict_report=None`, Gesamtheitsfall); §14 Kriterium 16 angepasst (stets leer, keine Sicherheits-/Ausführungsprüfung); §15 — VR-5 geschlossen, O-7.2-4 als entschieden markiert, O-7.2-2 aktualisiert; §16 — Re-Baseline auf Master Rev 1.19 (D33–D38, §21.20) |
| 1.7 | **Redaktionelle Korrekturrunde nach unabhängigem Vertragsaudit (Befunde M-1/M-2/M-3):** (M-1) §1 — aktive Master-Referenz von Rev 1.18 auf Rev 1.20 korrigiert (historische Rev-1.18-Nennungen in §15/§16 unverändert); (M-2) im Mastervertrag Rev 1.20 umgesetzt — §10.2 `preconditions`-Beispiel-Literal durch neutrale Erläuterung ersetzt (keine `detection_basis`-Semantik mehr als Beispiel); §15/§16 — aktive Master-Referenzen auf Rev 1.20 synchronisiert; (M-3) §15 — Statusformulierung für O2/O4/O5 präzisiert: O2/O4 bleiben im Master offen und sind nicht 7.2-blockierend, O5 entschieden (D16). Keine Vertrags-, Entscheidungs- oder Versionsänderung; `PROPOSAL_TEXT_VERSION`, Fingerprint-/ID-/Approval-Verträge unverändert. M-4 (Spec/Code-`priority`-Default-Divergenz) ausdrücklich nicht bearbeitet |
