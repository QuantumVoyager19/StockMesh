import csv
import io

from stockmesh.simulation.evaluation import comparisons, evaluate, report_csv, summarize
from stockmesh.simulation.world import Experiment, Scenario


def test_paired_t_interval_and_missing_denominators():
    assert summarize([]) == {"n": 0, "mean": None, "median": None, "stddev": None, "ci95": None}
    assert summarize([2])["ci95"] is None
    confidence = summarize([1, 2, 3])["ci95"]
    assert confidence[0] < 0 < 2 < confidence[1]
    keys = ("A", "B")
    from stockmesh.simulation.evaluation import UNITS
    rows = [
        {"strategy": strategy, "seed": seed, "metrics": dict.fromkeys(UNITS, (0 if strategy == "A" else 2))}
        for strategy in keys for seed in (2, 3, 4)
    ]
    difference = comparisons(rows, keys, "A")["B vs A"]["fulfilled_packs"]
    assert difference["mean"] == 2 and difference["relative_change_pct"] is None
    assert difference["ci95"] == [2, 2]


def test_comparative_report_includes_all_pairs_and_ablation(tmp_path):
    config = Experiment(scenario=Scenario(days=1), seed=42, replications=2, search_seconds=.20, ablations=True)
    ticks = []
    report = evaluate(config, tmp_path, progress=lambda done, total, label: ticks.append((done, total, label)))
    assert report["synthetic"] and report["validated"] and len(report["runs"]) == 14
    assert {"D vs A", "D_no_transfer vs D", "D_independent_routes vs D", "D_individual_procurement vs D"} <= (
        report["paired_differences"].keys()
    )
    for seed in (42, 43):
        paired = [row for row in report["runs"] if row["seed"] == seed]
        assert len({item["external_fingerprint"] for item in paired}) == 1
        assert len({item["metrics"]["requested_packs"] for item in paired}) == 1
    assert ticks[-1][0] == ticks[-1][1] == 14
    rows = list(csv.DictReader(io.StringIO(report_csv(report))))
    assert set(row["row_type"] for row in rows) == {"run", "summary", "paired_difference"}
    assert report["summary"]["D"]["fulfilled_packs"]["n"] == 2


def test_fixed_seed_economic_results_replay(tmp_path):
    config = Experiment(scenario=Scenario(days=2), strategies=("D",), replications=1, search_seconds=.30)
    first = evaluate(config, tmp_path / "first")
    second = evaluate(config, tmp_path / "second")
    columns = ("fulfilled_packs", "freight_paise", "gross_margin_paise", "closing_inventory_paise", "redistributed_packs")
    assert [first["runs"][0]["metrics"][key] for key in columns] == [
        second["runs"][0]["metrics"][key] for key in columns
    ]
