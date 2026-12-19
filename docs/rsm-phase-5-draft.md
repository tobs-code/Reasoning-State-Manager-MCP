# RSM Phase 5 – Dependency & Impact Analysis

## 1. Ziel und Abgrenzung

Phase 5 definiert read-only Analysen auf einem konsistenten RSM-Zustand. Sie ermitteln strukturelle Erreichbarkeit über Relationships und mögliche direkte oder transitive Betroffenheit. Die Analyse trifft keine Aussage über Wahrheit, Priorität, tatsächliche Auswirkungen oder erforderliche Maßnahmen.

**Status:** Designentwurf, nicht freigegeben; überarbeitete Fassung zur separaten Review.

**BELEGT:** Phase 2 speichert Relationships unveränderlich nachvollziehbar und bietet bereits direkte Impact Candidates. Phase 3 liefert aktuelle Context-Snapshots; Phase 4 liefert historische Zustände aus einem Eventpräfix.

**ABLEITUNG:** Dependency Analysis und Impact Analysis sind fachlich getrennte Operationen. Dependency Analysis folgt den Kanten in ihrer fachlichen Abhängigkeitsrichtung; Impact Analysis folgt den Kanten in der Richtung möglicher Betroffenheit.

## 2. Ausgangslage und bestehende Semantik

Relationships besitzen eine stabile ID, eine eigene Version und einen Lifecycle `ACTIVE`/`REVOKED`. Phase 2 definiert:

- `DEPENDS_ON` und `REQUIRES` als gerichtete Relationship-Typen;
- `source_item_id` hängt vom `target_item_id` ab;
- `RELATES_TO` und `CONTRADICTS` als symmetrische, kanonisch gespeicherte Beziehungen;
- widerrufene Relationships werden nicht als aktive Kanten verwendet;
- Selbstbeziehungen sind unzulässig;
- Relationship-Änderungen bleiben innerhalb ihrer Beziehungsklasse.

BELEGT: `rsm/core.py:get_potential_impact_candidates()` liefert für ein Item ausschließlich direkte, unmittelbare Kandidaten aus aktiven Relationships, exakt vier Felder pro Ergebnis (`affected_item_id`, `relationship_id`, `changed_item_role`, `impact_kind`) und deterministische Sortierung nach `(affected_item_id, relationship_id)`. Phase-2-Spezifikation Abschnitt 10.2 definiert die vier Felder, `changed_item_role` (`source`/`target` bei gerichteten Typen, `endpoint` bei symmetrischen Typen), `impact_kind` (`POTENTIAL_DIRECT_CANDIDATE`), die Auswahlregeln, das Sortierkriterium und die ausschließliche Nutzung aktiver Relationships.

**BELEGT (Widerspruch geklärt):** Die Eindeutigkeit dieser vier Felder gilt für `get_potential_impact_candidates()`. Für die Graph-Analysen ist ein eigenes Ergebnisformat definiert (Abschnitt 6); dort werden die vier Phase-2-Felder nicht als Kombination geführt. `get_potential_impact_candidates()` bleibt eine Operation ohne Tiefengrenze, ohne `max_nodes`, ohne `complete` und ohne Pfaddaten. Sie ist die einzige direkte aktuelle Analyse ohne `AnalysisResult` und liefert unverändert eine Liste von Dictionaries mit exakt vier Feldern pro Eintrag. Die historische Fassade `analyze_historical_context(..., analysis="direct_impact")` gibt ebenfalls die bestehende Vier-Felder-Liste zurück, berechnet ausschließlich aus den aktiven Relationships des übergebenen Contexts; sie ändert diese Operation nicht. Alle übrigen Analysen liefern `AnalysisResult`.

## 3. Fachliche Definition der Operationen

### 3.1 Direkte Dependencies

Die direkte Dependency-Menge eines Items enthält die unmittelbar von ihm abhängigen Ziel-Items:

- nur aktive `DEPENDS_ON`- und `REQUIRES`-Relationships;
- wenn `source_item_id == start_item_id`, ist `target_item_id` eine direkte Dependency;
- wenn das Startitem nur Ziel einer solchen Relationship ist, wird die Quelle nicht als Dependency ausgegeben;
- `RELATES_TO` und `CONTRADICTS` sind keine Dependencies.

`DEPENDS_ON` und `REQUIRES` haben für die strukturelle Traversierung dieselbe Richtung. In den transitiven Ergebnisdataclasses wird kein zusätzliches Relationship-Typ-Feld geführt; der verwendete Relationship-Pfad ist über die Relationship-IDs nachvollziehbar. `relationship_id` und `relation_type` sind in den transitiven Ergebnissen nicht als separates Einzelfeld vorhanden; `relation_type` wird für die Kantenwahl im Algorithmus verwendet, in der Ergebnisdarstellung aber nicht ausgegeben (Abschnitt 6). Die Analyse behauptet nicht, dass `REQUIRES` erfüllt sein muss.

### 3.2 Transitive Dependencies

Die transitive Dependency-Menge folgt wiederholt der Richtung `source -> target` für aktive gerichtete Dependency-Relationships. Das Ergebnis enthält jedes erreichbare Item höchstens einmal. Das Startitem wird nicht als eigenes Ergebnis ausgegeben, auch wenn ein beschädigter Graph einen Zyklus enthalten sollte.

**ABLEITUNG:** Die Analyse beschreibt Erreichbarkeit, nicht logische oder fachliche Notwendigkeit.

### 3.3 Direkte Impact Analysis

Die direkte Impact-Operation muss die bestehende Phase-2-Semantik unverändert verwenden und bleibt die direkte Phase-2-Operation ohne `AnalysisResult`; sie liefert weiterhin exakt ihre vier bestehenden Felder.

