import csv
import io
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import mean, median, stdev
from time import perf_counter

from scipy.stats import t as student_t

from stockmesh.demo_data import INDIA_TZ
from stockmesh.services.replay_clock import ReplayClock, replay_clock
from stockmesh.simulation.execution import ExecutionReplay
from stockmesh.simulation.strategies import predictive, traditional
from stockmesh.simulation.twin import Twin
from stockmesh.simulation.world import Experiment, build_world, epoch


ABLATIONS = ("D_no_transfer", "D_individual_procurement", "D_independent_routes")
STRATEGIES = {
    "A": "Conventional reorder point and safety stock",
    "B": "Production forecast and independent procurement",
    "C": "Production forecast, redistribution and independent procurement",
    "D": "Complete StockMesh with Phase 5 settlement",
    "D_no_transfer": "Complete system with peer allocation disabled",
    "D_individual_procurement": "Complete system with individual supplier purchasing",
    "D_independent_routes": "Complete system with independent routing",
}
UNITS = {
    "requested_packs": "packs", "fulfilled_packs": "packs", "unfulfilled_packs": "packs", "fulfilment": "ratio",
    "stockout_events": "events", "stockout_rate": "ratio", "stockout_hours": "shop-product hours",
    "expired_packs": "packs", "wasted_packs": "packs", "wastage_cost_paise": "paise", "dead_stock_packs": "packs",
    "blocked_capital_paise": "paise", "inventory_turnover": "turns", "retail_revenue_paise": "paise",
    "gross_margin_paise": "paise", "contribution_margin_paise": "paise", "procurement_cost_paise": "paise",
    "freight_paise": "paise", "platform_fees_paise": "paise", "closing_cash_paise": "paise",
    "committed_cash_paise": "paise", "closing_inventory_paise": "paise", "net_asset_change_paise": "paise",
    "successful_transfers": "shipments", "redistributed_packs": "packs", "supplier_fulfilment": "ratio",
    "on_time_delivery": "ratio", "closing_transit_packs": "packs", "solver_seconds": "seconds", "runtime_seconds": "seconds",
    "planned_route_distance_m": "metres", "candidate_edges": "edges", "peak_candidate_edges": "edges",
    "supplier_deliveries": "shipments", "supplier_cancellations": "orders", "phase5_approved_groups": "groups",
    "phase5_completed_groups": "groups",
}


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def metrics(twin, elapsed, audit):
    cash_totals = Counter()
    for _, kind, amount in twin.cash_journal:
        cash_totals[kind] += amount
    stats, counts = twin.statistics, twin.counts
    open_value = sum(row.quantity * twin.products[row.product].reference_cost for row in twin.world.opening)
    close_value = sum(twin.stock(key) * twin.products[key[1]].reference_cost for key in twin.protected)
    transit = sum(sum(lot.quantity for lot in lots) for _, _, _, lots, *_ in twin.in_transit.values())
    transit_value = sum(sum(lot.quantity for lot in lots) * twin.products[product].reference_cost
                        for _, _, product, lots, *_ in twin.in_transit.values())
    sold_value = sum(served * twin.products[key[1]].reference_cost for _, key, _, served in twin.demand_journal)
    days = twin.world.scenario.days
    slow = {key: twin.stock(key) for key, last in twin.last_positive_sale.items()
            if last is not None and days - 1 - last >= 30}
    dead = sum(twin.stock(key) for key, last in twin.last_positive_sale.items() if last is not None and days - 1 - last >= 90)
    expense = -cash_totals["procurement"] - cash_totals["freight"] - cash_totals["platform"]
    closing_cash = sum(twin.cash.values())
    opening_cash = sum(shop.opening_cash for shop in twin.world.shops)
    if closing_cash != opening_cash + stats["retail_revenue_paise"] - expense:
        raise AssertionError("External network cash flow did not reconcile")
    gross = stats["retail_revenue_paise"] - stats["retail_cogs_paise"]
    supplier_requested, supplier_received = sum(twin.ordered.values()), sum(twin.supplier_receipts.values())
    result = {
        "requested_packs": counts["requested"], "fulfilled_packs": counts["served"],
        "unfulfilled_packs": counts["requested"] - counts["served"], "fulfilment": ratio(counts["served"], counts["requested"]),
        "stockout_events": counts["stockout_events"], "stockout_rate": ratio(counts["stockout_events"], counts["demand_events"]),
        "stockout_hours": (stats["stockout_seconds"] + sum(twin.at - when for when in twin.zero_since.values())) / 3600,
        "expired_packs": counts["expired"], "wasted_packs": counts["expired"], "wastage_cost_paise": stats["wastage_cost_paise"],
        "dead_stock_packs": dead, "blocked_capital_paise": sum(qty * twin.products[key[1]].reference_cost for key, qty in slow.items()),
        "inventory_turnover": ratio(sold_value, (open_value + close_value) / 2),
        "retail_revenue_paise": stats["retail_revenue_paise"], "gross_margin_paise": gross,
        "contribution_margin_paise": gross + cash_totals["freight"] + cash_totals["platform"] - stats["wastage_cost_paise"],
        "procurement_cost_paise": -cash_totals["procurement"], "freight_paise": -cash_totals["freight"],
        "platform_fees_paise": -cash_totals["platform"], "closing_cash_paise": closing_cash,
        "committed_cash_paise": sum(twin.earmarked.values()), "closing_inventory_paise": close_value + transit_value,
        "net_asset_change_paise": closing_cash + close_value + transit_value - opening_cash - open_value,
        "successful_transfers": counts["successful_transfers"], "redistributed_packs": counts["redistributed"],
        "supplier_fulfilment": ratio(supplier_received, supplier_requested),
        "on_time_delivery": ratio(counts["on_time"], counts["supplier_deliveries"]),
        "closing_transit_packs": transit, "solver_seconds": stats["solver_seconds"], "runtime_seconds": elapsed,
        "planned_route_distance_m": audit.get("route_distance_m"), "candidate_edges": counts["candidate_edges"],
        "peak_candidate_edges": counts["peak_candidate_edges"],
        "supplier_deliveries": counts["supplier_deliveries"], "supplier_cancellations": counts["supplier_cancellations"],
        "phase5_approved_groups": counts["approved_groups"], "phase5_completed_groups": counts["completed_groups"],
    }
    if set(result) != UNITS.keys():
        raise AssertionError("Evaluation metric catalogue is inconsistent")
    return result


