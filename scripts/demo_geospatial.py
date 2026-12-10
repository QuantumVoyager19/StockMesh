"""Prepare a new synthetic SQLite fixture and matching map preview payload."""

import argparse
import json
import os
from datetime import date
from pathlib import Path
from time import time
from unittest.mock import patch

import benchmark_allocation
from demo_execution import proposal_request, run

from stockmesh.db.database import Database
from stockmesh.services.analysis import refresh_alerts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="A new directory for the synthetic database and payload")
    parser.add_argument("--simulate-delivery", action="store_true", help="Run the existing synthetic lifecycle to completion")
    args = parser.parse_args()
    directory = args.directory.resolve()
    try:
        directory.mkdir(parents=True)
    except FileExistsError:
        parser.error("Choose a new output directory")

    db = Database(f"sqlite:///{(directory / 'benchmark.sqlite').as_posix()}")
    os.environ["STOCKMESH_SPATIAL_BACKEND"] = "haversine"
    with (
        patch.object(benchmark_allocation, "ANCHOR", date.today()),
        patch("stockmesh.services.analysis._load_model", return_value=(None, "moving_average")),
    ):
        network = benchmark_allocation.load_pune_network(directory)
        now = int(time())
        request = proposal_request(network, now)
        if args.simulate_delivery:
            result = run(db, request, now)
            (directory / "simulation.json").write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        with db.connection() as connection:
            shops = db.execute(connection, "SELECT shop_id FROM shops ORDER BY shop_id").fetchall()
        for shop in shops:
            refresh_alerts(db, shop["shop_id"])

    if not args.simulate_delivery:
        (directory / "planning.json").write_text(request.planning.model_dump_json(indent=2), encoding="utf-8")
    print(f"Synthetic dataset prepared. Set DATABASE_URL to {db.url}")


if __name__ == "__main__":
    main()