- `DEPENDS_ON`/`REQUIRES`: nur das Source-Item wird gemeldet, wenn das geänderte Item das Target ist;
- bei Änderung des Source-Items wird nicht automatisch das Target gemeldet;
- `RELATES_TO`/`CONTRADICTS`: der jeweils andere Endpunkt wird gemeldet;
- nur aktive Relationships;
- Ausgabe exakt mit den bestehenden vier Feldern (ohne Grenzen, ohne `complete`/Pfaddaten; Abschnitt 5).
- Sie liefert kein `AnalysisResult` und wird nicht in `AnalysisResult` umgewandelt.

Die historische Fassade `analyze_historical_context()` bietet für `direct_impact` eine eigene Variante mit identischer Vier-Felder-Struktur, berechnet ausschließlich aus den aktiven Relationships des übergebenen Contexts; das ist keine Änderung dieser Operation (Abschnitt 5 und 8).

### 3.4 Transitive Impact Analysis

Die transitive Impact-Analyse erweitert die direkte Betroffenheitsrichtung strukturell:
- bei `DEPENDS_ON` und `REQUIRES` wird vom geänderten Target entgegen der gespeicherten Richtung zu den Source-Items traversiert;
- bei `RELATES_TO` und `CONTRADICTS` wird zum jeweils anderen Endpunkt traversiert;
- widerrufene Relationships werden ignoriert;
- direkt und indirekt erreichbare Items werden dedupliziert;
- die Analyse bewertet nicht, ob die Auswirkung tatsächlich eintritt.

Der Startitem ist dabei nur Eingabe und wird nicht als eigener Treffer ausgegeben. Die Richtung des Startitems ist nicht eine zusätzliche Spalte, sondern entscheidet darüber, welche Nachbarkante als Schritt in den Pfad zählt. Transitive Impact-Ergebnisse verwenden ein eigenes Ergebnisformat mit `affected_item_id`, Distanz und genau einem kanonischen Pfad (Abschnitt 6). Die direkte Phase-2-Operation bleibt unverändert und liefert weiterhin exakt ihre vier bestehenden Felder.

## 4. Traversierungsregeln

1. Startitem validieren; es ist Eingabe, wird nicht als Ergebnis ausgegeben und zählt als besuchter Knoten der Distanzstufe 0.
2. Ergebnis-Traversierung: BFS schichtweise durchführen. Nur bestätigte Knoten werden als Ergebnisse ausgegegeben und nur sie werden regulär expandiert, und zwar solange die Grenzen weitere Bestätigungen zulassen; bestätigte Knoten, deren Expansion nur Ergebnisse jenseits der Grenzen liefern würde, werden nicht mehr regulär expandiert. Nicht bestätigte Kandidaten werden weder ausgegeben noch regulär expandiert. Pro Stufe werden alle Kandidaten für die nächste Distanzstufe gesammelt.
3. Pro Zielitem wird innerhalb der Stufe genau ein kanonischer Pfad bestimmt: die Distanz ist innerhalb der Stufe konstant; bei mehreren Pfaden entscheidet lexikografisch `path_item_ids`, danach `path_relationship_ids`. Kandidaten, deren Zielitem bereits in einer früheren Stufe bestätigt wurde oder das Startitem ist, werden verworfen; sie erzeugen weder Ergebnisse noch Unvollständigkeit.
4. Die gesamte Kandidatenmenge der Stufe wird global deterministisch sortiert: `(distance, path_item_ids, path_relationship_ids, item_id)` — bei Impact-Analysen bezeichnet `item_id` das Ergebnisfeld `affected_item_id`. Die Auswahl hängt nicht von der Reihenfolge der expandierten Elternknoten, der Datenbankabfrage oder der Queue ab.
5. Danach wird die verbleibende `max_nodes`-Kapazität auf die sortierte Menge angewendet (Abschnitt 9): Kandidaten werden in dieser Reihenfolge übernommen, bis die Kapazität erschöpft ist. Nicht übernommene, noch nicht besuchte erreichbare Kandidaten werden nicht bestätigt und nicht expandiert; ihre Ausschließung setzt `complete=False` unmittelbar und dauerhaft — die Grenzprüfung muss diesen Fall nicht erneut entdecken.
6. Erst nach dieser Festlegung werden die bestätigten Pfade als Ergebnisse der Stufe übernommen und die Stufe expandiert. Nach Abschluss einer Stufe werden ihre Ergebnisse nicht mehr durch später gefundene Pfade ersetzt: spätere Stufen liefern nur längere Pfade, und alle Pfade gleicher Länge wurden bereits innerhalb der Stufe ausgetragen.
7. Fortfahren bis zur Erschöpfung der Stufen oder bis eine explizite Grenze (`max_depth` begrenzt die Distanz der bestätigten Ergebnisse, `max_nodes` die Anzahl bestätigter Knoten; Abschnitt 9) weitere Bestätigungen verhindert.