def summarize(samples):
    values = [value for value in samples if value is not None]
    size = len(values)
    centre = mean(values) if values else None
    deviation = stdev(values) if size >= 2 else None
    radius = float(student_t.ppf(.975, size - 1)) * deviation / size**.5 if deviation is not None else None
    return {"n": size, "mean": centre, "median": median(values) if values else None, "stddev": deviation,
            "ci95": [centre - radius, centre + radius] if radius is not None else None}


def comparisons(records, keys, control):
    indexed = {(row["strategy"], row["seed"]): row["metrics"] for row in records}
    seeds = sorted({row["seed"] for row in records})
    report = {}
    primary = [key for key in ("A", "B", "C", "D") if key in keys]
    pairs_to_report = [(alternative, baseline) for index, baseline in enumerate(primary)
                       for alternative in primary[index + 1:]]
    pairs_to_report.extend((key, "D") for key in ABLATIONS if key in keys)
    for alternative, baseline in pairs_to_report:
        result = {}
        for metric in UNITS:
            pairs = [(indexed[alternative, seed][metric], indexed[baseline, seed][metric]) for seed in seeds]
            pairs = [(new, old) for new, old in pairs if new is not None and old is not None]
            result[metric] = summarize(new - old for new, old in pairs)
            # Wall-clock metrics and arbitrary signed/zero baselines do not receive percentage claims.
            baseline_mean = mean(old for _, old in pairs) if pairs else None
            result[metric]["relative_change_pct"] = (
                result[metric]["mean"] / baseline_mean * 100 if baseline_mean and baseline_mean > 0
                and metric not in {"runtime_seconds", "solver_seconds"} else None
            )
        report[f"{alternative} vs {baseline}"] = result
    return report


