"""Persistent, append-only storage for Lumen.

Three things live under one data directory:

* ``lumen.db`` - SQLite database (WAL mode) holding document records and the
  hash-chained audit ledger. Both tables are append-only: SQLite triggers abort
  any UPDATE or DELETE.
* ``blobs/<first 2 hex>/<full sha256 hex>`` - content-addressed raw bytes, written
  atomically and re-hashed on every read.

Since schema version 2 the database also holds ``records``: generic insert-only
JSON records addressed by ``(kind, record_id)`` (for example recorded model
calls, kind ``llm_call``). Older databases are migrated in place on open; the
migration only adds tables and appends a ``schema_migration`` ledger event.

Thread safety: each thread gets its own sqlite3 connection (``threading.local``).
Appends run inside ``BEGIN IMMEDIATE`` with a busy timeout and read the chain
head inside that same transaction, so concurrent appends from threads *or*
separate processes serialize on SQLite's write lock and stay correctly chained.

The schema is kept as the ``SCHEMA_SQL`` string constant below rather than a
packaged ``.sql`` file, so it ships with the module without packaging config.
No payload contents are ever logged.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..audit import GENESIS_PREVIOUS_HASH, RULE_VERSION, canonical_json, hash_payload
from ..models import AuditVerification

SCHEMA_VERSION = 2
CODE_VERSION = "lumen-api/0.2.0"
DB_FILENAME = "lumen.db"
BLOB_DIRNAME = "blobs"
BUSY_TIMEOUT_MS = 30_000

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

# Version-1 schema. Frozen: never edit it; add a migration to MIGRATIONS instead.
SCHEMA_SQL = f"""
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    document_id  TEXT PRIMARY KEY,
    raw_sha256   TEXT NOT NULL,
    input_method TEXT NOT NULL CHECK (input_method IN ('url', 'manual_text')),
    fetched_at   TEXT NOT NULL,
    content_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_events (
    seq                 INTEGER NOT NULL UNIQUE CHECK (seq >= 0),
    event_id            TEXT NOT NULL UNIQUE,
    timestamp           TEXT NOT NULL,
    subject_id          TEXT,
    actor_type          TEXT NOT NULL,
    actor_id            TEXT NOT NULL,
    operation           TEXT NOT NULL,
    reason              TEXT NOT NULL,
    input_hash          TEXT NOT NULL,
    output_hash         TEXT NOT NULL,
    rule_version        TEXT NOT NULL,
    model_version       TEXT NOT NULL,
    prompt_hash         TEXT NOT NULL,
    code_version        TEXT NOT NULL,
    metadata_json       TEXT NOT NULL,
    previous_event_hash TEXT NOT NULL,
    event_hash          TEXT NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS ledger_events_subject ON ledger_events (subject_id, seq);

-- Append-only enforcement.
CREATE TRIGGER IF NOT EXISTS ledger_events_no_update
BEFORE UPDATE ON ledger_events
BEGIN SELECT RAISE(ABORT, 'ledger_events is append-only: UPDATE forbidden'); END;

CREATE TRIGGER IF NOT EXISTS ledger_events_no_delete
BEFORE DELETE ON ledger_events
BEGIN SELECT RAISE(ABORT, 'ledger_events is append-only: DELETE forbidden'); END;

CREATE TRIGGER IF NOT EXISTS documents_no_update
BEFORE UPDATE ON documents
BEGIN SELECT RAISE(ABORT, 'documents is insert-only: UPDATE forbidden'); END;

CREATE TRIGGER IF NOT EXISTS documents_no_delete
BEFORE DELETE ON documents
BEGIN SELECT RAISE(ABORT, 'documents is insert-only: DELETE forbidden'); END;

-- Chain enforcement on INSERT: seq must be exactly head+1 and
-- previous_event_hash must equal the prior row's event_hash (genesis: zeros).
CREATE TRIGGER IF NOT EXISTS ledger_events_chain_check
BEFORE INSERT ON ledger_events
WHEN NEW.seq != (SELECT COALESCE(MAX(seq), -1) + 1 FROM ledger_events)
  OR (NEW.seq = 0 AND NEW.previous_event_hash != '{GENESIS_PREVIOUS_HASH}')
  OR (NEW.seq > 0 AND NEW.previous_event_hash IS NOT
        (SELECT event_hash FROM ledger_events WHERE seq = NEW.seq - 1))
BEGIN SELECT RAISE(ABORT, 'ledger_events chain violation: bad seq or previous_event_hash'); END;
"""

# Version 2: generic insert-only records (e.g. recorded model calls).
RECORDS_SQL = """
CREATE TABLE IF NOT EXISTS records (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind       TEXT NOT NULL,
    record_id  TEXT NOT NULL,
    subject_id TEXT,
    created_at TEXT NOT NULL,
    body_json  TEXT NOT NULL,
    UNIQUE (kind, record_id)
);

CREATE INDEX IF NOT EXISTS records_kind_subject ON records (kind, subject_id, seq);

CREATE TRIGGER IF NOT EXISTS records_no_update
BEFORE UPDATE ON records
BEGIN SELECT RAISE(ABORT, 'records is insert-only: UPDATE forbidden'); END;

CREATE TRIGGER IF NOT EXISTS records_no_delete
BEFORE DELETE ON records
BEGIN SELECT RAISE(ABORT, 'records is insert-only: DELETE forbidden'); END;
"""

# target version -> SQL that upgrades a database from (target - 1). Additive only.
MIGRATIONS: dict[int, str] = {2: RECORDS_SQL}

_EVENT_COLUMNS = (
    "seq",
    "event_id",
    "timestamp",
    "subject_id",
    "actor_type",
    "actor_id",
    "operation",
    "reason",
    "input_hash",
    "output_hash",
    "rule_version",
    "model_version",
    "prompt_hash",
    "code_version",
    "metadata_json",
    "previous_event_hash",
    "event_hash",
)


class StorageError(Exception):
    """Raised for any storage integrity, serialization or lookup failure."""


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(timezone.utc)


def format_timestamp(value: datetime) -> str:
    """Fixed-precision ISO 8601 UTC string, e.g. 2026-01-02T03:04:05.000006Z."""

    return _to_utc(value).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_timestamp(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


def manual_text_document_id(raw: bytes) -> str:
    return "doc-" + sha256(b"manual_text\x00" + raw).hexdigest()[:16]


def screenshot_document_id(image_sha256: str, text_sha256: str | None) -> str:
    identity = f"screenshot\x00{image_sha256}{text_sha256 or ''}"
    return "doc-" + sha256(identity.encode("ascii")).hexdigest()[:16]


class StoredDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str
    input_method: Literal["url", "manual_text"]
    requested_url: str | None
    final_url: str | None
    raw_sha256: str
    raw_content_type: str | None
    text_sha256: str | None
    title: str | None
    site_name: str | None
    authors: list[str]
    published_at: str | None
    fetched_at: datetime
    metadata: dict[str, Any]

    @field_validator("fetched_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return _to_utc(value)

    def to_public(self) -> "StoredDocument":
        hidden = {"text", "raw_text", "submitted_text"}
        kept = {key: value for key, value in self.metadata.items() if key not in hidden}
        return self.model_copy(update={"metadata": kept})


class LedgerEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int
    event_id: str
    timestamp: datetime
    subject_id: str | None
    actor_type: str
    actor_id: str
    operation: str
    reason: str
    input_hash: str
    output_hash: str
    rule_version: str
    model_version: str
    prompt_hash: str
    code_version: str
    metadata: dict[str, Any]
    previous_event_hash: str
    event_hash: str

    @field_validator("timestamp")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return _to_utc(value)


def default_data_dir() -> Path:
    """``$LUMEN_DATA_DIR`` if set, else ``<repo root>/data/local``."""

    env = os.environ.get("LUMEN_DATA_DIR")
    if env:
        return Path(env).expanduser()
    # store.py -> storage -> app -> api -> apps -> <repo root>
    return Path(__file__).resolve().parents[4] / "data" / "local"


def _canonical(value: Any, what: str) -> str:
    try:
        return canonical_json(value)
    except (TypeError, ValueError) as exc:
        raise StorageError(f"{what} is not JSON-serializable: {type(exc).__name__}") from None


def _hash(value: Any, what: str) -> str:
    try:
        return hash_payload(value)
    except (TypeError, ValueError) as exc:
        raise StorageError(f"{what} is not JSON-serializable: {type(exc).__name__}") from None


def compute_event_hash(fields: dict[str, Any]) -> str:
    """SHA-256 over canonical JSON of every event field except ``event_hash``.

    ``timestamp`` must already be the fixed-precision UTC string and
    ``metadata`` the decoded JSON object.
    """

    payload = {key: value for key, value in fields.items() if key != "event_hash"}
    return hash_payload(payload)


def _row_to_fields(row: sqlite3.Row) -> dict[str, Any]:
    fields = {col: row[col] for col in _EVENT_COLUMNS if col != "metadata_json"}
    fields["metadata"] = json.loads(row["metadata_json"])
    return fields


def _fields_to_event(fields: dict[str, Any]) -> LedgerEvent:
    data = dict(fields)
    data["timestamp"] = parse_timestamp(data["timestamp"])
    return LedgerEvent(**data)


class Store:
    """Persistent document, blob and ledger store. Safe to share across threads."""

    def __init__(self, data_dir: str | Path) -> None:
        self.data_dir = Path(data_dir)
        self.blob_dir = self.data_dir / BLOB_DIRNAME
        self.db_path = self.data_dir / DB_FILENAME
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.blob_dir.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._connections: list[sqlite3.Connection] = []
        self._conn_lock = threading.Lock()
        self._closed = False
        self._initialize()

    # ------------------------------------------------------------------ setup

    def _connect(self) -> sqlite3.Connection:
        if self._closed:
            raise StorageError("store is closed")
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            return conn
        # isolation_level=None: we issue BEGIN/COMMIT ourselves.
        # check_same_thread=False only so close() can close every connection;
        # each connection is otherwise used solely by the thread that created it.
        conn = sqlite3.connect(
            self.db_path,
            timeout=BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA foreign_keys = ON")
        # INSERT OR REPLACE / REPLACE INTO delete the conflicting row without
        # firing DELETE triggers unless recursive triggers are on. With this on,
        # REPLACE on a protected table hits its delete-blocking trigger. An
        # outside connection can still turn it off; verify_ledger's record_refs
        # check is what makes replaced record bodies detectable.
        conn.execute("PRAGMA recursive_triggers = ON")
        # FULL rather than NORMAL: in WAL mode NORMAL may lose the most recent
        # commits on power loss. An audit ledger whose head hash may already have
        # been published externally must not silently lose committed events, so
        # we pay the extra fsync per commit.
        conn.execute("PRAGMA synchronous = FULL")
        self._local.conn = conn
        with self._conn_lock:
            self._connections.append(conn)
        return conn

    def _initialize(self) -> None:
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            for statement in _split_sql(SCHEMA_SQL):
                conn.execute(statement)
            row = conn.execute("SELECT value FROM schema_meta WHERE key = 'schema_version'").fetchone()
            fresh = row is None
            current = SCHEMA_VERSION if fresh else int(row["value"])
            if current > SCHEMA_VERSION:
                raise StorageError(
                    f"database schema version {row['value']} is newer than supported {SCHEMA_VERSION}"
                )
            if fresh:
                for version in sorted(MIGRATIONS):
                    for statement in _split_sql(MIGRATIONS[version]):
                        conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            if self._head_fields(conn) is None:
                self._insert_event(
                    conn,
                    operation="genesis",
                    reason="Initialize persistent Lumen audit ledger.",
                    input_payload={"genesis": True},
                    output_payload={"ledger": "initialized", "schema_version": current},
                    subject_id=None,
                    metadata={"rule_version": RULE_VERSION},
                    actor_type="system",
                    actor_id="lumen.storage",
                    model_version="none",
                    prompt_hash="none",
                )
            if current < SCHEMA_VERSION:
                self._migrate(conn, current)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def _migrate(self, conn: sqlite3.Connection, from_version: int) -> None:
        """Apply additive migrations inside the caller's write transaction."""

        for version in range(from_version + 1, SCHEMA_VERSION + 1):
            if version not in MIGRATIONS:
                raise StorageError(f"no migration to schema version {version}")
            for statement in _split_sql(MIGRATIONS[version]):
                conn.execute(statement)
        conn.execute(
            "UPDATE schema_meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),)
        )
        self._insert_event(
            conn,
            operation="schema_migration",
            reason=f"Migrate storage schema from version {from_version} to {SCHEMA_VERSION}.",
            input_payload={"schema_version": from_version},
            output_payload={"schema_version": SCHEMA_VERSION},
            subject_id=None,
            metadata={"from_version": from_version, "to_version": SCHEMA_VERSION},
            actor_type="system",
            actor_id="lumen.storage",
            model_version="none",
            prompt_hash="none",
        )

    def schema_version(self) -> int:
        row = self._connect().execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version'"
        ).fetchone()
        return int(row["value"])

    def close(self) -> None:
        with self._conn_lock:
            connections, self._connections = self._connections, []
            self._closed = True
        for conn in connections:
            try:
                conn.close()
            except sqlite3.Error:
                pass
        self._local = threading.local()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ blobs

    def _blob_path(self, sha256_hex: str) -> Path:
        if not isinstance(sha256_hex, str) or not _HEX64.match(sha256_hex):
            raise StorageError("blob key must be 64 lowercase hex characters")
        return self.blob_dir / sha256_hex[:2] / sha256_hex

    def put_blob(self, data: bytes) -> str:
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise StorageError("blob data must be bytes")
        data = bytes(data)
        digest = sha256(data).hexdigest()
        path = self._blob_path(digest)
        if path.exists():
            if sha256(path.read_bytes()).hexdigest() != digest:
                raise StorageError(f"existing blob {digest} is corrupted; refusing to overwrite")
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_name, 0o444)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise
        return digest

    def get_blob(self, sha256_hex: str) -> bytes:
        path = self._blob_path(sha256_hex)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            raise StorageError(f"blob {sha256_hex} not found") from None
        if sha256(data).hexdigest() != sha256_hex:
            raise StorageError(f"blob {sha256_hex} failed integrity check")
        return data

    # -------------------------------------------------------------- documents

    def save_document(self, doc: StoredDocument) -> None:
        if not _HEX64.match(doc.raw_sha256):
            raise StorageError("raw_sha256 must be 64 lowercase hex characters")
        if doc.text_sha256 is not None and not _HEX64.match(doc.text_sha256):
            raise StorageError("text_sha256 must be 64 lowercase hex characters")
        if doc.input_method == "manual_text" and (doc.raw_content_type or "").startswith("image/"):
            self.get_blob(doc.raw_sha256)
            expected_id = screenshot_document_id(doc.raw_sha256, doc.text_sha256)
        elif doc.input_method == "manual_text":
            expected_id = manual_text_document_id(self.get_blob(doc.raw_sha256))
        else:
            expected_id = "doc-" + doc.raw_sha256[:16]
        if doc.document_id != expected_id:
            raise StorageError(f"document_id must be {expected_id!r} for this raw_sha256 and input method")
        _canonical(doc.metadata, "document metadata")
        try:
            content = _canonical(doc.model_dump(mode="json"), "document")
        except Exception as exc:  # pydantic serialization errors
            if isinstance(exc, StorageError):
                raise
            raise StorageError(f"document is not JSON-serializable: {type(exc).__name__}") from None

        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT content_json FROM documents WHERE document_id = ?", (doc.document_id,)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO documents (document_id, raw_sha256, input_method, fetched_at, content_json)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (doc.document_id, doc.raw_sha256, doc.input_method, format_timestamp(doc.fetched_at), content),
                )
            elif row["content_json"] != content:
                raise StorageError(
                    f"document {doc.document_id} already exists with different content (documents are insert-only)"
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def get_document(self, document_id: str) -> StoredDocument | None:
        row = self._connect().execute(
            "SELECT content_json FROM documents WHERE document_id = ?", (document_id,)
        ).fetchone()
        if row is None:
            return None
        return StoredDocument.model_validate_json(row["content_json"])

    # ---------------------------------------------------------------- records

    def put_record(
        self,
        kind: str,
        record_id: str,
        body: dict[str, Any],
        *,
        subject_id: str | None = None,
    ) -> None:
        """Insert one record. Re-putting an identical record is a no-op; a different one raises."""

        if not isinstance(kind, str) or not kind:
            raise StorageError("record kind must be a non-empty string")
        if not isinstance(record_id, str) or not record_id:
            raise StorageError("record_id must be a non-empty string")
        if subject_id is not None and not isinstance(subject_id, str):
            raise StorageError("subject_id must be a string or None")
        if not isinstance(body, dict):
            raise StorageError("record body must be a dict")
        body_json = _canonical(body, "record body")

        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT body_json, subject_id FROM records WHERE kind = ? AND record_id = ?",
                (kind, record_id),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO records (kind, record_id, subject_id, created_at, body_json)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (kind, record_id, subject_id, format_timestamp(datetime.now(timezone.utc)), body_json),
                )
            elif row["body_json"] != body_json or row["subject_id"] != subject_id:
                raise StorageError(
                    f"record {kind}/{record_id} already exists with different content (records are insert-only)"
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def put_record_with_event(
        self,
        kind: str,
        record_id: str,
        body: dict[str, Any],
        *,
        subject_id: str | None,
        operation: str,
        reason: str,
        event_subject_id: str,
        details: dict[str, Any],
        actor_type: str = "system",
        actor_id: str = "lumen.pipeline",
    ) -> dict[str, Any]:
        if not all(isinstance(value, str) and value for value in (kind, record_id, operation, event_subject_id)):
            raise StorageError("record kind, record_id, operation and event_subject_id must be non-empty strings")
        if not isinstance(body, dict):
            raise StorageError("record body must be a dict")
        body_json = _canonical(body, "record body")

        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT body_json, subject_id FROM records WHERE kind = ? AND record_id = ?", (kind, record_id)
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO records (kind, record_id, subject_id, created_at, body_json)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (kind, record_id, subject_id, format_timestamp(datetime.now(timezone.utc)), body_json),
                )
            elif row["subject_id"] != subject_id:
                raise StorageError(f"record {kind}/{record_id} already exists for another subject")
            else:
                body_json = row["body_json"]
            logged = conn.execute(
                "SELECT metadata_json FROM ledger_events WHERE subject_id = ? AND operation = ?",
                (event_subject_id, operation),
            ).fetchall()
            if not any(json.loads(item["metadata_json"]).get("entry_id") == record_id for item in logged):
                digest = sha256(body_json.encode("utf-8")).hexdigest()
                self._insert_event(
                    conn,
                    operation=operation,
                    reason=reason,
                    input_payload={"entry_id": record_id},
                    output_payload=json.loads(body_json),
                    subject_id=event_subject_id,
                    metadata={
                        **details,
                        "entry_id": record_id,
                        "record_refs": [{"kind": kind, "record_id": record_id, "sha256": digest}],
                    },
                    actor_type=actor_type,
                    actor_id=actor_id,
                    model_version="none",
                    prompt_hash="none",
                )
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return json.loads(body_json)

    def record_sha256(self, kind: str, record_id: str) -> str | None:
        """sha256 hex of the stored canonical body, or None if the record does not exist."""

        row = self._connect().execute(
            "SELECT body_json FROM records WHERE kind = ? AND record_id = ?", (kind, record_id)
        ).fetchone()
        return None if row is None else sha256(row["body_json"].encode("utf-8")).hexdigest()

    def record_ref(self, kind: str, record_id: str) -> dict[str, str]:
        """A ``record_refs`` entry for an existing record, for ledger event metadata."""

        digest = self.record_sha256(kind, record_id)
        if digest is None:
            raise StorageError(f"record {kind}/{record_id} not found")
        return {"kind": kind, "record_id": record_id, "sha256": digest}

    def get_record(self, kind: str, record_id: str) -> dict[str, Any] | None:
        row = self._connect().execute(
            "SELECT body_json FROM records WHERE kind = ? AND record_id = ?", (kind, record_id)
        ).fetchone()
        return None if row is None else json.loads(row["body_json"])

    def list_records(self, kind: str, *, subject_id: str | None = None) -> list[dict[str, Any]]:
        """Bodies of every record of ``kind`` (optionally for one subject), in insertion order."""

        conn = self._connect()
        if subject_id is None:
            rows = conn.execute(
                "SELECT body_json FROM records WHERE kind = ? ORDER BY seq", (kind,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT body_json FROM records WHERE kind = ? AND subject_id = ? ORDER BY seq",
                (kind, subject_id),
            ).fetchall()
        return [json.loads(row["body_json"]) for row in rows]

    # ----------------------------------------------------------------- ledger

    @staticmethod
    def _head_fields(conn: sqlite3.Connection) -> dict[str, Any] | None:
        row = conn.execute(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM ledger_events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        return None if row is None else _row_to_fields(row)

    def _insert_event(
        self,
        conn: sqlite3.Connection,
        *,
        operation: str,
        reason: str,
        input_payload: Any,
        output_payload: Any,
        subject_id: str | None,
        metadata: dict[str, Any] | None,
        actor_type: str,
        actor_id: str,
        model_version: str,
        prompt_hash: str,
    ) -> dict[str, Any]:
        """Insert one event. Caller must hold a write transaction."""

        if metadata is not None and not isinstance(metadata, dict):
            raise StorageError("metadata must be a dict")
        metadata_json = _canonical(metadata or {}, "metadata")
        input_hash = _hash(input_payload, "input_payload")
        output_hash = _hash(output_payload, "output_payload")

        head = self._head_fields(conn)
        seq = 0 if head is None else head["seq"] + 1
        previous = GENESIS_PREVIOUS_HASH if head is None else head["event_hash"]
        fields: dict[str, Any] = {
            "seq": seq,
            "event_id": f"evt-{seq:08d}-{uuid.uuid4().hex[:12]}",
            "timestamp": format_timestamp(datetime.now(timezone.utc)),
            "subject_id": subject_id,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "operation": operation,
            "reason": reason,
            "input_hash": input_hash,
            "output_hash": output_hash,
            "rule_version": RULE_VERSION,
            "model_version": model_version,
            "prompt_hash": prompt_hash,
            "code_version": CODE_VERSION,
            "metadata": json.loads(metadata_json),
            "previous_event_hash": previous,
        }
        fields["event_hash"] = compute_event_hash(fields)
        row = dict(fields)
        row["metadata_json"] = metadata_json
        del row["metadata"]
        conn.execute(
            f"INSERT INTO ledger_events ({', '.join(_EVENT_COLUMNS)})"
            f" VALUES ({', '.join('?' for _ in _EVENT_COLUMNS)})",
            tuple(row[col] for col in _EVENT_COLUMNS),
        )
        return fields

    def append_event(
        self,
        *,
        operation: str,
        reason: str,
        input_payload: Any,
        output_payload: Any,
        subject_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        actor_type: str = "system",
        actor_id: str = "lumen.pipeline",
        model_version: str = "none",
        prompt_hash: str = "none",
    ) -> LedgerEvent:
        conn = self._connect()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if self._head_fields(conn) is None:  # e.g. a DB created outside this class
                self._insert_event(
                    conn,
                    operation="genesis",
                    reason="Initialize persistent Lumen audit ledger.",
                    input_payload={"genesis": True},
                    output_payload={"ledger": "initialized", "schema_version": SCHEMA_VERSION},
                    subject_id=None,
                    metadata={"rule_version": RULE_VERSION},
                    actor_type="system",
                    actor_id="lumen.storage",
                    model_version="none",
                    prompt_hash="none",
                )
            fields = self._insert_event(
                conn,
                operation=operation,
                reason=reason,
                input_payload=input_payload,
                output_payload=output_payload,
                subject_id=subject_id,
                metadata=metadata,
                actor_type=actor_type,
                actor_id=actor_id,
                model_version=model_version,
                prompt_hash=prompt_hash,
            )
            conn.execute("COMMIT")
        except sqlite3.IntegrityError as exc:
            conn.execute("ROLLBACK")
            raise StorageError(f"ledger append rejected: {exc}") from None
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        return _fields_to_event(fields)

    def events(self, *, subject_id: str | None = None) -> list[LedgerEvent]:
        cols = ", ".join(_EVENT_COLUMNS)
        conn = self._connect()
        if subject_id is None:
            rows = conn.execute(f"SELECT {cols} FROM ledger_events ORDER BY seq").fetchall()
        else:
            rows = conn.execute(
                f"SELECT {cols} FROM ledger_events WHERE subject_id = ? ORDER BY seq", (subject_id,)
            ).fetchall()
        return [_fields_to_event(_row_to_fields(row)) for row in rows]

    def head(self) -> LedgerEvent | None:
        fields = self._head_fields(self._connect())
        return None if fields is None else _fields_to_event(fields)

    @staticmethod
    def _verify_record_refs(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> list[str]:
        def lookup(kind: str, record_id: str) -> str | None:
            row = conn.execute(
                "SELECT body_json FROM records WHERE kind = ? AND record_id = ?", (kind, record_id)
            ).fetchone()
            return None if row is None else row["body_json"]

        errors: list[str] = []
        for row in rows:
            try:
                metadata = json.loads(row["metadata_json"])
            except (ValueError, TypeError):
                continue  # already reported as malformed
            errors.extend(_check_record_refs(row["seq"], metadata, lookup))
        return errors

    def verify_ledger(self) -> AuditVerification:
        """Re-read every ledger row and check hashes, seq continuity, linkage and record refs.

        Checks: every event hash, seq continuity, previous-hash linkage, the
        genesis event, and, for each event whose ``metadata`` carries
        ``record_refs`` ([{"kind", "record_id", "sha256"}, ...]), that the record
        still exists and its canonical body hashes to the recorded value. Since
        metadata is inside the event hash, referenced record bodies are
        tamper-evident up to the ledger head.

        A valid result proves only that the chain and the records it references
        are internally consistent up to the current head. It does NOT prove:
        that the tail was not truncated (removing the newest N events leaves a
        shorter self-consistent chain); that the database was not rebuilt
        wholesale with a fresh, self-consistent chain; or anything about records
        no event references. Detecting the first two needs ``latest_event_hash``
        published outside this database (e.g. a signed release note or a
        separate log) and compared later.
        """

        conn = self._connect()
        rows = conn.execute(
            f"SELECT {', '.join(_EVENT_COLUMNS)} FROM ledger_events ORDER BY seq"
        ).fetchall()
        if not rows:
            return AuditVerification(valid=False, event_count=0, errors=["audit ledger is empty"])

        errors: list[str] = []
        previous_hash: str | None = None
        for index, row in enumerate(rows):
            seq = row["seq"]
            try:
                fields = _row_to_fields(row)
                parse_timestamp(fields["timestamp"])
            except (ValueError, TypeError) as exc:
                errors.append(f"event seq {seq} is malformed: {type(exc).__name__}")
                previous_hash = row["event_hash"]
                continue
            if seq != index:
                errors.append(f"seq gap: expected {index}, found {seq}")
            if index == 0:
                if seq != 0 or fields["operation"] != "genesis":
                    errors.append("first event is not genesis")
                if fields["previous_event_hash"] != GENESIS_PREVIOUS_HASH:
                    errors.append("genesis previous hash is invalid")
            elif fields["previous_event_hash"] != previous_hash:
                errors.append(f"event seq {seq} previous hash mismatch")
            if compute_event_hash(fields) != fields["event_hash"]:
                errors.append(f"event seq {seq} hash mismatch")
            previous_hash = fields["event_hash"]

        errors.extend(self._verify_record_refs(conn, rows))
        return AuditVerification(
            valid=not errors,
            event_count=len(rows),
            errors=errors,
            genesis_event_hash=rows[0]["event_hash"],
            latest_event_hash=rows[-1]["event_hash"],
        )


def _check_record_refs(seq: int, metadata: Any, lookup) -> list[str]:
    if not isinstance(metadata, dict) or "record_refs" not in metadata:
        return []
    refs = metadata["record_refs"]
    if not isinstance(refs, list):
        return [f"event {seq}: record_refs is not a list"]
    errors: list[str] = []
    for ref in refs:
        if not isinstance(ref, dict) or not all(isinstance(ref.get(k), str) for k in ("kind", "record_id", "sha256")):
            errors.append(f"event {seq}: malformed record ref")
            continue
        label = f"{ref['kind']}/{ref['record_id']}"
        body_json = lookup(ref["kind"], ref["record_id"])
        if body_json is None:
            errors.append(f"event {seq}: record {label} is missing")
        elif sha256(body_json.encode("utf-8")).hexdigest() != ref["sha256"]:
            errors.append(f"event {seq}: record {label} does not match its recorded hash")
    return errors


def _split_sql(script: str) -> list[str]:
    """Split SCHEMA_SQL into statements (trigger bodies contain inner ';')."""

    statements: list[str] = []
    buffer = ""
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buffer += line + "\n"
        if sqlite3.complete_statement(buffer):
            statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise StorageError("incomplete statement in schema")
    return statements