**Grenzprüfung (`complete`):** Die Ergebnis-Traversierung stoppt an den expliziten Grenzen; sie wird nicht fortgesetzt, um unerfasste Erreichbarkeit zu finden. `complete=False` hat zwei unabhängige Ursachen: (1) Die `max_nodes`-Auswahl hat erreichbare Kandidaten ausgeschlossen (Regel 5); dies wird bei der Auswahl festgestellt und dauerhaft gehalten. (2) Die Grenzprüfung findet unter den bestätigten Knoten (einschließlich des Startitems) mindestens einen mit einem aktiven, für die jeweilige Analyse relevanten Nachbarn, der nicht bestätigt ist. Die Prüfung umfasst die analyse-relevanten aktiven Nachbarschaften sämtlicher bestätigter Knoten und ist nicht auf die letzte BFS-Stufe oder den zuletzt bestätigten Knoten beschränkt. Ein bestätigter Knoten, dessen gesamte analyse-relevante aktive Nachbarschaft während der regulären Expansion vollständig als Kandidaten verarbeitet wurde, darf übersprungen werden, weil sein Beitrag zum Prüfergebnis bereits feststeht — ein etwaiger unbestätigter Kandidat seiner Nachbarschaft hätte die Ursache (1) bereits ausgelöst. Alle übrigen bestätigten Knoten — insbesondere solche, deren Expansion durch `max_depth` oder `max_nodes` unvollständig blieb — müssen geprüft werden; bei gleichzeitig wirksamen `max_depth`- und `max_nodes`-Grenzen sind die Nachbarschaften sämtlicher bestätigten Knoten zu berücksichtigen, deren Expansion unvollständig blieb. Ein einziger aktiver, analyse-relevanter und unbestätigter Nachbar genügt für `complete=False`; sobald er festgestellt wird, ist das Ergebnis eindeutig und eine vollständige weitere Traversierung ist nicht erforderlich (Short-Circuit). Die Prüfung verwendet dieselbe Kantenrichtung und dieselben aktiven Relationship-Typen wie die Analyse; sie bestätigt keine zusätzlichen Knoten und erzeugt keine Ergebnisse und prüft die durch die `max_nodes`-Auswahl bereits festgestellten Ausschlüsse nicht erneut. Bereits bestätigte Items und Zykluskanten lösen keine Unvollständigkeit aus; ist weder Ursache (1) noch Ursache (2) eingetreten, ist `complete=True`, auch wenn eine Grenze erreicht wurde.

Die Kanonisierung erfolgt innerhalb jeder Distanzstufe: Alle Kandidaten für dasselbe Zielitem konkurrieren um genau einen kanonischen Pfad; innerhalb einer Stufe ist `distance` konstant, entscheidend sind die lexikografischen Vergleiche von `path_item_ids` und `path_relationship_ids`. Die Ergebnisliste wird dagegen nach `(distance, item_id, path_item_ids, path_relationship_ids)` beziehungsweise `(distance, affected_item_id, path_item_ids, path_relationship_ids)` sortiert; dies ist die Ausgabereihenfolge und nicht die Grundlage der `max_nodes`-Auswahl. Die Iteration über Kanten und Nachbarn ist dabei stabil sortiert, beeinflusst das Ergebnis aber nicht. Bestätigte Ergebnisitems einschließlich des Startitems bilden die besuchten Knoten; Kanten auf sie erzeugen keine neuen Kandidaten.

Zyklen werden durch die Menge besuchter Items erkannt: Kanten auf bereits bestätigte Items — einschließlich des Startitems — erzeugen keine neuen Kandidaten, keine Ergebnisse und keine Unvollständigkeit. Ein Zyklus ist kein fachlicher Konflikt und verändert die Struktur nicht. Das Startitem wird nie als eigener Treffer ausgegeben, auch wenn ein Zyklus es erreichbar macht.

**ABLEITUNG:** BFS mit einheitlichen Kantenkosten liefert den kürzesten strukturellen Pfad; die stufenweise Kanonisierung liefert zusätzlich den kanonischen Pfad bei gleicher Länge und ist stabil gegenüber Implementierungsdetails und Datenbankreihenfolge. Nach Abschluss einer Stufe sind die bestätigten Pfade final.

## 5. Vorgeschlagene öffentliche Schnittstelle

Der Algorithmus ist um einen reinen Traversal-Kern (Abschnitt 4) strukturiert; dieser Kern ist eine interne, klar abgegrenzte Funktion und keine öffentliche API. Er enthält keine SQLite-Abhängigkeit, keine I/O-Ausgabe und keine Zeit-/Zufallsabhängigkeit. Die Kanonisierung von `RELATES_TO`/`CONTRADICTS`-Endpunkten, die kanonische Symmetriebehandlung, die Kantenwahl pro Typ und die Startrichtung werden als Funktionsargumente übergeben (typ: `source → target` gerichtet, beidseitig symmetrisch, Impact-Reverse für Dependency-Kanten). Die Ergebnisfassade ist `AnalysisResult` (Abschnitt 6).

Für historische Zustände gibt es eine einzige zusätzliche öffentliche Fassade, damit keine vier nahezu identischen Context-Varianten entstehen:

```python
analyze_historical_context(
    *, context: HistoricalContextObject, item_id: str,
    analysis: Literal["direct_dependencies", "transitive_dependencies", "direct_impact", "transitive_impact"],
    max_depth: int | None = None,
    max_nodes: int | None = None,
) -> AnalysisResult | list[dict[str, Any]]
```

Sie validiert den historischen Context und delegiert an denselben SQLite-unabhängigen Graph-Algorithmus. Für `direct_dependencies`, `transitive_dependencies` und `transitive_impact` liefert sie `AnalysisResult`; für `direct_dependencies` gilt dabei dieselbe Tiefen-1-Semantik wie bei `get_direct_dependencies()`. Für `direct_impact` liefert sie eine Liste von Dictionaries mit denselben vier Feldern wie `get_potential_impact_candidates()` (`affected_item_id`, `relationship_id`, `changed_item_role`, `impact_kind`), berechnet ausschließlich aus den aktiven Relationships des übergebenen Contexts. `max_depth` und `max_nodes` gelten nicht für `direct_dependencies` und `direct_impact`; Werte ungleich `None` sind `ValidationError`. Sie lädt keine aktuellen Daten. Die Graphfunktion und ihre Adapter bleiben intern.

### Direkte Dependencies

```python
get_direct_dependencies(
    *, task_id: str, item_id: str
) -> AnalysisResult
```

