"""Persistent append-only storage: documents, records, content-addressed blobs, audit ledger."""

from .store import (
    SCHEMA_VERSION,
    LedgerEvent,
    StorageError,
    Store,
    StoredDocument,
    compute_event_hash,
    default_data_dir,
    manual_text_document_id,
    screenshot_document_id,
)

__all__ = [
    "SCHEMA_VERSION",
    "LedgerEvent",
    "StorageError",
    "Store",
    "StoredDocument",
    "compute_event_hash",
    "default_data_dir",
    "manual_text_document_id",
    "screenshot_document_id",
]
