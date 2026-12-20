# Phase 9.0 – Performance Baseline (Lightweight)

Reproduzierbare Performance-Messung des RSM vor möglichen Phase-9-Optimierungen
(persistente Context-Snapshots, Context-Cache, inkrementelle Aktualisierung).

**Reiner Mess-Code:** keine Produktionsänderungen, keine Optimierungen.

## Voraussetzungen

- Python 3.14 (projektweit)
- `psutil` (RSS-Messung; in der Umgebung vorhanden)
- Optional für MCP-Messung: `pip install -r requirements-mcp.txt` (`mcp==1.30.0`)

## Ausführung

```bash
python -m benchmarks.run                      # alle Szenarien
python -m benchmarks.run --scenarios klein    # Einzelnes Szenario
python -m benchmarks.run --reps 10 --cold-reps 0
```

- Datensätze: deterministisch via Core-Schreiboperationen, gecacht unter
  `temp/bench/data/<szenario>.db` (gitignored). Der Manifest-Cache gilt nur
  bei vollständiger Übereinstimmung von Szenario-Parametern **und** Seed
  sowie einer intakten SQLite-Datenbank (`PRAGMA quick_check`,
  RSM-Tabellen, Manifest-Zahlen) — abweichende Seeds, Konfigurationen
  oder beschädigte Dateien invalidieren den Cache und lösen einen
  regulären Rebuild aus.
- Ergebnisse: `temp/bench/results/baseline_<ts>.json` + `.md` (Bericht).

## Szenarien (explizite Fixture-Parameter, Ist-Werte im Manifest)

| Szenario | Items | Evidence | Evidence-Links | Relationships | Events (Ist) |
|---|---:|---:|---:|---:|---:|
| klein | 25 | 25 | 25 | 50 | 126 |
| mittel | 250 | 250 | 250 | 500 | 1.251 |
| gross | 1.000 | 1.000 | 1.000 | 2.000 | 5.001 |

Evidence-Links sind ein expliziter Fixture-Parameter — die Event-Anzahl wird
ausschließlich aus den tatsächlich ausgeführten Core-Operationen ermittelt
(1 Event pro Mutation inkl. Task-Event). Item-, Evidence-, Link- und
Beziehungsauswahl läuft über `random.Random` mit festem Seed
(`DEFAULT_SEED`, gesalzen mit Szenario-Name) — Link- und
Relationship-Auswahl verwenden dabei zwei getrennte RNG-Ströme
(`:links`/`:rels`), sind also gegenseitig unabhängig. Es gibt keine
Modulo-Perioden, keine systematischen Auslassungen oder Duplikate.
`build_fixture` validiert alle Größen- und Kapazitätsparameter vor der
ersten Datenbankoperation (`FixtureValidationError`); eine erschöpfte
Auswahlmenge bzw. ein erreichtes Versuchslimit werden über eigene
Exception-Typen (`SelectionSpaceExhausted`, `SelectionAttemptLimitExceeded`)
unterschieden.

Generator-Tests: `python -m pytest benchmarks/test_datasets.py`

## Messpunkte

- **A** `reconstruct_context` (plain + `include_events=True`),
  `reconstruct_historical_context` (as_of = Watermark), `get_snapshot`
- **B** `AgentGateway.get_context` (komplett + `canonical_json`-Serialisierung
  als Teilkosten-Näherung)
- **C** `rsm_get_context` über echten MCP-stdio-Client, zweimal:
  `default_logging` (INFO) und `warning_logging` (Server-Logger via
  `-c`-Wrapper auf WARNING — keine Produktionsänderung)

## Methodik

- 3 Warm-up + 10 Messwiederholungen (Median/Min/Max, ms)
- Cold Runs standardmäßig deaktiviert (`--cold-reps 0`): neue Verbindung pro
  Rep möglich, aber OS-Dateicache nicht kontrollierbar → kein Cold-Cache-Test
- Memory: `tracemalloc`-Peak (Python-Allokationen) + RSS-Delta
- Korrektheit: Events, Snapshot, `last_event_seq`, Idempotency-Records,
  `verify_replay` vor/nach jeder Szenario-Messreihe