Die direkte Dependency-Analyse ist die Variante mit maximaler Tiefe 1 im selben Algorithmus (`max_depth=1`): Das Startitem hat Distanz 0 und wird nicht ausgegeben; jede unmittelbare Dependency hat Distanz 1 und genau einen kanonischen Pfad. `results` enthält genau die direkten Dependencies. `complete` folgt der allgemeinen Regel (Abschnitt 9): Es ist `False`, sobald über die direkten Dependencies hinaus weitere Items erreichbar sind, und `True`, wenn die erreichbare Graphstruktur auf die direkten Dependencies beschränkt ist. `get_direct_dependencies()` ist eine konkrete Fassade ohne `max_depth`/`max_nodes`-Parameter und führt keine eigene Rückgabetyp-Familie ein; sie liefert dasselbe `AnalysisResult`.

### Transitive Dependencies

```python
get_transitive_dependencies(
    *, task_id: str, item_id: str,
    max_depth: int | None = None,
    max_nodes: int | None = None,
) -> AnalysisResult
```

### Direkte Auswirkungen

Diese Operation muss die bestehende direkte Phase-2-Semantik abbilden. Die öffentliche Signatur bleibt die bestehende ohne Tiefengrenze und ohne Context-Parameter:

```python
get_potential_impact_candidates(
    *, item_id: str, relation_types: Iterable[str] | None = None
) -> list[dict[str, Any]]
```

Sie liefert exakt die vier Felder pro Ergebnis, ist read-only und ohne `max_depth`/`max_nodes`/`complete`/Pfadangaben. Diese Grenz-/Vollständigkeits- und Pfadsemantik gilt ausschließlich für die Analysen mit `AnalysisResult` (Abschnitt 6); eine Umbenennung oder Ersetzung der Operation ist nicht Teil dieser Spezifikation.

### Transitive Auswirkungen

```python
get_transitive_impact(
    *, task_id: str, item_id: str,
    max_depth: int | None = None,
    max_nodes: int | None = None,
) -> AnalysisResult
```

Gemeinsame Regeln:

- unbekannte Task → `TaskNotFound`;
- unbekanntes Item innerhalb einer bekannten Task → `ItemNotFound`;
- fremdes Item (nicht in der betrachteten Task): `ItemNotFound`; die Task-Isolation wird über den expliziten `task_id`-Parameter durchgesetzt (nach Abschnitt 8 wird die historische Fassung ausschließlich aus dem Context gespeist);
- ungültige Grenzwerte → `ValidationError`;
- beschädigte Relationships oder inkonsistente Context-Daten → `IntegrityViolation`;
- terminale Items werden nicht automatisch ausgeschlossen;
- keine Schreiboperationen.

Alle öffentlichen Analysen dieses Abschnitts liefern `AnalysisResult` (Abschnitt 6) — mit einer Ausnahme: die direkte Impact-Analyse liefert die unveränderte Liste mit vier Feldern pro Ergebnis. Das betrifft `get_potential_impact_candidates()` und `direct_impact` der historischen Fassade; beide verwenden dieselbe Vier-Felder-Struktur, die historische Variante ausschließlich aus dem Context.

## 6. Ergebnisobjekt und -dataclasses

Für die Graph-Analysen mit `AnalysisResult` ist ein Ergebnis pro erreichbarem Item sinnvoller als ein Ergebnis pro Pfad, weil Zyklen und mehrere Pfade sonst redundante Ausgaben erzeugen. Ein Ergebnis repräsentiert genau ein eindeutig erreichbares Item und enthält genau einen kanonischen kürzesten Pfad. Einzelne Relationship-Felder (`relationship_id`, `relation_type`) und `changed_item_role` sind in den transitiven Ergebnisdataclasses nicht zusätzlich enthalten, weil ihre Bedeutung bei mehrstufigen Pfaden nicht eindeutig wäre.

```python
@dataclass(frozen=True)
class DependencyResult:
    item_id: str
    distance: int
    path_item_ids: tuple[str, ...]
    path_relationship_ids: tuple[str, ...]
```

```python
@dataclass(frozen=True)
class ImpactResult:
    affected_item_id: str
    distance: int
    path_item_ids: tuple[str, ...]
    path_relationship_ids: tuple[str, ...]
```

```python
from typing import Literal, NamedTuple

class AnalysisResult(NamedTuple):
    """Unveränderliches Ergebnisobjekt für Dependency- und Impact-Graph-Analysen (Abschnitt 6)."""
    analysis_id: Literal["dependencies", "impact"]
    start_item_id: str
    results: tuple[DependencyResult | ImpactResult, ...]
    complete: bool
```

- `analysis_id` unterscheidet Dependency- von Impact-Analyse; `start_item_id` ist bei beiden das Ausgangs- bzw. geänderte Item.
- `results` ist die Ergebnisfolge (ein Eintrag pro erreichbarem Item, kanonisch und nach Abschnitt 4 sortiert).
- `complete` beschreibt die Vollständigkeit nach Abschnitt 9.
- `DependencyAnalysis` und `ImpactAnalysis` entfallen; die Item-Namen bleiben ausschließlich in `DependencyResult`/`ImpactResult` (unterscheiden sich nur im Feldnamen) und in `start_item_id`.
- `path_item_ids` enthält das Startitem und alle nachfolgenden Items bis einschließlich des Zielitems; `path_relationship_ids` enthält die verwendeten Relationship-IDs in derselben Schrittfolge. Es gilt immer `len(path_item_ids) == len(path_relationship_ids) + 1`; `distance` entspricht `len(path_relationship_ids)`.
- Der Startpunkt ist bei jeder Analyse das übergebene `item_id` — auch bei Impact-Analysen, bei denen `affected_item_id` den Endpunkt des Pfads bezeichnet. Der lexikografische Vergleich erfolgt über die vollständigen Tupel mit normaler String-Sortierung und ist die Grundlage der Kanonisierung und `max_nodes`-Auswahl aus Abschnitt 4.
- Das Objekt ist unveränderlich (`NamedTuple`) und wird direkt von den öffentlichen Fassaden zurückgegeben; es gibt keinen zusätzlichen öffentlichen Wrapper. `get_direct_dependencies()`, `get_transitive_dependencies()` und `get_transitive_impact()` liefern `AnalysisResult`; `analyze_historical_context(...)` liefert `AnalysisResult` für `direct_dependencies`, `transitive_dependencies` und `transitive_impact` sowie die Vier-Felder-Liste für `direct_impact`.

