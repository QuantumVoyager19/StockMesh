import time

from stockmesh.db.database import Database


def acquire_job_lease(
    database: Database,
    job_name: str,
    owner_id: str,
    *,
    lease_seconds: int = 3600,
    now: int | None = None,
) -> bool:
    if lease_seconds < 1:
        raise ValueError("Lease duration must be positive")
    current_time = int(time.time()) if now is None else int(now)
    with database.transaction() as connection:
        result = database.execute(
            connection,
            "INSERT INTO job_leases (job_name, owner_id, lease_expires_epoch) "
            "VALUES (?, ?, ?) "
            "ON CONFLICT (job_name) DO UPDATE SET "
            "owner_id = excluded.owner_id, "
            "lease_expires_epoch = excluded.lease_expires_epoch "
            "WHERE job_leases.lease_expires_epoch <= ? "
            "RETURNING job_name",
            (job_name, owner_id, current_time + lease_seconds, current_time),
        ).fetchone()
    return result is not None


def release_job_lease(
    database: Database,
    job_name: str,
    owner_id: str,
) -> bool:
    with database.transaction() as connection:
        result = database.execute(
            connection,
            "DELETE FROM job_leases WHERE job_name = ? AND owner_id = ?",
            (job_name, owner_id),
        )
    return result.rowcount == 1
