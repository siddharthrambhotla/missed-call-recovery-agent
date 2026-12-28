"""Store factory.

    sqlite:///agent.db        a file next to the service
    sqlite:///:memory:        the demo and the tests
    postgresql://user:pass@host/db

Everything above the store talks to BaseStore, so swapping one for the other is
a change to DATABASE_URL and nothing else.
"""
from __future__ import annotations

from .base import BaseStore, StoreError
from .postgres import PostgresStore
from .sqlite import SQLiteStore

__all__ = ["BaseStore", "SQLiteStore", "PostgresStore", "StoreError", "make_store", "Store"]


def make_store(database_url: str) -> BaseStore:
    url = (database_url or "").strip()
    if url.startswith("postgres://") or url.startswith("postgresql://"):
        return PostgresStore(url)
    if url.startswith("sqlite:///"):
        path = url[len("sqlite:///"):]
        return SQLiteStore(path or ":memory:")
    if url in (":memory:", ""):
        return SQLiteStore(":memory:")
    return SQLiteStore(url)


# The demo and the tests use a plain SQLite store.
Store = SQLiteStore
