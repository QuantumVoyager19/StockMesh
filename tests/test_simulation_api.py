import os
import subprocess
import sys
from time import monotonic, sleep

from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from stockmesh.simulation.jobs import JobBusy, acquire_worker_lock, release_worker_lock

from test_geo import ADMIN
from test_optimization_integration import _inventory_state, seeded_network


def poll(client, identifier, where):
    deadline = monotonic() + 35
    while monotonic() < deadline:
        result = client.get(f"/admin/simulations/{identifier}", headers=ADMIN)
        assert result.status_code == 200
        status = result.json()
        if where(status) or status["state"] in {"failed", "completed", "cancelled"}:
            return status
        sleep(.08)
    raise AssertionError("Experiment progress did not reach the requested state")


def test_authorized_experiment_downloads_and_isolation(seeded_network, tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    monkeypatch.setenv("STOCKMESH_EXPERIMENT_DIR", str(root))
    before = _inventory_state(seeded_network)
    payload = {"experiment": {"scenario": {"days": 1}, "strategies": ["A", "D"], "replications": 1},
               "sensitivity": {"factor": "participation", "value": 0}}
    with TestClient(create_app(seeded_network)) as client:
        assert client.post("/admin/simulations", json=payload).status_code == 401
        assert client.post("/admin/simulations", headers=ADMIN,
                           json={"experiment": {"scenario": {"days": 31}}}).status_code == 422
        response = client.post("/admin/simulations", headers=ADMIN, json=payload)
        assert response.status_code == 202, response.text
        job = response.json()["id"]
        status = poll(client, job, lambda row: row["state"] == "completed")
        assert status["state"] == "completed", status
        assert status["completed_days"] == status["total_days"] == 4
        assert client.get(f"/admin/simulations/{job}/report.csv").status_code == 401
        response = client.get(f"/admin/simulations/{job}/report.json", headers=ADMIN)
        assert response.headers["cache-control"] == "private, no-store"
        report = response.json()
        assert report["validated"] and report["summary"]["D"]["successful_transfers"]["mean"] == 1
        assert report["sensitivity"]["summary"]["D"]["successful_transfers"]["mean"] == 0
        assert "sensitivity_difference" in client.get(f"/admin/simulations/{job}/report.csv", headers=ADMIN).text
    assert _inventory_state(seeded_network) == before
    assert (root / job.replace("-", "") / "config.json").exists()
    with TestClient(create_app(seeded_network)) as restarted:
        assert restarted.get(f"/admin/simulations/{job}", headers=ADMIN).json()["state"] == "completed"


def test_worker_cancels_and_rejects_parallel_submission(seeded_network, tmp_path, monkeypatch):
    monkeypatch.setenv("STOCKMESH_EXPERIMENT_DIR", str(tmp_path / "jobs"))
    payload = {"experiment": {"scenario": {"days": 24, "shops": 6}, "strategies": ["D"], "replications": 2}}
    with TestClient(create_app(seeded_network)) as client:
        created = client.post("/admin/simulations", headers=ADMIN, json=payload)
        assert created.status_code == 202
        job = created.json()["id"]
        assert client.post("/admin/simulations", headers=ADMIN, json=payload).status_code == 409
        status = poll(client, job, lambda row: row["completed_days"] >= 1)
        assert status["state"] == "running"
        assert client.post(f"/admin/simulations/{job}/cancel").status_code == 401
        response = client.post(f"/admin/simulations/{job}/cancel", headers=ADMIN)
        assert response.json()["state"] in {"cancelling", "cancelled"}
        status = poll(client, job, lambda row: row["state"] == "cancelled")
        assert status["state"] == "cancelled"
        assert 1 <= status["completed_days"] < status["total_days"]
        assert client.get(f"/admin/simulations/{job}/report.json", headers=ADMIN).status_code == 409


def test_worker_file_lock_excludes_a_second_server_process(tmp_path):
    path = tmp_path / "jobs" / ".worker.lock"
    path.parent.mkdir()
    held = acquire_worker_lock(path)
    try:
        probe = subprocess.run(
            [sys.executable, "-c", "from pathlib import Path; from stockmesh.simulation.jobs import "
             "acquire_worker_lock, JobBusy; import sys; "
             "p=Path(sys.argv[1]); "
             "\ntry: acquire_worker_lock(p)\nexcept JobBusy: raise SystemExit(23)\nraise SystemExit(0)", str(path)],
            env=os.environ, capture_output=True, text=True, timeout=10,
        )
        assert probe.returncode == 23, probe.stdout + probe.stderr
    finally:
        release_worker_lock(held)
    released = acquire_worker_lock(path)
    release_worker_lock(released)
