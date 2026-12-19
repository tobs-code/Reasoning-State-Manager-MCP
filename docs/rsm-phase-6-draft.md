# RSM Phase 6 – Conflict Detection

## 1. Ziel und Abgrenzung

Phase 6 definiert read-only Konfliktanalysen auf einem konsistenten RSM-Zustand. Sie erkennen strukturelle Unvereinbarkeiten und explizite Konflikthinweise zwischen Items, ihren Relationships und ihren Evidence-Referenzen und geben sie als nachvollziehbaren, deterministischen Bericht aus.

**Status:** Designentwurf, nicht freigegeben; zur erneuten unabhängigen Review. Revision 8.2 finalisiert (Abschnitte 1–14 vollständig, keine offenen Designentscheidungen, keine dokumentierten Widersprüche).

**BELEGT:** Phase 2 speichert Relationships (inkl. `CONTRADICTS`) und Evidence-Verknüpfungen (`item_evidence` mit `relation` ∈ `SUPPORTS`/`CONTRADICTS`/`CONTEXT`) unveränderlich nachvollziehbar. Phase 3 liefert `ContextObject` mit `snapshot.items`, `snapshot.evidence`, `snapshot.item_evidence`, `snapshot.relationships` in einem Read-Snapshot. Phase 4 liefert `HistoricalContextObject` mit demselben Snapshot-Aufbau für einen Eventpräfix. Phase 5 zeigt das Muster „interne SQLite-unabhängige Analysefunktion + aktuelle/historische Fassaden + strukturelle Integritätsvalidierung".

**ABLEITUNG:** Konflikterkennung ist keine Zustandsänderung und keine Wahrheitseinschätzung. Sie beschreibt, dass und warum ein Hinweis vorliegt — nicht, welcher Sachverhalt fachlich gewinnt.

### 1.1 Explizit nicht Bestandteil

- LLM- oder semantische Widerspruchserkennung;
- automatische Konfliktauflösung oder Bevorzugung von Items;
- Statusänderungen, Kaskaden, persistente Conflict-Entities oder Events;
- Caches oder vorab berechnete Ergebnisse;
- eine eigene Regelsprache oder ein Regelinterpreter;
- Plugin-Systeme, Agenten- oder LLM-Integration;
- Änderungen an Phase 1–5-Verträgen;
- Evidence-Bewertung, -Gewichtung oder Glaubwürdigkeitsurteile;
- implizite Interpretation von `item.content` oder `metadata` durch den Core.

## 2. Begriffe und Konfliktkategorien

### 2.1 Kategorien als Ergebnisvokabular, nicht als Erkennungsmechanismus

Die vier vorgeschlagenen Kategorien überlappen an einer kritischen Stelle: „strukturelle Inkonsistenz" kann der Core nicht selbst erkennen, weil der Core bewusst keine domänenspezifischen Regeln enthält. Datenintegrität auf technischer Ebene (fehlende Endpunkte, falsche Task-Zugehörigkeit, Lifecycle-Widersprüche) ist **kein** Konfliktergebnis, sondern `IntegrityViolation` — das ist bereits Phase-5-Semantik. Eine „strukturelle Inkonsistenz" im fachlichen Sinn (z. B. zwei Items zum selben Sachverhalt mit abweichenden Werten) ist zwangsläufig eine **Regelbewertung**.

**Verbindlich:** Die vier Kategorien bleiben als `conflict_kind`-Vokabular des **Ergebnisses** erhalten, werden aber nicht als Erkennungsmechanismen geführt. Erkannt wird auf genau zwei Wegen:

1. **Explizite Marker:** `ACTIVE`-`CONTRADICTS`-Relationships und `CONTRADICTS`-Evidence-Verknüpfungen (Abschnitt 6.2). Beide Marker haben in Phase 2/3 bereits definierte Semantik: Sie dokumentieren einen Aufrufervermerk, keine festgestellte Unvereinbarkeit. **Ihre Bezugsstrukturen sind unterschiedlich und werden nicht gleichgesetzt** (Abschnitt 6.2).
2. **Externe Regeln:** vom Aufrufer bereitgestellte, deterministische Auswertungen, die einen `conflict_kind` aus dem für Regeln zulässigen Vokabular zuweisen.

So bleibt die Aussagequalität eines Hinweises (`conflict_kind`) sauber von seiner Herkunft (`detection_basis`) getrennt, ohne dass der Core Fachlogik errät.

### 2.2 Vokabular und Zuständigkeit

`conflict_kind` (Ergebnisfeld, core-validiert):

| Wert | Wer darf ihn erzeugen | Bedeutung |
|---|---|---|
| `EXPLICIT_CONTRADICTION_MARKER` | **nur Core-Marker** | Ein `CONTRADICTS`-Marker existiert: eine `ACTIVE`-Relationship oder eine vorhandene `CONTRADICTS`-Evidence-Verknüpfung (`item_evidence` besitzt keinen eigenen Lifecycle). Kein Beweis für tatsächlichen Widerspruch. |
| `STRUCTURAL_INCONSISTENCY` | nur externe Regeln | Eine externe Regel stellt eine **fachliche** Strukturverletzung fest (z. B. zwei Items zum selben Sachverhalt mit abweichenden Werten). **Technische** RSM-Datenintegritätsfehler (fehlende Endpunkte, Lifecycle-Widersprüche, korruptete Verknüpfungen) sind `IntegrityViolation` und werden **niemals** als `ConflictFinding` ausgegeben. |
| `RULE_BASED_INCOMPATIBILITY` | nur externe Regeln | Eine Regel meldet eine Unvereinbarkeit nach einer explizit formulierten fachlichen Regel. |
| `POTENTIAL_INCOMPATIBILITY` | nur externe Regeln | Eine Regel meldet einen Hinweis ohne sichere Feststellbarkeit. |

`detection_basis` (immer core-bestimmt, nie von der Regel frei wählbar):

| Wert | Bedeutung |
|---|---|
| `CONTRADICTS_RELATIONSHIP` | Aktive `CONTRADICTS`-Relationship zwischen zwei Items. |
| `CONTRADICTS_EVIDENCE_LINK` | Vorhandene `CONTRADICTS`-Evidence-Verknüpfung zwischen einer Evidence-Referenz und einem Item. |
| `EXTERNAL_RULE` | Von einer externen Regel erzeugt; `rule_id`/`rule_version` pflichtmäßig. |

**Verbindlich:** `EXPLICIT_CONTRADICTION_MARKER` ist den Core-Markern vorbehalten. Eine Regel, die diesen Wert emittiert, verletzt den Regelvertrag → `ValidationError` (Abschnitt 7). So kann keine externe Regel die Herkunft eines Markers vortäuschen; `detection_basis` und `conflict_kind` bleiben unabhängig prüfbar.

**Zulässige Kombinationen von `conflict_kind` und `detection_basis` (Ergebnisinvariante, vom Core sichergestellt):**

| `conflict_kind` | Zulässige `detection_basis` |
|---|---|
| `EXPLICIT_CONTRADICTION_MARKER` | `CONTRADICTS_RELATIONSHIP` oder `CONTRADICTS_EVIDENCE_LINK` |
| `STRUCTURAL_INCONSISTENCY` | `EXTERNAL_RULE` |
| `RULE_BASED_INCOMPATIBILITY` | `EXTERNAL_RULE` |
| `POTENTIAL_INCOMPATIBILITY` | `EXTERNAL_RULE` |

Zusätzliche Invarianten:

- Marker-Findings haben `rule_id=None` und `rule_version=None`.
- Regel-Findings haben gültige `rule_id` und `rule_version`.
- Eine Marker-Kategorie (`EXPLICIT_CONTRADICTION_MARKER`) mit `detection_basis=EXTERNAL_RULE` ist unzulässig.
- Eine Regel-Kategorie (`STRUCTURAL_INCONSISTENCY`, `RULE_BASED_INCOMPATIBILITY`, `POTENTIAL_INCOMPATIBILITY`) mit einer Marker-Basis (`CONTRADICTS_RELATIONSHIP`, `CONTRADICTS_EVIDENCE_LINK`) ist unzulässig.

Diese Invarianten werden nicht von der Regel bzw. den Marker-Rohdaten übernommen, sondern bei der Finding-Erzeugung im Core durchgesetzt (Marker setzen die Felder fest; Regel-Findings erhalten `detection_basis=EXTERNAL_RULE` vom Core).

**ABLEITUNG:** `RELATES_TO`, `DEPENDS_ON`, `REQUIRES` und Evidence-Relationen `SUPPORTS`/`CONTEXT` erzeugen niemals Konflikthinweise. Sie können aber sehr wohl in der Eingabe externer Regeln stehen — die fachliche Bewertung liegt dann bei der Regel, nicht im Core.

## 3. Architektur und Verantwortlichkeiten

```text
┌─────────────────────────────────────────────────────────┐
│ Öffentliche Fassaden (core.py)                           │
│  analyze_conflicts(task_id, rules)                       │
│  analyze_historical_conflicts(context, rules)            │
│  → Snapshot laden (1 Read-Tx) bzw. Context übernehmen      │
│  → Integritätsvalidierung (Items, Evidence, Links, Rels) │
│  → _run_conflict_analysis (rein, SQLite-unabhängig)       │
└─────────────────────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────┐
│ Analysekern (conflicts.py, intern)                       │
│  1. Marker-Extraktion (CONTRADICTS rels / evidence links) │
│  2. Regel-Orchestrierung (sortiert, isolierte Eingaben)   │
│  3. Finding-Validierung (Vertrag + Referenzen)            │
│  4. Evidenz-Aggregation & Sortierung & Deduplizierung     │
└─────────────────────────────────────────────────────────┘
```

- Der **Analysekern** ist eine interne, SQLite-unabhängige Funktion — analog `rsm/traversal.py` in Phase 5. Er ist keine öffentliche API.
- **Graphfunktion und Adapter bleiben intern**; die Regeln erhalten eine isolierte Analyse-Eingabe auf Basis einer kanonischen Momentaufnahme. Mutationen ihrer privaten Kopie beeinflussen weder die kanonische Grundlage noch andere Regeln (Abschnitt 4.1).
- Der Core übernimmt: Snapshot-Bildung, Integritätsvalidierung, Marker-Extraktion, Regel-Orchestrierung, Finding-Validierung, Evidenz-Aggregation, Sortierung, Deduplizierung, Provenienz.
- Die **Regel** übernimmt: fachliche Konfliktbewertung innerhalb der vom Core gelieferten Daten. Sie enthält keine I/O-, Zeit-, Zufalls- oder Datenbankzugriffe (Konvention, nicht technisch erzwingbar — dokumentiert als Regelvertrag).

