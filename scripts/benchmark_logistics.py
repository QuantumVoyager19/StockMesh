"""Compare routing methods on the same synthetic Pune supplier and transfer plan."""

import argparse
import csv
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmark_allocation import ANCHOR, load_pune_network
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.logistics import route_proposals
from stockmesh.optimization.logistics_schemas import LogisticsRequest
from stockmesh.optimization.procurement import plan_procurement


def scenario(network, *, start_date=ANCHOR):
    rows = [row for row in network["recommendations"] if row["canonical_product_id"] == 1001]
    donor = next(row for row in rows if row["transferable_surplus"] > 0)
    buyer = next(row for row in rows if row["shortage"] > 0)
    window = {"start_seconds": 0, "end_seconds": 14400}
    stop = {"window": window, "service_seconds": 120, "handling_paise": 15}
    return {
        "procurement": {
            "allocation": {
                "policy": {
                    "sourcing_radius_km": 8,
                    "transfer_quotes": {"1001": {"unit": "pack", "price_per_unit_inr": "29"}},
                    "transport_base_inr": 0, "transport_per_km_inr": 0,
                    "platform_fee_rate": "0.01", "minimum_supplier_margin": "0.01",
                    "minimum_receiver_margin": "0.01", "include_demo_data": True,
                },
                "expected_sell_through": {"1001": "0.99"}, "transport_per_unit_km_inr": "0.25",
            },
            "suppliers": [{
                "supplier_id": "demo-wholesaler", "provenance": "synthetic",
                "covered_shop_ids": [buyer["shop_id"]], "fixed_delivery_paise": 700, "platform_fee_paise": 15,
                "catalogue": [{
                    "quote_id": "benchmark-milk", "canonical_product_id": 1001, "unit": "pack",
                    "valid_from": start_date, "valid_until": start_date + timedelta(days=3),
                    "unit_price_paise": 2500, "available_quantity": 6, "pack_size": 1,
                    "variable_delivery_paise_per_unit": 0, "lead_days": 0,
                }],
            }],
            "budgets": [{"shop_id": buyer["shop_id"], "budget_paise": 500000}],
            "requirements": [{
                "shop_product_id": buyer["shop_product_id"], "deadline": start_date + timedelta(days=2),
                "expected_sell_through": "0.99",
            }],
            "allow_synthetic_suppliers": True,
        },
        "planning_start": datetime.combine(start_date, datetime.min.time(), tzinfo=timezone(timedelta(hours=5, minutes=30))).replace(hour=8),
        "locations": {
            "demo-depot": {"latitude": donor["latitude"] - 0.002, "longitude": donor["longitude"]},
            "supplier:demo-wholesaler": {
                "latitude": donor["latitude"], "longitude": donor["longitude"] - 0.003,
            },
        },
        "stop_terms": {
            f"shop:{donor['shop_id']}": {"pickup": stop},
            f"shop:{buyer['shop_id']}": {"delivery": stop},
            "supplier:demo-wholesaler": {"pickup": stop},
        },
        "cargo": {1001: {
            "unit": "pack", "weight_grams_per_unit": 550, "volume_ml_per_unit": 650, "storage": "chilled",
        }},
        "fleet": [{
            "vehicle_id": key, "start_location_id": "demo-depot", "end_location_id": "demo-depot",
            "capacity_grams": 40000, "capacity_ml": 40000, "storage": "chilled", "availability": window,
            "max_distance_m": 30000, "max_duration_seconds": 14400,
            "activation_paise": 100, "distance_paise_per_km": 30, "time_paise_per_minute": 4,
        } for key in ("demo-van-1", "demo-van-2")],
        "matrix": {"provider": "haversine", "approximate_speed_kmph": 25},
        "search_seconds": 0.3, "max_reoptimization_rounds": 2,
    }


def benchmark(network, repeats):
    data = scenario(network)
    request = LogisticsRequest.model_validate(data)
    allocation = allocate_inventory(network, request.procurement.allocation, today=ANCHOR)
    procurement = plan_procurement(network, allocation, request.procurement, today=ANCHOR)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow([
        "method", "status", "fulfilled", "unscheduled", "trips", "distance_m", "travel_seconds",
        "cost_paise", "peak_weight_percent", "peak_volume_percent",
        "recipient_expected_profit_paise", "median_solver_ms",
    ])
    for method in ("independent", "nearest_neighbour", "ortools"):
        request = LogisticsRequest.model_validate({**data, "method": method})
        route_proposals(network, allocation, procurement, request, today=ANCHOR)
        runs = [route_proposals(network, allocation, procurement, request, today=ANCHOR) for _ in range(repeats)]
        first = runs[0]
        signatures = {
            (result.status, sum(len(route.charges) for route in result.routes),
             result.total_logistics_paise, sum(route.distance_m for route in result.routes))
            for result in runs
        }
        if len(signatures) != 1 or first.status not in {"OPTIMAL", "FEASIBLE"}:
            raise RuntimeError(f"{method}: inconsistent or failed benchmark runs: {signatures}")
        writer.writerow([
            method, first.status, sum(len(route.charges) for route in first.routes),
            len(first.unscheduled), len(first.routes), sum(route.distance_m for route in first.routes),
            sum(route.travel_seconds for route in first.routes), first.total_logistics_paise,
            f"{100 * max((route.weight_utilization for route in first.routes), default=0):.2f}",
            f"{100 * max((route.volume_utilization for route in first.routes), default=0):.2f}",
            sum(record.expected_profit_paise for record in first.economics),
            f"{median(run.solver_time_ms for run in runs):.3f}",
        ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=10)
    parser.add_argument("--temp-parent", type=Path, default=Path.cwd())
    parser.add_argument("--example-request", action="store_true", help="Print the synthetic API request instead")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    with TemporaryDirectory(prefix="stockmesh-logistics-", dir=args.temp_parent) as directory:
        network = load_pune_network(Path(directory))
        if args.example_request:
            print(LogisticsRequest.model_validate(scenario(network)).model_dump_json(indent=2))
        else:
            benchmark(network, args.repeat)


if __name__ == "__main__":
    main()
