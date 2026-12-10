"""Measure authenticated report response time on isolated synthetic datasets."""

import argparse
import csv
import os
import platform
import sys
from datetime import date, timedelta
from pathlib import Path
from statistics import median
from time import perf_counter, time
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from demo_execution import proposal_request, run
from stockmesh.api.app import create_app
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import PRODUCTS, generate_fresh_demo_dataset
from stockmesh.services.analysis import analyze_network_inventory, refresh_alerts


CATALOGUE_KEYS = ("canonical_product_id", "standard_name", "brand", "variant", "package_size", "package_unit", "category")


def seed(db, fixture):
    if not db.is_sqlite:
        with db.connection() as connection:
            if db.execute(connection, "SELECT to_regclass('shops') AS present").fetchone()["present"]:
                raise ValueError("Benchmark PostgreSQL URL must identify a new disposable database")
    migrate(db)
    with db.transaction() as connection:
        db.executemany(connection, "INSERT INTO canonical_products (canonical_product_id,standard_name,brand,variant,"
                       "package_size,package_unit,category,base_unit) VALUES (?,?,?,?,?,?,?,'pack')",
                       [tuple(product[key] for key in CATALOGUE_KEYS) for product in PRODUCTS])
    seed_fresh_demo_data(db, fixture)
    with patch("stockmesh.services.analysis._load_model", return_value=(None, "moving_average")):
        now = int(time())
        simulation = run(db, proposal_request(analyze_network_inventory(db), now), now)
        for shop_id in simulation["independent_shop_approvals"]:
            refresh_alerts(db, shop_id)


def expand(db, count):
    anchor = date.today()
    shops = [(10_000 + offset, f"[SYNTHETIC] Scale shop {offset}") for offset in range(count)]
    products = [(20_000 + 3 * index + offset, shop[0], item["canonical_product_id"], item["standard_name"])
                for index, shop in enumerate(shops) for offset, item in enumerate(PRODUCTS)]
    days = [(anchor - timedelta(days=offset)).isoformat() for offset in range(30)]
    with db.transaction() as connection:
        db.executemany(connection, "INSERT INTO shops (shop_id,name,city) VALUES (?,?,'Pune')", shops)
        db.executemany(connection, "INSERT INTO shop_products (shop_product_id,shop_id,canonical_product_id,raw_name,"
                       "unit,lead_time_days,reorder_point,selling_price,procurement_cost) VALUES (?,?,?,?,'pack',1,0,30,20)", products)
        db.executemany(connection, "INSERT INTO inventory (shop_product_id,current_stock,reserved_stock) VALUES (?,20,0)",
                       [(item[0],) for item in products])
        db.executemany(connection, "INSERT INTO historical_sales (shop_product_id,sale_date,quantity_sold,sales_amount,is_synthetic) "
                       "VALUES (?,?,2,60,TRUE)", [(item[0], day) for item in products for day in days])
        db.execute(connection, "ANALYZE")


def benchmark(db, fixture, repeats, writer):
    seed(db, fixture)
    headers = {"X-Admin-Token": os.environ["STOCKMESH_ADMIN_TOKEN"]}
    for size in (2, 500):
        if size == 500:
            expand(db, size - 2)
        with db.connection() as connection:
            observations = db.execute(connection, "SELECT COUNT(*) AS count FROM historical_sales").fetchone()["count"]
        with TestClient(create_app(db)) as client:
            for section in ("overview", "finance", "inventory", "demand"):
                path = "/admin/analytics/" + section
                request = {"headers": headers, "params": {"limit": 30, "interval": "week"}}
                warmup = client.get(path, **request)
                warmup.raise_for_status()
                timings = []
                for _ in range(repeats):
                    started = perf_counter()
                    result = client.get(path, **request)
                    timings.append((perf_counter() - started) * 1000)
                    result.raise_for_status()
                writer.writerow(["sqlite" if db.is_sqlite else "postgresql", size, observations, section,
                                 len(warmup.content), f"{median(timings):.3f}"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=9)
    parser.add_argument("--postgresql", action="store_true")
    parser.add_argument("--temp-parent", type=Path, default=Path(".venv"))
    args = parser.parse_args()
    if not 1 <= args.repeat <= 100:
        parser.error("--repeat must be between 1 and 100")
    root = args.temp_parent.resolve() / ("analytics-benchmark-" + uuid4().hex)
    root.mkdir(parents=True)
    fixture = root / "pune"
    generate_fresh_demo_dataset(fixture, as_of_date=date.today(), seed=42)
    os.environ["STOCKMESH_ADMIN_TOKEN"] = uuid4().hex
    os.environ["STOCKMESH_SCHEDULER_ENABLED"] = "false"
    os.environ["STOCKMESH_SPATIAL_BACKEND"] = "haversine"
    print(f"{platform.platform()} | Python {platform.python_version()} | {args.repeat} measured requests per row", file=sys.stderr)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(("backend", "shops", "sales_rows", "section", "response_bytes", "median_ms"))
    benchmark(Database("sqlite:///" + (root / "analytics.sqlite").as_posix()), fixture, args.repeat, writer)
    if args.postgresql:
        benchmark(Database(os.environ["STOCKMESH_ANALYTICS_BENCH_DATABASE_URL"]), fixture, args.repeat, writer)


if __name__ == "__main__":
    main()
