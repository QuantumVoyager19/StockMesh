import os
import socket
import subprocess
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import pytest
import uvicorn

from stockmesh.api.app import create_app

from test_business_analytics import completed
from test_geo import ADMIN, refreshed
from test_optimization_integration import seeded_network


def test_analytics_dashboard_chrome(completed, tmp_path):
    chrome = os.getenv("STOCKMESH_GEO_TEST_CHROME")
    if not chrome:
        pytest.skip("Set STOCKMESH_GEO_TEST_CHROME to verify analytics in Chrome or Chromium")
    db, _ = completed
    with db.transaction() as connection:
        db.execute(connection, "UPDATE shops SET name = '[SYNTHETIC] Donor <b>literal</b>' WHERE shop_id = 1")
    root = Path(__file__).resolve().parents[1]
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(create_app(db), log_level="warning", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [listening]}, daemon=True)
        base = f"http://127.0.0.1:{listening.getsockname()[1]}"
        thread.start()
        try:
            deadline = monotonic() + 10
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(.05)
            assert server.started
            result = subprocess.run(
                ["node", str(root / "tests" / "frontend" / "geo_smoke.mjs"), base, chrome, str(tmp_path),
                 "unused", "analytics"], env=os.environ | {"STOCKMESH_GEO_BROWSER_TOKEN": ADMIN["X-Admin-Token"]},
                capture_output=True, text=True, timeout=45,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        finally:
            server.should_exit = True
            thread.join(timeout=5)
