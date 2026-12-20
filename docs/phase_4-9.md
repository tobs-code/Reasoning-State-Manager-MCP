# Reasoning State Manager (RSM)
## Entwicklungsfahrplan – Phase 4 bis Phase 9

**Ausgangsstand:** Phase 1–3 abgeschlossen  
**Stand:** 19. Dezember 2026

## 1. Übergeordnetes Entwicklungsziel

Die nächsten Entwicklungsphasen erweitern RSM schrittweise um historische Zustandsrekonstruktion, Beziehungsanalyse, Konflikterkennung und externe Agentenintegration.

Die bestehende Architektur bleibt dabei verbindlich:

- Event Log ist die autoritative Historie.
- Projektionstabellen bilden den aktuellen Zustand ab.
- Der Core entscheidet deterministisch über zulässige Zustandsänderungen.
- RSM bewertet keine Wahrheit.
- Externe Agenten und LLMs dürfen Vorschläge liefern, aber keine Zustandsänderungen eigenmächtig ausführen.
- Keine impliziten Schreiboperationen oder Statuskaskaden.
- Jede persistente Änderung bleibt validiert, atomar und eventbasiert.

Die Erweiterungen werden unabhängig voneinander konzipiert und implementiert.

---

# 2. Geplante Phasen

## Phase 4 – Historical State Reconstruction

**Ziel:** Frühere Task-Zustände reproduzierbar rekonstruieren können.

Phase 3 liefert einen konsistenten Kontext des aktuellen Zustands. Phase 4 ergänzt die Möglichkeit, einen früheren Zustand aus der Event-Historie abzuleiten.

### Funktionsumfang

- Historische Rekonstruktion anhand einer Event-Sequenz.
- Optional historische Rekonstruktion anhand eines Zeitpunkts.
- Historische Task-, Item-, Evidence- und Relationship-Projektionen.
- Deterministische Wiederherstellung des Zustands zum gewählten Stichtag.
- Strikte Trennung zwischen aktuellem Zustand und historischem Zustand.
- Provenienz für alle rekonstruierten Objekte.
- Prüfung der Event-Sequenz und der historischen Referenzintegrität.

### Architekturentscheidungen

- Event Log bleibt die einzige historische Quelle.
- Historische Projektionen werden aus Events abgeleitet.
- Aktuelle Projektionstabellen werden nicht verändert.
- Keine automatische Reparatur.
- Keine Vermischung historischer und aktueller Objekte.
- Keine implizite Interpretation von Statusänderungen.

### Wichtige Designfrage

Die Sequenznummer sollte die primäre deterministische Referenz sein.

Eine Zeitangabe muss eindeutig definieren, wie mit mehreren Events desselben Zeitstempels umgegangen wird. Event-Zeit und tatsächliche Commit-Reihenfolge dürfen nicht gleichgesetzt werden.

### Abnahmekriterien

- Identischer Event-Verlauf ergibt identische historische Zustände.
- Historische Rekonstruktion verändert keinerlei persistente Daten.
- Historische Zustände stimmen mit unabhängig ermittelten Replay-Ergebnissen überein.
- Aktuelle Projektionen bleiben unverändert.
- Fehlerhafte oder unvollständige Event-Historien führen zu expliziten Integritätsfehlern.

---

## Phase 5 – Dependency & Impact Analysis

**Ziel:** Beziehungen zwischen Items systematisch auswerten.

Phase 2 stellt bereits die Relationship-Infrastruktur und eine begrenzte direkte Impact-Kandidaten-Ermittlung bereit. Phase 5 erweitert diese Fähigkeiten um kontrollierte Graph-Auswertungen.

### Funktionsumfang

- Transitive Dependency-Auswertung.
- Ermittlung erreichbarer Items.
- Vorwärts- und Rückwärtsanalyse.
- Erkennung von Zyklen.
- Ermittlung zusammenhängender Beziehungskomponenten.
- Analyse aktiver und optional historischer Beziehungen.
- Begrenzbare Traversierung mit definierten Tiefen- und Umfangsgrenzen.

### Architekturentscheidungen

- Analyse bleibt read-only.
- Keine automatische Statusänderung.
- Keine automatische Priorisierung.
- Keine Annahme, dass eine Beziehung eine fachliche Wahrheit darstellt.
- Ergebnisse enthalten nachvollziehbare Beziehungspfade.
- Deterministische Sortierung und reproduzierbare Ergebnisse.
- Zyklen werden erkannt, nicht automatisch aufgelöst.