### 3.1 Wiederverwendung bestehender Bausteine

| Vorhanden | Verwendung in Phase 6 |
|---|---|
| `_read_transaction` / `_task` / `_item` / `_evidence` (`core.py`) | Snapshot-Leseoperationen, TaskNotFound/ItemNotFound-Konventionen |
| `_relationship`, `_validate_analysis_relationships` (Phase 5) | Relationship-Struktur- und Lifecycle-Validierung **unverändert** wiederverwenden — keine neuen, abweichenden Verträge für bestehende Datenstrukturen |
| `reconstruct_historical_context` / `HistoricalContextObject` (Phase 4) | Historische Eingabe; `snapshot` enthält bereits `items`, `evidence`, `item_evidence`, `relationships` |
| `reconstruct_context` / `ContextObject` (Phase 3) | Alternative Context-Quelle — in Phase 6 **nicht** verwendet (entschieden, Abschnitt 12 D5) |
| `ContextSnapshot`/`ContextItem`/`ContextEvidence`/`ContextItemEvidence`/`ContextRelationship` (`models.py`) | Einheitliche Datengrundlage für aktuelle und historische Analysen |
| Fehlerklassen (`errors.py`) | `TaskNotFound`, `ItemNotFound`, `ValidationError`, `IntegrityViolation`; eine neue Klasse nur für Regel-Ausführungsfehler (Abschnitt 7, D3) |

### 3.2 Kanonische Normalisierung beider Datenquellen

Aktuelle und historische Analysen verwenden **dieselbe** interne Normalisierungsschicht — sie ist Voraussetzung dafür, dass beide Fassaden identische Ergebnisse auf identischen fachlichen Zuständen liefern.

- Interne Funktion (z. B. `_normalize_conflict_snapshot`): Bildet die jeweilige Rohdatenquelle auf eine **kanonische fachliche Datenrepräsentation** ab, aus der `ConflictAnalysisInput` und die Marker-Extraktion gespeist werden.
- **Aktuelle Quelle:** SQLite-Projektionszeilen (Task, Items, Evidence, `item_evidence`, Relationships) → kanonische Dicts.
- **Historische Quelle (Phase 4):** `context.task.data`, `ContextItem.data`, `ContextEvidence.data`, `ContextItemEvidence.data`, `ContextRelationship.data` → dieselben kanonischen Dicts. **Verifiziert gegen `rsm/models.py`:** Alle Context-Typen (`ContextTask`, `ContextItem`, `ContextEvidence`, `ContextItemEvidence`, `ContextRelationship`) besitzen ein `data: dict[str, Any]`-Feld — `context.task.data` existiert also tatsächlich. Zusätzlich trägt jeder Context-Eintrag ein separates `provenance: ContextProvenance`-Feld, das die Datenherkunft beschreibt; es wird für die Analyse nicht benötigt und fließt nicht in die kanonische Repräsentation ein. Phase 3/4 speichern die Daten bereits als `.data`-Payloads in Projektionform; die Normalisierung übernimmt sie unverändert in die kanonische Struktur — es entsteht **keine** neue Persistenz und **keine** neue öffentliche API.
- **Task- und Endpoint-Referenzen** (`task_id`, `item_task_id`, `evidence_task_id`, `source_item_task_id`, `target_item_task_id`) werden als kanonische Felder mitgeführt und durch die Integritätsvalidierung (Abschnitt 8.1) auf Konsistenz geprüft — genau wie im aktuellen Pfad.
- **Provenienz-Begriffe sind zu unterscheiden (verbindlich):**
  - **`evidence.provenance`** ist ein *fachliches* Datenfeld der Evidence (gespeicherte Herkunftsbeschreibung des Belegs) und **Bestandteil der Rule-Input-Whitelist** (Abschnitt 4.1) — Regeln dürfen es auswerten.
  - **`ContextProvenance`** (`projection`/`event_log` + Event-Referenz) ist *technische* Herkunft der Context-Einträge aus Phase 3/4; es wird **niemals** an Regeln weitergegeben und fließt nicht in die kanonische Repräsentation ein.
  - **Audit-Felder** (`created_at`, `created_by`, `updated_at`, `revoked_*`, `version`, `content_revision`, `content_hash`, Event-Sequenzen) bleiben in der kanonischen Repräsentation als eigener Feldraum erhalten, werden vom Core nie zu Findings verarbeitet und sind in der Rule-Input-Projektion **nicht enthalten**.
- **Zwei Datenansichten (verbindlich):** Die kanonische Repräsentation ist die **vollständige** Datengrundlage und speist Marker-Extraktion, Referenzprüfung und Evidenz-Aggregation. `ConflictAnalysisInput` ist dagegen eine **explizit definierte fachliche Projektion** daraus — nur die in Abschnitt 4.1 festgelegten Felder erreichen die Regeln. Audit-Felder (`created_at`, `created_by`, `updated_at`, `revoked_*`, `version`, `content_revision`, `content_hash`, `last_event_seq`) sind in der Rule-Input-Projektion **nicht enthalten**; `evidence.provenance` ist dagegen enthalten (fachliches Feld, siehe oben).
- **Isolation:** Die Normalisierung historischer Daten liest ausschließlich den übergebenen `HistoricalContextObject`. Es gibt **keinen** Mechanismus, der fehlende oder andere historische Felder aus aktuellen Projektionen ergänzt oder ersetzt — was der Kontext nicht enthält, existiert für die Analyse nicht.
- **JSON-Kompatibilität der Snapshot-Daten (überprüfbare Core-Invariante, Voraussetzung für `deepcopy`-Isolation):** Die kanonischen Snapshot-Daten müssen **ausschließlich** die folgenden exakten eingebauten Typen enthalten — keine Subklassen, keine stillschweigende Konvertierung: `None`, `bool`, `int`, `float` (ausschließlich endlich), `str`, `list`, `dict`. Jeder Wert wird mit exakter Typprüfung geprüft (`type(value) is ...`, nicht `isinstance` — eine `str`-Subklasse oder `dict`-Subklasse ist unzulässig). Zusätzlich gelten:
  1. `float` ist nur zulässig, wenn der Wert **endlich** ist — `NaN`, `Infinity` und `-Infinity` sind abzulehnen.
  2. `dict`-Schlüssel müssen **exakt** vom Typ `str` sein.
  3. **Zirkuläre Referenzen** in Listen oder Dicts müssen erkannt und abgelehnt werden. Als Zyklus gilt ausschließlich eine **tatsächliche Rückreferenz innerhalb des gerade durchlaufenen Rekursionspfads** (ein Container, der direkt oder indirekt sich selbst enthält). Eine mehrfach referenzierte, aber **nicht zyklische** Liste oder ein mehrfach referenziertes Dict — also geteilte Referenzen außerhalb des aktuellen Pfads — ist **kein** Zyklus und darf nicht abgelehnt werden.
  4. Die Prüfung erfolgt **rekursiv** für sämtliche Snapshot-Daten einschließlich verschachtelter `metadata`-Werte.
  5. Die Normalisierung darf **keine** nicht unterstützten Objekte in die Regel-Eingabe übernehmen — insbesondere keine Funktionsreferenzen, Locks, Dateien, Module oder andere nicht reproduzierbare Objekte, die `deepcopy` nicht sicher verarbeiten kann.
  6. Ein Verstoß ist ein **Integritätsfehler** (`IntegrityViolation`): Der Core filtert nicht stillschweigend, serialisiert nicht stillschweigend, konvertiert nicht stillschweigend und lässt die Analyse nicht mit unvollständigen Daten weiterlaufen. Die Prüfung muss abgeschlossen sein, **bevor die erste Regel ausgeführt wird**.

  Diese Invariante ist eine Core-Verantwortung und wird nicht an die Regeln delegiert; sie schützt die `deepcopy`-Isolation und die Determinismus-Grundlage der kanonischen Eingabe.
- Beide Quellen durchlaufen **dieselbe** Validierung (Abschnitt 8.1) und **dieselbe** Analyse (`_run_conflict_analysis`); nur die Provenienzfelder des Reports unterscheiden sich (`snapshot_source`, `snapshot_sequence`).

## 4. Regel-Schnittstelle

Ziel: minimale, klar typisierte Schnittstelle — keine Plugin-Architektur, kein Interpreter.

### 4.1 Eingabe für Regeln und Unveränderlichkeit

```python
@dataclass(frozen=True)
class ConflictAnalysisInput:
    task_id: str
    items: tuple[dict[str, Any], ...]
    relationships: tuple[dict[str, Any], ...]  # nur ACTIVE Relationships
    item_evidence: tuple[dict[str, Any], ...]
    evidence: tuple[dict[str, Any], ...]
```

**Verbindlich — Unveränderlichkeitsmodell:** `frozen=True` + Tuple-Semantik allein garantiert **keine** Unveränderlichkeit, weil die enthaltenen `dict`-Werte (und verschachtelte `metadata`-Dicts) weiter mutierbar sind. Gewählte Lösung:

- Der Core hält genau **eine kanonische, unveränderte Momentaufnahme** der Analyse-Daten (reine Python-Dicts/Listen, aus dem Snapshot gebaut).
- Vor jedem `evaluate`-Aufruf erhält die Regel eine **eigene tiefe Kopie** (`copy.deepcopy`) der `ConflictAnalysisInput`. Die Kopie ist vollständig eigenständig: Auch verschachtelte `metadata`-Dicts, Listen und beliebige Werte können von der Regel verändert werden, ohne dass
  - andere Regeln,
  - nachfolgende Regeln oder
  - die kanonische Grundlage
  betroffen sind.
- Die Findings werden **ausschließlich gegen die kanonische Momentaufnahme** validiert (Referenzprüfung, Abschnitt 8.2), niemals gegen den Zustand, den eine Regel in ihrer privaten Kopie erzeugt hat. Eine Regel, die ihre Eingabe mutiert, verändert damit nur ihre eigene Sicht für den Rest ihres `evaluate`-Laufs.
- `ConflictAnalysisInput` selbst bleibt `frozen`; die Unveränderlichkeit ergibt sich aus der **Kopier-Isolation**, nicht aus der Frozen-Semantik der Felder.

**Grenzen (dokumentiert):**

