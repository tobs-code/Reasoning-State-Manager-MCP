"""Tests für benchmarks/datasets.py — Fixture-Generator-Härtung.

Sichert ab: exakte Link-/Objektzahlen, keine Duplikate, referenzielle
Integrität, Seed-Determinismus, Seed-Variation, Größenunabhängigkeit,
keine periodischen Auslassungen, korrekte Event-Zahl, Replay-Konsistenz.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchmarks import datasets
from benchmarks.datasets import SCENARIOS, build_dataset, build_fixture
from rsm import ReasoningStateManager, SQLiteStore
from rsm.agent import AgentGateway


class GeneratorTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rsm_bench_test_"))

    def _build(self, name="t", items=10, evidence=10, links=10,
               relationships=10, seed=42, data_dir=None, subdir=None):
        base = data_dir or (self.tmp / subdir if subdir else self.tmp)
        base.mkdir(parents=True, exist_ok=True)
        db_path = base / f"{name}.db"
        return build_fixture(
            name=name,
            items=items,
            evidence=evidence,
            links=links,
            relationships=relationships,
            seed=seed,
            db_path=db_path,
        )

    def _snapshot(self, manifest):
        store = SQLiteStore(manifest["db_path"])
        self.addCleanup(store.close)
        rsm = ReasoningStateManager(store)
        return rsm.get_snapshot(manifest["task_id"]), rsm, store

    @staticmethod
    def _link_tuples(snapshot):
        return {
            (link["item_id"], link["evidence_id"], link["relation"])
            for link in snapshot.item_evidence
        }

    @staticmethod
    def _rel_tuples(snapshot):
        return {
            (rel["source_item_id"], rel["target_item_id"], rel["relation_type"])
            for rel in snapshot.relationships
        }

    @staticmethod
    def _index_map(snapshot):
        """Objekt-ID → Erzeugungsindex (unabhängig von UUID/Sortierung).

        Items tragen ``metadata.index``, Evidence den Index im ``locator``.
        """
        item_idx = {
            obj["item_id"]: obj["metadata"]["index"]
            for obj in snapshot.items
        }
        ev_idx = {
            obj["evidence_id"]: int(obj["locator"].rsplit("/", 1)[-1])
            for obj in snapshot.evidence
        }
        return item_idx, ev_idx

    def _assert_rejected(self, db_name, **kw):
        """build_fixture muss mit FixtureValidationError scheitern, bevor
        die Zieldatei entsteht."""
        db_path = self.tmp / f"{db_name}.db"
        with self.assertRaises(datasets.FixtureValidationError):
            build_fixture(db_path=db_path, **kw)
        self.assertFalse(db_path.exists(), "DB darf bei Invalidität nicht entstehen")

    def _index_patterns(self, manifest):
        """Sortierte (link_tuple, rel_tuple) nach Erzeugungsindex."""
        snapshot, _, _ = self._snapshot(manifest)
        item_idx, ev_idx = self._index_map(snapshot)
        links = sorted(
            (item_idx[l["item_id"]], ev_idx[l["evidence_id"]], l["relation"])
            for l in snapshot.item_evidence
        )
        rels = sorted(
            (item_idx[r["source_item_id"]], item_idx[r["target_item_id"]],
             r["relation_type"])
            for r in snapshot.relationships
        )
        return links, rels


class ScenarioCompositionTests(GeneratorTestBase):
    """1+8: Exakte Zahlen und Event-/Replay-Korrektheit für alle Szenarien."""

    def test_scenario_object_counts(self):
        data_dir = self.tmp / "scen"
        for name, cfg in SCENARIOS.items():
            with self.subTest(scenario=name):
                manifest = build_dataset(name, data_dir)
                counts = manifest["counts"]
                self.assertEqual(counts["items"], cfg["items"])
                self.assertEqual(counts["evidence"], cfg["evidence"])
                self.assertEqual(counts["item_evidence_links"], cfg["links"])
                self.assertEqual(counts["relationships"], cfg["relationships"])

    def test_event_count_matches_operations(self):
        data_dir = self.tmp / "scen2"
        for name, cfg in SCENARIOS.items():
            with self.subTest(scenario=name):
                manifest = build_dataset(name, data_dir)
                expected = (
                    1 + cfg["items"] + cfg["evidence"]
                    + cfg["links"] + cfg["relationships"]
                )
                self.assertEqual(manifest["counts"]["events"], expected)
                self.assertEqual(manifest["counts"]["idempotency_records"], expected)

    def test_replay_consistent_all_scenarios(self):
        data_dir = self.tmp / "scen3"
        for name in SCENARIOS:
            with self.subTest(scenario=name):
                manifest = build_dataset(name, data_dir)
                self.assertTrue(manifest["replay_consistent"])
                snapshot, rsm, _ = self._snapshot(manifest)
                replay = rsm.verify_replay(task_id=manifest["task_id"])
                self.assertTrue(replay.consistent)
                self.assertEqual(replay.event_count, manifest["counts"]["events"])


class LinkIntegrityTests(GeneratorTestBase):
    """2+3: Keine Duplikate, alle Referenzen existieren."""

    def test_no_duplicate_link_tuples(self):
        manifest = self._build(links=50)
        snapshot, _, _ = self._snapshot(manifest)
        tuples = [
            (l["item_id"], l["evidence_id"], l["relation"])
            for l in snapshot.item_evidence
        ]
        self.assertEqual(len(tuples), len(set(tuples)))
        self.assertEqual(len(tuples), 50)

    def test_all_references_exist(self):
        manifest = self._build(items=11, evidence=13, links=40)
        snapshot, _, _ = self._snapshot(manifest)
        item_ids = {i["item_id"] for i in snapshot.items}
        ev_ids = {e["evidence_id"] for e in snapshot.evidence}
        for link in snapshot.item_evidence:
            self.assertIn(link["item_id"], item_ids)
            self.assertIn(link["evidence_id"], ev_ids)
            self.assertEqual(link["item_task_id"], link["evidence_task_id"])
        for rel in snapshot.relationships:
            self.assertIn(rel["source_item_id"], item_ids)
            self.assertIn(rel["target_item_id"], item_ids)
            self.assertNotEqual(rel["source_item_id"], rel["target_item_id"])


class DeterminismTests(GeneratorTestBase):
    """4+5: gleicher Seed → gleiches Ergebnis; anderer Seed → anders."""

    def test_same_seed_same_distribution(self):
        # Gleicher Szenario-Name (Seed-Salt) + gleicher Seed, verschiedene DBs.
        m1 = self._build(name="same", seed=7, subdir="s1")
        m2 = self._build(name="same", seed=7, subdir="s2")
        self.assertEqual(m1["counts"], m2["counts"])
        self.assertEqual(self._index_patterns(m1), self._index_patterns(m2))

    def test_different_seed_different_distribution(self):
        m1 = self._build(name="diff", seed=1, subdir="s1")
        m2 = self._build(name="diff", seed=2, subdir="s2")
        self.assertNotEqual(self._index_patterns(m1), self._index_patterns(m2))


class SizeIndependenceTests(GeneratorTestBase):
    """6+7: Funktion über Größen; keine periodischen Auslassungen."""

    def test_various_sizes_build(self):
        for n in (7, 8, 25, 31, 100):
            with self.subTest(n=n):
                manifest = self._build(
                    name=f"n{n}", items=n, evidence=n,
                    links=n, relationships=n, seed=3,
                )
                counts = manifest["counts"]
                self.assertEqual(counts["item_evidence_links"], n)
                self.assertEqual(counts["relationships"], n)
                self.assertEqual(counts["events"], 1 + 4 * n)

    def test_no_systematic_exclusion(self):
        """Mit 4 Links/Item und 2 Rels/Item muss jedes Item und jede
        Evidence mindestens einmal vorkommen (Seed fix → deterministisch)."""
        n = 31
        manifest = self._build(
            name="cov", items=n, evidence=n, links=8 * n,
            relationships=4 * n, seed=11,
        )
        snapshot, _, _ = self._snapshot(manifest)
        linked_items = {l["item_id"] for l in snapshot.item_evidence}
        linked_evs = {l["evidence_id"] for l in snapshot.item_evidence}
        rel_items = set()
        for r in snapshot.relationships:
            rel_items.add(r["source_item_id"])
            rel_items.add(r["target_item_id"])
        self.assertEqual(linked_items, {i["item_id"] for i in snapshot.items})
        self.assertEqual(linked_evs, {e["evidence_id"] for e in snapshot.evidence})
        self.assertEqual(rel_items, {i["item_id"] for i in snapshot.items})

    def test_links_exceeding_items(self):
        """links > items darf nicht periodisch scheitern."""
        manifest = self._build(
            name="many", items=7, evidence=7, links=49,
            relationships=21, seed=5,
        )
        self.assertEqual(manifest["counts"]["item_evidence_links"], 49)


class CacheIdentityTests(GeneratorTestBase):
    """F1: Manifest-Cache nur bei vollständiger Config- und Seed-Übereinstimmung."""

    def test_default_seed_cache_hit(self):
        data_dir = self.tmp / "cache-hit"
        m1 = build_dataset("klein", data_dir)
        with mock.patch.object(
            datasets, "build_fixture",
            side_effect=AssertionError("cache miss: rebuild triggered"),
        ):
            m2 = build_dataset("klein", data_dir)
        self.assertEqual(m1, m2)
        self.assertTrue(datasets.dataset_exists("klein", data_dir))

    def test_custom_seed_cache_hit(self):
        data_dir = self.tmp / "cache-seed"
        build_dataset("klein", data_dir, seed=99)
        self.assertTrue(datasets.dataset_exists("klein", data_dir, seed=99))
        # Default-Seed-Identität darf nicht auf Custom-Seed-Manifest greifen.
        self.assertFalse(datasets.dataset_exists("klein", data_dir))
        m = build_dataset("klein", data_dir)  # Default-Seed → Rebuild
        self.assertEqual(m["config"]["seed"], datasets.DEFAULT_SEED)

    def test_different_seed_is_cache_miss(self):
        data_dir = self.tmp / "cache-miss-seed"
        build_dataset("klein", data_dir, seed=1)
        self.assertFalse(datasets.dataset_exists("klein", data_dir, seed=2))

    def test_changed_scenario_config_is_cache_miss(self):
        data_dir = self.tmp / "cache-miss-cfg"
        build_dataset("klein", data_dir)
        _, manifest_path = datasets.dataset_paths("klein", data_dir)
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        saved["config"]["links"] += 1
        manifest_path.write_text(json.dumps(saved), encoding="utf-8")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_missing_manifest_is_cache_miss(self):
        data_dir = self.tmp / "cache-miss-manifest"
        data_dir.mkdir(parents=True)
        db, _ = datasets.dataset_paths("klein", data_dir)
        db.write_bytes(b"")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_corrupt_manifest_is_cache_miss(self):
        data_dir = self.tmp / "cache-corrupt"
        data_dir.mkdir(parents=True)
        _, manifest_path = datasets.dataset_paths("klein", data_dir)
        manifest_path.write_text("{not json", encoding="utf-8")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_outdated_manifest_format_is_cache_miss(self):
        data_dir = self.tmp / "cache-old"
        data_dir.mkdir(parents=True)
        _, manifest_path = datasets.dataset_paths("klein", data_dir)
        manifest_path.write_text(json.dumps({
            "scenario": "klein",
            "config": {"items": 25, "evidence": 25, "target_events": 100},
        }), encoding="utf-8")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_generator_version_is_cache_identity(self):
        data_dir = self.tmp / "cache-gen"
        build_dataset("klein", data_dir)
        _, manifest_path = datasets.dataset_paths("klein", data_dir)
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        saved["config"]["generator"] = datasets.GENERATOR_VERSION - 1
        manifest_path.write_text(json.dumps(saved), encoding="utf-8")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_unknown_scenario_is_cache_miss(self):
        self.assertFalse(datasets.dataset_exists("kein-szenario", self.tmp))


class DbIntegrityCacheTests(GeneratorTestBase):
    """F1-Nachbesserung: Cache-Hit nur bei intakter, nutzbarer SQLite-DB."""

    def _build_cached(self, subdir="integ"):
        data_dir = self.tmp / subdir
        manifest = build_dataset("klein", data_dir)
        db_path, _ = datasets.dataset_paths("klein", data_dir)
        return data_dir, db_path, manifest

    def _corrupt_file(self, db_path):
        """Überschreibt einen zusammenhängenden Mittelbereich der DB-Datei
        mit Nullbytes — ein echter Integritätsschaden, kein Mock."""
        data = bytearray(db_path.read_bytes())
        start = len(data) // 3
        end = min(len(data), start + max(4096, len(data) // 3))
        data[start:end] = b"\x00" * (end - start)
        db_path.write_bytes(bytes(data))

    def test_valid_db_and_manifest_is_cache_hit(self):
        data_dir, _, _ = self._build_cached("hit")
        self.assertTrue(datasets.dataset_exists("klein", data_dir))

    def test_missing_db_is_cache_miss(self):
        data_dir, db_path, _ = self._build_cached("nodb")
        db_path.unlink()
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_random_bytes_db_is_cache_miss(self):
        data_dir, db_path, _ = self._build_cached("rand")
        db_path.write_bytes(os.urandom(8192))
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_empty_db_file_is_cache_miss(self):
        data_dir, db_path, _ = self._build_cached("empty")
        db_path.write_bytes(b"")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_sqlite_without_required_tables_is_cache_miss(self):
        data_dir, db_path, _ = self._build_cached("notables")
        db_path.unlink()
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute("CREATE TABLE unrelated (x INTEGER)")
            conn.commit()
        finally:
            conn.close()
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_corrupt_db_is_cache_miss(self):
        """Beschädigte DB: Öffnen, quick_check oder Strukturprüfung schlägt
        fehl — alle Wege führen deterministisch zu Cache-Miss."""
        data_dir, db_path, _ = self._build_cached("corrupt")
        self._corrupt_file(db_path)
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_fixture_count_mismatch_is_cache_miss(self):
        """Strukturell intakte DB, aber ein Idempotency-Record fehlt →
        Counts im Manifest stimmen nicht mehr mit der DB überein.
        (events ist per Trigger append-only, daher idempotency_records.)"""
        data_dir, db_path, manifest = self._build_cached("countmis")
        conn = sqlite3.connect(str(db_path))
        try:
            conn.execute(
                "DELETE FROM idempotency_records WHERE rowid = "
                "(SELECT rowid FROM idempotency_records LIMIT 1)"
            )
            conn.commit()
        finally:
            conn.close()
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_cache_miss_triggers_regular_rebuild(self):
        """Beschädigter Cache → build_dataset baut Fixture regulär neu."""
        data_dir, db_path, _ = self._build_cached("rebuild")
        self._corrupt_file(db_path)
        manifest = build_dataset("klein", data_dir)
        self.assertTrue(datasets.dataset_exists("klein", data_dir))
        self.assertEqual(manifest["counts"]["events"], 126)
        self.assertTrue(manifest["replay_consistent"])

    def test_valid_cache_is_not_rebuilt(self):
        """Gültiger Cache: build_dataset darf build_fixture nicht erneut
        aufrufen (Cache-Hit ohne Rebuild)."""
        data_dir, _, _ = self._build_cached("norebuild")
        with mock.patch.object(
            datasets, "build_fixture",
            side_effect=AssertionError("valid cache must not rebuild"),
        ):
            manifest = build_dataset("klein", data_dir)
        self.assertEqual(manifest["counts"]["items"], 25)

    def _rewrite_manifest(self, data_dir, mutate):
        _, manifest_path = datasets.dataset_paths("klein", data_dir)
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        mutate(saved)
        manifest_path.write_text(json.dumps(saved), encoding="utf-8")


class ReadOnlyCacheTests(GeneratorTestBase):
    """Cache-Validierung muss die Fixture-DB nachweislich nicht verändern."""

    def _build_cached(self, subdir="ro"):
        data_dir = self.tmp / subdir
        build_dataset("klein", data_dir)
        db_path, _ = datasets.dataset_paths("klein", data_dir)
        return data_dir, db_path

    def test_validator_connection_rejects_writes(self):
        """Die tatsächlich verwendete Verbindung ist read-only: eine
        Schreiboperation schlägt mit OperationalError fehl."""
        _, db_path = self._build_cached("conn")
        conn = datasets._connect_readonly(db_path)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("CREATE TABLE should_not_exist (x)")
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute(
                    "INSERT INTO items (item_id, task_id, item_type, status,"
                    " content, created_at, updated_at, version)"
                    " VALUES ('x','t','FACT','ACTIVE','c','n','n',1)"
                )
        finally:
            conn.close()

    def test_db_file_byte_identical_after_validation(self):
        data_dir, db_path = self._build_cached("bytes")
        before = hashlib.sha256(db_path.read_bytes()).digest()
        self.assertTrue(datasets.dataset_exists("klein", data_dir))
        after = hashlib.sha256(db_path.read_bytes()).digest()
        self.assertEqual(before, after)

    def test_validation_creates_no_files(self):
        """Keine -wal/-shm-Dateien und keine neuen Einträge im Verzeichnis."""
        data_dir, db_path = self._build_cached("nofiles")
        before = {p.name for p in data_dir.iterdir()}
        self.assertTrue(datasets.dataset_exists("klein", data_dir))
        after = {p.name for p in data_dir.iterdir()}
        self.assertEqual(before, after)
        self.assertFalse((data_dir / "klein.db-wal").exists())
        self.assertFalse((data_dir / "klein.db-shm").exists())

    def test_existing_sidecars_left_untouched(self):
        """Vorhandene Sidecars bleiben byte-identisch. Ein -wal-Sidecar
        (auch nur als Sentinel-Datei) erzwingt Cache-Miss; die
        Hauptdatei wird dabei nicht verändert."""
        data_dir, db_path = self._build_cached("sidecars")
        wal = data_dir / "klein.db-wal"
        shm = data_dir / "klein.db-shm"
        wal.write_bytes(b"sentinel-wal")
        shm.write_bytes(b"sentinel-shm")
        db_before = hashlib.sha256(db_path.read_bytes()).digest()
        self.assertFalse(datasets.dataset_exists("klein", data_dir))
        self.assertEqual(wal.read_bytes(), b"sentinel-wal")
        self.assertEqual(shm.read_bytes(), b"sentinel-shm")
        self.assertEqual(
            hashlib.sha256(db_path.read_bytes()).digest(), db_before
        )

    def test_uri_escapes_special_characters(self):
        """Pfad mit Leerzeichen und URI-Sonderzeichen bleibt öffnbar."""
        base = self.tmp / "dir with space&odd#chars"
        base.mkdir(parents=True)
        db_path = base / "fixture db.db"
        build_fixture(
            name="x", items=2, evidence=2, links=1, relationships=1,
            seed=1, db_path=db_path,
        )
        conn = datasets._connect_readonly(db_path)
        try:
            self.assertEqual(
                conn.execute("PRAGMA quick_check").fetchone()[0], "ok"
            )
        finally:
            conn.close()


class WalConsistencyTests(GeneratorTestBase):
    """Cache-Validator: vorhandenes -wal ⇒ immer Cache-Miss.

    Tests erzeugen echte WAL-Frames über eine offene Read/Write-
    SQLite-Verbindung (kein Mock, keine leeren Datei-Platzhalter).
    """

    def _build_cached(self, subdir="wal"):
        data_dir = self.tmp / subdir
        manifest = build_dataset("klein", data_dir)
        db_path, _ = datasets.dataset_paths("klein", data_dir)
        return data_dir, db_path, manifest

    @staticmethod
    def _open_writer(db_path):
        """Öffnet eine normale RW-Verbindung; writes landen im WAL,
        solange die Verbindung offen bleibt."""
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _assert_real_wal(self, data_dir, db_path):
        wal = data_dir / "klein.db-wal"
        self.assertTrue(wal.exists())
        self.assertGreater(wal.stat().st_size, 0)

    def test_checkpointed_db_without_wal_is_cache_hit(self):
        data_dir, db_path, _ = self._build_cached("clean")
        self.assertFalse((data_dir / "klein.db-wal").exists())
        self.assertTrue(datasets.dataset_exists("klein", data_dir))

    def test_open_wal_with_extra_row_is_cache_miss(self):
        """Nicht-checkpointeter INSERT (Idempotency-Record) → Miss,
        obwohl die Manifest-Counts noch zur Hauptdatei passen."""
        data_dir, db_path, _ = self._build_cached("walrow")
        conn = self._open_writer(db_path)
        try:
            conn.execute(
                "INSERT INTO idempotency_records "
                "(operation, idempotency_key, request_hash, response_json,"
                " created_at) VALUES ('x','k','h','{}','now')"
            )
            conn.commit()
            self._assert_real_wal(data_dir, db_path)
            self.assertFalse(datasets.dataset_exists("klein", data_dir))
            # Sidecars und Hauptdatei bleiben während der Prüfung
            # unverändert (Validator steigt vor dem Öffnen aus).
            wal = data_dir / "klein.db-wal"
            self.assertGreater(wal.stat().st_size, 0)
        finally:
            conn.close()

    def test_open_wal_same_counts_changed_content_is_cache_miss(self):
        """UPDATE ändert Inhalt bei identischen Zeilenzahlen → trotzdem
        Miss, weil -wal existiert (immutable sähe nur den alten Stand)."""
        data_dir, db_path, _ = self._build_cached("walupd")
        conn = self._open_writer(db_path)
        try:
            conn.execute(
                "UPDATE items SET content = content || ' [tampered]' "
                "WHERE item_id = (SELECT item_id FROM items LIMIT 1)"
            )
            conn.commit()
            self._assert_real_wal(data_dir, db_path)
            self.assertFalse(datasets.dataset_exists("klein", data_dir))
        finally:
            conn.close()

    def test_empty_wal_file_is_cache_miss(self):
        """Konservative Regel: -wal existiert ⇒ Miss, auch bei 0 Bytes."""
        data_dir, db_path, _ = self._build_cached("wal0")
        (data_dir / "klein.db-wal").write_bytes(b"")
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_shm_without_wal_is_cache_hit(self):
        """Verwaistes -shm ohne -wal enthält nur den WAL-Index, keine
        Daten → kein Miss; Datei bleibt unverändert."""
        data_dir, db_path, _ = self._build_cached("shmonly")
        shm = data_dir / "klein.db-shm"
        shm.write_bytes(b"sentinel-shm")
        self.assertTrue(datasets.dataset_exists("klein", data_dir))
        self.assertEqual(shm.read_bytes(), b"sentinel-shm")

    def test_wal_miss_leads_to_regular_rebuild(self):
        """Cache-Miss wegen WAL → build_dataset baut regulär neu."""
        data_dir, db_path, _ = self._build_cached("walrebuild")
        conn = self._open_writer(db_path)
        try:
            conn.execute(
                "INSERT INTO idempotency_records "
                "(operation, idempotency_key, request_hash, response_json,"
                " created_at) VALUES ('x','k','h','{}','now')"
            )
            conn.commit()
            self.assertFalse(datasets.dataset_exists("klein", data_dir))
        finally:
            conn.close()
        # Nach close() ist der WAL checkpointed; die zusätzliche Zeile
        # macht den Counts-Abgleich unplausibel → weiterhin Miss.
        manifest = build_dataset("klein", data_dir)
        self.assertTrue(datasets.dataset_exists("klein", data_dir))
        self.assertEqual(manifest["counts"]["events"], 126)
        self.assertTrue(manifest["replay_consistent"])

    def test_rebuilt_fixture_without_wal_is_cache_hit(self):
        data_dir, db_path, _ = self._build_cached("walclean")
        self.assertTrue(datasets.dataset_exists("klein", data_dir))
        self.assertFalse((data_dir / "klein.db-wal").exists())


class ManifestFieldTests(GeneratorTestBase):
    """Pflichtfelder und Count-Typen eines regulären v2-Manifests."""

    def _build_cached(self, subdir="mf"):
        data_dir = self.tmp / subdir
        build_dataset("klein", data_dir)
        return data_dir

    def _rewrite(self, data_dir, mutate):
        _, manifest_path = datasets.dataset_paths("klein", data_dir)
        saved = json.loads(manifest_path.read_text(encoding="utf-8"))
        mutate(saved)
        manifest_path.write_text(json.dumps(saved), encoding="utf-8")

    def test_complete_manifest_is_cache_hit(self):
        data_dir = self._build_cached("full")
        self.assertTrue(datasets.dataset_exists("klein", data_dir))

    def test_missing_task_id_is_cache_miss(self):
        data_dir = self._build_cached("notask")
        self._rewrite(data_dir, lambda m: m.pop("task_id"))
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_missing_counts_is_cache_miss(self):
        data_dir = self._build_cached("nocounts")
        self._rewrite(data_dir, lambda m: m.pop("counts"))
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_missing_single_count_field_is_cache_miss(self):
        for key in datasets._REQUIRED_COUNT_FIELDS:
            with self.subTest(field=key):
                sub = self.tmp / f"miss-{key}"
                sub.mkdir(parents=True)
                # eigener Datenbereich pro Subtest: Manifest mutieren
                data_dir = sub
                build_dataset("klein", data_dir)
                self._rewrite(data_dir, lambda m, k=key: m["counts"].pop(k))
                self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_count_bool_is_cache_miss(self):
        data_dir = self._build_cached("boolc")
        self._rewrite(data_dir, lambda m: m["counts"].__setitem__("items", True))
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_count_float_is_cache_miss(self):
        data_dir = self._build_cached("floatc")
        self._rewrite(
            data_dir, lambda m: m["counts"].__setitem__("events", 126.0)
        )
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_count_string_is_cache_miss(self):
        data_dir = self._build_cached("strc")
        self._rewrite(
            data_dir,
            lambda m: m["counts"].__setitem__("item_evidence_links", "25"),
        )
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_negative_count_is_cache_miss(self):
        data_dir = self._build_cached("negc")
        self._rewrite(
            data_dir, lambda m: m["counts"].__setitem__("evidence", -1)
        )
        self.assertFalse(datasets.dataset_exists("klein", data_dir))

    def test_incomplete_manifest_miss_rebuilds(self):
        """Unvollständiges Manifest → Cache-Miss → regulärer Rebuild."""
        data_dir = self._build_cached("rebuild-mf")
        self._rewrite(data_dir, lambda m: m.pop("task_id"))
        self.assertFalse(datasets.dataset_exists("klein", data_dir))
        manifest = build_dataset("klein", data_dir)
        self.assertTrue(manifest["replay_consistent"])
        self.assertTrue(datasets.dataset_exists("klein", data_dir))


class RngIndependenceTests(GeneratorTestBase):
    """F4: Link- und Relationship-Auswahl sind über getrennte RNGs entkoppelt."""

    def test_link_count_does_not_change_relationships(self):
        kw = dict(name="ind", items=30, evidence=30, relationships=40, seed=9)
        m1 = self._build(links=15, subdir="a", **kw)
        m2 = self._build(links=60, subdir="b", **kw)
        self.assertEqual(self._index_patterns(m1)[1], self._index_patterns(m2)[1])
        self.assertNotEqual(self._index_patterns(m1)[0], self._index_patterns(m2)[0])

    def test_relationship_count_does_not_change_links(self):
        kw = dict(name="ind2", items=30, evidence=30, links=30, seed=9)
        m1 = self._build(relationships=10, subdir="a", **kw)
        m2 = self._build(relationships=80, subdir="b", **kw)
        self.assertEqual(self._index_patterns(m1)[0], self._index_patterns(m2)[0])
        self.assertNotEqual(self._index_patterns(m1)[1], self._index_patterns(m2)[1])


class ValidationTests(GeneratorTestBase):
    """F5: Ungültige Parameter werden vor Datenbankoperationen abgelehnt."""

    def test_negative_values_rejected(self):
        for field in ("items", "evidence", "links", "relationships"):
            with self.subTest(field=field):
                kw = dict(items=4, evidence=4, links=4, relationships=4)
                kw[field] = -1
                self._assert_rejected(f"neg-{field}", name="x", seed=1, **kw)

    def test_bool_values_rejected(self):
        for field in ("items", "evidence", "links", "relationships"):
            with self.subTest(field=field):
                kw = dict(items=4, evidence=4, links=4, relationships=4)
                kw[field] = True
                self._assert_rejected(f"bool-{field}", name="x", seed=1, **kw)

    def test_non_int_values_rejected(self):
        for bad in (4.0, "4", None):
            with self.subTest(value=bad):
                self._assert_rejected(
                    f"type-{type(bad).__name__}", name="x", seed=1,
                    items=bad, evidence=4, links=0, relationships=0,
                )

    def test_zero_values_accepted(self):
        manifest = self._build(
            name="zeros", items=0, evidence=0, links=0, relationships=0, seed=1,
        )
        self.assertEqual(manifest["counts"]["items"], 0)
        self.assertEqual(manifest["counts"]["events"], 1)
        self.assertTrue(manifest["replay_consistent"])

    def test_links_above_space_rejected(self):
        # Link-Raum: 2 × 3 × 3 Relationen = 18
        self._assert_rejected(
            "links-over", name="x", seed=1,
            items=2, evidence=3, links=19, relationships=0,
        )
        manifest = self._build(
            name="links-max", items=2, evidence=3, links=18,
            relationships=0, seed=1,
        )
        self.assertEqual(manifest["counts"]["item_evidence_links"], 18)

    def test_relationships_above_space_rejected(self):
        # Rel-Raum: 3 × 2 × 2 Typen = 12
        self._assert_rejected(
            "rels-over", name="x", seed=1,
            items=3, evidence=3, links=0, relationships=13,
        )
        manifest = self._build(
            name="rels-max", items=3, evidence=3, links=0,
            relationships=12, seed=1,
        )
        self.assertEqual(manifest["counts"]["relationships"], 12)

    def test_empty_space_rejected(self):
        self._assert_rejected(
            "empty-link", name="x", seed=1,
            items=0, evidence=5, links=1, relationships=0,
        )
        self._assert_rejected(
            "empty-rel", name="x", seed=1,
            items=1, evidence=5, links=0, relationships=1,
        )


class SelectionErrorTests(unittest.TestCase):
    """F6: Auswahlfehler sind eindeutig typisiert."""

    def test_space_exhausted_is_typed(self):
        with self.assertRaises(datasets.SelectionSpaceExhausted):
            datasets._unique_picks(5, lambda: ("k", "p"), space_size=4)

    def test_attempt_limit_is_typed_and_distinct(self):
        # draw() liefert immer denselben Key: nur 1 unique Pick möglich,
        # count=2 scheitert am Attempt-Limit — keine Erschöpfung behauptet.
        with self.assertRaises(datasets.SelectionAttemptLimitExceeded) as ctx:
            datasets._unique_picks(2, lambda: ("k", "p"), space_size=100)
        self.assertNotIsInstance(ctx.exception, datasets.SelectionSpaceExhausted)
        self.assertIn("not proven exhausted", str(ctx.exception))

    def test_selection_errors_are_runtime_errors(self):
        self.assertTrue(issubclass(datasets.SelectionSpaceExhausted, RuntimeError))
        self.assertTrue(issubclass(datasets.SelectionAttemptLimitExceeded, RuntimeError))


class BoundaryIntegrityTests(GeneratorTestBase):
    """F7: Grenzfälle und Integrität der erzeugten Fixtures."""

    def test_links_zero_and_one(self):
        for links in (0, 1):
            with self.subTest(links=links):
                manifest = self._build(
                    name=f"l{links}", items=5, evidence=5,
                    links=links, relationships=0, seed=2,
                )
                self.assertEqual(manifest["counts"]["item_evidence_links"], links)
                self.assertEqual(manifest["counts"]["events"], 1 + 5 + 5 + links)
                self.assertTrue(manifest["replay_consistent"])

    def test_max_link_utilization(self):
        manifest = self._build(
            name="linkmax", items=4, evidence=4, links=48,
            relationships=0, seed=2,
        )
        self.assertEqual(manifest["counts"]["item_evidence_links"], 48)
        self.assertTrue(manifest["replay_consistent"])

    def test_max_relationship_utilization(self):
        manifest = self._build(
            name="relmax", items=4, evidence=4, links=0,
            relationships=24, seed=2,
        )
        self.assertEqual(manifest["counts"]["relationships"], 24)
        self.assertTrue(manifest["replay_consistent"])

    def test_items_one_relationships_rejected(self):
        self._assert_rejected(
            "items1", name="rej", seed=1,
            items=1, evidence=2, links=0, relationships=1,
        )

    def test_asymmetric_sizes(self):
        manifest = self._build(
            name="asym", items=2, evidence=5, links=30,
            relationships=4, seed=2,
        )
        counts = manifest["counts"]
        self.assertEqual(counts["items"], 2)
        self.assertEqual(counts["evidence"], 5)
        self.assertEqual(counts["item_evidence_links"], 30)
        self.assertEqual(counts["relationships"], 4)
        self.assertTrue(manifest["replay_consistent"])


class ContextLinkPresenceTests(GeneratorTestBase):
    """F7: Evidence-Links sind im rekonstruierten Kontext und im
    AgentGateway-Dokument tatsächlich enthalten — nicht nur gezählt."""

    def _expected_link_set(self, manifest):
        snapshot, _, _ = self._snapshot(manifest)
        return {
            (l["item_id"], l["evidence_id"], l["relation"])
            for l in snapshot.item_evidence
        }

    def test_links_in_reconstructed_context(self):
        manifest = self._build(
            name="ctx", items=6, evidence=6, links=15,
            relationships=4, seed=8,
        )
        store = SQLiteStore(manifest["db_path"])
        self.addCleanup(store.close)
        rsm = ReasoningStateManager(store)
        context = rsm.reconstruct_context(task_id=manifest["task_id"])
        got = {
            (e.data["item_id"], e.data["evidence_id"], e.data["relation"])
            for e in context.snapshot.item_evidence
        }
        self.assertEqual(got, self._expected_link_set(manifest))
        self.assertEqual(len(got), 15)

    def test_links_in_gateway_document(self):
        manifest = self._build(
            name="gw", items=6, evidence=6, links=15,
            relationships=4, seed=8,
        )
        store = SQLiteStore(manifest["db_path"])
        self.addCleanup(store.close)
        rsm = ReasoningStateManager(store)
        gateway = AgentGateway(rsm)
        doc = gateway.get_context(json.dumps({
            "schema_version": 1,
            "kind": "CURRENT",
            "task_id": manifest["task_id"],
        }))
        self.assertNotIn("error", doc)
        got = {
            (e["item_id"], e["evidence_id"], e["relation"])
            for e in doc["item_evidence"]
        }
        self.assertEqual(got, self._expected_link_set(manifest))
        self.assertEqual(len(got), 15)


if __name__ == "__main__":
    unittest.main()
