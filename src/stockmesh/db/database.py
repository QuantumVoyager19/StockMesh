import os
import sqlite3
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path


def _project_root() -> Path:
    configured = os.environ.get("STOCKMESH_PROJECT_ROOT")
    if configured:
        return Path(configured).expanduser().resolve()
    source_root = Path(__file__).resolve().parents[3]
    if (source_root / "pyproject.toml").is_file():
        return source_root
    working_root = Path.cwd().resolve()
    if (working_root / "pyproject.toml").is_file():
        return working_root
    return working_root


PROJECT_ROOT = _project_root()
DEFAULT_DATABASE_PATH = PROJECT_ROOT / "data" / "stockmesh_demo.db"


class Database:
    """Small DB-API wrapper for SQLite demo mode and PostgreSQL deployments."""

    def __init__(self, url: str | None = None):
        self.url = url or os.environ.get("DATABASE_URL", "")
        if not self.url:
            DEFAULT_DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
            self.url = f"sqlite:///{DEFAULT_DATABASE_PATH.as_posix()}"
        self.is_sqlite = self.url.startswith("sqlite:")
        self.demo_mode = self.is_sqlite
        self.sqlite_path = self._sqlite_path() if self.is_sqlite else None

    def _sqlite_path(self) -> str:
        if self.url in ("sqlite://", "sqlite:///:memory:"):
            return ":memory:"
        prefix = "sqlite:///"
        if not self.url.startswith(prefix):
            raise ValueError("SQLite DATABASE_URL must start with sqlite:///")
        raw_path = self.url[len(prefix):]
        path = Path(raw_path)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return str(path)

    def connect(self):
        if self.is_sqlite:
            connection = sqlite3.connect(self.sqlite_path, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            return connection

        import psycopg
        from psycopg.rows import dict_row

        url = self.url.replace("postgres://", "postgresql://", 1)
        url = url.replace("postgresql+psycopg://", "postgresql://", 1)
        return psycopg.connect(url, row_factory=dict_row)

    @contextmanager
    def connection(self):
        connection = self.connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @contextmanager
    def transaction(self):
        connection = self.connect()
        try:
            if self.is_sqlite:
                connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def execute(self, connection, query: str, parameters=()):
        if not self.is_sqlite:
            query = query.replace("?", "%s")
        else:
            parameters = tuple(
                float(value) if isinstance(value, Decimal) else value
                for value in parameters
            )
        return connection.execute(query, parameters)

    def executemany(self, connection, query: str, rows):
        if not self.is_sqlite:
            query = query.replace("?", "%s")
        else:
            rows = [
                tuple(float(value) if isinstance(value, Decimal) else value for value in row)
                for row in rows
            ]
        return connection.cursor().executemany(query, rows)


def get_database() -> Database:
    return Database()