- Das Modell garantiert Integrität der **gemeinsamen Grundlage**, nicht Unveränderlichkeit der **privaten Kopie** — eine Regel darf und kann ihre eigene Kopie verändern; das ist unschädlich.
- Jede Regel erhält bei **jedem** `evaluate`-Aufruf eine frische tiefe Kopie ihrer Eingabe. Dadurch sind die kanonische Analysegrundlage und die Eingaben nachfolgender Regeln vor Mutationen durch eine vorherige Regel geschützt; die private Kopie selbst darf die Regel verändern (das ist unschädlich).
- `deepcopy` kostet pro Regel O(Snapshotgröße); bei sehr großen Tasks und vielen Regeln ist das der Preis der Isolation. Eine Alternative (rekursives Einfrieren in `MappingProxyType`/immutable Tupel) wurde verworfen: Sie ist fehleranfälliger, bricht die „vollständige, vertraute Dict-Struktur" für Regelautoren und garantiert bei eingebetteten mutablen Objekten (z. B. `set`, `bytearray`) ebenfalls nichts ohne Zusatzlogik.
- Die `deepcopy`-Isolation schützt die **kanonische Eingabe und nachfolgende Regeln** vor Mutationen durch eine vorherige Regel. Sie verhindert **nicht**, dass eine Regelinstanz internen Zustand über Aufrufe hinweg hält (Instanzattribute, externe Referenzen) — das bleibt möglich.
- **Determinismus und zustandsfreies Verhalten sind dokumentierte Anforderungen an die Regelimplementierung, keine technisch erzwungene Eigenschaft.** Der Core kann diese Anforderungen nicht erzwingen und garantiert keine Determinismus externer Regelimplementierungen; Regelinstanzen müssen ihren eigenen Zustand selbst vertragsgemäß so verwalten, dass die dokumentierte Determinismus-Eigenschaft (gleiche Eingabe → gleiche Findings) eingehalten wird.

**Inhalt der Eingabe — explizite Feld-Whitelists (verbindlich):**

`ConflictAnalysisInput` enthält pro Entität **nur** die folgenden fachlichen Felder; alle Audit-Felder (`created_at`, `created_by`, `updated_at`, `revoked_*`, `version`, `content_revision`, `content_hash`, `last_event_seq`) sowie `ContextProvenance` werden von der Projektion **ausgeschlossen** und erreichen die Regeln nicht. `evidence.provenance` ist ein fachliches Datenfeld und bleibt in der Whitelist. Die Whitelists sind der vollständige Satz dessen, was eine Regel sehen darf — die Implementierung entscheidet nichts implizit.

- `items`: `item_id`, `task_id`, `item_type`, `status`, `content`, `metadata`.
- `relationships`: `relationship_id`, `task_id`, `source_item_id`, `target_item_id`, `relation_type`, `status` (stets `ACTIVE`, da nur aktive Beziehungen in der Eingabe stehen). Endpoint-Task-ID-Felder und Versions-/Zeitstempel sind nicht enthalten.
- `item_evidence`: `item_id`, `item_task_id`, `evidence_id`, `evidence_task_id`, `relation`.
- `evidence`: `evidence_id`, `task_id`, `kind`, `locator`, `content`, `provenance`, `metadata`.

Weitere Eigenschaften:

- Der Core interpretiert `content`/`metadata`/`provenance` nicht; ob eine Regel sie liest, ist Sache der Regel (D4).
- `relationships` enthält ausschließlich `ACTIVE`-Einträge — REVOKED-Beziehungen sind für die Analyse nicht relevant (Phase-5-Konvention).
- Regeln erhalten **keine** Zeit-, Sequenz-, Audit- oder `ContextProvenance`-Metadaten des Snapshots außer `task_id` — die Datengrundlage ist der fachliche Zustand, nicht sein Audit-Trail. `evidence.provenance` ist ein fachliches Datenfeld und wird weitergegeben (siehe 3.2). (Historische Provenienz steht im Report, nicht in der Regel-Eingabe.)

### 4.2 Regelvertrag

```python
class ConflictRule(Protocol):
    rule_id: str
    rule_version: int
    def evaluate(self, snapshot: ConflictAnalysisInput) -> Iterable[RuleFinding]: ...
```

- `rule_id`: nicht-leerer String; **eindeutig innerhalb eines Aufrufs** — zwei Regeln mit gleicher `rule_id` sind unzulässig, **unabhängig von `rule_version`** (auch gleiche ID + unterschiedliche Version ist ein Konflikt) → `ValidationError`. Die Eindeutigkeit bezieht sich also auf `rule_id` allein, nicht auf das Paar.
- `rule_version`: `type(x) is int` und `>= 1` — **`bool` ist kein gültiger `rule_version`** (`isinstance(True, int)` ist `True`, daher explizit `type(...) is int` prüfen, wie in Phase 5 für `relationship_version`).
- `evaluate` muss deterministisch sein: gleiche Eingabe → gleiche Findings. Das ist ein dokumentierter Regelvertrag; der Core kann externe Determinismus nicht erzwingen, garantiert aber Identität und Sortierung seiner eigenen Verarbeitung.
- Eine Regel darf mehrere Items und Relationships gemeinsam betrachten; die Eingabe ist task-weit, nicht auf ein Startitem beschränkt (Konfliktanalyse ist keine Pfadanalyse).
- `evaluate` darf ein Iterable oder einen Generator zurückgeben; der Core iteriert es **vollständig und genau einmal** innerhalb der Regel-Orchestrierung. Fehler, die erst **während dieser Iteration** auftreten (Generator wirft nach erstem Yield), werden genauso behandelt wie Fehler im `evaluate`-Aufruf selbst: `RuleEvaluationError`, keine Teilresultate.
- **Endlichkeit der Regelausgabe (verbindlicher Regelvertrag):** Die von `evaluate()` zurückgegebene Iterable muss **endlich** sein und ihre Iteration muss **terminieren**. Unbeschränkt fortlaufende Generatoren sind vertragswidrig. Der Core garantiert **keine** Terminierung fehlerhafter externer Regeln — das ist eine dokumentierte Pflicht der Regelimplementierung, keine technisch erzwungene Core-Garantie. Es wird **keine** unbegründete Obergrenze für Findings eingeführt und **keine** neue Abbruch-/Timeout-Semantik ergänzt; die bestehende Fehlerbehandlung für Exceptions während der Iteration bleibt unverändert.
- **`rules` wird vor Analysebeginn vollständig und genau einmal materialisiert** (`tuple(rules)`). Ein Fehler während der Materialisierung (Parameter nicht iterierbar, Iterator wirft) → `ValidationError`. Erst nach erfolgreicher Materialisierung werden **sämtliche** Regelobjekte validiert; erst danach beginnt die sortierte Regelausführung. Materialisierungs- oder Validierungsfehler hinterlassen keine Teilresultate.
- **Endlichkeit der Regelregistrierung (verbindlicher Aufrufer-Vertrag):** Das an die öffentlichen Analysefunktionen übergebene `rules`-Iterable muss **endlich** sein und seine vollständige Iteration muss **terminieren**. Unbeschränkt fortlaufende oder nicht terminierende Iteratoren sind vertragswidrig — der Core materialisiert sie vollständig und würde sonst unbegrenzt laufen, ohne Regelvalidierung oder Fehlerbehandlung zu erreichen. Der Core garantiert **keine** technische Terminierung fehlerhafter externer Iteratoren; dies ist eine dokumentierte Pflicht des Aufrufers, analog zum Endlichkeitsvertrag der `evaluate()`-Ausgabe (Abschnitt 4.2). Es wird **keine** Obergrenze und **keine** Timeout-Semantik eingeführt; es entsteht **keine** neue Fehlerklasse.
- **Stabile Regelregistrierung:** Nach erfolgreicher Validierung hält der Core `rule_id`, `rule_version` und die `evaluate`-Methode **einmalig** in einem internen, unveränderlichen Datensatz fest (z. B. frozen Dataclass oder NamedTuple). Die weitere Verarbeitung — Sortierung, Finding-Provenienz (`rule_id`/`rule_version` im `ConflictFinding`), Deduplizierung — verwendet ausschließlich diese registrierten Werte, niemals erneut gelesene Objektattribute. Damit ist die Regelidentität für die Dauer des Analyseaufrufs stabil, auch wenn eine Regelinstanz Properties mit dynamischen Rückgabewerten besitzt; nachfolgende `evaluate`-Aufrufe werden über die registrierte Methodenreferenz ausgeführt.
- **Fehler beim Registrierungszugriff:** Sämtliche Fehler, die beim **Lesen und Validieren** von `rule_id`, `rule_version` und `evaluate` auftreten — einschließlich Exceptions aus Properties/Deskriptoren und nicht-aufrufbarem `evaluate` — werden als `ValidationError` behandelt. Erst **nach** erfolgreicher Registrierung darf eine Exception aus der tatsächlichen Regelausführung als `RuleEvaluationError` klassifiziert werden.
- **`rule_id`-Wertregel:** `type(x) is str` und **kein führender oder nachfolgender Whitespace** — `x == x.strip()` und `x` nicht leer. Externer Whitespace wird **abgelehnt** (`" rule_a "` → `ValidationError`), es gibt keine Normalisierung oder stillschweigende Veränderung; die Eindeutigkeit wird auf dem akzeptierten Originalwert geprüft, sodass `"rule_a"` und `" rule_a "` nicht als zwei gültige IDs registriert werden können.
- **Vertrauensgrenze der Registrierung:** Das einmalige Lesen von `rule_id`, `rule_version` und `evaluate` kann Python-Property-Getter oder Deskriptoren ausführen — der Core garantiert **keine Nebenwirkungsfreiheit** solcher Getter. Nebenwirkungsfreie Registrierungseigenschaften sind eine dokumentierte Anforderung an Regelimplementierungen. Der Core liest und speichert die benötigten Werte einmalig; er bietet **keine Sandbox** und keine Isolation gegen beliebigen Python-Code.

### 4.3 Finding-Ausgabe einer Regel

```python
@dataclass(frozen=True)
class RuleFinding:
    conflict_kind: str            # eines der drei regelzulässigen Werte (Abschnitt 2.2)
    item_ids: tuple[str, ...]     # nicht leer
    explanation: str              # Pflichtfeld, kein Default, nicht leer
    relationship_ids: tuple[str, ...] = ()
    evidence_ids: tuple[str, ...] = ()   # von der Regel als ursächlich erklärt
```