Das ist die einzige öffentliche Ergebnisfamilie für Dependency- und Impact-Graph-Analysen einschließlich `get_direct_dependencies()`; die Rückgabe ist ausschließlich das typisierte `AnalysisResult`-NamedTuple — kein untypisiertes Tupel und kein zusätzlicher Wrapper.

```text
affected_item_id
relationship_id
changed_item_role
impact_kind
```

Diese Felder gelten für die direkte Impact-Analyse: `get_potential_impact_candidates()` und `direct_impact` der historischen Fassade (Abschnitt 5). Sie sind nicht als Feldset der transitiven `DependencyResult`/`ImpactResult` definiert. Die direkte Phase-2-Rückgabe bleibt davon unberührt und typisiert als Liste von Dictionaries; sie wird nicht in `AnalysisResult` umgewandelt.

## 7. Determinismus und Integrität

Die Analyse arbeitet auf genau einem Read-Snapshot beziehungsweise auf einem explizit übergebenen historischen Context:

- aktuelle Analyse: Task, Items und Relationships aus einer SQLite-Read-Transaktion;
- historische Analyse: ausschließlich Items und Relationships aus dem übergebenen `HistoricalContextObject`;
- keine Kombination aktueller Items mit historischen Relationships;
- alle Relationships werden vollständig strukturell geprüft, unabhängig von ihrem Lifecycle-Status:
  - sie haben ein gültiges Schema, eine gültige Relation und einen gültigen Lifecycle-Status, Version und unveränderliche Felder gemäß Phase 2;
  - beide Endpunkte existieren im betrachteten Task-Context (aktuelle Projektion bzw. historisches Snapshot-Objekt);
  - Task-Isolation stimmt: die Relationship und beide Endpunkt-Task-IDs gehören zum betrachteten Task;
  - gerichtete Relationships haben ihre gespeicherte Richtung beibehalten, symmetrische Relationships sind kanonisch (`source_item_id < target_item_id`);
  - nicht strukturell gültige oder widersprüchliche Relationships werden nicht übersprungen, sondern als `IntegrityViolation` gemeldet;
- erst nach erfolgreicher Gesamtprüfung aller Relationships werden ausschließlich `ACTIVE` Relationships als Graphkanten verwendet;
- `REVOKED` Relationships werden nicht traversiert und liefern keine Kanten;
- beschädigte Daten werden nicht stillschweigend ignoriert.

**Historische Contexts (Phase 4):** Die Integritätsprüfung verwendet ausschließlich die im `HistoricalContextObject` übermittelten Items und Relationships. Es dürfen keine aktuellen Projektionen, keinen aktuellen Task und keine aktuellen Relationships nachgeladen oder als Fallback verwendet werden. Eine historische Relationship, die zum historischen Zeitpunkt nicht existierte, ist nicht Teil des übermittelten Snapshots und darf nicht nachgeladen werden. Die Trennung gilt auch für die Ergebnisse: ein historisches Ergebnis — `AnalysisResult` oder die Vier-Felder-Liste bei `direct_impact` — enthält ausschließlich Items und Kanten aus dem Context, keine aktuellen Projektionswerte.

Die Iteration über Kanten und Nachbarn ist stabil sortiert. `visited_item_ids` verhindert doppelte Ergebnisse und Zyklus-Schleifen; die schichtweise Kanonisierung nach Abschnitt 4 bestimmt den kanonischen Pfad. Der Algorithmus nimmt keine Rücksicht auf Item-Status, Evidence oder semantische Wahrheit.

## 8. Historische Analyse

Eine historische Analyse darf nur auf dem Zustand nach einer bestimmten Phase-4-Referenzsequenz laufen. Die Relationships des `HistoricalContextObject.snapshot` sind die alleinige Beziehungssicht.

- kein Nachladen aktueller Relationship-Projektionen;
- keine erneute Rekonstruktion aus einem anderen Watermark;
- die historische Referenzsequenz wird aus dem übergebenen Context übernommen und nicht als zusätzliches Ergebnisfeld geführt;
- das Ergebnis hat dieselbe Form wie bei aktuellen Analysen — `AnalysisResult` beziehungsweise die Vier-Felder-Liste für `direct_impact` — mit Daten ausschließlich aus dem Context;
- aktive und revoked Relationships werden nach dem historischen Zustand behandelt;
- eine Relationship, die historisch noch nicht existierte, darf nicht traversiert werden;
- eine Relationship, die historisch bereits revoked war, darf nicht traversiert werden.

Der übergebene `HistoricalContextObject` ist die Provenienz für historische Ergebnisse; ein zusätzlicher Snapshot-Typ ist nicht erforderlich. `as_of_sequence` ist ausschließlich Teil des Context-Objekts und wird nicht in die Ergebnisdataclasses wiederholt; die historische Referenz bleibt über den aufrufenden Context abrufbar.

## 9. Fehlerverhalten und terminale Items

Ein terminaler Status verändert die Graphsemantik nicht. Ein terminales Item kann Ausgangsitem, Dependency oder Impact-Kandidat sein, sofern eine aktive Relationship es strukturell verbindet. Die Analyse interpretiert den Status nicht und löst keine Kaskade aus.

Ein leerer Graph liefert eine leere, deterministische Ergebnisfolge. Ein unbekanntes Item ist kein leerer Graph, sondern ein typisierter Fehler.

