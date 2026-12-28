"""Postgres store for deployments that outgrow a file.

It speaks the same SQL as the SQLite store; only the driver and the placeholder
differ. The driver is imported lazily so the package still runs on a machine
without it.
"""
from __future__ import annotations

from .base import BaseStore, StoreError
from .migrations import run_migrations


class PostgresStore(BaseStore):
    dialect = "postgres"
    placeholder = "%s"

    def __init__(self, dsn: str, migrate: bool = True) -> None:
        try:
            import psycopg  # type: ignore
        except ImportError as exc:  # pragma: no cover - depends on the machine
            raise StoreError(
                "Postgres needs the psycopg driver: pip install 'psycopg[binary]'"
            ) from exc
        self.dsn = dsn
        self.conn = psycopg.connect(dsn)
        if migrate:
            run_migrations(self.conn, "postgres")

    def _cursor(self):
        return self.conn.cursor()
