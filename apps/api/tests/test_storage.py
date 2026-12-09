from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from app.storage import LedgerEvent, StorageError, Store, StoredDocument, default_data_dir

ZEROS = "0" * 64


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "data")
    yield s
    s.close()


def _raw(store: Store) -> sqlite3.Connection:
    conn = sqlite3.connect(store.db_path, isolation_level=None)
    return conn


def _doc(raw: bytes = b"<html>raw</html>", **overrides) -> StoredDocument:
    digest = sha256(raw).hexdigest()
    data = dict(
        document_id="doc-" + digest[:16],
        input_method="url",
        requested_url="https://example.org/a",
        final_url="https://example.org/a",
        raw_sha256=digest,
        raw_content_type="text/html",
        text_sha256=None,
        title="A",
        site_name="Example",
        authors=["Jane Doe"],
        published_at="2026-01-01",
        fetched_at=datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=timezone.utc),
        metadata={"redirects": []},
    )
    data.update(overrides)
    return StoredDocument(**data)


def test_init_creates_layout_and_genesis(store):
    assert store.db_path.exists()
    assert store.blob_dir.is_dir()
    events = store.events()
    assert len(events) == 1
    genesis = events[0]
    assert genesis.seq == 0
    assert genesis.operation == "genesis"
    assert genesis.previous_event_hash == ZEROS
    assert store.head() == genesis
    assert store.schema_version() == 1
    mode = store._connect().execute("PRAGMA journal_mode").fetchone()[0]
    assert mode.lower() == "wal"


def test_init_is_idempotent(tmp_path):
    Store(tmp_path).close()
    s = Store(tmp_path)
    assert len(s.events()) == 1
    s.close()


def test_append_chains_and_verifies(store):
    a = store.append_event(operation="fetch", reason="r", input_payload={"u": 1}, output_payload={"o": 1})
    b = store.append_event(operation="extract", reason="r", input_payload="x", output_payload=[1, 2])
    genesis = store.events()[0]
    assert (a.seq, b.seq) == (1, 2)
    assert a.previous_event_hash == genesis.event_hash
    assert b.previous_event_hash == a.event_hash
    assert len({genesis.event_hash, a.event_hash, b.event_hash}) == 3
    result = store.verify_ledger()
    assert result.valid, result.errors
    assert result.event_count == 3
    assert result.genesis_event_hash == genesis.event_hash
    assert result.latest_event_hash == b.event_hash


def test_timestamp_is_part_of_hash(store):
    store.append_event(operation="op", reason="r", input_payload={}, output_payload={})
    conn = _raw(store)
    conn.execute("DROP TRIGGER ledger_events_no_update")
    conn.execute("UPDATE ledger_events SET timestamp = '2000-01-01T00:00:00.000000Z' WHERE seq = 1")
    conn.close()
    result = store.verify_ledger()
    assert not result.valid
    assert any("seq 1 hash mismatch" in e for e in result.errors)


def test_tamper_edited_field_detected(store):
    for i in range(3):
        store.append_event(operation="op", reason=f"r{i}", input_payload=i, output_payload=i)
    conn = _raw(store)
    conn.execute("DROP TRIGGER ledger_events_no_update")
    conn.execute("UPDATE ledger_events SET reason = 'forged' WHERE seq = 2")
    conn.close()
    result = store.verify_ledger()
    assert not result.valid
    assert any("seq 2 hash mismatch" in e for e in result.errors)


def test_tamper_deleted_middle_row_detected(store):
    for i in range(3):
        store.append_event(operation="op", reason=f"r{i}", input_payload=i, output_payload=i)
    conn = _raw(store)
    conn.execute("DROP TRIGGER ledger_events_no_delete")
    conn.execute("DELETE FROM ledger_events WHERE seq = 2")
    conn.close()
    result = store.verify_ledger()
    assert not result.valid
    assert any("seq gap" in e for e in result.errors)
    assert any("previous hash mismatch" in e for e in result.errors)


