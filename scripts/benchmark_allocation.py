"""Compare the solvers on an isolated, reproducible synthetic network."""

import argparse
import csv
import sys
from datetime import date
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch

from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import PRODUCTS, generate_fresh_demo_dataset
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.allocation_schemas import AllocationRequest
from stockmesh.services import analysis


ANCHOR = date(2026, 12, 9)
SOLVERS = ("greedy", "minimum_cost_flow", "cp_sat")


class BenchmarkDate(date):
    @classmethod
    def today(cls):
        return ANCHOR


def load_pune_network(root: Path) -> dict:
    db = Database(f"sqlite:///{(root / 'benchmark.sqlite').as_posix()}")
    migrate(db)
    with db.transaction() as connection:
        db.executemany(
            connection,
            "INSERT INTO canonical_products "
            "(canonical_product_id, standard_name, brand, variant, package_size, "
            "package_unit, category, base_unit) VALUES (?, ?, ?, ?, ?, ?, ?, 'pack')",
            (
                tuple(product[column] for column in (
                    "canonical_product_id", "standard_name", "brand", "variant",
                    "package_size", "package_unit", "category",
                ))
                for product in PRODUCTS
            ),
        )
    fixture = root / "pune"
    generate_fresh_demo_dataset(fixture, as_of_date=ANCHOR, seed=42)
    seed_fresh_demo_data(db, fixture, today=ANCHOR)
    with (
        patch.object(analysis, "date", BenchmarkDate),
        patch.object(analysis, "_load_model", return_value=(None, "moving_average")),
    ):
        return analysis.analyze_network_inventory(db)


def make_contended_network(pune: dict) -> dict:
    milk = [row for row in pune["recommendations"] if row["canonical_product_id"] == 1001]
    donor, buyer = milk
    center = donor["longitude"]
    stores = []
    for shop, offset, supply, demand in (
        (11, 0.00, 4, 0), (12, 0.04, 4, 0), (13, 0.01, 0, 4), (14, -0.03, 0, 4),
    ):
        stores.append({
            **(donor if supply else buyer),
            "shop_id": shop,
            "shop_product_id": shop,
            "latitude": donor["latitude"],
            "longitude": center + offset,
            "current_stock": supply + 2,
            "reserved_stock": 1,
            "available_stock": supply + 1,
            "transferable_surplus": supply,
            "shortage": demand,
        })
    return {"recommendations": stores}


def run_benchmark(pune: dict, repeat: int) -> None:
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow([
        "scenario", "solver", "status", "fulfilled_packs", "unfulfilled_packs",
        "transport_inr", "seller_profit_inr", "buyer_profit_inr", "benefit_inr",
        "median_solver_ms", "median_total_ms",
    ])
    for scenario, network in (
        ("pune_fixture", pune), ("competing_shops", make_contended_network(pune)),
    ):
        for solver in SOLVERS:
            request = AllocationRequest.model_validate({
                "policy": {
                    "sourcing_radius_km": 4,
                    "transfer_quotes": {
                        1001: {"unit": "pack", "price_per_unit_inr": "29"},
                        1004: {"unit": "pack", "price_per_unit_inr": "28"},
                        1021: {"unit": "pack", "price_per_unit_inr": "138"},
                    },
                    "transport_base_inr": "0",
                    "transport_per_km_inr": "0",
                    "platform_fee_rate": "0.01",
                    "minimum_supplier_margin": "0.01",
                    "minimum_receiver_margin": "0.01",
                    "include_demo_data": True,
                },
                "solver": {"name": solver, "random_seed": 0},
                "expected_sell_through": {1001: "0.99", 1004: "0.99", 1021: "0.99"},
                "transport_per_unit_km_inr": "0.25",
            })
            allocate_inventory(network, request, today=ANCHOR)  # Warm imports and native solvers.
            results = [allocate_inventory(network, request, today=ANCHOR) for _ in range(repeat)]
            result = results[0]
            if any(run.status not in {"OPTIMAL", "FEASIBLE"} for run in results):
                raise RuntimeError(f"{scenario}/{solver}: {[run.status for run in results]}")
            if any(run.allocations != result.allocations for run in results):
                raise RuntimeError(f"{scenario}/{solver}: inconsistent allocations across repetitions")
            totals = result.totals
            writer.writerow([
                scenario, solver, result.status, totals.fulfilled_quantity_by_unit.get("pack", 0),
                totals.unfulfilled_quantity_by_unit.get("pack", 0), totals.transport_cost_inr,
                totals.expected_supplier_profit_inr, totals.expected_receiver_profit_inr,
                totals.expected_incremental_benefit_inr,
                f"{median(run.solver_time_ms for run in results):.3f}",
                f"{median(run.execution_time_ms for run in results):.3f}",
            ])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=10)
    parser.add_argument("--temp-parent", type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    with TemporaryDirectory(prefix="stockmesh-allocation-", dir=args.temp_parent) as temporary:
        run_benchmark(load_pune_network(Path(temporary)), args.repeat)


if __name__ == "__main__":
    main()
