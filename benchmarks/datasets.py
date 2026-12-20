"""Reproduzierbare Benchmark-Datensätze (feste Seeds, nur Core-Schreiboperationen).

Komposition pro Szenario (deterministisch, geseedete Zufallsauswahl):
- ``items`` FACT-Items, ``evidence`` Evidence-Objekte
- ``links`` Evidence-Verknüpfungen (explizit, nicht aus Events abgeleitet)
- ``relationships`` gerichtete DEPENDS_ON/REQUIRES-Beziehungen zwischen Items

Item-/Evidence-/Beziehungsauswahl läuft über zwei getrennte
``random.Random``-Ströme mit eigenen Salts — Link- und
Relationship-Auswahl sind voneinander unabhängig. Es gibt keine
Modulo-Perioden, keine systematischen Auslassungen oder Duplikate
(used-Set + Versuchs-Obergrenze als Absicherung).

Jede Mutation erzeugt genau ein Event. Items bleiben im Status ACTIVE —
ein gültiger RSM-Zustand.
"""

from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path
from typing import Any, Callable

from rsm import ReasoningStateManager, SQLiteStore

DEFAULT_SEED = 20261220

SCENARIOS: dict[str, dict[str, int]] = {
    "klein": {"items": 25, "evidence": 25, "links": 25, "relationships": 50},
    "mittel": {"items": 250, "evidence": 250, "links": 250, "relationships": 500},
    "gross": {"items": 1000, "evidence": 1000, "links": 1000, "relationships": 2000},
}

_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = _REPO_ROOT / "temp" / "bench" / "data"
_MANIFEST = "manifest.json"

_REL_TYPES = ("DEPENDS_ON", "REQUIRES")
_LINK_RELATIONS = ("SUPPORTS", "CONTRADICTS", "CONTEXT")

# Obergrenze für Verwerfungsversuche bei der Zufallsauswahl; verhindert
# endlose Schleifen bei hoher Auslastung des Kombinationsraums. Ein
# Erreichen dieses Limits ist kein Beweis für Erschöpfung — siehe
# SelectionAttemptLimitExceeded.
_MAX_ATTEMPTS_FACTOR = 100

# Version des Fixture-Generators; Teil der Cache-Identität, damit Fixtures
# aus einem älteren Generationsschema (z. B. anderer RNG-Salt-Aufbau)
# nicht still als aktuell gelten.
GENERATOR_VERSION = 2

# Zählfelder, die ein reguläres v2-Manifest in ``counts`` enthalten muss
# (aus dem Rückgabedict von build_fixture abgeleitet).
_REQUIRED_COUNT_FIELDS = (
    "items",
    "evidence",
    "item_evidence_links",
    "relationships",
    "events",
    "idempotency_records",
)

# Tabellen, die eine RSM-Fixture-Datenbank enthält (aus rsm/storage.py
# SCHEMA abgeleitet). Ein Cache-Hit erfordert deren vollständige
# Existenz.
_REQUIRED_TABLES = frozenset(
    {
        "tasks",
        "items",
        "evidence",
        "item_evidence",
        "relationships",
        "events",
        "idempotency_records",
    }
)


class FixtureValidationError(ValueError):
    """Ungültige Fixture-Parameter; wird vor jeder Datenbankoperation geworfen."""


class SelectionSpaceExhausted(RuntimeError):
    """Der Kombinationsraum enthält weniger eindeutige Tupel als ``count``."""


class SelectionAttemptLimitExceeded(RuntimeError):
    """Das Zufallsauswahl-Limit wurde erreicht; keine Aussage über den
    verbleibenden Kombinationsraum."""


def dataset_paths(name: str, data_dir: Path | None = None) -> tuple[Path, Path]:
    """Liefert (db_path, manifest_path) für ein Szenario."""
    base = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
    return base / f"{name}.db", base / f"{name}.{_MANIFEST}"


def _expected_config(name: str, seed: int) -> dict[str, Any]:
    """Vollständige Cache-Identität eines Szenarios inklusive Seed und
    Generator-Version."""
    return {
        **SCENARIOS[name],
        "seed": seed,
        "generator": GENERATOR_VERSION,
    }


