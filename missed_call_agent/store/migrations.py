"""Versioned schema migrations.

Each dialect has its own folder of numbered .sql files, so the SQLite schema can
stay SQLite-shaped where it needs to be. Applied versions are recorded in
schema_migrations, so starting the service twice is safe and an upgrade is just a
deploy.
"""
from __future__ import annotations

import os
import re

MIGRATIONS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "migrations",
)


def migration_files(dialect: str, directory: str | None = None) -> list[tuple[int, str]]:
    directory = directory or os.path.join(MIGRATIONS_DIR, dialect)
    found: list[tuple[int, str]] = []
    for name in sorted(os.listdir(directory)):
        match = re.match(r"^(\d+)_.*\.sql$", name)
        if match:
            found.append((int(match.group(1)), os.path.join(directory, name)))
    return found


def split_statements(sql: str) -> list[str]:
    statements = []
    for chunk in sql.split(";"):
        cleaned = "\n".join(
            line for line in chunk.splitlines() if not line.strip().startswith("--")
        ).strip()
        if cleaned:
            statements.append(cleaned)
    return statements


def run_migrations(connection, dialect: str, directory: str | None = None) -> list[int]:
    """Apply every migration newer than the recorded version, return the numbers applied."""
    placeholder = "?" if dialect == "sqlite" else "%s"
    cursor = connection.cursor()
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    connection.commit()

    cursor.execute("SELECT version FROM schema_migrations")
    applied = {row[0] for row in cursor.fetchall()}

    applied_now: list[int] = []
    for version, path in migration_files(dialect, directory):
        if version in applied:
            continue
        with open(path, encoding="utf-8") as handle:
            sql = handle.read()
        for statement in split_statements(sql):
            cursor.execute(statement)
        cursor.execute(
            f"INSERT INTO schema_migrations (version, applied_at) VALUES ({placeholder}, {placeholder})",
            (version, "2026-01-01T00:00:00"),
        )
        connection.commit()
        applied_now.append(version)
    return applied_now
