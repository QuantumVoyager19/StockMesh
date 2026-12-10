import os
import socket
import subprocess
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from stockmesh.api.app import create_app

from test_geo import ADMIN
from test_optimization_integration import seeded_network


def test_simulation_chart_and_exports_in_chrome(seeded_network, tmp_path, monkeypatch):
    chrome = os.getenv("STOCKMESH_GEO_TEST_CHROME")
    if not chrome:
        pytest.skip("Set STOCKMESH_GEO_TEST_CHROME to an installed Chrome executable")
    monkeypatch.setenv("STOCKMESH_EXPERIMENT_DIR", str(tmp_path / "jobs"))
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(seeded_network), log_level="warning", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [listening]}, daemon=True)
        base = f"http://127.0.0.1:{listening.getsockname()[1]}"
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(.05)
            assert server.started
            result = subprocess.run(
                ["node", str(root / "tests" / "frontend" / "geo_smoke.mjs"), base, chrome, str(tmp_path), "unused", "simulation"],
                env=os.environ | {"STOCKMESH_GEO_BROWSER_TOKEN": ADMIN["X-Admin-Token"]},
                capture_output=True, text=True, timeout=45,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        finally:
            server.should_exit = True
            thread.join(timeout=5)