def dataset_exists(name: str, data_dir: Path | None = None, *, seed: int = DEFAULT_SEED) -> bool:
    """Cache-Check: nur bei vollständiger Konfigurations-Übereinstimmung True.

    Ein Cache-Hit erfordert identische Szenario-Parameter UND identischen
    Seed. Fehlende, beschädigte oder veraltete Manifeste gelten als Miss.
    Ein reguläres Manifest muss ``task_id`` und vollständige, nicht
    negative ``counts``-Integer enthalten. Zusätzlich muss die
    Datenbank read-only öffnbar sein, ``PRAGMA quick_check`` ``ok``
    liefern, die RSM-Tabellen enthalten und die Zeilenzahlen mit den
    Manifest-Angaben übereinstimmen. Ein vorhandenes ``-wal``-Sidecar
    bedeutet Cache-Miss: es kann nicht-checkpointete Frames enthalten,
    die ``immutable=1`` nicht sieht. Ein verwaistes ``-shm`` ohne
    ``-wal`` ist unkritisch (es enthält nur den WAL-Index, keine
    Daten) und löst keinen Miss aus.
    """
    if name not in SCENARIOS:
        return False
    db, manifest = dataset_paths(name, data_dir)
    if not (db.exists() and manifest.exists()):
        return False
    try:
        saved = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(saved, dict):
        return False
    if not (
        saved.get("scenario") == name
        and saved.get("config") == _expected_config(name, seed)
    ):
        return False
    if not _manifest_fields_valid(saved):
        return False
    # Ein vorhandenes WAL kann nicht-checkpointete Änderungen enthalten,
    # die der immutable-Zugriff nicht sieht — sicherheitshalber immer
    # Cache-Miss, ohne den WAL-Inhalt interpretieren zu müssen. Ein
    # -wal mit 0 Bytes wird genauso behandelt (einfache, konservative
    # Regel). -shm allein ist unkritisch: es referenziert nur den
    # WAL-Index und enthält keine Daten.
    if Path(str(db) + "-wal").exists():
        return False
    return _db_cache_valid(db, saved)