- `conflict_kind` muss `STRUCTURAL_INCONSISTENCY`, `RULE_BASED_INCOMPATIBILITY` oder `POTENTIAL_INCOMPATIBILITY` sein — `EXPLICIT_CONTRADICTION_MARKER` ist den Core-Markern vorbehalten.
- `item_ids` nicht leer; `relationship_ids`/`evidence_ids` dürfen leer sein, wenn die Regel ohne sie auskommt.
- **`explanation` ist ein Pflichtfeld ohne Default und muss nach Anwendung von `strip()` mindestens ein Zeichen enthalten.** Es gibt keinen vorgegebenen Standardwert: Eine Regel, die einen leeren oder fehlenden Begründungstext liefert, verletzt den Regelvertrag → `ValidationError`. Die Regelbegründung bleibt von der Core-generierten Marker-Erklärung (Abschnitt 6.2) strikt getrennt — der Core erfindet keine Begründung für Regel-Befunde.
- `evidence_ids` in `RuleFinding` bezeichnet die **von der Regel für kausal/ursächlich erklärten** Evidence-Referenzen — nicht die bloße Vereinigung aller mit den Items verknüpften Evidenzen (Abschnitt 5.2).

**Strenge Laufzeittypen der `RuleFinding`-Felder (verbindlich):**

- `conflict_kind`: exakt `str` (`type(x) is str`).
- `item_ids`, `relationship_ids`, `evidence_ids`: exakt `tuple` (`type(x) is tuple`) — **kein Listen, kein String**: Ein `str` darf niemals als Iterable von IDs interpretiert werden; ein String in diesen Feldern ist ein Typverstoß, kein implizites „eine ID".
- Jedes ID-Element muss ein nicht-leerer `str` sein (`type(x) is str and x.strip()`).
- `item_ids` muss mindestens eine ID enthalten; `relationship_ids`/`evidence_ids` dürfen leer sein.
- `explanation`: exakt `str`, nach `strip()` nicht leer. **Validierung und Speicherung sind getrennt:** Der Core verwendet `strip()` ausschließlich zur Leere-Prüfung; er trimmt, normalisiert oder verändert den ursprünglichen String **nicht** — der unverändert zurückgegebene String wird im Finding gespeichert.
- **Keine automatische Typkonvertierung:** Der Core wandelt keine Listen in Tupel, keine Strings in ID-Listen und keine Subklassen stillschweigend um. Ungültige Feldtypen oder Feldinhalte eines erfolgreich zurückgegebenen `RuleFinding` führen zu `ValidationError`.

**Fehlergrenze Konstruktor/Ausführung vs. Finding-Validierung:**

- Fehler, die während `evaluate` auftreten — einschließlich eines `TypeError` beim **Erzeugen** eines `RuleFinding` (z. B. fehlendes Pflichtfeld beim Konstruktoraufruf) — werden als `RuleEvaluationError` behandelt.
- Ein **erfolgreich zurückgegebenes** Objekt, das **nicht** exakt `type(value) is RuleFinding` ist (Subklassen werden nicht akzeptiert) oder dessen Felder gegen den Finding-Vertrag verstoßen (inkl. der strengen Typen oben), führt zu `ValidationError`. Die Abgrenzung bleibt: Fehler innerhalb `evaluate()` inkl. Konstruktorfehlern → `RuleEvaluationError`; erfolgreich zurückgegebenes Objekt mit falschem Typ oder vertragswidrigen Feldern → `ValidationError`.
- Ein fehlendes Pflichtfeld, das bereits beim Konstruktoraufruf einen Fehler auslöst, ist damit **kein** nachträglicher Finding-Validierungsfehler — die Unterscheidung ist: `evaluate` läuft schief → `RuleEvaluationError`; `evaluate` liefert ein typkorrektes, aber vertragswidriges `RuleFinding` → `ValidationError`.

### 4.4 Fehlerverhalten bei Regeln (Übersicht, Details in Abschnitt 7)

| Fall | Fehler |
|---|---|
| Regel ohne `rule_id`/`rule_version`/`evaluate`, falsche Typen, `rule_version` bool/nicht-int, doppelte `rule_id` (unabhängig von `rule_version`) | `ValidationError` vor Analysebeginn |
| `evaluate` wirft (inkl. `TypeError` beim Konstruieren eines `RuleFinding`), gibt Nicht-Iterierbares zurück oder Iteration wirft | `RuleEvaluationError`, keine Teilresultate |
| Zurückgegebenes Objekt ist kein `RuleFinding` oder `RuleFinding` mit vertragswidrigen Feldern: falsche Laufzeittypen (Liste/String statt `tuple`, `str`-Elemente, `bool`/Subklassen), unbekannter `conflict_kind`, `EXPLICIT_CONTRADICTION_MARKER` von Regel, leere `item_ids`, leere `explanation` | `ValidationError` (Regelvertrag verletzt) |
| Finding referenziert nicht-existente IDs oder verletzt Referenzstruktur (Abschnitt 8.2) | `ValidationError` — Ausgabe-Vertrag der Regel verletzt (Snapshot selbst ist nicht notwendigerweise inkonsistent) |

## 5. Ergebnis- und Provenienzmodell

### 5.1 Finding (öffentliches Ergebnis)

```python
@dataclass(frozen=True)
class ConflictFinding:
    conflict_kind: str
    detection_basis: str
    item_ids: tuple[str, ...]               # sortiert, dedupliziert
    relationship_ids: tuple[str, ...]       # sortiert, dedupliziert
    evidence_ids: tuple[str, ...]           # URSÄCHLICHE Evidenz (sortiert, dedupliziert)
    context_evidence_ids: tuple[str, ...]   # alle mit den Items verknüpften Evidenzen (sortiert, dedupliziert)
    rule_id: str | None                     # None für Marker-Befunde
    rule_version: int | None
    explanation: str
```

- `item_ids`/`relationship_ids`/`evidence_ids`/`context_evidence_ids` werden vom Core **kanonisch sortiert und dedupliziert** — Reihenfolge und Duplikate aus Regel oder Marker-Aufzählung sind irrelevant.
- `evidence_ids` = **nur** die Evidence, die den Hinweis unmittelbar ausgelöst oder die die Regel als ursächlich deklariert hat. **Begriffspräzisierung:** Bei `CONTRADICTS`-Evidence-Verknüpfungen (Marker B) handelt es sich um *explizite Marker bzw. auslösende Referenzen* — daraus folgt **keine** tatsächliche Kausalität. Eine von einer externen Regel als ursächlich bezeichnete Evidence bleibt eine **Aussage der Regel**, keine Feststellung des Core. Marker-Referenzen und regelbehauptete ursächliche Evidence werden sprachlich nicht gleichgesetzt: erstere sind core-verifizierte strukturelle Marker, letztere regelbehauptete Kausalität.
  - Bei `CONTRADICTS_EVIDENCE_LINK`-Markern: genau die verknüpfte Evidence.
  - Bei `CONTRADICTS_RELATIONSHIP`-Markern: leer — eine Relationship hat keine auslösende Evidence.
  - Bei Regel-Befunden: die von der Regel in `RuleFinding.evidence_ids` deklarierten IDs (validiert, Abschnitt 8).
- `context_evidence_ids` = **deterministische Aggregation**: Vereinigung aller Evidence-IDs, die über `item_evidence` mit mindestens einem `item_id` der Finding verknüpft sind — unabhängig davon, ob sie den Hinweis ausgelöst haben. Sie ist ausdrücklich als **Kontext**, nicht als Ursache gekennzeichnet; das Feld verhindert, dass nicht-ursächliche Referenzen als Auslöser missverstanden werden.
- `context_evidence_ids` ist eine **Teilmenge-Beziehung** zu `evidence_ids` nicht erforderlich: `evidence_ids` kann IDs enthalten, die nicht in `context_evidence_ids` liegen (wenn eine Regel Evidence zitiert, die nicht mit den Finding-Items verknüpft ist — zulässig gemäß Abschnitt 8.3). Beide Felder bleiben unabhängig sortiert.
- `rule_id`/`rule_version` sind `None` für Marker-Befunde und für Regel-Befunde immer gesetzt — die Herkunft ist nicht wegoptimierbar.
- Die Verknüpfung `(item_id, evidence_id, relation)` bleibt im Snapshot rückführbar; `context_evidence_ids` ist davon abgeleitet, nicht ersetzend.

**Begründung der Zwei-Felder-Struktur (statt einer pauschalen Aggregation):** Eine einzige `evidence_ids`-Aggregation würde nicht-ursächliche Referenzen als wenn sie den Hinweis ausgelöst hätten erscheinen lassen — genau das ist fachlich irreführend, weil Evidence-Zuordnung keine Ursachenerklärung ist. Zwei Felder (`evidence_ids` = Ursache, `context_evidence_ids` = Kontext) halten die Aussagequalitäten sauber getrennt und sind der kleinste Vertrag, der dies leistet. Eine dritte Differenzierung (z. B. `relation`-Werte der Verknüpfungen) wurde verworfen: `relation` ist kein Gut-/Schlecht-Kriterium und würde nur wieder Interpretationsspielraum eröffnen.

### 5.2 Evidenz-Aggregation (deterministisch)

- `context_evidence_ids`: Vereinigung der `evidence_id` aller `item_evidence`-Verknüpfungen, deren `item_id` in `finding.item_ids` liegt; sortiert, dedupliziert. Die `relation` der Verknüpfung geht **nicht** in die Aggregation ein.
- `evidence_ids`: wie in 5.1 — Marker-fest bzw. regel-deklariert, validiert gegen die kanonische Grundlage.
- Fehlende Evidence-Verknüpfungen ergeben leere Tupel — kein Fehler, kein Hinweis.
- Evidenz-Inhalte, Provenance oder Hashes werden nicht bewertet oder gewichtet.

### 5.3 Report

```python
class ConflictReport(NamedTuple):
    task_id: str
    snapshot_source: Literal["projection", "event_log"]
    snapshot_sequence: int
    findings: tuple[ConflictFinding, ...]
```

