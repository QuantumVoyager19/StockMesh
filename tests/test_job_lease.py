from stockmesh.services.job_lease import acquire_job_lease, release_job_lease

from test_inventory_service import make_database


def test_job_lease_blocks_concurrent_workers_and_expires(tmp_path):
    database = make_database(tmp_path)

    assert acquire_job_lease(
        database, "test-job", "worker-a", lease_seconds=30, now=1000
    )
    assert not acquire_job_lease(
        database, "test-job", "worker-b", lease_seconds=30, now=1010
    )
    assert acquire_job_lease(
        database, "test-job", "worker-b", lease_seconds=30, now=1030
    )
    assert not release_job_lease(database, "test-job", "worker-a")
    assert release_job_lease(database, "test-job", "worker-b")