Die Grenzen `max_depth` und `max_nodes` sind explizite API-Parameter: `None` bedeutet keine Grenze; `max_depth < 0` und `max_nodes < 1` sind `ValidationError`. `max_depth` ist die maximale Distanz der Ergebnisitems; `max_depth=0` traversiert keine Kanten und liefert eine leere Ergebnisfolge. `max_nodes` zählt den Startitem als besuchten Knoten; `max_nodes=1` erlaubt daher keine weiteren besuchten Knoten und entspricht im Ergebnis der Situation `max_depth=0`. Die `max_nodes`-Auswahl erfolgt deterministisch: pro Stufe wird zuerst kanonisiert, dann die gesamte Kandidatenmenge nach `(distance, path_item_ids, path_relationship_ids, item_id)` sortiert und erst danach die verbleibende Kapazität vergeben (Abschnitt 4). Die Grenzen begrenzen ausschließlich die Ergebnis-Traversierung — Bestätigung, Expansion und Ausgabe der Ergebnisse; sie stoppen nicht die separate Grenzprüfung auf unerfasste Erreichbarkeit (Abschnitt 4); bei der `max_nodes`-Auswahl ausgeschlossene Kandidaten setzen `complete=False` bereits bei der Auswahl. Wird ein Knoten nur an der Grenze sichtbar, wird er nicht ausgegeben.

`complete` ist `True`, wenn alle erreichbaren Items der tatsächlichen Graphstruktur verarbeitet wurden: die Stufenausbeute ist erschöpft, die `max_nodes`-Auswahl hat keinen Kandidaten ausgeschlossen und die Grenzprüfung findet unter den bestätigten Knoten keinen mit unbestätigtem aktiven, analyse-relevanten Nachbarn. `complete` ist `False` in zwei Fällen: (1) Die `max_nodes`-Auswahl hat mindestens einen erreichbaren Kandidaten ausgeschlossen; dies wird unmittelbar und dauerhaft festgehalten. (2) Die Grenzprüfung stellt fest, dass ein bestätigter Knoten, dessen Expansion wegen einer Grenze unvollständig blieb, einen unbestätigten aktiven, analyse-relevanten Nachbarn hat. Beide Ursachen können auch gleichzeitig vorliegen. Bereits bestätigte Items und Zykluskanten erzeugen keine Unvollständigkeit. Das bloße Erreichen von `max_nodes` oder `max_depth` bedeutet nicht automatisch `complete=False`; entscheidend sind ausschließlich die Ausschlüsse der `max_nodes`-Auswahl und das Ergebnis der Grenzprüfung.

**Entscheidung (minimale Komplexität):** `complete` wird als Feld des gemeinsamen Ergebnisobjekts `AnalysisResult` geführt (Abschnitt 6), nicht als separates Metadatum. Es gehört zu derselben Analyse, wird bei jeder Analyse einmal berechnet und ist damit ohne zusätzliche Spezifikation oder Aufruf konsistent. Ein separates Metadatum würde ein zweites Ergebnisobjekt und eine Verknüpfungsregel erfordern; ein zweiter Statuswert im Ergebnistyp würde die Analysentypen vermischen. Die Begrenzung ist API-Sichtbarkeit, keine fachliche Einschränkung des Graphen.

**Beispiele (Grenz- und Vollständigkeitsfälle):** `complete=False` entsteht entweder durch ausgeschlossene `max_nodes`-Kandidaten (unmittelbar und dauerhaft bei der Auswahl) oder durch die Grenzprüfung, die einen bestätigten Knoten mit unbestätigtem aktiven, analyse-relevanten Nachbarn feststellt (Abschnitt 4).

- `A → B`, `max_depth=0`: keine Kanten werden traversiert, `results` ist leer; B ist ein unbestätigter erreichbarer Nachbar von A → `complete=False`.
- `A → B → C`, `max_depth=1`: B wird als Ergebnis bestätigt; C ist ein unbestätigter erreichbarer Nachbar von B → `complete=False`. Analog `max_nodes=2`: B wird bestätigt, C bleibt unbestätigt → `complete=False`.
- `A → B`, `max_nodes=1`: nur das Startitem ist bestätigt; B bleibt unerfasst → `results` leer, `complete=False`.
- `A → B`, `max_nodes=2` oder `max_depth=1`: B wird bestätigt; es gibt keinen unbestätigten erreichbaren Nachbarn → `complete=True`, obwohl die Grenze erreicht wurde. `max_nodes` zählt dabei den Startitem-Knoten: `max_nodes=2` erlaubt B als zweiten Knoten.
- `A → B → A` (Zyklus), unbeschränkte Grenzen: B wird bestätigt; die Kante B → A führt auf das bereits bestätigte Startitem und erzeugt keine Unvollständigkeit; weitere erreichbare Items gibt es nicht → `complete=True`.

**Beispiele (deterministische `max_nodes`-Auswahl):** Startitem A mit drei direkten Dependencies B, C, D und `max_nodes=2`: Nach Kanonisierung und Sortierung der Stufe wird genau ein Kandidat übernommen (Kapazität: Startitem plus ein weiterer Knoten); die beiden übrigen erreichbaren Kandidaten werden ausgeschlossen, nicht bestätigt und nicht expandiert; ihre Ausschließung setzt `complete=False` unmittelbar und dauerhaft bei der Auswahl, die Grenzprüfung muss sie nicht erneut entdecken. Die Auswahl ist unabhängig von der Reihenfolge der aus A expandierten Kanten, der Datenbankreihenfolge und der Queue.

## 10. Performance und Komplexität