- `snapshot_source` dokumentiert die **Herkunft** der Daten: `projection` für `analyze_conflicts`, `event_log` für `analyze_historical_conflicts`.
- `snapshot_sequence` bezeichnet den **ausgewerteten RSM-Zustand** und hat in beiden Quellen dieselbe Bedeutung: Bei aktueller Analyse entspricht er `tasks.last_event_seq`, gelesen innerhalb desselben Read-Snapshots wie die übrigen Analysedaten; bei historischer Analyse entspricht er `HistoricalContextObject.as_of_sequence` (gleichbedeutend mit `snapshot.last_event_seq` des Contexts). Beide haben dieselbe Semantik: „der Zustand, auf dem diese Findings basieren".
- `findings` ist stabil sortiert (Abschnitt 9). Ein `complete`-Feld ist nicht vorgesehen: Die Analyse ist endlich und erschöpfend über Marker + alle Regeln; es gibt keine Begrenzungen, die Ergebnisse abschneiden könnten. Diese Endlichkeit gilt **unter der Voraussetzung des Regelvertrags aus Abschnitt 4.2** — jede Regel muss ein endliches, terminierendes Ergebnis liefern; der Core garantiert diese Eigenschaft für externe Regeln nicht technisch (dokumentierte Pflicht, keine erzwungene Core-Garantie).

### 5.4 Trennung Datenprovenienz / fachliche Begründung

- **Provenienz** (task_id, snapshot_source, snapshot_sequence, rule_id, rule_version, referenzierte IDs) sagt *woher* der Hinweis stammt.
- **Begründung** (`explanation`, `conflict_kind`, `detection_basis`) sagt *was* behauptet wird.
- Keine Provenienzreferenz impliziert eine kausale Erklärung; umgekehrt ist `explanation` Freitext der Regel (oder Core-Standardtext für Marker) und wird nicht maschinell interpretiert.

## 6. Marker-Semantik und Current-/Historical-Semantik

### 6.1 Öffentliche Schnittstellen

```python
analyze_conflicts(*, task_id: str, rules: Iterable[ConflictRule]) -> ConflictReport

analyze_historical_conflicts(*, context: HistoricalContextObject, rules: Iterable[ConflictRule]) -> ConflictReport
```

- `rules` ist Pflichtparameter (kann leer sein → Report nur mit Marker-Befunden).
- `analyze_conflicts` liest Task, Items, Evidence, `item_evidence` und Relationships in **einem** `_read_transaction`-Snapshot (Phase-5-Muster) und normalisiert sie über die gemeinsame Schicht aus Abschnitt 3.2.
- `analyze_historical_conflicts` verwendet **ausschließlich** das übergebene `HistoricalContextObject`; kein DB-Zugriff, keine Fallbacks, keine Vermischung (Phase-5-Muster, inkl. Struktur-/Integritätsprüfung der Context-Typen). Die `.data`-Payloads werden über dieselbe Normalisierungsschicht (Abschnitt 3.2) in die kanonische Repräsentation überführt.
- Beide normalisieren auf dieselbe kanonische Struktur und delegieren an denselben internen `_run_conflict_analysis`; nur die Provenienzfelder des Reports unterscheiden sich (`snapshot_source`, `snapshot_sequence`).

**Verbindliche Operationsreihenfolge (für beide Fassaden, soweit anwendbar):**

1. Parameter-Grundtypen validieren (`task_id`/`context`/`rules`-Typen). **`task_id`-Vertrag (verbindlich):** `type(task_id) is str` und `task_id.strip()` nicht leer — keine Subklassen, kein implizites `str()`, keine Konvertierung; Whitespace-only oder falscher Typ → `ValidationError` vor jedem Datenbankzugriff.
2. `rules` vollständig materialisieren (`tuple(rules)`).
3. Alle Regeln registrieren und validieren (inkl. Registrierungszugriff-Fehler → `ValidationError`).
4. Snapshot laden (`analyze_conflicts`) bzw. `HistoricalContextObject`-Struktur prüfen (`analyze_historical_conflicts`).
5. Kanonische Daten normalisieren und strukturell validieren (Abschnitt 8.1, inkl. JSON-Invariante).
6. Marker extrahieren.
7. Regeln sortiert ausführen (`RuleEvaluationError`/`ValidationError`/`IntegrityViolation` wie spezifiziert).
8. Findings validieren, kanonisieren, deduplizieren und sortieren (Abschnitte 8.2, 9).
9. `ConflictReport` erzeugen.

**Fehlerpriorität:** Regel-Fehler (Materialisierung, Registrierung, Struktur) treten **vor** dem Snapshot-Laden auf — eine ungültige Regel wird also erkannt, ohne dass ein Datenbankzugriff oder Context-Zugriff erfolgt. Bei unbekannter Task **und** ungültiger Regel gleichzeitig ist `ValidationError` (Regel) der erste Fehler. Diese Reihenfolge ist für beide Fassaden identisch; nur Schritt 4 unterscheidet sich (DB-Lese vs. Context-Validierung).

### 6.2 Marker-Extraktion (zwei unterschiedliche Bezugsstrukturen)

**Marker A — `CONTRADICTS`-Relationship (Item↔Item):**

- Nur `ACTIVE`; symmetrische Endpunkte sind kanonisch gespeichert.
- `item_ids` = beide Endpunkt-Item-IDs, sortiert.
- `relationship_ids` = alle `CONTRADICTS`-Relationship-IDs, die **dasselbe kanonische Item-Paar** betreffen (Deduplizierung: mehrere Relationships auf demselben Paar → ein Befund mit allen IDs).
- `evidence_ids` = leer (keine auslösende Evidence).
- `context_evidence_ids` = Aggregation über beide Items (Abschnitt 5.2).
- `explanation` = festes Core-Template (siehe unten), deterministisch und unabhängig von Einfügereihenfolgen.

**Marker B — `CONTRADICTS`-Evidence-Verknüpfung (Evidence↔Item):**

- `item_evidence`-Einträge mit `relation == "CONTRADICTS"`. **Belegt:** `item_evidence` besitzt **kein** Lifecycle — das Schema (`storage.py`) hat keine `status`/`revoked_*`-Felder, und es gibt keine Aufhebungsoperation; eine Verknüpfung existiert oder existiert nicht. Daher gibt es **keine** „aktiven" Evidence-Verknüpfungen; Marker B entsteht aus allen vorhandenen `CONTRADICTS`-Einträgen. Die strukturelle Existenz und Gültigkeit der Verknüpfung (Endpoints, Task-Felder, Relation-Wert, Duplikate) wird weiterhin durch Abschnitt 8.1 abgesichert. `ACTIVE` wird ausschließlich für Relationships verwendet, die tatsächlich einen Lifecycle besitzen.
- `item_ids` = das verknüpfte Item (einelementig).
- `evidence_ids` = die verknüpfte Evidence (auslösende Referenz).
- `context_evidence_ids` = Aggregation über das eine Item (enthält die auslösende Evidence sowie alle weiteren verknüpften Evidenzen).
- `relationship_ids` = leer.
- `explanation` = festes Core-Template (siehe unten), deterministisch und unabhängig von Einfügereihenfolgen.
- **Keine Gleichsetzung mit Marker A:** Ein Evidence-Link-Konflikt ist ein Hinweis auf Unvereinbarkeit zwischen *einer Referenz und einem Item*, nicht zwischen zwei Items. Die Felder machen die Bezugsstruktur maschinell unterscheidbar (`detection_basis` + Kardinalität von `item_ids`/`evidence_ids`).

**Feste Erklärungstemplates für Marker (deterministisch, stabile ID-Reihenfolge):**

Alle im Template vorkommenden IDs werden vom Core **kanonisch sortiert** (lexikografisch) eingefügt, bevor der Text erzeugt wird — die Reihenfolge hängt nicht von Datenbank-Einfügereihenfolgen oder Context-Reihenfolgen ab. Es wird keine fachliche Interpretation oder zusätzliche Aussage eingeführt; das Template benennt nur die strukturelle Grundlage des Hinweises.

- **Marker A:** `"active CONTRADICTS relationship marker between items {item_a}, {item_b}: {rel_id_1}, {rel_id_2}, ..."` — mit `item_a < item_b` (sortierte Endpunkte) und sortierter Liste der `relationship_ids`.
- **Marker B:** `"CONTRADICTS evidence link between item {item_id} and evidence {evidence_id}"` — einelementige IDs, keine Sortierung nötig. (Kein `active`-Präfix: `item_evidence` hat keinen Lifecycle, der den Begriff rechtfertigen würde.)

**Deduplizierung der Marker (getrennt vom Regel-Dedup):**

- Marker A: Deduplizierungsschlüssel = kanonisches Item-Paar `(min(item_ids), max(item_ids))` → ein Befund pro Paar, alle `relationship_ids` gesammelt.
- Marker B: Deduplizierungsschlüssel = `(item_id, evidence_id)` der Verknüpfung → ein Befund pro Verknüpfung.
- Marker- und Regel-Befunde werden **nie** miteinander dedupliziert oder verschmolzen — unterschiedliche `detection_basis`/Provenienz bleiben erhalten.

## 7. Fehler- und Integritätsverhalten

| Situation | Fehler |
|---|---|
| Unbekannte Task (`analyze_conflicts`) | `TaskNotFound` |
| Item-Filter (falls D6 später eingeführt wird) | `ItemNotFound` — in Phase 6 nicht vorgesehen, Analyse ist task-weit |
| Ungültige Regel-Objekte, falsche Typen, `rule_version` bool/nicht-int, doppelte `rule_id` | `ValidationError` vor Analysebeginn |
| `rules` nicht iterierbar oder Iterator wirft während Materialisierung | `ValidationError` — Materialisierung schlägt vor jeder Regelvalidierung fehl |
| `evaluate` wirft — einschließlich `TypeError` beim Konstruieren eines `RuleFinding` (fehlendes Pflichtfeld) — / gibt Nicht-Iterierbares zurück / Iteration des Finders wirft | `RuleEvaluationError` (D3), keine Teilresultate |
| Erfolgreich zurückgegebenes Objekt ist kein `RuleFinding` oder `RuleFinding` mit vertragswidrigen Feldern: falsche Laufzeittypen (Liste/String statt `tuple`, `str`-Elemente, `bool`/Subklassen), unbekannter oder Marker-`conflict_kind`, leere `item_ids`, leere `explanation` | `ValidationError` — Regelvertrag verletzt |
| Finding referenziert nicht-existente Item/Relationship/Evidence-ID **oder** verletzt die Referenzstruktur aus Abschnitt 8.2 | `ValidationError` — Verletzung des Ausgabe-Vertrags der Regel, nicht der Snapshot-Daten |
| Beschädigte Projektion (Items, Evidence, Links, Relationships) | `IntegrityViolation` — strukturelle Validierung vor der Analyse, wie Phase 5 |
| Snapshot-Daten verletzen die JSON-Kompatibilitäts-Invariante (Abschnitt 3.2): nicht endlicher `float`, Nicht-`str`-Dict-Schlüssel, zirkuläre Referenz, Subklasse oder nicht unterstützter Typ — rekursiv inkl. `metadata` | `IntegrityViolation` **vor der ersten Regelausführung** — keine stille Konvertierung/Filterung |
| `context`/`rules`-Parameter falschen Typs oder `context` nicht `HistoricalContextObject` | `ValidationError` (Parameterfehler), wie Phase 5 |
| Beschädigter `HistoricalContextObject`-**Inhalt**: Cursor-Invarianten aus 8.1 verletzt (`as_of_sequence`, `snapshot.last_event_seq`, `current_watermark`, `task.data["last_event_seq"]` — Typen, Gleichheiten), fehlende Attribute/Datenfelder, strukturelle Snapshot-Verstöße (Items, Evidence, Links, Relationships), JSON-Invariante | `IntegrityViolation` — Kontextdaten selbst sind inkonsistent; fehlende Attribute führen kontrolliert zu `IntegrityViolation`, nicht zu `AttributeError`/`KeyError` |
| Storage-/SQLite-Fehler | `StorageError`/`StorageBusy` durch `store.transaction`/`_read_transaction` unverändert |

