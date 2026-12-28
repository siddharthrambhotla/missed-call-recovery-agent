"""SQLite store, the default.

One file, no server, WAL on so a webhook handler and a cron worker can use the
same database at the same time. A lock keeps the connection usable from the
threads the HTTP server creates.
"""
from __future__ import annotations

import sqlite3
import threading

from .base import BaseStore
from .migrations import run_migrations


class SQLiteStore(BaseStore):
    dialect = "sqlite"
    placeholder = "?"

    def __init__(self, path: str = ":memory:", migrate: bool = True) -> None:
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self._lock = threading.RLock()
        if migrate:
            run_migrations(self.conn, "sqlite")

    def _cursor(self):
        return _LockedCursor(self.conn.cursor(), self._lock)


class _LockedCursor:
    """Serialises access to the shared SQLite connection."""

    def __init__(self, cursor, lock: threading.RLock) -> None:
        self._cursor = cursor
        self._lock = lock

    def execute(self, sql: str, params: tuple = ()):
        with self._lock:
            return self._cursor.execute(sql, params)

    def fetchall(self):
        with self._lock:
            return self._cursor.fetchall()

    def fetchone(self):
        with self._lock:
            return self._cursor.fetchone()

    @property
    def description(self):
        return self._cursor.description
