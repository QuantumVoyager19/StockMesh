import ctypes
import json
import sys
from time import sleep
from pathlib import Path

from stockmesh.simulation.evaluation import evaluate, summarize
from stockmesh.simulation.world import Experiment, Scenario


SCENARIOS = ("normal", "festival", "seasonal", "supplier_disruption", "expiry", "dead_stock",
             "tight_budget", "high_freight", "low_participation", "forecast_error", "regional_imbalance")
SENSITIVITY = {
    "participation": (0, .5), "shops": (4, 8), "products": (2, 3),
    "freight_paise_per_km": (200, 1000), "sourcing_radius_km": (.5, 3),
    "platform_fee_rate": (".00", ".15"), "minimum_margin": (".00", ".20"),
    "supplier_moq": (15, 45), "forecast_multiplier": (.55, 1.5),
    "vehicle_capacity_packs": (12, 35),
}


def cases(study, days):
    control = Scenario(days=days)
    if study == "scenarios":
        return [(name, Scenario.model_validate(control.model_dump() | {"name": name})) for name in SCENARIOS]
    if study == "stress":
        return [(f"shops-{shops}", Scenario.model_validate(control.model_dump() | {"shops": shops}))
                for shops in (10, 20, 50, 100)]
    return [("control", control), *[
        (f"{key}-{value}", Scenario.model_validate(control.model_dump() | {key: value}))
        for key, values in SENSITIVITY.items() for value in values
    ]]


def peak_memory():
    if sys.platform != "win32":
        try:
            import resource
            value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        except (ImportError, ValueError):
            return None
        return value if sys.platform == "darwin" else value * 1024
    from ctypes import wintypes

    class ProcessMemory(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD),
                    *[(field, ctypes.c_size_t) for field in ("peak_rss", "rss", "peak_paged", "paged",
                                                            "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]]

    info = ProcessMemory()
    info.size = ctypes.sizeof(info)
    current = ctypes.windll.kernel32.GetCurrentProcess
    current.restype = wintypes.HANDLE
    memory = ctypes.windll.psapi.GetProcessMemoryInfo
    memory.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD)
    return int(info.peak_rss) if memory(current(), ctypes.byref(info), info.size) else None


def write_json(path: Path, result):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    for attempt in range(5):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            sleep(.02)


def study_run(name, root, days, seed, replications, search_seconds, *, notify=print):
    root.mkdir(parents=True)
    reports, baseline = {}, None
    for label, scenario in cases(name, days):
        experiment = Experiment(scenario=scenario, seed=seed, replications=replications,
                                strategies=("D",) if name == "stress" else ("A", "D"), search_seconds=search_seconds)
        notify(f"Running {label}")
        result = evaluate(experiment, root / label)
        write_json(root / label / "report.json", result)
        if label == "control":
            baseline = {row["seed"]: row["metrics"] for row in result["runs"] if row["strategy"] == "D"}
        record = {
            "scenario": scenario.model_dump(mode="json"), "summary": result["summary"],
            "paired_differences": result["paired_differences"], "process_peak_rss_bytes": peak_memory(),
            "diagnostics": [row["diagnostics"] for row in result["runs"] if row["strategy"] == "D"],
            "relative_report": f"{label}/report.json",
        }
        if baseline is not None and label != "control":
            runs = [row for row in result["runs"] if row["strategy"] == "D"]
            record["D_vs_sensitivity_control"] = {
                metric: summarize(row["metrics"][metric] - baseline[row["seed"]][metric] for row in runs
                                  if row["metrics"][metric] is not None and baseline[row["seed"]][metric] is not None)
                for metric in baseline[seed]
            }
        reports[label] = record
        write_json(root / "study.json", {"synthetic": True, "study": name, "cases": reports})
    return reports
