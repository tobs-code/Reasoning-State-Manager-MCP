from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .errors import StorageBusy, StorageError


# SQLite serializes schema changes per database, but two connections can still
# interleave DROP/CREATE statements from executescript.  Serialize the
# additive initializer within this process so an existing database is never
# opened while its trigger set is being replaced.
_INITIALIZE_LOCK = threading.RLock()

# Schema-Versionen: 0 = Legacy (CHECK-Listen ohne REQUIREMENT/VERIFICATION/
# VERIFIES), 1 = aktuelles Schema. ``PRAGMA user_version`` wird innerhalb
# der Migrations-Transaktion gesetzt und ist damit atomar mit dem Rebuild.
_SCHEMA_VERSION = 1

# Atomare Tabellen-Rebuilds für die Migration 0 -> 1, pro Tabelle gekapselt.
# SQLite kann CHECK-Constraints nicht verändern; vorhandene Tabellen werden
# neu angelegt, Daten übernommen, umbenannt und Indizes neu erstellt. Die
# FK-Klauseln und ``UNIQUE(item_id, task_id)`` bleiben wortgleich, damit
# ``_validate_fork_schema`` und die Child-Tabellen (``item_evidence``,
# ``relationships``) weiterhin gültige Parent-Keys vorfinden. Sehr alte
# Bestands-DBs können einzelne Tabellen (z. B. ``relationships``) noch nicht
# besitzen — der Rebuild läuft daher nur für tatsächlich vorhandene Tabellen.
_MIGRATION_ITEMS_DDL = (
    """CREATE TABLE items_new (
    item_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK (item_type IN ('FACT', 'HYPOTHESIS', 'DECISION', 'CONSTRAINT', 'OPEN', 'REQUIREMENT', 'VERIFICATION')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'UNDER_REVIEW', 'CONFIRMED', 'REJECTED', 'INVALIDATED', 'RESOLVED')),
    content TEXT NOT NULL,
    content_revision INTEGER NOT NULL DEFAULT 1 CHECK (content_revision = 1),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    UNIQUE (item_id, task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
)""",
    "INSERT INTO items_new SELECT * FROM items",
    "DROP TABLE items",
    "ALTER TABLE items_new RENAME TO items",
    "CREATE INDEX idx_items_task_status ON items(task_id, status)",
)

_MIGRATION_RELATIONSHIPS_DDL = (
    """CREATE TABLE relationships_new (
    relationship_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    source_item_id TEXT NOT NULL,
    source_item_task_id TEXT NOT NULL,
    target_item_id TEXT NOT NULL,
    target_item_task_id TEXT NOT NULL,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('RELATES_TO', 'DEPENDS_ON', 'REQUIRES', 'CONTRADICTS', 'VERIFIES')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'REVOKED')),
    relationship_version INTEGER NOT NULL CHECK (relationship_version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL CHECK (length(created_by) BETWEEN 1 AND 128),
    revoked_at TEXT,
    revoked_reason TEXT,
    CHECK (task_id = source_item_task_id),
    CHECK (task_id = target_item_task_id),
    CHECK (source_item_id <> target_item_id),
    CHECK (relation_type NOT IN ('RELATES_TO', 'CONTRADICTS') OR source_item_id < target_item_id),
    CHECK ((status = 'ACTIVE' AND revoked_at IS NULL AND revoked_reason IS NULL)
        OR (status = 'REVOKED' AND revoked_at IS NOT NULL AND length(revoked_reason) BETWEEN 1 AND 2000)),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (source_item_id, source_item_task_id) REFERENCES items(item_id, task_id),
    FOREIGN KEY (target_item_id, target_item_task_id) REFERENCES items(item_id, task_id)
)""",
    "INSERT INTO relationships_new SELECT * FROM relationships",
    "DROP TABLE relationships",
    "ALTER TABLE relationships_new RENAME TO relationships",
    "CREATE INDEX idx_relationships_task ON relationships(task_id, status, relation_type)",
    "CREATE INDEX idx_relationships_source ON relationships(task_id, source_item_id, status)",
    "CREATE INDEX idx_relationships_target ON relationships(task_id, target_item_id, status)",
    "CREATE UNIQUE INDEX relationships_active_identity ON relationships(task_id, source_item_id, target_item_id, relation_type) WHERE status = 'ACTIVE'",
)


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('ACTIVE')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_event_seq INTEGER NOT NULL DEFAULT 0 CHECK (last_event_seq >= 0)
);

