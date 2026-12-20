# Phase 9 – Performance-Bilanz und Abschlussentscheidung

Stand: Commit `1c6ffe3` (master). Diese Bilanz konsolidiert Baseline,
umgesetzte Optimierungen, verworfene Kandidaten und die finale
Architekturentscheidung zu persistenten Context-Caches.
Messartefakte liegen gitignored unter `temp/bench/` und
`temp/bench/profiling/`; dieser Bericht ist die normative Zusammenfassung.

## 1. Ausgangslage und Methodik

- Benchmark-Infrastruktur: Commit `503bd6b` (`benchmarks/`-Paket,
  deterministische Fixture-Generierung, Manifest-Cache-Validierung via
  Szenario-Parametern, Seed und `PRAGMA quick_check`).
- Fixture „gross": 1.000 Items, 1.000 Evidence, 1.000 Evidence-Links,
  2.000 Relationships, 5.001 Events; Fingerprint
  `8b0bb21fd1f95be2` über alle Runden unverändert.
- Ursprüngliche Baseline: `temp/bench/results/baseline_20261220T031116Z.md`
  (n=10, warm; keine Cold-Start-, Parallelitäts- oder Lastmessungen).
- Vertiefte Basislinie nach C1: `baseline_round2_20261220T042208Z.md`
  (2 Warm-ups, 10 unprofilierte Läufe, 3 cProfile-Läufe je Szenario,
  echter stdio-MCP-Client).

## 2. Konsolidierte Performance-Tabelle

Vorsicht: Werte stammen aus unterschiedlichen Sessions/Läufen; als
indikative Entwicklung, nicht als streng kontrollierter Vorher-Nachher-Vergleich.

| Operation | Ursprüngliche Baseline (ms) | Runde-2-Baseline (ms) | Nach Kandidat D (ms) |
|---|---:|---:|---:|
| `reconstruct_context` | 84,39 | 51,00 | — |
| `reconstruct_context` + History | 420,72 | 321,18 | — |
| `reconstruct_historical_context` | 331,04 | 270,23 | — |
| `get_snapshot` | 44,49 | 57,37* | — |
| `AgentGateway.get_context` | 187,01 | 157,34 | ~115–116 |
| `canonical_json(result)` | 40,15 | 43,97 | — |
| `verify_replay` | — | 380,64 | — |
| MCP stdio (warning) | ~412 | 378,92 | — |

\* Median durch Ausreisser aufgebläht (min 45,9 ≈ Baseline); Codepfad
unberührt, als Messrauschen gewertet.

Ungefähre Gesamtentwicklung seit Baseline: History-Pfad ~−24 %,
Historical ~−18 %, Gateway ~−39 % (187 → ~115 ms, davon ~16 % durch
C1-Vorstufe und ~25 % durch Kandidat D), MCP ~−8 %.

## 3. Umgesetzte Optimierungen

| Commit | Änderung | Nachweis |
|---|---|---|
| `07b4bbf` | Entfernte redundante `deepcopy`-Aufrufe in `reconstruct_context`/`reconstruct_historical_context`; Isolation bleibt über frisch aufgebaute Strukturen gewahrt | Mutations-Isolationstests (`tests/test_context_isolation.py`); Audit `PASS_WITH_WARNINGS` (CRLF-Nebenbefund) |
| `0e0856b` | Konstanten-Hoisting in `_validate_event_contract` u. a.: ~20 unveränderliche Lookup-Tabellen (frozensets, Tupel, `MappingProxyType`) auf Modulebene | 170-Fall-Differentialprobe vs. `git archive`-Referenz: byte-identisches Fehlerverhalten; Audit `PASS` |
| `1c6ffe3` | Kandidat D: eine `canonical_json`-Serialisierung des Context-Bodys statt zweier; Hash-Bytes per dokumentierter Konkatenation; dynamische UTF-8-Größenberechnung (`_context_document_size`) statt fest codierter 84-Byte-Konstante; leerer Body fällt auf vollständigen Dump zurück | Unabhängige Audits `PASS_WITH_WARNINGS` → `PASS`; 303-Doc-Differentialprobe (Hash, Dokument, Größe, Exceptions) fehlerfrei; 54/54 Größenfälle exakt; Boundary-Tests exakt am Limit; `context_id` byte-identisch |

Gesamtergebniss: Gateway `get_context` ~187 → ~115 ms (−39 %),
History-Rekonstruktion ~421 → ~321 ms (−24 %), Historical ~331 → ~270 ms
(−18 %). Regression: 878 Tests + 514 Subtests grün.

## 4. Verlassene Kandidaten

