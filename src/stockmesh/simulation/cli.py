import argparse
import sys
from pathlib import Path

from stockmesh.simulation.evaluation import evaluate, report_csv
from stockmesh.simulation.studies import peak_memory, study_run, write_json
from stockmesh.simulation.world import Experiment, Scenario


def write_report(directory, report):
    report["process_peak_rss_bytes"] = peak_memory()
    write_json(directory / "report.json", report)
    (directory / "report.csv").write_text(report_csv(report), encoding="utf-8", newline="")


def main():
    parser = argparse.ArgumentParser(description="StockMesh synthetic digital twin")
    kinds = parser.add_subparsers(dest="command", required=True)
    run = kinds.add_parser("run", help="Run a single isolated comparison")
    run.add_argument("output", type=Path)
    run.add_argument("--config", type=Path)
    run.add_argument("--days", type=int, default=7)
    run.add_argument("--seed", type=int, default=42)
    run.add_argument("--replications", type=int, default=3)
    run.add_argument("--ablations", action="store_true")
    study = kinds.add_parser("study", help="Explicitly run a scenario, sensitivity or stress sweep")
    study.add_argument("study", choices=("scenarios", "sensitivity", "stress"))
    study.add_argument("output", type=Path)
    study.add_argument("--days", type=int, default=2)
    study.add_argument("--seed", type=int, default=42)
    study.add_argument("--replications", type=int, default=2)
    study.add_argument("--search-seconds", type=float, default=.15)
    worker = kinds.add_parser("_worker", help=argparse.SUPPRESS)
    worker.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "_worker":
        from stockmesh.simulation.jobs import run_worker
        run_worker(args.output, write_report)
        return
    if args.output.exists():
        parser.error("Choose a new output directory")
    if args.command == "study":
        study_run(args.study, args.output.resolve(), args.days, args.seed, args.replications, args.search_seconds,
                  notify=lambda label: print(label, file=sys.stderr, flush=True))
    else:
        experiment = Experiment.model_validate_json(args.config.read_text(encoding="utf-8")) if args.config else Experiment(
            scenario=Scenario(days=args.days), seed=args.seed, replications=args.replications, ablations=args.ablations,
        )
        args.output.mkdir(parents=True)
        report = evaluate(experiment, args.output / "replay")
        write_report(args.output, report)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