Die Integritätsprüfung validiert sämtliche Relationships des Task-Contexts einschließlich `REVOKED` (Abschnitt 7), bevor aktive Graphkanten gebildet werden; sie berücksichtigt damit die gesamte Relationship-Menge `R` des Contexts und nicht nur die später erreichbaren Kanten. Die Bildung des aktiven Graphen aus den `ACTIVE` Relationships ist ebenfalls proportional zu `R`. Der Graphdurchlauf — Expansion der bestätigten Items, Bildung der Kandidaten und Markierung besuchter Knoten — benötigt bei `V` besuchten Items und `E` untersuchten aktiven Relationships `O(V + E)` Zeit; diese Angabe gilt ausschließlich für den Durchlauf und nicht für Validierung und Graphbildung. Die Kanonisierung und `max_nodes`-Auswahl kommen hinzu: Sortieren der Kandidatenmenge je Stufe, lexikografische Pfadvergleiche und Pfadkopien verursachen zusätzliche Kosten, die von der Kandidatenzahl, den Pfadlängen und der Ergebnisgröße abhängen; für diese Pfadverarbeitung wird keine engere obere Schranke behauptet. Die Grenzprüfung ist eine flache Nachbarschaftsprüfung über die bestätigten Knoten (dieselben Kantenrichtung und aktiven Relationship-Typen) und keine zusätzliche Traversierung; sie skaliert mit der Anzahl der geprüften aktiven Kanten der bestätigten Knoten. Die bei der `max_nodes`-Auswahl bereits festgestellten Ausschlüsse werden nicht erneut geprüft.

Der Speicherbedarf umfasst den Graphen (`O(V + E)`), die besuchten Knoten (`O(V)`) und die gespeicherten kanonischen Pfade (ein Pfad je Ergebnis; die Länge hängt von `distance` und der Pfaddarstellung ab).

`max_depth` und `max_nodes` sind explizite API-Parameter; unbegrenzte Standardwerte sind fachlich einfach, können aber bei sehr großen Graphen hohe Speicherlast verursachen.

DFS wäre ebenfalls linear, liefert aber ohne zusätzliche Logik keinen kürzesten Pfad; BFS ist deshalb die bevorzugte deterministische Wahl. Eine rekursive Implementierung ist ausgeschlossen; die schichtbasierte (Queue-basierte) Traversierung muss auch bei großen oder zyklischen Graphen terminieren.

## 11. Testmatrix

Jeder Test prüft eine fachliche Invariante, nicht eine private Implementierungsstruktur.

| Bereich | Szenario | Invariante |
|---|---|---|
| Direkte Dependencies | `A DEPENDS_ON B` | `get_direct_dependencies` liefert B mit Distanz 1 für A; B liefert nicht A |
| Directed Types | `DEPENDS_ON` und `REQUIRES` | beide folgen source → target; die verwendeten Relationship-IDs sind im `path_relationship_ids` je Schritt sichtbar |
| Symmetric Types | `RELATES_TO`, `CONTRADICTS` | keine Dependency-Ausgabe; Impact liefert den anderen Endpunkt; beide Richtungen führen zum selben Item |
| Kanonischer Pfad | A → C → D und A → B → D bei gleicher Länge, sowie identischer Item-Pfad mit anderem Relationship-Pfad | genau ein Eintrag; Auswahl nach Abschnitt 4, unabhängig von der Kanten-/Snapshot-Reihenfolge |
| `max_nodes`-Auswahl | Stufe mit mehr neuen Kandidaten als Restkapazität | Auswahl ausschließlich nach der Sortierung aus Abschnitt 4, unabhängig von Eltern-, Datenbank- und Queue-Reihenfolge; ausgeschlossene erreichbare Kandidaten → `complete=False` |
| Grenzprüfung und `max_nodes`-Ausschluss | bestätigter Knoten mit unbestätigtem aktiven Nachbarn vs. ohne; ausgeschlossene `max_nodes`-Kandidaten; Betrachtung der Nachbarschaften unvollständig expandierter bestätigter Knoten, nicht nur der letzten Stufe oder des zuletzt bestätigten Knotens | `complete=False` (unmittelbar und dauerhaft bei `max_nodes`-Ausschluss) bzw. `complete=True`; Prüfung bestätigt keine Knoten, liefert keine Ergebnisse, prüft bekannte Ausschlüsse nicht erneut und nutzt dieselbe Kantenrichtung und aktiven Relationship-Typen wie die Analyse |
| Grenzen | `max_depth=0`, `max_depth=1`, `max_nodes=1`, `max_nodes>1`, `max_depth=None`/`max_nodes=None`, negative oder 0-Werte | definierte Begrenzungs-, Teilausgabe- und `complete`-Semantik (Abschnitt 9); `max_depth=0` und `max_nodes=1` liefern leere Ergebnisse; ungültige Werte (`max_depth < 0`, `max_nodes < 1`) erzeugen `ValidationError`; `get_potential_impact_candidates()` hat keine Grenzen und kein `complete` |
| `complete` | vollständig verarbeiteter Zyklus | `complete=True` trotz Zykluskanten |
| `complete` | erreichte Grenze ohne weitere unverarbeitbare Items | `complete=True` |
| `complete` | tatsächlich abgeschnittener Graph | `complete=False`, mindestens ein erreichbares Item nicht verarbeitet |
| Rückgabe | Analysen mit `AnalysisResult` | ein einziges unveränderliches `AnalysisResult` mit `analysis_id`, `start_item_id`, `results`, `complete`; kein untypisiertes Tupel, kein `DependencyAnalysis`/`ImpactAnalysis`, kein zusätzlicher Wrapper |
| Rückgabe | `get_potential_impact_candidates()` | unverändert: Liste mit exakt vier Feldern pro Ergebnis, ohne `AnalysisResult`, ohne Grenzen |
| Rückgabe | `analyze_historical_context(analysis="direct_impact")` | Liste mit denselben vier Feldern wie die Phase-2-Direktoperation, ausschließlich aus Context-Daten; `AnalysisResult` für die übrigen `analysis`-Werte |
| Snapshot-Konsistenz | paralleler Commit während der Analyse | ein konsistenter Vorher-/Nachher-Snapshot, keine gemischten Items/Relationships |
| Unbekannt | unbekannte Task/Item-ID | typisierter Fehler; fremde Item-IDs ohne Mischung aktueller/historischer Daten |
| Isolation | Kante zu anderer Task | `IntegrityViolation` |
| Integrität | beschädigte Relationship (Selbstbeziehung, nicht kanonische symmetrische Endpunkte, fehlender Endpunkt, ungültige Version/Status) | `IntegrityViolation`; keine stille Filterung |
| Zyklus | A → B → A | Terminiert; Startitem nicht als Treffer; kanonischer Pfad innerhalb der Stufe, keine Ersetzung nach Stufenabschluss |
| Leerer Graph | keine aktiven Kanten | leere Ergebnisfolge, `complete=True` |
| Großer Graph | viele Knoten/Kanten | Graphdurchlauf linear; Sortier- und Pfadkosten zusätzlich (Abschnitt 10), keine Rekursionstiefe |
| Read-only | Analyse wiederholt | keine Events, Projektionen oder Idempotency Records verändert |