def evaluate(experiment: Experiment, directory: Path, *, cancelled=lambda: False, progress=lambda finished, total, label: None):
    directory.mkdir(parents=True, exist_ok=True)
    keys = (*experiment.strategies, *ABLATIONS) if experiment.ablations else experiment.strategies
    total = experiment.replications * len(keys) * experiment.scenario.days
    finished = 0
    records = []
    for seed in range(experiment.seed, experiment.seed + experiment.replications):
        world = build_world(experiment.scenario, seed, directory / f"world-{seed}")
        for strategy in keys:
            twin = Twin(world)
            label = f"{strategy} · seed {seed}"
            progress(finished, total, label)
            started = perf_counter()
            multiplier = experiment.scenario.forecast_multiplier * (.55 if experiment.scenario.name == "forecast_error" else 1)
            clock = replay_clock.set(ReplayClock(
                lambda: datetime.fromtimestamp(epoch(min(twin.at, world.scenario.days * 86400 - 1)), INDIA_TZ), multiplier
            ))
            try:
                replay = ExecutionReplay(twin, experiment, directory / f"{strategy}-{seed}", variant=strategy) if strategy.startswith("D") else None

                def advance():
                    nonlocal finished
                    finished += 1
                    progress(finished, total, label)

                policy = replay.plan if replay else traditional if strategy == "A" else (
                    lambda state: predictive(state, experiment, redistribute=strategy == "C")
                )
                validation = twin.run(policy, cancelled=cancelled, day_finished=advance)
                audit = replay.audit() if replay else {}
                evidence = twin.demand_journal
                if [(at, key[0], key[1], actual) for at, key, actual, _ in evidence] != [
                    (row.second, row.shop, row.product, row.quantity) for row in world.demand
                ]:
                    raise AssertionError("Policy changed the external demand replay")
                records.append({"strategy": strategy, "seed": seed, "external_fingerprint": world.fingerprint,
                                "metrics": metrics(twin, perf_counter() - started, audit), "diagnostics": dict(twin.counts),
                                "validation": validation, "execution_audit": audit})
            finally:
                replay_clock.reset(clock)
    control = "A" if "A" in keys else keys[0]
    return {
        "synthetic": True, "config": experiment.model_dump(mode="json"), "validated": True, "control": control,
        "forecast_model": "Production moving_average fallback on closed-day synthetic observations",
        "strategies": {key: STRATEGIES[key] for key in keys}, "units": UNITS, "runs": records,
        "summary": {key: {metric: summarize(row["metrics"][metric] for row in records if row["strategy"] == key)
                          for metric in UNITS} for key in keys},
        "paired_differences": comparisons(records, keys, control),
    }


def report_csv(report):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(("synthetic", "row_type", "strategy_or_comparison", "seed", "metric", "unit",
                     "value_or_mean", "median", "stddev", "ci95_lower", "ci95_upper", "n", "relative_change_pct"))
    for kind, rows in (("run", report["runs"]), ("sensitivity_run", report.get("sensitivity", {}).get("runs", []))):
        for row in rows:
            for key, value in row["metrics"].items():
                writer.writerow((True, kind, row["strategy"], row["seed"], key, UNITS[key], value, "", "", "", "", "", ""))
    for kind, groups in (("summary", report["summary"]), ("paired_difference", report["paired_differences"]),
                         ("sensitivity_difference", report.get("sensitivity", {}).get("paired_differences", {}))):
        for key, summaries in groups.items():
            for metric, stats in summaries.items():
                lower, upper = stats["ci95"] or (None, None)
                writer.writerow((True, kind, key, "", metric, UNITS[metric], stats["mean"], stats["median"], stats["stddev"],
                                 lower, upper, stats["n"], stats.get("relative_change_pct")))
    return output.getvalue()