**Fehlerklassen-Prinzip (konsistent):**

- `ValidationError` = **Vertragsverletzung der Eingabe und der Regel-Ausgabe** (Regel-Objekte, Finding-Struktur, **Finding-Referenzen**, Parameter). Eine Regel, die eine nicht-existente ID oder eine strukturell unmögliche Referenz nennt, hat ihren Ausgabe-Vertrag verletzt — auch wenn die Snapshot-Daten selbst völlig korrekt sind.
- `IntegrityViolation` = **Inkonsistenz innerhalb der Snapshot-Daten selbst** (korrupte Projektion/Context, JSON-Verstöße). Sie setzt voraus, dass die Daten fehlerhaft sind — nicht, dass eine Regel eine ungültige Referenz genannt hat.
- `RuleEvaluationError` = **Ausführungsfehler der externen Regel** (Ausnahme während `evaluate` oder Iterator-Next). **Vertrag:** Unterklasse von `RSMError`; führt die registrierte `rule_id`/`rule_version` der fehlerhaften Regel; erhält die ursprüngliche Exception als Ursache (`raise ... from exc` — die ursprüngliche Exception wird nicht verschluckt oder stillschweigend konvertiert); keine Teilresultate. Die ursprüngliche Exception-Nachricht wird nicht als strukturierter Inhalt nach außen propagiert — die Fehleridentität ergibt sich aus `rule_id`/`rule_version` und der Exception-Kette.

Die Zuordnung ist damit eine Consequenz der Frage „wer ist verantwortlich": Eingabe-Vertrag und Regel-Ausgabe-Vertrag → `ValidationError`; Inkonsistenz innerhalb der Snapshot-Daten → `IntegrityViolation`; Regel-Absturz → `RuleEvaluationError`. Eine Regel, die eine nicht-existente ID referenziert, hat ihren **Ausgabe-Vertrag** verletzt (`ValidationError`) — auch wenn die Snapshot-Daten selbst einwandfrei sind.

Keine stillschweigende Reparatur, keine Teilresultate: Die Validierung aller Eingaben (Snapshot-Daten **und** Regel-Verträge) und die vollständige Verarbeitung aller Findings erfolgt bevor der Report zurückgegeben wird; ein Fehler irgendwo verwirft das Gesamtergebnis.

## 8. Integritätsvalidierung

### 8.1 Snapshot-Daten (vor der Analyse)

Der Core validiert strukturell — **unverändert nach den Phase-2/5-Verträgen, keine abweichenden Regeln**:

- **Relationships**: `_validate_analysis_relationships` aus Phase 5 unverändert (Pflichtfelder, Task-Isolation inkl. Endpoint-Task-IDs, Lifecycle-Konsistenz ACTIVE/REVOKED, kanonische symmetrische Endpunkte, keine Selbstbeziehungen, Endpunkt-Existenz, Version int ≥ 1 ohne bool).
- **Task**: exakt die Felder `{"task_id", "title", "status", "created_at", "updated_at", "last_event_seq"}`; `task_id`/`title`/`created_at`/`updated_at` nicht-leere Strings, `status == "ACTIVE"`, `last_event_seq` `int` ≥ 1 (exakt `int`, kein `bool`). Entspricht dem bestehenden Task-Vertrag aus Phase 3/4.
- **Items**: exakt die Felder `{"item_id", "task_id", "item_type", "status", "content", "content_revision", "metadata", "created_at", "updated_at", "version"}` — keine fehlenden, keine zusätzlichen Felder. `item_id`/`created_at`/`updated_at` nicht-leere Strings; `task_id` nicht-leerer String == Analyse-Task; `item_type` ∈ `{FACT, HYPOTHESIS, DECISION, CONSTRAINT, OPEN}`; `status` ∈ `{ACTIVE, UNDER_REVIEW, CONFIRMED, REJECTED, INVALIDATED, RESOLVED}`; `content` String; `content_revision` `type(x) is int and x == 1` (exakter Phase-1-Vertrag: nur der Wert 1 ist zulässig, keine Erweiterung auf ≥ 1); `metadata` `dict`; `version` `int` ≥ 1 (exakt `int`, kein `bool`). Keine doppelten `item_id` innerhalb der Task. Entspricht dem bestehenden Item-Vertrag aus `_validate_event_contract` (Phase 1/4).
- **Evidence**: exakt die Felder `{"evidence_id", "task_id", "kind", "locator", "content", "content_hash", "provenance", "metadata", "created_at"}`. `evidence_id`/`kind`/`content_hash`/`created_at` nicht-leere Strings; `task_id` nicht-leerer String == Analyse-Task; `locator` `None` oder String; `content` String; `provenance`/`metadata` `dict`. Keine doppelten `evidence_id` innerhalb der Task.
- **`item_evidence`-Links**: exakt die Felder `{"item_id", "item_task_id", "evidence_id", "evidence_task_id", "relation", "created_at", "created_by"}` — keine fehlenden, keine zusätzlichen Felder (zusätzliche Felder historischer Contexts werden wie bei Items/Evidence als `IntegrityViolation` abgelehnt; die SQLite-Projektion hat eine feste Tabellenstruktur, die Normalisierung darf keine Felder still weglassen oder ergänzen). `item_id`/`item_task_id`/`evidence_id`/`evidence_task_id`/`relation`/`created_at` nicht-leere Strings; `created_by` `None` oder nicht-leerer String; `relation` ∈ `{SUPPORTS, CONTRADICTS, CONTEXT}`; beide Endpunkte existieren in der Task; `item_task_id == evidence_task_id == task_id`; keine Duplikate des Schlüssels `(item_id, evidence_id, relation)` (entspricht dem SQLite-Primary-Key).

- **`HistoricalContextObject`-Cursor** (nur `analyze_historical_conflicts`, vor der ersten Regel-Ausführung, `IntegrityViolation` bei Verstoß): `type(context.as_of_sequence) is int and context.as_of_sequence >= 1`; `type(context.snapshot.last_event_seq) is int and context.snapshot.last_event_seq == context.as_of_sequence`; `type(context.current_watermark) is int and context.current_watermark >= context.as_of_sequence`; `type(context.task.data["last_event_seq"]) is int and context.task.data["last_event_seq"] == context.snapshot.last_event_seq`. Damit ist die Gleichheit aller drei Sequenzwerte sichergestellt: `task.data["last_event_seq"] == snapshot.last_event_seq == as_of_sequence`; `current_watermark` bleibt davon getrennt und darf größer sein. Fehlende Attribute oder Datenfelder (`as_of_sequence`, `snapshot`, `task.data`) dürfen nicht unkontrolliert zu `AttributeError`/`KeyError` führen — fehlende oder unvollständige Context-Strukturen werden kontrolliert als `IntegrityViolation` behandelt. Der Check ist eigenständig und redundant-frei: `snapshot.last_event_seq` wird **nicht** bereits durch die Feldervalidierung in 8.1 abgedeckt (diese prüft Task/Items/Evidence/Links/Relationships, nicht den Context-Cursor), daher ist die Cursor-Prüfung hier der einzige Ort dafür. Es findet keinerlei Rückgriff auf aktuelle Datenbankprojektionen statt; die Prüfung ist mit den Phase-3/4-Verträgen konsistent (Phase 4 garantiert `snapshot.last_event_seq == as_of_sequence`).

Dies ist **strukturelle Projektion** (Ebene 1). Historische Event-Payload-Validierung (Ebene 2) bleibt Phase-4-Aufgabe (`reconstruct_historical_context`); volle Replay-Verifikation (Ebene 3) bleibt `verify_replay`. Die drei Ebenen werden nicht gleichgesetzt.

### 8.2 Finding-Referenzprüfung (nach der Regel-Auswertung, vor der Report-Erzeugung)

Bloße Existenz der referenzierten IDs im Snapshot reicht nicht. Diese Prüfung ist eine **Vertragsprüfung der Regel-Ausgabe** — ein Verstoß ist `ValidationError` (Abschnitt 7), da die Regel für ihre Ausgabe verantwortlich ist; `IntegrityViolation` bleibt den inkonsistenten Snapshot-Daten selbst vorbehalten (Abschnitt 8.1). Zusätzlich:

- **`item_ids`**: nicht leer, jede ID existiert als Item der Task.
- **`relationship_ids`**: jede ID existiert, ist `ACTIVE` (REVOKED-Referenzen sind unzulässig — sie können keinen Hinweis tragen) und **beide Endpunkt-Item-IDs der Relationship müssen in `finding.item_ids` enthalten sein**. Das zwingt die Regel, den vollen Betroffenenkreis zu deklarieren; eine Relationship, die nur ein Item des Findings berührt, ist ein Vertragsverstoß (`ValidationError`).
- **`evidence_ids`** (ursächliche Evidenz): jede ID existiert im kanonischen Snapshot und gehört derselben Task an. Eine direkte `item_evidence`-Verknüpfung mit einem Finding-Item ist **nicht** erforderlich — die Regel ist für die fachliche Kausalitätsbehauptung verantwortlich; der Core prüft Existenz und Task-Zugehörigkeit, nicht die behauptete Kausalität (Abschnitt 8.3).
- **`context_evidence_ids`** wird vom Core berechnet, nicht von der Regel übernommen — keine Validierung nötig.

