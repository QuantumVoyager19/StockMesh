import logging
import os
from pathlib import Path

from stockmesh.db.database import Database, PROJECT_ROOT


MIGRATIONS_DIR = PROJECT_ROOT / "db" / "migrations"
logger = logging.getLogger(__name__)


def _statements(sql: str):
    return [statement.strip() for statement in sql.split(";") if statement.strip()]


def migrate(database: Database | None = None) -> list[str]:
    database = database or Database()
    dialect = "sqlite" if database.is_sqlite else "postgresql"
    migration_files = sorted(MIGRATIONS_DIR.glob(f"*_{dialect}.sql"))
    applied = []

    with database.transaction() as connection:
        database.execute(
            connection,
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)",
        )
        existing = {
            row["version"]
            for row in database.execute(
                connection, "SELECT version FROM schema_migrations"
            ).fetchall()
        }

        for migration_file in migration_files:
            version = migration_file.name.split("_", 1)[0]
            if version in existing:
                continue
            for statement in _statements(migration_file.read_text(encoding="utf-8")):
                database.execute(connection, statement)
            database.execute(
                connection,
                "INSERT INTO schema_migrations (version) VALUES (?)",
                (version,),
            )
            applied.append(version)

        if not database.is_sqlite and os.getenv("STOCKMESH_SPATIAL_BACKEND", "haversine") == "postgis":
            for migration_file in sorted(MIGRATIONS_DIR.glob("*_postgis.sql")):
                version = migration_file.name.split("_", 1)[0]
                if version in existing:
                    continue
                # Psycopg nests a savepoint here. Failure leaves the ordinary
                # schema intact and the spatial migration pending for a retry.
                from psycopg import Error

                try:
                    with connection.transaction():
                        for statement in _statements(migration_file.read_text(encoding="utf-8")):
                            database.execute(connection, statement)
                        database.execute(connection, "INSERT INTO schema_migrations (version) VALUES (?)", (version,))
                except Error as error:
                    if error.sqlstate not in {"42501", "0A000", "58P01"}:
                        raise
                    logger.warning("PostGIS bootstrap pending (SQLSTATE %s). Ask the database owner to install it.", error.sqlstate)
                else:
                    applied.append(version)

    return applied


if __name__ == "__main__":
    completed = migrate()
    print("Applied migrations: " + (", ".join(completed) if completed else "none"))