def test_triggers_block_update_and_delete(store):
    store.save_document(_doc())
    conn = _raw(store)
    for sql in (
        "UPDATE ledger_events SET reason = 'x' WHERE seq = 0",
        "DELETE FROM ledger_events WHERE seq = 0",
        "UPDATE documents SET content_json = '{}'",
        "DELETE FROM documents",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append-only|insert-only"):
            conn.execute(sql)
    conn.close()
    assert store.verify_ledger().valid


def test_insert_trigger_rejects_broken_chain(store):
    conn = _raw(store)
    row = conn.execute("SELECT * FROM ledger_events WHERE seq = 0").fetchone()
    values = list(row)
    values[0] = 1  # seq
    values[1] = "evt-forged"
    values[-1] = "f" * 64  # event_hash
    values[-2] = "e" * 64  # previous_event_hash: wrong
    placeholders = ", ".join("?" for _ in values)
    with pytest.raises(sqlite3.IntegrityError, match="chain violation"):
        conn.execute(f"INSERT INTO ledger_events VALUES ({placeholders})", values)
    values[0] = 5  # gap in seq
    values[-2] = row[-1]
    with pytest.raises(sqlite3.IntegrityError, match="chain violation"):
        conn.execute(f"INSERT INTO ledger_events VALUES ({placeholders})", values)
    conn.close()


def test_concurrent_appends_from_threads(store):
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(25):
                store.append_event(
                    operation="concurrent", reason="t", input_payload=[n, i], output_payload=None,
                    subject_id=f"thread-{n}",
                )
        except BaseException as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    events = store.events()
    assert len(events) == 201
    seqs = [e.seq for e in events]
    assert seqs == list(range(201))
    assert len(set(seqs)) == 201
    result = store.verify_ledger()
    assert result.valid, result.errors
    assert result.event_count == 201


def test_events_filtered_by_subject(store):
    store.append_event(operation="a", reason="r", input_payload=1, output_payload=1, subject_id="doc-1")
    store.append_event(operation="b", reason="r", input_payload=1, output_payload=1, subject_id="doc-2")
    store.append_event(operation="c", reason="r", input_payload=1, output_payload=1, subject_id="doc-1")
    assert [e.operation for e in store.events(subject_id="doc-1")] == ["a", "c"]
    assert [e.operation for e in store.events(subject_id="doc-2")] == ["b"]
    assert store.events(subject_id="nope") == []
    assert len(store.events()) == 4


def test_reopen_continues_chain(tmp_path):
    s1 = Store(tmp_path)
    first = s1.append_event(operation="one", reason="r", input_payload=1, output_payload=1)
    s1.close()
    s2 = Store(tmp_path)
    second = s2.append_event(operation="two", reason="r", input_payload=2, output_payload=2)
    assert second.seq == first.seq + 1
    assert second.previous_event_hash == first.event_hash
    assert s2.verify_ledger().valid
    s2.close()
    with pytest.raises(StorageError):
        s2.events()


def test_blob_roundtrip_and_idempotence(store):
    data = b"\x00raw bytes \xff exactly as received"
    key = store.put_blob(data)
    assert key == sha256(data).hexdigest()
    assert store.put_blob(data) == key
    assert store.get_blob(key) == data
    path = store.blob_dir / key[:2] / key
    assert path.is_file()
    assert not [p for p in path.parent.iterdir() if p.name.startswith(".tmp-")]


def test_blob_missing_and_bad_key(store):
    with pytest.raises(StorageError, match="not found"):
        store.get_blob("a" * 64)
    with pytest.raises(StorageError):
        store.get_blob("../../etc/passwd")


def test_blob_corruption_detected(store):
    key = store.put_blob(b"original")
    path = store.blob_dir / key[:2] / key
    os.chmod(path, 0o644)
    path.write_bytes(b"tampered")
    with pytest.raises(StorageError, match="integrity"):
        store.get_blob(key)
    with pytest.raises(StorageError, match="corrupted"):
        store.put_blob(b"original")


def test_document_insert_only(store):
    doc = _doc()
    store.save_document(doc)
    store.save_document(doc)  # identical: no-op
    assert store.get_document(doc.document_id) == doc
    with pytest.raises(StorageError, match="different content"):
        store.save_document(doc.model_copy(update={"title": "Changed"}))
    assert store.get_document(doc.document_id).title == "A"
    assert store.get_document("doc-missing") is None


def test_document_id_must_match_raw_hash(store):
    with pytest.raises(StorageError, match="document_id"):
        store.save_document(_doc(document_id="doc-0000000000000000"))


def test_document_fetched_at_roundtrip_utc(store):
    plus2 = timezone(timedelta(hours=2))
    doc = _doc(fetched_at=datetime(2026, 1, 2, 5, 4, 5, 6, tzinfo=plus2))
    store.save_document(doc)
    loaded = store.get_document(doc.document_id)
    assert loaded.fetched_at.utcoffset() == timedelta(0)
    assert loaded.fetched_at == datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=timezone.utc)


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        _doc(fetched_at=datetime(2026, 1, 1))


def test_event_timestamps_roundtrip_tz_aware(tmp_path):
    s = Store(tmp_path)
    appended = s.append_event(operation="op", reason="r", input_payload=1, output_payload=1)
    s.close()
    s = Store(tmp_path)
    loaded = s.events()[-1]
    s.close()
    assert isinstance(loaded, LedgerEvent)
    assert loaded.timestamp.tzinfo is not None
    assert loaded.timestamp.utcoffset() == timedelta(0)
    assert loaded.timestamp == appended.timestamp
    assert loaded == appended


def test_non_serializable_metadata_and_payload_raise(store):
    with pytest.raises(StorageError, match="metadata"):
        store.append_event(operation="op", reason="r", input_payload=1, output_payload=1, metadata={"x": object()})
    with pytest.raises(StorageError, match="input_payload"):
        store.append_event(operation="op", reason="r", input_payload={1, 2}, output_payload=1)
    with pytest.raises(StorageError):
        store.save_document(_doc(metadata={"x": object()}))
    assert len(store.events()) == 1
    assert store.verify_ledger().valid


def test_default_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA_DIR", str(tmp_path / "x"))
    assert default_data_dir() == tmp_path / "x"
    monkeypatch.delenv("LUMEN_DATA_DIR")
    path = default_data_dir()
    assert path.parts[-2:] == ("data", "local")
    assert (path.parent.parent / "apps" / "api").is_dir()
