"""Measure equivalent radius searches on explicitly isolated synthetic data."""

import argparse
import csv
import os
import platform
import random
import sys
from pathlib import Path
from statistics import median
from time import perf_counter
from uuid import uuid4

from stockmesh.api.geo_schemas import MapFilters
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.services.spatial import GEOGRAPHY, ORIGIN, search_shops


CENTER = (18.5204, 73.8567)
SIZES = (500, 25_000)
FILTERS = MapFilters(latitude=CENTER[0], longitude=CENTER[1], radius_km=5, limit=500)


def fixture():
    rng = random.Random(42)
    yield "[SYNTHETIC] Pune Donor Market", *CENTER
    yield "[SYNTHETIC] Pune Shortage Market", 18.531, 73.846
    for index in range(SIZES[-1] - 2):
        yield f"[SYNTHETIC] Pune shop {index}", CENTER[0] + rng.uniform(-.7, .7), CENTER[1] + rng.uniform(-.7, .7)


def run(db, backends, repeat, writer):
    if not db.is_sqlite:
        with db.connection() as connection:
            if db.execute(connection, "SELECT to_regclass('shops') AS present").fetchone()["present"] is not None:
                raise ValueError("The optional benchmark URL must identify an empty disposable database")
    os.environ["STOCKMESH_SPATIAL_BACKEND"] = backends[-1]
    migrate(db)
    positions = list(fixture())
    previous_size = 0
    for size in SIZES:
        with db.transaction() as connection:
            db.executemany(connection, "INSERT INTO shops (name, city, latitude, longitude) VALUES (?, 'Pune', ?, ?)",
                           positions[previous_size:size])
            db.execute(connection, "ANALYZE shops")
        previous_size = size
        for backend in backends:
            os.environ["STOCKMESH_SPATIAL_BACKEND"] = backend
            with db.connection() as connection:
                matches, more, status = search_shops(db, connection, FILTERS)
                samples = []
                for _ in range(repeat):
                    start = perf_counter()
                    search_shops(db, connection, FILTERS)
                    samples.append((perf_counter() - start) * 1000)
                index_used = False
                if status.indexed:
                    plan = db.execute(connection, f"EXPLAIN SELECT shop_id FROM shops s WHERE ST_DWithin({GEOGRAPHY}, {ORIGIN}, ?)",
                                      (CENTER[1], CENTER[0], 5000)).fetchall()
                    index_used = any("ix_shops_geography" in next(iter(row.values())) for row in plan)
            writer.writerow([size, status.backend, len(matches), more, index_used, f"{median(samples):.3f}"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-parent", type=Path, default=Path(".venv"))
    parser.add_argument("--repeat", type=int, default=25)
    parser.add_argument("--postgresql", action="store_true", help="Use the empty database in STOCKMESH_GEO_BENCH_DATABASE_URL")
    args = parser.parse_args()
    if not 1 <= args.repeat <= 1000:
        parser.error("--repeat must be between 1 and 1000")
    root = args.temp_parent.resolve() / f"spatial-benchmark-{uuid4().hex}"
    root.mkdir(parents=True)
    print(f"{platform.platform()} | Python {platform.python_version()} | {args.repeat} measured samples per row", file=sys.stderr)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["shops", "backend", "matches", "more", "gist_in_radius_plan", "median_ms"])
    run(Database(f"sqlite:///{(root / 'benchmark.sqlite').as_posix()}"), ["haversine"], args.repeat, writer)
    if args.postgresql:
        run(Database(os.environ["STOCKMESH_GEO_BENCH_DATABASE_URL"]), ["haversine", "postgis"], args.repeat, writer)


if __name__ == "__main__":
    main()