| Kandidat | Bewertung | Kategorie |
|---|---|---|
| `evidence_refs_json`-Parse-Eliminierung (Stringvergleich) | `NOT_SAFE_TO_OPTIMIZE`: formatierungsgleiche, semantisch gleiche Header würden rejected; korrupte Header andere Exception; Gewinn ≤ ~5 % (real ~1–3 %) | technisch unsicher |
| Weitere Mikrooptimierungen in `_validate_event_contract` | Restkosten sind inhärente ~130 Prüfungen × 5.001 Events; verbleibendes Potenzial zu klein für den Prüfaufwand | wirtschaftlich nicht sinnvoll |
| Persistenter/Call-lokaler Validierungs-Cache | Events werden pro Aufruf bereits genau einmal validiert; persistenter Cache würde Autorität des Event Logs verwässern | unsicher bzw. unnötig |
| MCP-Transportoptimierung | ~220 ms/Call sind Framework-/Prozesskosten außerhalb des RSM-Kerns | außerhalb des Scopes |
| Alternative Serializer (orjson o. ä.) | Byte-Äquivalenz über alle JSON-Kanten nicht nachweisbar; durch Kandidat D nicht mehr relevant | Risiko > Nutzen |
| Persistenter Context-Cache | siehe §5 — nicht gerechtfertigt | — |

## 5. Architekturentscheidung: persistenter Context-Cache

**Entschieden: nicht implementieren.**

Begründung anhand der Messdaten:

1. **Absolute Latenz:** Die gemessenen Latenzen liegen im untersuchten
   synthetischen Szenario zwischen etwa 51 und 115 ms. Ein daraus
   resultierender Performance-Engpass wurde bislang nicht nachgewiesen.
2. **Skalierung:** Die untersuchten Verarbeitungspfade zeigen
   eventzahlabhängigen Aufwand. Die Messungen liefern keinen Nachweis
   für ein Skalierungsproblem, das eine persistente Optimierung
   erforderlich machen würde.
3. **Dominante Kosten:** `_validate_event_contract` (~55–65 % der
   Event-Pfade) und `canonical_json` — beides pro Aufruf fachlich
   erforderlich, kein wiederverwendbarer Zwischenschritt.
4. **Invalidierung/Provenienz:** Korrekte Caches bräuchten
   Event-Watermark-/Snapshot-Bindung; das ist genau die Freshness-Prüfung,
   die der Gateway bereits pro Aufruf durchführt — ein Cache würde sie
   nicht überflüssig machen, sondern verdoppeln.
5. **Risiken:** Ein persistenter Cache würde zusätzliche
   Konsistenz-, Invalidierungs- und Provenienzmechanismen erfordern.
   Da bislang kein ausreichender Performancebedarf nachgewiesen wurde,
   rechtfertigt der erwartbare Nutzen diese zusätzliche Komplexität
   nicht.
6. **Nutzen:** Kein gemessener Anwendungsfall, der 51–115 ms pro
   Kontextanforderung als untragbar belegt.

Damit bleibt Phase 9 bei der Roadmap-Formulierung „optional" und die
Architekturprinzipien (Event Log autoritativ, Projektionen maßgeblich,
keine schwächere Validierung) unverändert gewahrt.

## 6. Offene Punkte und Grenzen

Nach Relevanz:

1. **Keine Last-/Concurrency-Messungen** — bei realem Parallelbetrieb
   könnten SQLite-Lock-Kosten (`StorageBusy`) dominanter werden als hier
   sichtbar; relevant für einen künftigen Deployment-Bedarf, nicht für
   die Phase-9-Aussage.
2. **Keine Cold-Start-Messung** — erste Aufrufe (Cache-Kalt, Dateisystem)
   sind nicht erfasst.
3. **Ein synthetisches Szenario** — reale Datenverteilungen (längere
   Contents, mehr Relationships pro Item) können andere Hotspots
   verschieben.
4. **`get_snapshot`-Median-Streuung** — durch Ausreisser; min-Wert bestätigt
   keine Regression.
5. **Messungen in einer Session** — Tagesschwankungen nicht ausgeschlossen;
   alle Vergleiche sind indikativ.

Keine dieser Punkte ist ein offener Arbeitsauftrag; sie definieren den
Gültigkeitsbereich der Messwerte.

## 7. Abschluss-Verdict

**`PHASE_9_COMPLETE_WITH_OPTIONAL_FOLLOW_UPS`**

- Baseline dokumentiert und reproduzierbar (`benchmarks/` + Artefakte).
- Drei Optimierungen implementiert, einzeln auditiert und committed.
- Korrektheit durch Differentiaprobe, Boundary- und Mutationstests belegt.
- Regression grün (878 Tests, 514 Subtests).
- Kandidaten systematisch bewertet; kein `SAFE_TO_OPTIMIZE`-Rest.
- Persistente Context-Caches **bewusst nicht** eingeführt —
  Architecture-Entscheidung mit Messbegründung.

Optionale Folgepunkte (nur bei nachgewiesenem Bedarf): Last-/Concurrency-
Benchmarking und ein gezieltes Profiling mit produktionsnaher
Datenverteilung.