## 12. Nicht-Ziele

Nicht Bestandteil sind:

- automatische Statusänderungen oder Statuskaskaden;
- automatische Blockierung, Freigabe, Priorisierung oder Bewertung;
- Wahrheitseinschätzungen;
- Konflikterkennung oder Konfliktauflösung;
- Maßnahmen, Empfehlungen oder Agenten-/LLM-Integration;
- persistente Analyseergebnisse oder Caches;
- neue Relationship-Typen oder Lifecycle-Regeln;
- Änderungen an Phase 1–4-Verträgen;
- semantische Interpretation von `DEPENDS_ON`, `REQUIRES`, `RELATES_TO` oder `CONTRADICTS` über die dokumentierte Richtung beziehungsweise Symmetrie hinaus.

## 13. Offene Designentscheidungen

Nach dieser Überarbeitung sind die zuvor offenen Punkte entschieden (Abschnitt 5, 6 und 8): `get_direct_dependencies()` ist verbindlich Teil der öffentlichen API — eine interne Delegation an `get_transitive_dependencies(max_depth=1)` ist zulässig, aber keine offene Designentscheidung. Es wird kein versteckter Hard Safety Cap eingeführt: `max_depth=None` und `max_nodes=None` bedeuten eine unbegrenzte Analyse hinsichtlich dieser beiden Parameter, Begrenzungen erfolgen ausschließlich über die expliziten API-Parameter. Eine spätere globale Ressourcenbegrenzung benötigt einen eigenen dokumentierten Fehlervertrag und darf Ergebnisse nicht stillschweigend abschneiden oder `complete` verfälschen. Verbleibend offen:

1. Implementierungsspezifisch: die interne API des reinen Traversal-Kerns (Funktionssignatur und Optionen) bleibt bis zur Implementierung zu bestätigen; die fachliche Semantik in Abschnitt 4 und 5 ist davon unabhängig verbindlich.

## 14. Untersuchungsnachweis

Untersucht wurden:

- `AGENTS.md`;
- `docs/rsm-phase-0-final.md`;
- `docs/rsm-phase-2-draft.md`;
- `docs/rsm-phase-3-draft.md`;
- `docs/rsm-phase-4-draft.md`;
- `rsm/core.py`, `rsm/models.py`, `rsm/storage.py`, `rsm/errors.py`;
- `tests/test_rsm.py`, `tests/test_phase3.py`, `tests/test_phase4.py`.

Die bestehende Phase-2-Direktsemantik (`get_potential_impact_candidates()`, vier Felder, Sortierung, aktive Relationships), die Event-/Replay-Integrität, die Read-Snapshot-Garantie sowie die Trennung aktueller und historischer Contexts müssen unverändert erhalten bleiben.

**Abgeprüft nach der Überarbeitung:** keine widersprüchlichen API-Rückgabetypen: `get_potential_impact_candidates()` und `direct_impact` der historischen Fassade liefern die Vier-Felder-Liste, alle übrigen Analysen `AnalysisResult`; es gibt weder ein untypisiertes Tupel noch einen zusätzlichen Wrapper — die Rückgabe ist ausschließlich das typisierte `AnalysisResult`-NamedTuple. Direkte Dependencies sind die Tiefe-1-Variante (`max_depth=1`); `max_depth=0` und `max_nodes=1` traversieren keine Kanten. `max_nodes` wählt deterministisch nach der kanonischen Stufensortierung; ausgeschlossene erreichbare Kandidaten setzen `complete=False` unmittelbar und dauerhaft bei der Auswahl; die Grenzprüfung prüft nur noch die Nachbarschaften bestätigter Knoten, deren Expansion wegen einer Grenze unvollständig blieb — sie umfasst nicht nur die letzte Stufe, bestätigt keine Knoten und erzeugt keine Ergebnisse. Kanonische Pfade werden innerhalb der Stufe bestimmt und sind nach Stufenabschluss final; das Startitem wird nie ausgegeben. Die `complete`-Semantik ist eindeutig inklusive Beispiele; Grenzdefinitionen widerspruchsfrei; Phase-2-Direktsemantik unverändert; aktuelle/historische Trennung unverändert (historisch ausschließlich aus `HistoricalContextObject`, Integritätsprüfung vor Kantenbildung, historische Ergebnisse nur aus Context-Daten).

**BELEGT:** Es wurde ausschließlich `docs/rsm-phase-5-draft.md` überarbeitet; keine Implementierung von Phase 5, keine Änderung an anderen Dateien, kein Commit und kein Staging.