### 8.3 Explizit erlaubte Referenzformen (ausdrücklich definiert)

- **Evidence ohne Verknüpfung zu Finding-Items:** Eine Regel darf Evidence zitieren, die im Snapshot existiert und zur Task gehört, aber **nicht** über `item_evidence` mit einem Finding-Item verknüpft ist (z. B. eine Evidenz, die den Sachverhalt beschreibt, aber formal einem anderen Item zugeordnet ist). Der Core prüft nur Existenz und Task-Zugehörigkeit; warum diese Evidence den Hinweis ausgelöst hat, ist Sache der Regel — keine inhaltliche Wahrheitseinschätzung. Die zitierte Evidence ist über den Task-Snapshot (z. B. die `evidence`-Einträge) auffindbar — **nicht** über `context_evidence_ids`, das ausschließlich tatsächlich mit den Finding-Items verknüpfte Evidenzen enthält.
- **Relationship ohne beide Endpunkte in `item_ids`:** Nicht zulässig — hier ist die strukturelle Eindeutigkeit (Endpoints ⊆ item_ids) nicht missbrauchbar, weil eine Relationship immer genau zwei Items verbindet. Wer nur ein Ende meint, muss das andere mit in `item_ids` aufnehmen.

## 9. Determinismus und Sortierung

**Verbindliche Verarbeitungsreihenfolge für jedes Finding:**

1. **Strukturelle Validierung** des zurückgegebenen `RuleFinding` (Vertrag inkl. strenger Laufzeittypen, Abschnitt 4.3).
2. **Kanonisierung aller ID-Tupel** (`item_ids`, `relationship_ids`, `evidence_ids`): sortieren und deduplizieren.
3. **Berechnung von `context_evidence_ids`** anhand der kanonischen `item_ids`.
4. **Regelinterne Deduplizierung** anhand der vollständig kanonisierten Finding-Felder: Zwei Findings derselben Regel und Version, die nach Kanonisierung identische Felder besitzen, gelten als exakte Duplikate und werden auf eines reduziert. Findings unterschiedlicher Regeln bleiben auch bei identischem Inhalt getrennt.
5. **Globale Sortierung des Reports** (unten).

- **Finding-Sortierung** (nach Report-Erzeugung, unabhängig von Regel-Reihenfolge und Marker-Reihenfolge):
  `(conflict_kind, detection_basis, item_ids, relationship_ids, rule_id or "", rule_version or 0, evidence_ids, context_evidence_ids, explanation)`
- **Deduplizierung — zwei getrennte Ebenen, mit expliziten Schlüsseln:**
  1. **Marker-Ebene:** Deduplizierung wie in 6.2 (Paar-Schlüssel für Marker A, `(item_id, evidence_id)` für Marker B). Ein Marker-Befund pro kanonischem Schlüssel.
  2. **Regel-Ebene:** Exakte Duplikate **innerhalb derselben Regel** werden entfernt. **Expliziter Deduplizierungsschlüssel** (nach Kanonisierung der ID-Tupel): `(conflict_kind, canonical_item_ids, canonical_relationship_ids, canonical_evidence_ids, explanation)` — zusätzlich getrennt nach `(rule_id, rule_version)`. `context_evidence_ids` ist **nicht** Teil des Schlüssels, da es ausschließlich deterministisch aus den kanonischen `item_ids` und demselben unveränderten Snapshot abgeleitet wird. **Über Regelgrenzen hinweg wird nie dedupliziert**: zwei verschiedene Regeln mit identischem Inhalt sind zwei unterschiedliche Provenienzen.
  3. **Marker vs. Regel:** Nie verschmolzen — `detection_basis` unterscheidet sie immer.
- **Interne Iteration** stabil sortiert (Items, Relationships, Links, Regeln nach `(rule_id, rule_version)`); die Ausgabe hängt nicht von Eingangsreihenfolgen ab, solange die Regeln deterministisch sind.
- **Regel-Ausführungsreihenfolge:** sortiert nach `(rule_id, rule_version)` — beeinflusst das Ergebnis nicht (Findings werden sortiert dedupliziert), macht die Orchestrierung aber reproduzierbar.

## 10. Testmatrix

| Bereich | Szenario | Invariante |
|---|---|---|
| Marker A | aktive `CONTRADICTS`-Relationship zwischen A,B | ein `EXPLICIT_CONTRADICTION_MARKER`/`CONTRADICTS_RELATIONSHIP`-Befund mit `item_ids`={A,B}, `relationship_ids`={rel}, `evidence_ids`=leer, `context_evidence_ids`=aggregiert |
| Marker A | widerrufene `CONTRADICTS`-Relationship | kein Befund |
| Marker A | mehrere `CONTRADICTS`-Relationships auf demselben kanonischen Paar | **ein** Befund mit allen `relationship_ids` |
| Marker A | `RELATES_TO`/`DEPENDS_ON`/`REQUIRES` | kein Befund (Negativtest) |
| Marker B | `CONTRADICTS`-Evidence-Verknüpfung (item↔evidence) | `CONTRADICTS_EVIDENCE_LINK`-Befund mit `item_ids`={item}, `evidence_ids`={ev}, `context_evidence_ids`≥{ev} |
| Marker B | `SUPPORTS`/`CONTEXT`-Verknüpfungen | kein Befund (Negativtest) |
| Marker-Trennung | ein Item ist gleichzeitig Endpunkt einer aktiven `CONTRADICTS`-Relationship und besitzt eine `CONTRADICTS`-Evidence-Verknüpfung | zwei getrennte Befunde mit unterschiedlicher `detection_basis` und Bezugsstruktur (Marker A: Item-Paar + Relationship; Marker B: Item + Evidence) |
| Regel | externe Regel mit Treffer auf 3 Items | `EXTERNAL_RULE`-Befund mit `rule_id`/`rule_version`, `item_ids` kanonisch sortiert |
| Regel | Regel ohne Treffer | keine Findings |
| Regel | Regel mit mehreren Treffern | mehrere Findings, sortiert |
| Regel | `item_ids`/`relationship_ids`/`evidence_ids` unsortiert oder dupliziert übergeben | kanonische Sortierung/Deduplizierung im Bericht |
| Regel | Regel A und Regel B mit identischem Finding-Inhalt | beide bleiben (unterschiedliche Provenienz) |
| Regel | dieselbe Regel liefert dasselbe Finding zweimal | einmal im Bericht (Regel-Ebenen-Dedup) |
| Regel | Regel + Marker auf denselben Items | beide Befunde bleiben unterscheidbar |
| Regel-Vertrag | `conflict_kind=EXPLICIT_CONTRADICTION_MARKER` von Regel | `ValidationError` |
| Regel-Vertrag | `rule_version=True` oder `rule_version="1"` | `ValidationError` |
| Regel-Vertrag | `explanation=""` oder nur Whitespace in erfolgreich konstruiertem `RuleFinding` | `ValidationError` |
| Regel-Ausführung | `TypeError` beim Konstruieren von `RuleFinding` (z. B. fehlendes Pflichtfeld) innerhalb `evaluate` | `RuleEvaluationError` — kein nachträglicher Finding-Validierungsfehler |
| Regel-Vertrag | ID-Felder als `list` oder `str` statt `tuple` übergeben; `str`-Elemente in ID-Listen; `bool`/Subklassen wo `int`/`str` verlangt | `ValidationError` — keine Typkonvertierung, String nie als ID-Iterable |
| Regel-Vertrag | doppelte `rule_id` — auch mit unterschiedlicher `rule_version` | `ValidationError` |
| Regel-Materialisierung | `rules` nicht iterierbar oder Generator wirft während `tuple(rules)` | `ValidationError`, keine Regelvalidierung, keine Teilresultate |
| Regel-Materialisierung | `rules` ist Generator, Materialisierung erfolgreich, dann Validierung | Regeln genau einmal materialisiert; Ausführung nur nach vollständiger Validierung |
| Regel-Registrierung | Regelobjekt mit `rule_id`/`rule_version` als Property, die bei jedem Zugriff andere Werte liefert | Provenienz und Sortierung verwenden die einmalig registrierten Werte; `evaluate` wird über die registrierte Referenz aufgerufen |
| Regel-Registrierung | `rule_id`/`rule_version`/`evaluate`-Property wirft Exception beim Zugriff; `evaluate` nicht-aufrufbar; `rule_id` Whitespace-only | jeweils `ValidationError` — vor Snapshot-Laden, vor jeder Regelausführung |
| Fehlerpriorität | unbekannte Task **und** ungültige Regel gleichzeitig | `ValidationError` (Regel) — Regelprüfung erfolgt vor dem Datenbankzugriff |
| Regel-Ausführung | `evaluate` wirft beliebige Exception | `RuleEvaluationError` mit registrierter `rule_id`/`rule_version`, ursprüngliche Exception als Ursache erhalten, keine Teilresultate |
| Regel-Ausführung | `evaluate` wirft / gibt Nicht-Iterierbares / Generator wirft nach Yield | `RuleEvaluationError`, keine Teilresultate |
| Ergebnisinvariante | `conflict_kind`/`detection_basis`-Kombinationen außerhalb der Tabelle in 2.2; Marker-Finding mit `rule_id`/`rule_version` gesetzt; Regel-Finding mit `rule_id=None` | ausgeschlossen durch Core-Erzeugung — Marker setzen Felder fest, Regel-Findings erhalten `EXTERNAL_RULE` + gesetzte IDs |
| Ergebnisinvariante | zwei Findings derselben Regel+Version, die nach Kanonisierung (Sortierung/Deduplizierung der ID-Tupel) identische Felder haben, aber mit unterschiedlicher Eingabereihenfolge ankamen | exakt ein Befund (kanonische Deduplizierung, Abschnitt 9 Schritt 4) |
| Ergebnisinvariante | zwei Findings mit identischen `conflict_kind`/`detection_basis`/IDs/`rule_id`/`rule_version`, aber **unterschiedlichen** `explanation` — in umgekehrter Reihenfolge von der Regel geliefert | identischer Report: `explanation` ist letztes Sortierkriterium, keine Abhängigkeit von Lieferreihenfolge |
| Referenzprüfung | Finding referenziert Geister-Item/Relationship/Evidence | `ValidationError` — Regel-Ausgabe-Vertrag verletzt |
| Referenzprüfung | `relationship_ids` enthält REVOKED-Relationship | `ValidationError` |
| Referenzprüfung | `relationship_ids` enthält Relationship, deren Endpunkt nicht in `item_ids` | `ValidationError` |
| Referenzprüfung | `evidence_ids` enthält Evidence, die nicht zur Task gehört oder nicht existiert | `ValidationError` |
| Referenzprüfung | `evidence_ids` enthält Task-Evidence ohne Verknüpfung zu `item_ids` (Abschnitt 8.3) | zulässig, kein Fehler — Core prüft nur Existenz/Task-Zugehörigkeit |
| Snapshot-Integrität | korrupte Projektion (fehlender Endpunkt, Lifecycle-Widerspruch, REVOKED-Schaden, kaputter Link) | `IntegrityViolation`, keine stillen Filter |
| Snapshot-Integrität | `context`-Parameter falschen Typs oder kein `HistoricalContextObject` | `ValidationError` (Parameterfehler), wie Phase 5 |
| Snapshot-Integrität | `HistoricalContextObject` mit korrektem Typ, aber beschädigtem Inhalt (Cursor-Invarianten aus 8.1 verletzt, fehlende Felder/Attribute, strukturelle Snapshot-Verstöße) | `IntegrityViolation` |
| Fehler | unbekannte Task | `TaskNotFound` |
| Determinismus | gleiche Eingaben, andere Einfügereihenfolge (Items/Relationships/Links/Regelreihenfolge) | identischer `ConflictReport` |
| Snapshot | paralleler Commit während `analyze_conflicts` | ein konsistenter Read-Snapshot (Phase-5-Muster-Test) |
| Unveränderlichkeit | Regel mutiert ihre Eingabe (inkl. verschachtelte `metadata`) | nachfolgende Regeln und kanonische Grundlage unverändert; Finding-Validierung gegen Original |
| Historisch | Analyse auf `HistoricalContextObject` vor/nach aktuellen Änderungen | identisches Ergebnis; kein aktueller Datenzugriff |
| Normalisierung | gleicher fachlicher Zustand einmal als aktuelle Projektion, einmal als `HistoricalContextObject` | identische kanonische Repräsentation → identische Findings; `snapshot_source` unterscheidet sich, `snapshot_sequence` bildet den jeweils ausgewerteten Zustand ab |
| Provenienz | `analyze_conflicts` auf Task mit `last_event_seq=N` | `snapshot_source="projection"`, `snapshot_sequence=N` (aus demselben Read-Snapshot) |
| Provenienz | `analyze_historical_conflicts` auf Context mit `as_of_sequence=M` | `snapshot_source="event_log"`, `snapshot_sequence=M` |
| Marker-Erklärung | Marker A mit mehreren `relationship_ids` und Items in umgekehrter Einfügereihenfolge | `explanation` enthält sortierte Item-IDs und sortierte Relationship-IDs — identischer Text bei gleicher Datenlage |
| Snapshot-Daten | verschachtelter `metadata`-Wert enthält `NaN` | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | verschachtelter `metadata`-Wert enthält `Infinity` bzw. `-Infinity` | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | `metadata` enthält dict mit Nicht-`str`-Schlüssel | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | `metadata` enthält verschachtelt nicht unterstütztes Objekt (z. B. Funktion in tiefer List) | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | zirkuläre `list` in `metadata` | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | zirkuläres `dict` in `metadata` | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | Subklasse eines erlaubten Builtin-Typs (z. B. `str`-Subklasse, `dict`-Subklasse, `float`-Subklasse) | `IntegrityViolation` vor erster Regelausführung |
| Snapshot-Daten | mehrfach referenzierte, aber **nicht** zyklische Liste/dict in `metadata` (geteilte Referenz außerhalb des Rekursionspfads) | **zulässig** — kein Zyklus, kein `IntegrityViolation` |
| Read-only | Analyse wiederholt | keine Events, Projektionen, Idempotency-Records verändert |
| False-Positive | leere Task, nur `SUPPORTS`/`CONTEXT`-Verknüpfungen, Regel ohne Treffer | leerer `findings`-Tuple, gültiger Report |