CREATE TABLE IF NOT EXISTS items (
    item_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    item_type TEXT NOT NULL CHECK (item_type IN ('FACT', 'HYPOTHESIS', 'DECISION', 'CONSTRAINT', 'OPEN', 'REQUIREMENT', 'VERIFICATION')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'UNDER_REVIEW', 'CONFIRMED', 'REJECTED', 'INVALIDATED', 'RESOLVED')),
    content TEXT NOT NULL,
    content_revision INTEGER NOT NULL DEFAULT 1 CHECK (content_revision = 1),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    UNIQUE (item_id, task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS evidence (
    evidence_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    locator TEXT,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    provenance_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (evidence_id, task_id),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS item_evidence (
    item_id TEXT NOT NULL,
    item_task_id TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    evidence_task_id TEXT NOT NULL,
    relation TEXT NOT NULL CHECK (relation IN ('SUPPORTS', 'CONTRADICTS', 'CONTEXT')),
    created_at TEXT NOT NULL,
    created_by TEXT,
    PRIMARY KEY (item_id, evidence_id, relation),
    FOREIGN KEY (item_id, item_task_id) REFERENCES items(item_id, task_id),
    FOREIGN KEY (evidence_id, evidence_task_id) REFERENCES evidence(evidence_id, task_id),
    CHECK (item_task_id = evidence_task_id)
);

CREATE TABLE IF NOT EXISTS relationships (
    relationship_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    source_item_id TEXT NOT NULL,
    source_item_task_id TEXT NOT NULL,
    target_item_id TEXT NOT NULL,
    target_item_task_id TEXT NOT NULL,
    relation_type TEXT NOT NULL CHECK (relation_type IN ('RELATES_TO', 'DEPENDS_ON', 'REQUIRES', 'CONTRADICTS', 'VERIFIES')),
    status TEXT NOT NULL CHECK (status IN ('ACTIVE', 'REVOKED')),
    relationship_version INTEGER NOT NULL CHECK (relationship_version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    created_by TEXT NOT NULL CHECK (length(created_by) BETWEEN 1 AND 128),
    revoked_at TEXT,
    revoked_reason TEXT,
    CHECK (task_id = source_item_task_id),
    CHECK (task_id = target_item_task_id),
    CHECK (source_item_id <> target_item_id),
    CHECK (relation_type NOT IN ('RELATES_TO', 'CONTRADICTS') OR source_item_id < target_item_id),
    CHECK ((status = 'ACTIVE' AND revoked_at IS NULL AND revoked_reason IS NULL)
        OR (status = 'REVOKED' AND revoked_at IS NOT NULL AND length(revoked_reason) BETWEEN 1 AND 2000)),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (source_item_id, source_item_task_id) REFERENCES items(item_id, task_id),
    FOREIGN KEY (target_item_id, target_item_task_id) REFERENCES items(item_id, task_id)
);

CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    event_seq INTEGER NOT NULL CHECK (event_seq >= 1),
    aggregate_type TEXT NOT NULL,
    aggregate_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    previous_status TEXT,
    new_status TEXT,
    previous_version INTEGER,
    new_version INTEGER,
    reason TEXT NOT NULL,
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (task_id, event_seq),
    FOREIGN KEY (task_id) REFERENCES tasks(task_id)
);

CREATE TABLE IF NOT EXISTS idempotency_records (
    operation TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (operation, idempotency_key)
);

CREATE TABLE IF NOT EXISTS task_forks (
    fork_task_id TEXT PRIMARY KEY,
    source_task_id TEXT NOT NULL,
    source_sequence INTEGER NOT NULL CHECK (source_sequence >= 1),
    forked_at TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1 CHECK (schema_version = 1),
    CHECK (fork_task_id <> source_task_id),
    FOREIGN KEY (fork_task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (source_task_id) REFERENCES tasks(task_id),
    FOREIGN KEY (source_task_id, source_sequence)
        REFERENCES events(task_id, event_seq)
);

CREATE TABLE IF NOT EXISTS fork_id_map (
    fork_task_id TEXT NOT NULL,
    entity_type TEXT NOT NULL
        CHECK (entity_type IN ('ITEM', 'EVIDENCE', 'RELATIONSHIP')),
    source_entity_id TEXT NOT NULL,
    fork_entity_id TEXT NOT NULL,
    PRIMARY KEY (fork_task_id, entity_type, source_entity_id),
    UNIQUE (fork_task_id, entity_type, fork_entity_id),
    FOREIGN KEY (fork_task_id) REFERENCES task_forks(fork_task_id)
);

CREATE TABLE IF NOT EXISTS fork_link_map (
    fork_task_id TEXT NOT NULL,
    source_item_id TEXT NOT NULL,
    source_evidence_id TEXT NOT NULL,
    relation TEXT NOT NULL
        CHECK (relation IN ('SUPPORTS', 'CONTRADICTS', 'CONTEXT')),
    fork_item_id TEXT NOT NULL,
    fork_evidence_id TEXT NOT NULL,
    PRIMARY KEY (
        fork_task_id,
        source_item_id,
        source_evidence_id,
        relation
    ),
    UNIQUE (
        fork_task_id,
        fork_item_id,
        fork_evidence_id,
        relation
    ),
    FOREIGN KEY (fork_task_id)
        REFERENCES task_forks(fork_task_id),
    FOREIGN KEY (fork_item_id, fork_evidence_id, relation)
        REFERENCES item_evidence(item_id, evidence_id, relation)
);

CREATE INDEX IF NOT EXISTS idx_items_task_status ON items(task_id, status);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id);
CREATE INDEX IF NOT EXISTS idx_events_task_seq ON events(task_id, event_seq);
CREATE INDEX IF NOT EXISTS idx_events_aggregate ON events(aggregate_type, aggregate_id);
CREATE UNIQUE INDEX IF NOT EXISTS relationships_active_identity
ON relationships(task_id, source_item_id, target_item_id, relation_type)
WHERE status = 'ACTIVE';
CREATE INDEX IF NOT EXISTS idx_relationships_task ON relationships(task_id, status, relation_type);
CREATE INDEX IF NOT EXISTS idx_relationships_source ON relationships(task_id, source_item_id, status);
CREATE INDEX IF NOT EXISTS idx_relationships_target ON relationships(task_id, target_item_id, status);

DROP TRIGGER IF EXISTS events_valid_aggregate_type;
CREATE TRIGGER events_valid_aggregate_type
BEFORE INSERT ON events
WHEN NEW.aggregate_type NOT IN ('TASK', 'ITEM', 'EVIDENCE', 'ITEM_EVIDENCE', 'RELATIONSHIP')
BEGIN
    SELECT RAISE(ABORT, 'unknown event aggregate type');
END;

CREATE TRIGGER IF NOT EXISTS events_relationship_aggregate_same_task
BEFORE INSERT ON events
WHEN NEW.aggregate_type = 'RELATIONSHIP'
 AND NOT EXISTS (
     SELECT 1 FROM relationships
     WHERE relationship_id = NEW.aggregate_id
       AND task_id = NEW.task_id
 )
BEGIN
    SELECT RAISE(ABORT, 'relationship event aggregate does not belong to event task');
END;

CREATE TRIGGER IF NOT EXISTS events_task_aggregate_same_task
BEFORE INSERT ON events
WHEN NEW.aggregate_type = 'TASK'
 AND NOT EXISTS (
     SELECT 1 FROM tasks
     WHERE task_id = NEW.task_id
       AND task_id = NEW.aggregate_id
 )
BEGIN
    SELECT RAISE(ABORT, 'task event aggregate does not belong to event task');
END;

CREATE TRIGGER IF NOT EXISTS events_item_aggregate_same_task
BEFORE INSERT ON events
WHEN NEW.aggregate_type = 'ITEM'
 AND NOT EXISTS (
     SELECT 1 FROM items
     WHERE item_id = NEW.aggregate_id
       AND task_id = NEW.task_id
 )
BEGIN
    SELECT RAISE(ABORT, 'item event aggregate does not belong to event task');
END;

CREATE TRIGGER IF NOT EXISTS events_evidence_aggregate_same_task
BEFORE INSERT ON events
WHEN NEW.aggregate_type = 'EVIDENCE'
 AND NOT EXISTS (
     SELECT 1 FROM evidence
     WHERE evidence_id = NEW.aggregate_id
       AND task_id = NEW.task_id
 )
BEGIN
    SELECT RAISE(ABORT, 'evidence event aggregate does not belong to event task');
END;

CREATE TRIGGER IF NOT EXISTS events_item_evidence_aggregate_same_task
BEFORE INSERT ON events
WHEN NEW.aggregate_type = 'ITEM_EVIDENCE'
 AND NOT EXISTS (
     SELECT 1
     FROM item_evidence ie
     JOIN items i
       ON i.item_id = ie.item_id
      AND i.task_id = ie.item_task_id
     JOIN evidence e
       ON e.evidence_id = ie.evidence_id
      AND e.task_id = ie.evidence_task_id
     WHERE ie.item_id = NEW.aggregate_id
       AND ie.item_task_id = NEW.task_id
       AND ie.evidence_id = json_extract(NEW.payload_json, '$.item_evidence.evidence_id')
       AND ie.evidence_task_id = NEW.task_id
 )
BEGIN
    SELECT RAISE(ABORT, 'item-evidence event aggregate does not belong to event task');
END;

CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;

CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'events are append-only'); END;
"""


class SQLiteStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        with _INITIALIZE_LOCK:
            self.connection = self._open()
            try:
                self.initialize()
            except Exception:
                self.connection.close()
                raise

    def _open(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, isolation_level=None, timeout=5.0)
        connection.row_factory = sqlite3.Row
        self._configure_connection(connection)
        return connection

    @staticmethod
    def _configure_connection(connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA busy_timeout = 5000")
        # SQLite cannot use WAL for a private :memory: database. File-backed
        # databases must use WAL; the in-memory mode is only a test adapter.
        if connection.execute("PRAGMA database_list").fetchone()[2] != "":
            if connection.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
                raise StorageError("SQLite WAL mode could not be enabled")

    def new_connection(self) -> sqlite3.Connection:
        connection = self._open()
        return connection

    def initialize(self) -> None:
        try:
            with _INITIALIZE_LOCK:
                self._initialize()
        except sqlite3.Error as exc:
            self._rollback_quietly()
            raise StorageError(str(exc)) from exc
        except Exception:
            self._rollback_quietly()
            raise

    def _initialize(self) -> None:
        version = int(
            self.connection.execute("PRAGMA user_version").fetchone()[0]
        )
        if version > _SCHEMA_VERSION:
            raise StorageError(f"unsupported schema version: {version}")
        legacy = version == 0 and self._has_table("items")
        if legacy:
            self._migrate_legacy()
        self.connection.execute("BEGIN IMMEDIATE")
        statement = ""
        for line in SCHEMA.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                if statement.strip():
                    self.connection.execute(statement)
                statement = ""
        if statement.strip():
            self.connection.execute(statement)
        self._validate_fork_schema(self.connection)
        self.connection.execute("COMMIT")
        if not legacy:
            # Frische Datenbank: SCHEMA enthält bereits das Zielschema.
            self.connection.execute(
                f"PRAGMA user_version = {_SCHEMA_VERSION}"
            )

    def _has_table(self, name: str) -> bool:
        row = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (name,),
        ).fetchone()
        return row is not None

    def _migrate_legacy(self) -> None:
        """Atomarer Rebuild von ``items``/``relationships`` (user_version 0 -> 1).

        ``PRAGMA foreign_keys`` ist verbindungsbezogen und in einer
        Transaktion nichtänderbar — daher wird es vor ``BEGIN IMMEDIATE``
        deaktiviert und im ``finally`` garantiert wiederhergestellt.
        ``user_version`` wird innerhalb derselben Transaktion gelesen und
        gesetzt; ``BEGIN IMMEDIATE`` serialisiert den Ablauf auch
        prozessübergreifend, sodass ein parallel initialisierender Prozess
        den bereits migrierten Stand erkennt.

        ``PRAGMA legacy_alter_table`` ist verbindungsbezogen und in einer
        Transaktion nicht änderbar — es wird daher ebenfalls vor
        ``BEGIN IMMEDIATE`` gesetzt. Ohne diese Einstellung parsiert
        ``ALTER TABLE ... RENAME`` abhängige Schema-Objekte neu; die
        Trigger auf ``events`` referenzieren ``items``/``relationships``
        namentlich und schlagen fehl, solange die alte Tabelle gedroppt und
        die neue noch nicht umbenannt ist. Der Legacy-Modus unterbindet
        das Umschreiben von Referenzen — hier nicht nötig, da die
        Tabellennamen identisch bleiben.
        """
        conn = self.connection
        conn.execute("PRAGMA foreign_keys = OFF")
        previous_legacy_alter_table = int(
            conn.execute("PRAGMA legacy_alter_table").fetchone()[0]
        )
        conn.execute("PRAGMA legacy_alter_table = ON")
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                version = int(
                    conn.execute("PRAGMA user_version").fetchone()[0]
                )
                if version == _SCHEMA_VERSION:
                    # Ein anderer Prozess hat die Migration bereits
                    # committed; der Schreibpfad ist damit abgeschlossen.
                    conn.execute("COMMIT")
                    return
                if version > _SCHEMA_VERSION:
                    raise StorageError(
                        f"unsupported schema version: {version}"
                    )
                # Rebuild nur für tatsächlich vorhandene Tabellen; sehr
                # alte Bestände können z. B. ``relationships`` noch nicht
                # besitzen — die fehlende Tabelle entsteht schema
                # run mit dem aktuellen CHECK.
                for table, ddl in (
                    ("items", _MIGRATION_ITEMS_DDL),
                    ("relationships", _MIGRATION_RELATIONSHIPS_DDL),
                ):
                    if self._has_table(table):
                        for statement in ddl:
                            conn.execute(statement)
                violations = conn.execute(
                    "PRAGMA foreign_key_check"
                ).fetchall()
                if violations:
                    raise StorageError(
                        "foreign_key_check failed during schema migration"
                    )
                conn.execute(
                    f"PRAGMA user_version = {_SCHEMA_VERSION}"
                )
                conn.execute("COMMIT")
            except Exception:
                self._rollback_quietly()
                raise
        finally:
            conn.execute(
                "PRAGMA legacy_alter_table = "
                f"{previous_legacy_alter_table}"
            )
            conn.execute("PRAGMA foreign_keys = ON")

    @staticmethod
    def _has_unique_key(
        connection: sqlite3.Connection, table: str, columns: list[str]
    ) -> bool:
        for index in connection.execute(f'PRAGMA index_list("{table}")').fetchall():
            if not index["unique"] or index["partial"]:
                continue
            name = index["name"].replace('"', '""')
            actual = [
                info["name"]
                for info in connection.execute(
                    f'PRAGMA index_info("{name}")'
                ).fetchall()
            ]
            if actual == columns:
                return True
        return False

    @classmethod
    def _validate_fork_schema(cls, connection: sqlite3.Connection) -> None:
        if connection.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
            raise StorageError("foreign key enforcement is not enabled")
        if not cls._has_unique_key(
            connection, "item_evidence", ["item_id", "evidence_id", "relation"]
        ):
            raise StorageError(
                "item_evidence lacks the unique parent key required by fork_link_map"
            )
        expected = [
            ("task_forks", "tasks", ["fork_task_id"], ["task_id"]),
            ("task_forks", "tasks", ["source_task_id"], ["task_id"]),
            ("task_forks", "events", ["source_task_id", "source_sequence"],
             ["task_id", "event_seq"]),
            ("fork_id_map", "task_forks", ["fork_task_id"], ["fork_task_id"]),
            ("fork_link_map", "task_forks", ["fork_task_id"], ["fork_task_id"]),
            ("fork_link_map", "item_evidence",
             ["fork_item_id", "fork_evidence_id", "relation"],
             ["item_id", "evidence_id", "relation"]),
        ]
        for child, parent, from_columns, to_columns in expected:
            groups: dict[int, list[sqlite3.Row]] = {}
            for row in connection.execute(
                f'PRAGMA foreign_key_list("{child}")'
            ).fetchall():
                if row["table"] == parent:
                    groups.setdefault(row["id"], []).append(row)
            matched = False
            for rows in groups.values():
                rows.sort(key=lambda row: row["seq"])
                if ([row["from"] for row in rows] == from_columns
                        and [row["to"] for row in rows] == to_columns):
                    matched = True
                    break
            if not matched:
                raise StorageError(
                    f"{child} lacks the required foreign key to {parent}"
                )
            if not cls._has_unique_key(connection, parent, to_columns):
                raise StorageError(
                    f"{parent} lacks the unique parent key required by {child}"
                )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            yield self.connection
            self.connection.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            self._rollback_quietly()
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise StorageBusy(str(exc)) from exc
            raise StorageError(str(exc)) from exc
        except sqlite3.Error as exc:
            self._rollback_quietly()
            raise StorageError(str(exc)) from exc
        except Exception:
            self._rollback_quietly()
            raise

    @contextmanager
    def _read_transaction(self) -> Iterator[sqlite3.Connection]:
        """Provide one consistent, short-lived SQLite read snapshot."""
        try:
            self.connection.execute("BEGIN")
            yield self.connection
            self.connection.execute("COMMIT")
        except sqlite3.OperationalError as exc:
            self._rollback_quietly()
            if "locked" in str(exc).lower() or "busy" in str(exc).lower():
                raise StorageBusy(str(exc)) from exc
            raise StorageError(str(exc)) from exc
        except sqlite3.Error as exc:
            self._rollback_quietly()
            raise StorageError(str(exc)) from exc
        except Exception:
            self._rollback_quietly()
            raise

    def _rollback_quietly(self) -> None:
        try:
            self.connection.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    def close(self) -> None:
        self.connection.close()

    def __enter__(self) -> "SQLiteStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