### Abnahmekriterien

- Alle Traversierungen sind deterministisch.
- Zyklen führen nicht zu Endlosschleifen.
- Revoked Relationships werden korrekt behandelt.
- Task-Isolation bleibt vollständig erhalten.
- Keine persistente Änderung durch Analyseoperationen.

---

## Phase 6 – Conflict Detection

**Ziel:** Widersprüche und potenzielle Konflikte zwischen Items und ihren Evidenzen erkennen.

### Funktionsumfang

- Ermittlung direkter CONTRADICTS-Beziehungen.
- Erkennung widersprüchlicher Zustandsinformationen anhand expliziter Regeln.
- Ermittlung potenziell inkompatibler Claims.
- Zusammenführung relevanter Evidenzreferenzen.
- Konfliktberichte mit nachvollziehbarer Herkunft.
- Unterscheidung zwischen festgestellter struktureller Inkonsistenz und lediglich möglichem inhaltlichem Widerspruch.

### Architekturentscheidungen

- Konflikterkennung ist keine Wahrheitsbewertung.
- Eine CONTRADICTS-Beziehung beweist keinen tatsächlichen Widerspruch.
- Automatische Konfliktauflösung ist ausgeschlossen.
- Keine automatische Auswahl eines bevorzugten Items.
- Konfliktergebnisse sind zunächst abgeleitete Analyseergebnisse, keine neuen Core-Zustände.

### Abnahmekriterien

- Jede Konfliktmeldung besitzt eine nachvollziehbare Begründung.
- Keine implizite Wahrheitsentscheidung.
- Keine automatische Mutation.
- Deterministische Ergebnisse bei identischer Ausgangslage.
- Negativtests für falsch positive Konflikterkennung.

---

## Phase 7 – Explicit Policy & Decision Layer

**Ziel:** Explizite Regeln zur Interpretation von Zuständen und zur Bewertung möglicher Folgeschritte bereitstellen.

Diese Phase ist bewusst von der bisherigen Core-Logik getrennt.

### Funktionsumfang

- Konfigurierbare Interpretationsregeln.
- Explizite Bewertung von Statuskombinationen.
- Ermittlung möglicher Folgeaktionen.
- Simulation potenzieller Statusänderungen.
- Dry-Run für vorgeschlagene Änderungen.
- Erklärbare Entscheidungsberichte.
- Optionale Freigabe durch einen externen Aufrufer.

### Architekturentscheidungen

- Keine versteckten Statuskaskaden im Core.
- Keine automatische Änderung durch eine Analyse.
- Regeln müssen explizit definiert und versioniert sein.
- Vorschlag und Ausführung sind getrennte Operationen.
- Jede tatsächliche Änderung muss anschließend über die regulären Core-Operationen erfolgen.
- Der Policy Layer darf keine Datenbankänderungen am Core vorbei ausführen.

### Abnahmekriterien

- Jede Entscheidung ist auf eine explizite Regel zurückführbar.
- Dry-Run und tatsächliche Ausführung sind klar getrennt.
- Kein Regelwerk kann Core-Invarianten umgehen.
- Nicht eindeutig interpretierbare Situationen bleiben offen.

---

## Phase 8 – External Agent / LLM Integration

**Ziel:** RSM als deterministische Zustands- und Kontrollinstanz für externe Agenten nutzbar machen.

### Funktionsumfang

- Strukturierte Übergabe von Context Reconstruction an externe Agenten.
- Annahme maschinenlesbarer Änderungsvorschläge.
- Validierung von Vorschlägen durch den Core.
- Rückmeldung abgelehnter Änderungen mit strukturierten Fehlern.
- Unterstützung für wiederholbare Request- und Idempotency-Abläufe.
- Klare Trennung zwischen Agentenentscheidung und Core-Ausführung.
- Adapter für MCP oder andere externe Schnittstellen.

### Architekturentscheidungen

- LLMs erhalten keine direkte Schreibberechtigung auf die RSM-Datenbank.
- Agenten liefern Vorschläge, keine autorisierten Mutationen.
- Der Core entscheidet über Zulässigkeit.
- Keine Abhängigkeit des RSM-Cores von einem bestimmten Modell oder Provider.
- Externe Schnittstellen gelten als nicht vertrauenswürdige Eingabequellen.
- Jede Mutation läuft über die bestehenden Core-Operationen.

