import json
import os
import socket
import subprocess
from pathlib import Path
from threading import Thread
from time import monotonic, sleep, time

import pytest
import uvicorn

from stockmesh.api.app import create_app
from stockmesh.services.analysis import analyze_network_inventory

from test_geo import ADMIN, refreshed
from test_optimization_integration import seeded_network


def test_leaflet_map_against_synthetic_backend(refreshed, tmp_path, monkeypatch):
    chrome = os.getenv("STOCKMESH_GEO_TEST_CHROME")
    if not chrome:
        pytest.skip("Set STOCKMESH_GEO_TEST_CHROME to a Chrome or Chromium executable")
    monkeypatch.delenv("STOCKMESH_TILE_URL", raising=False)
    monkeypatch.delenv("STOCKMESH_TILE_ATTRIBUTION", raising=False)
    monkeypatch.setenv("STOCKMESH_SCHEDULER_ENABLED", "false")
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    from demo_execution import proposal_request

    db, shops = refreshed
    proposal = proposal_request(analyze_network_inventory(db), int(time()))
    with db.transaction() as connection:
        db.execute(connection, "UPDATE shops SET name = ? WHERE shop_id = ?",
                   ("[SYNTHETIC] Donor <b>literal</b>", shops[0]))
    payload = tmp_path / "planning.json"
    payload.write_text(json.dumps(proposal.planning.model_dump(mode="json")), encoding="utf-8")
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
                ["node", str(root / "tests" / "frontend" / "geo_smoke.mjs"), base, chrome, str(tmp_path), str(payload)],
                env=os.environ | {"STOCKMESH_GEO_BROWSER_TOKEN": ADMIN["X-Admin-Token"]},
                capture_output=True, text=True, timeout=45,
            )
            assert result.returncode == 0, result.stdout + result.stderr
        finally:
            server.should_exit = True
            thread.join(timeout=5)
