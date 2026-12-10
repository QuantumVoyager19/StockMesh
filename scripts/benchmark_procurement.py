"""Measure synthetic standalone and pooled wholesale sourcing on identical demand."""

import argparse
import csv
import sys
from datetime import timedelta
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmark_allocation import ANCHOR, load_pune_network
from stockmesh.optimization.allocation import allocate_inventory
from stockmesh.optimization.procurement import plan_procurement
from stockmesh.optimization.procurement_schemas import ProcurementRequest


def scenario(pune):
    source = next(
        row for row in pune["recommendations"]
        if row["canonical_product_id"] == 1001 and row["shortage"] > 0
    )
    network = {"recommendations": [
        {**source, "shop_id": shop, "shop_product_id": shop, "shortage": shortage}
        for shop, shortage in ((21, 4), (22, 6))
    ]}
    request = {
        "allocation": {
            "policy": {
                "sourcing_radius_km": 5, "transfer_quotes": {},
                "transport_base_inr": 0, "transport_per_km_inr": 0,
                "platform_fee_rate": 0, "minimum_supplier_margin": 0,
                "minimum_receiver_margin": 0, "include_demo_data": True,
            },
            "expected_sell_through": {},
            "transport_per_unit_km_inr": 0,
        },
        "suppliers": [{
            "supplier_id": "synthetic-pune-wholesaler", "provenance": "synthetic",
            "covered_shop_ids": [21, 22], "fixed_delivery_paise": 250, "platform_fee_paise": 50,
            "catalogue": [{
                "quote_id": "benchmark-milk", "canonical_product_id": 1001, "unit": "pack",
                "valid_from": ANCHOR, "valid_until": ANCHOR + timedelta(days=3),
                "unit_price_paise": 2500, "available_quantity": 20, "pack_size": 1,
                "variable_delivery_paise_per_unit": 25, "lead_days": 1,
                "tiers": [{"threshold": 8, "unit_price_paise": 2350}],
            }],
        }],
        "budgets": [{"shop_id": shop, "budget_paise": 20000} for shop in (21, 22)],
        "requirements": [
            {"shop_product_id": shop, "deadline": ANCHOR + timedelta(days=2), "expected_sell_through": "0.98"}
            for shop in (21, 22)
        ],
        "allow_synthetic_suppliers": True,
    }
    return network, request


def benchmark(network, data, repeat):
    initial = ProcurementRequest.model_validate(data)
    allocation = allocate_inventory(network, initial.allocation, today=ANCHOR)
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow([
        "mode", "status", "landed_paise", "delivery_paise", "fulfilled_packs",
        "remaining_packs", "savings_paise", "projected_profit_paise", "projected_margin_percent",
        "median_solver_ms", "median_planning_ms",
    ])
    for mode in ("individual", "collective"):
        request = ProcurementRequest.model_validate({**data, "mode": mode})
        plan_procurement(network, allocation, request, today=ANCHOR)
        runs = [plan_procurement(network, allocation, request, today=ANCHOR) for _ in range(repeat)]
        result = runs[0]
        if any(run.status != "OPTIMAL" or run.orders != result.orders for run in runs):
            raise RuntimeError(f"{mode} runs did not agree on an optimal plan")
        profit = sum(shop.expected_profit_paise for shop in result.shops)
        revenue = sum(shop.expected_retail_revenue_paise for shop in result.shops)
        remaining = sum(row.unfulfilled_quantity for row in result.shortages)
        writer.writerow([
            mode, result.status, result.landed_paise,
            result.cost.variable_delivery_paise + result.cost.shared_delivery_paise,
            sum(row.remaining_after_proposed_transfers for row in result.shortages) - remaining,
            remaining, result.total_savings_paise, profit, f"{100 * profit / revenue:.2f}",
            f"{median(run.solver_time_ms for run in runs):.3f}",
            f"{median(run.execution_time_ms for run in runs):.3f}",
        ])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=10)
    parser.add_argument("--temp-parent", type=Path, default=Path.cwd())
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    with TemporaryDirectory(prefix="stockmesh-procurement-", dir=args.temp_parent) as directory:
        network, request = scenario(load_pune_network(Path(directory)))
        benchmark(network, request, args.repeat)


if __name__ == "__main__":
    main()