### Abnahmekriterien

- Ungültige Agentenvorschläge können keine Zustandsänderung auslösen.
- Wiederholte Requests erzeugen keine unbeabsichtigten Doppelmutationen.
- Provider-Ausfälle beeinträchtigen nicht die Integrität des Cores.
- Agenten können weder Transition-Matrix noch Invarianten umgehen.
- Vollständige Nachvollziehbarkeit der tatsächlich ausgeführten Änderungen.

---

## Phase 9 – Persistent Context & Performance

**Ziel:** Kontextbereitstellung bei Bedarf effizienter machen, ohne die Event-Sourcing- und Integritätsprinzipien aufzugeben.

Diese Phase ist ausdrücklich optional und sollte erst nach realen Performance-Messungen begonnen werden.

### Funktionsumfang

- Optional persistierte Context-Snapshots.
- Optionaler Context-Cache.
- Wiederverwendung bereits rekonstruierter Kontexte.
- Snapshot-Versionierung.
- Erkennung veralteter Kontexte.
- Definierte Invalidierungsregeln.
- Optional inkrementelle Kontextaktualisierung.

### Architekturentscheidungen

- Persistierte Kontexte sind abgeleitete Daten, niemals autoritative Zustände.
- Event Log und aktuelle Projektionen bleiben maßgeblich.
- Ein Cache darf niemals ungeprüft als aktueller Zustand ausgegeben werden.
- Jede Context-Version muss ihre Herkunft und ihren zugrunde liegenden Event-Watermark ausweisen.
- Veraltete oder nicht verifizierbare Daten werden abgelehnt.
- Keine versteckten Änderungen an Domain-Objekten durch Cache-Mechanismen.

### Abnahmekriterien

- Ein Cache-Ausfall beeinträchtigt nicht die Korrektheit von RSM.
- Cache und Snapshot können vollständig verworfen und neu aufgebaut werden.
- Identische Ausgangszustände erzeugen identische Context-Inhalte.
- Keine Inkonsistenz zwischen Cache, Projektionen und Event Log.
- Performance-Gewinn ist durch Messungen belegt.

---

# 3. Empfohlene Reihenfolge

| Phase | Schwerpunkt | Abhängigkeit |
|---|---|---|
| 4 | Historical State Reconstruction | Phase 1–3 |
| 5 | Dependency & Impact Analysis | Phase 2–3 |
| 6 | Conflict Detection | Phase 2–5 |
| 7 | Explicit Policy & Decision Layer | Phase 4–6 |
| 8 | External Agent / LLM Integration | Phase 3–7 |
| 9 | Persistent Context & Performance | Phase 3–8, optional |

Die Reihenfolge ist eine fachliche Empfehlung. Phase 5 kann beispielsweise unabhängig von Phase 4 entwickelt werden, sofern die benötigten historischen Daten zunächst nicht ausgewertet werden.

# 4. Verbindliche Entwicklungsregeln für alle weiteren Phasen

Jede Phase durchläuft denselben Prozess:

1. Spezifikation erstellen und gegen bestehende Dokumente prüfen.
2. Scope und Nicht-Ziele explizit festlegen.
3. Architektur und Datenverträge unabhängig reviewen.
4. Testfälle vor der Implementierung definieren.
5. Ausschließlich den freigegebenen Umfang implementieren.
6. Vollständige Regressionstests ausführen.
7. Unabhängigen Code- und Integritätsaudit durchführen.
8. Erst nach bestandener Abnahme committen.

Keine Phase darf bestehende Core-Invarianten stillschweigend verändern.

Neue Funktionen müssen additive Erweiterungen bleiben oder eine explizit freigegebene Änderung der bestehenden Spezifikation erhalten.

# 5. Nicht-Ziele des Gesamtprojekts

Auch nach Abschluss dieser Phasen soll RSM ausdrücklich kein:

- autonomes Agentensystem;
- Wahrheitsbewertungssystem;
- automatischer Konfliktlöser;
- selbstständig handelnder Workflow-Manager;
- LLM-abhängiger State Store;
- undurchsichtiger Memory-Manager

werden.

RSM soll eine nachvollziehbare, deterministische und überprüfbare Zustandsinstanz bleiben.

**Leitprinzip: Externe Systeme dürfen interpretieren und vorschlagen. RSM entscheidet über die Integrität und Zulässigkeit persistenter Zustandsänderungen.**
