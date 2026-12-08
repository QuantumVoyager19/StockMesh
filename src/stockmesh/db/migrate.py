from pathlib import Path

from stockmesh.db.database import Database, PROJECT_ROOT


MIGRATIONS_DIR = PROJECT_ROOT / "db" / "migrations"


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

    return applied


if __name__ == "__main__":
    completed = migrate()
    print("Applied migrations: " + (", ".join(completed) if completed else "none"))