def _manifest_fields_valid(manifest: dict) -> bool:
    """Struktur- und Typprüfung der Pflichtfelder eines v2-Manifests.

    Erforderlich sind ``task_id`` (nicht-leerer str) und ``counts``
    (dict) mit allen ``_REQUIRED_COUNT_FIELDS`` als exakten, nicht
    negativen ``int``-Werten. ``bool`` wird nicht als Integer
    akzeptiert. Ein unvollständiges reguläres Manifest ist ein
    Cache-Miss — die Count-Prüfung wird nicht stillschweigend
    übersprungen.
    """
    task_id = manifest.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        return False
    counts = manifest.get("counts")
    if not isinstance(counts, dict):
        return False
    for key in _REQUIRED_COUNT_FIELDS:
        value = counts.get(key)
        if type(value) is not int or value < 0:
            return False
    return True


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Öffnet die Fixture-DB garantiert read-only.

    URI mit ``mode=ro`` und ``immutable=1``: ``immutable`` verhindert,
    dass SQLite WAL-Index/-Shm-Dateien erzeugt oder verändert — die
    Cache-Prüfung hat keinerlei Dateisystem-Nebeneffekte. ``as_uri``
    kodiert Pfad-Sonderzeichen korrekt. Die Verbindung wird nur
    aufgerufen, wenn kein ``-wal``-Sidecar existiert (siehe
    ``dataset_exists``); das verbleibende Restrisiko ist eine Race
    zwischen Sidecar-Prüfung und Öffnen, die eine exklusive Kontrolle
    des Fixture-Verzeichnisses voraussetzt.
    """
    uri = db_path.resolve().as_uri() + "?mode=ro&immutable=1"
    return sqlite3.connect(uri, uri=True)


def _db_cache_valid(db_path: Path, manifest: dict) -> bool:
    """Begrenze SQLite-Integritätsprüfung für den Cache-Pfad.

    Ein Cache-Hit ist nur zulässig, wenn die Datenbank geöffnet werden
    kann, ``PRAGMA quick_check`` ``ok`` liefert, alle für eine
    RSM-Fixture erforderlichen Tabellen vorhanden sind und die
    Zeilenzahlen mit den Manifest-Angaben übereinstimmen.

    Erwartbare Validierungsfehler (keine SQLite-Datei, Beschädigung,
    fehlende Tabellen, Counts-Mismatch) ergeben ``False``; der Aufrufer
    behandelt das als Cache-Miss und führt einen Rebuild aus.
    Programmierfehler werden nicht verschluckt. Die Verbindung wird
    ausschließlich über ``_connect_readonly`` geöffnet.
    """
    try:
        conn = _connect_readonly(db_path)
    except sqlite3.Error:
        return False
    try:
        try:
            rows = conn.execute("PRAGMA quick_check").fetchall()
        except sqlite3.Error:
            return False
        if len(rows) != 1 or rows[0][0] != "ok":
            return False
        try:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        except sqlite3.Error:
            return False
        if not _REQUIRED_TABLES <= tables:
            return False
        return _manifest_counts_match(conn, manifest)
    finally:
        conn.close()


def _manifest_counts_match(conn: sqlite3.Connection, manifest: dict) -> bool:
    """Vergleicht Manifest-Zahlen mit den tatsächlichen Zeilenzahlen.

    Alle ``_REQUIRED_COUNT_FIELDS`` sind Pflicht (vorab durch
    ``_manifest_fields_valid`` sichergestellt) und werden gegen die
    Datenbank geprüft: task-bezogene Tabellen über ``task_id``,
    ``idempotency_records`` global (eine Fixture-DB enthält genau eine
    Task). Ein Mismatch ist ein Cache-Miss.
    """
    task_id = manifest["task_id"]
    counts = manifest["counts"]
    checks = (
        ("SELECT COUNT(*) FROM items WHERE task_id = ?", "items"),
        ("SELECT COUNT(*) FROM evidence WHERE task_id = ?", "evidence"),
        (
            "SELECT COUNT(*) FROM item_evidence WHERE item_task_id = ?",
            "item_evidence_links",
        ),
        ("SELECT COUNT(*) FROM relationships WHERE task_id = ?", "relationships"),
        ("SELECT COUNT(*) FROM events WHERE task_id = ?", "events"),
        ("SELECT COUNT(*) FROM idempotency_records", "idempotency_records"),
    )
    try:
        for sql, key in checks:
            params = () if key == "idempotency_records" else (task_id,)
            got = conn.execute(sql, params).fetchone()[0]
            if got != counts[key]:
                return False
    except sqlite3.Error:
        return False
    return True


def _unique_picks(
    count: int,
    draw: Callable[[], tuple[Any, Any]],
    *,
    space_size: int | None = None,
) -> list:
    """Zieht ``count`` eindeutige Tupel per RNG.

    ``draw()`` muss ein Tupel ``(key, payload)`` liefern; ``key`` geht in das
    used-Set, ``payload`` in die Ergebnisliste.

    Raises:
        FixtureValidationError: ``count`` ist negativ.
        SelectionSpaceExhausted: ``space_size`` ist bekannt und kleiner als
            ``count`` — der Kombinationsraum kann die Auswahl nicht liefern.
        SelectionAttemptLimitExceeded: Die Versuchsobergrenze wurde erreicht,
            ohne ``count`` Treffer zu erzielen. Das ist keine Aussage über
            tatsächliche Erschöpfung.
    """
    if type(count) is not int or count < 0:
        raise FixtureValidationError(f"count must be a non-negative int, got {count!r}")
    if space_size is not None and count > space_size:
        raise SelectionSpaceExhausted(
            f"selection space too small: need {count} unique picks, "
            f"space holds at most {space_size}"
        )
    chosen: list = []
    used: set = set()
    max_attempts = max(count * _MAX_ATTEMPTS_FACTOR, 1000)
    attempts = 0
    while len(chosen) < count:
        attempts += 1
        if attempts > max_attempts:
            raise SelectionAttemptLimitExceeded(
                f"attempt limit reached: {len(chosen)}/{count} unique "
                f"picks after {attempts} attempts "
                f"(limit {max_attempts}); space not proven exhausted"
            )
        key, payload = draw()
        if key is None or key in used:
            continue
        used.add(key)
        chosen.append(payload)
    return chosen


def _require_count(value: Any, field: str) -> int:
    """Validiert einen ganzzahligen, nicht-booleschen, nicht-negativen Parameter."""
    if type(value) is not int:
        raise FixtureValidationError(
            f"{field} must be an int, got {type(value).__name__} ({value!r})"
        )
    if value < 0:
        raise FixtureValidationError(f"{field} must be >= 0, got {value}")
    return value


def build_fixture(
    *,
    name: str,
    items: int,
    evidence: int,
    links: int,
    relationships: int,
    seed: int = DEFAULT_SEED,
    db_path: str | Path,
    progress: bool = False,
) -> dict:
    """Erzeugt einen Benchmark-Datensatz und gibt die Manifest-Daten zurück.

    Args:
        name: Szenario-Name (für Idempotency-Keys und Metadaten).
        items/evidence/links/relationships: explizite Objektzahlen.
        seed: fester Seed für die deterministische Auswahl.
        db_path: Ziel-Datenbankdatei.

    Returns:
        Manifest-Dict mit Ist-Zahlen, Watermark und Replay-Status.
    """
    # Validierung vor jeder Datenbankoperation (auch Dateisystem-Eingriff).
    if not isinstance(name, str) or not name:
        raise FixtureValidationError(f"name must be a non-empty str, got {name!r}")
    items = _require_count(items, "items")
    evidence = _require_count(evidence, "evidence")
    links = _require_count(links, "links")
    relationships = _require_count(relationships, "relationships")
    if type(seed) is not int:
        raise FixtureValidationError(f"seed must be an int, got {type(seed).__name__}")

    # Tatsächliche Kombinationsräume aus den Generatorregeln:
    # Links: items × evidence × Anzahl Link-Relationen.
    # Relationships: items × (items-1) × Anzahl Rel-Typen; src == dst wird
    # in draw_rel verworfen, daher items-1.
    link_space = items * evidence * len(_LINK_RELATIONS)
    rel_space = items * (items - 1) * len(_REL_TYPES)
    if links > link_space:
        raise FixtureValidationError(
            f"links={links} exceeds link space {link_space} "
            f"({items} items × {evidence} evidence × {len(_LINK_RELATIONS)} relations)"
        )
    if relationships > rel_space:
        raise FixtureValidationError(
            f"relationships={relationships} exceeds relationship space {rel_space} "
            f"({items} items × {items - 1} targets × {len(_REL_TYPES)} types)"
        )

    cfg = {
        "items": items,
        "evidence": evidence,
        "links": links,
        "relationships": relationships,
        "seed": seed,
        "generator": GENERATOR_VERSION,
    }
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()

    store = SQLiteStore(str(db_path))
    rsm = ReasoningStateManager(store)
    task = rsm.create_task(
        idempotency_key=f"bench-{name}-task", title=f"Benchmark {name}"
    )
    task_id = task["task_id"]

    item_ids: list[str] = []
    for i in range(items):
        item = rsm.add_item(
            idempotency_key=f"bench-{name}-item-{i}",
            task_id=task_id,
            item_type="FACT",
            content=f"Benchmark claim {i}: deterministischer Inhalt für Skalierungsmessung.",
            metadata={"benchmark": name, "index": i},
        )
        item_ids.append(item["item_id"])

    evidence_ids: list[str] = []
    for i in range(evidence):
        ev = rsm.add_evidence(
            idempotency_key=f"bench-{name}-ev-{i}",
            task_id=task_id,
            kind="OBSERVATION",
            content=f"Benchmark evidence {i}: deterministischer Beobachtungsinhalt.",
            locator=f"bench://{name}/evidence/{i}",
            provenance={"generator": "benchmarks.datasets", "scenario": name},
        )
        evidence_ids.append(ev["evidence_id"])

    # Zwei getrennte RNG-Ströme mit eigenen Salts: die Link-Auswahl darf die
    # Relationship-Auswahl nicht beeinflussen und umgekehrt.
    link_rng = random.Random(f"rsm-bench:{name}:{seed}:links")
    rel_rng = random.Random(f"rsm-bench:{name}:{seed}:rels")

    # Evidence-Links: geseedete Auswahl ohne Modulo-Perioden.
    def draw_link():
        ii = link_rng.randrange(items)
        ei = link_rng.randrange(evidence)
        ri = link_rng.randrange(len(_LINK_RELATIONS))
        return (
            (item_ids[ii], evidence_ids[ei], _LINK_RELATIONS[ri]),
            (ii, ei, ri),
        )

    link_picks = _unique_picks(links, draw_link, space_size=link_space)
    for count, (ii, ei, ri) in enumerate(link_picks):
        rsm.link_evidence(
            idempotency_key=f"bench-{name}-link-{count}",
            item_id=item_ids[ii],
            evidence_id=evidence_ids[ei],
            relation=_LINK_RELATIONS[ri],
            created_by="benchmark-generator",
        )

    # Gerichtete Relationships: geseedete Auswahl, src != dst erzwungen.
    def draw_rel():
        si = rel_rng.randrange(items)
        ti = rel_rng.randrange(items)
        if si == ti:
            return None, None
        ri = rel_rng.randrange(len(_REL_TYPES))
        return (
            (item_ids[si], item_ids[ti], _REL_TYPES[ri]),
            (si, ti, ri),
        )

    rel_picks = _unique_picks(relationships, draw_rel, space_size=rel_space)

    for count, (si, ti, ri) in enumerate(rel_picks):
        rsm.create_relationship(
            idempotency_key=f"bench-{name}-rel-{count}",
            source_item_id=item_ids[si],
            target_item_id=item_ids[ti],
            relation_type=_REL_TYPES[ri],
            reason=f"Benchmark relationship {count}",
            actor="benchmark-generator",
        )
        if progress and (count + 1) % 1000 == 0:
            print(f"    relationships {count + 1}/{relationships}", flush=True)

    snapshot = rsm.get_snapshot(task_id)
    watermark = snapshot.task["last_event_seq"]
    replay = rsm.verify_replay(task_id)
    idem = store.connection.execute(
        "SELECT COUNT(*) FROM idempotency_records"
    ).fetchone()[0]
    store.close()

    return {
        "scenario": name,
        "config": cfg,
        "task_id": task_id,
        "counts": {
            "items": len(snapshot.items),
            "evidence": len(snapshot.evidence),
            "item_evidence_links": len(snapshot.item_evidence),
            "relationships": len(snapshot.relationships),
            "events": watermark,
            "idempotency_records": idem,
        },
        "event_watermark": watermark,
        "replay_consistent": replay.consistent,
        "db_path": str(db_path),
        "db_size_bytes": db_path.stat().st_size,
    }


def build_dataset(
    name: str,
    data_dir: Path | None = None,
    *,
    force: bool = False,
    progress: bool = False,
    seed: int = DEFAULT_SEED,
) -> dict:
    """Erzeugt den Szenario-Datensatz falls nötig (Cache über Manifest-Config).

    Nutzt ausschließlich reguläre Core-Schreiboperationen. Deterministisch:
    gleiche Szenario-Definition + Seed → gleicher fachlicher Inhalt.
    """
    cfg = SCENARIOS[name]
    db_path, manifest_path = dataset_paths(name, data_dir)
    if dataset_exists(name, data_dir, seed=seed) and not force:
        return json.loads(manifest_path.read_text(encoding="utf-8"))

    manifest = build_fixture(
        name=name,
        items=cfg["items"],
        evidence=cfg["evidence"],
        links=cfg["links"],
        relationships=cfg["relationships"],
        seed=seed,
        db_path=db_path,
        progress=progress,
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
