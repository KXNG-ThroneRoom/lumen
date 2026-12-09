"""Persistent, append-only storage for Lumen.

Three things live under one data directory:

* ``lumen.db`` - SQLite database (WAL mode) holding document records and the
  hash-chained audit ledger. Both tables are append-only: SQLite triggers abort
  any UPDATE or DELETE.
* ``blobs/<first 2 hex>/<full sha256 hex>`` - content-addressed raw bytes, written
  atomically and re-hashed on every read.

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

SCHEMA_VERSION = 1
CODE_VERSION = "lumen-api/0.2.0"
DB_FILENAME = "lumen.db"
BLOB_DIRNAME = "blobs"
BUSY_TIMEOUT_MS = 30_000

_HEX64 = re.compile(r"^[0-9a-f]{64}$")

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
            if row is None:
                conn.execute(
                    "INSERT INTO schema_meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif int(row["value"]) > SCHEMA_VERSION:
                raise StorageError(
                    f"database schema version {row['value']} is newer than supported {SCHEMA_VERSION}"
                )
            if self._head_fields(conn) is None:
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
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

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
        expected_id = "doc-" + doc.raw_sha256[:16]
        if doc.document_id != expected_id:
            raise StorageError(f"document_id must be {expected_id!r} for this raw_sha256")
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

    def verify_ledger(self) -> AuditVerification:
        """Re-read every ledger row and check hashes, seq continuity and linkage.

        Detects edited fields, deleted or reordered rows anywhere except the end,
        and a forged genesis. It CANNOT detect truncation of the tail (removing
        the newest N events leaves a self-consistent shorter chain). To detect
        that, publish ``latest_event_hash`` externally (e.g. in a signed release
        note or a separate log) and compare it against the ledger later.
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

        return AuditVerification(
            valid=not errors,
            event_count=len(rows),
            errors=errors,
            genesis_event_hash=rows[0]["event_hash"],
            latest_event_hash=rows[-1]["event_hash"],
        )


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