## 11. Abnahmekriterien

1. Jeder Konflikthinweis besitzt `explanation` (nicht leer; bei Markern Core-Standardtext, bei Regeln Pflichttext) und vollständige Provenienz (`detection_basis`, IDs, `rule_id`/`rule_version` wo zutreffend).
2. Keine implizite Wahrheitseinschätzung: `CONTRADICTS`-Marker und `POTENTIAL_INCOMPATIBILITY`-Befunde behaupten keine tatsächliche Unvereinbarkeit; der Report enthält keine Wertung.
3. Keine Mutation: keine Events, keine Statusänderungen, keine persistierten Objekte — read-only wie Phase 5.
4. **Core-Garantie:** Bei identischer kanonischer Snapshot-Grundlage und identischen Regelergebnissen erzeugt der Core denselben normalisierten, deduplizierten und sortierten Report — unabhängig von Eingabereihenfolgen. **Externer Regelvertrag (nicht Core-garantiert):** Die Regelimplementierung ist dafür verantwortlich, bei gleicher Eingabe dieselben Findings zu liefern; diese Eigenschaft ist dokumentiert (Abschnitt 4.1/4.2), wird vom Core aber nicht technisch erzwungen.
5. Aussagequalitäten unterscheidbar: `conflict_kind` und `detection_basis` sind getrennte, sortierte Felder; Marker und Regel werden nie verschmolzen; `evidence_ids` (Ursache) und `context_evidence_ids` (Kontext) sind getrennt.
6. Isolation: historische Analysen lesen ausschließlich den Context; aktuelle Analysen genau einen Read-Snapshot.
7. Keine Regression: Phase-1–5-Tests unverändert grün; `get_potential_impact_candidates()` und Phase-5-APIs unverändert.
8. Regel-Isolation: Eine Regel kann die gemeinsame Grundlage nicht verändern; nachfolgende Regeln sehen den unveränderten Zustand.

## 12. Offene Designentscheidungen

**Durch Review entschieden (nicht mehr offen):**

- D1 `CONTRADICTS`-Evidence-Verknüpfungen als Marker-Quelle → **ja**, mit eigener Bezugsstruktur (Abschnitt 6.2, Marker B).
- D3 Fehlerklassen-Mapping → **festgelegt** in Abschnitt 7 (`ValidationError`/`IntegrityViolation`/`RuleEvaluationError`).
- D7 `explanation` → **Pflicht** für alle Findings; Core-Standardtext nur für Marker.
- D2 Regel-Schnittstelle → **entschieden:** `Protocol` mit `rule_id`, `rule_version`, `evaluate` (Abschnitt 4.2). Keine Callable-Variante, keine Basisklasse.
- D4 Umfang der Regel-Eingabe → **entschieden:** fachliche Projektion mit expliziten Feld-Whitelists (Abschnitt 4.1) — `content`/`metadata`/`evidence.provenance` ja, Audit-Felder und `ContextProvenance` nein. Keine reduzierte Ansicht, aber auch keine blinden „vollständigen" Dicts.
- D5 `ContextObject` (Phase 3) als zusätzliche Quelle → **entschieden: nein in Phase 6.** Nur `task_id`-Pfad (`analyze_conflicts`) und `HistoricalContextObject`-Pfad (`analyze_historical_conflicts`); ein `ContextObject`-Pfad kann später symmetrisch ergänzt werden, ohne den Vertrag zu brechen.
- D6 Task- vs. Item-bezogene Analyse → **entschieden: task-weit ohne `item_id`-Filter** (Abschnitt 6.1). Kein Filterparameter in Phase 6.
- D8 `deepcopy`-Kosten → **entschieden: akzeptieren.** O(Snapshotgröße × Regelanzahl) ist für erwartete Task-Größen unkritisch; Lazy-/Shared-Immutable-Alternativen sind komplexer und nicht erforderlich. Bei konkretem Performance-Bedarf neu bewertbar, ohne den Vertrag zu ändern.

**Damit sind alle Designentscheidungen geschlossen; es verbleiben keine offenen Punkte.**

## 13. Untersuchungsnachweis

Untersucht wurden:

- `AGENTS.md`;
- `docs/rsm-phase-0-final.md` bis `docs/rsm-phase-5-draft.md` (relevante Abschnitte: Relationship-/Evidence-Semantik Phase 2, Context-Aufbau Phase 3/4, Analyse- und Integrationsmuster Phase 5);
- `rsm/models.py` (`ContextSnapshot`, `ContextTask`, `ContextItem`, `ContextEvidence`, `ContextItemEvidence`, `ContextRelationship`, `ContextProvenance`, `HistoricalContextObject`, `EvidenceRelation`);
- `rsm/core.py` (`_read_transaction`, `_task`, `_item`, `_evidence`, `_relationship`, `_validate_analysis_relationships`, `_run_analysis`, `analyze_historical_context`, `link_evidence`, `get_potential_impact_candidates`);
- `rsm/traversal.py`, `rsm/errors.py`, `rsm/storage.py` (Schema: `relationships`, `item_evidence`, `events`-Constraints);
- `tests/test_phase5.py` (Muster für Snapshot-, Integrity- und History-Tests).

## 14. Abgrenzungs- und Konsistenzprüfung

- Keine Kollision mit Phase-1–5-Verträgen: Phase 6 ist rein additiv (neue Modelle, neue Kernmodule, neue Fassaden); keine bestehenden Signaturen geändert.
- Die Vier-Kategorien-Kritik (Abschnitt 2.1) bleibt die zentrale Designkorrektur: Kategorien sind **Ergebnisvokabular**, keine Erkennungsmechanismen; „strukturelle Inkonsistenz" als Datenfehler bleibt `IntegrityViolation`, nicht Conflict-Befund.
- `CONTRADICTS`-Semantik bleibt unberührt: Marker ja, Auflösung nein. Relationship- und Evidence-Link-Marker behalten unterschiedliche Bezugsstrukturen.
- Die Regel-Schnittstelle ist bewusst klein (Protocol + isolierte Frozen Input/Findings); keine Regelsprache, kein Interpreter, kein Plugin-Framework.
- Die Unveränderlichkeit wird durch **Kopier-Isolation pro Regel** erreicht, nicht durch tiefes Einfrieren — einfacher, mit der dokumentierten JSON-Kompatibilitäts-Voraussetzung (Abschnitt 3.2).
- `evidence_ids` (Ursache) und `context_evidence_ids` (Kontext) sind getrennte Felder; keine pauschale Evidenz-Aggregation als „Auslöser".
