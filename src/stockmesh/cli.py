import argparse
import json

import uvicorn

from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed import seed_demo_data
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.forecasting.data import load_training_data
from stockmesh.forecasting.evaluation import train_and_evaluate
from stockmesh.services.analysis import analyze_shop_inventory
from stockmesh.services.scheduler import run_scheduled_alert_refresh


def _print_json(value):
    print(json.dumps(value, indent=2, default=str, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="stockmesh",
        description="Local development commands for the StockMesh data subsystem.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="Apply database migrations")
    commands.add_parser("seed", help="Load the labelled synthetic demo dataset")
    fresh_demo = commands.add_parser(
        "seed-fresh-demo",
        help="Add the separate recent synthetic dataset without replacing existing data",
    )
    fresh_demo.add_argument(
        "--dataset-dir", default="data/fresh_demo", help="Generated dataset directory"
    )
    analyze = commands.add_parser("analyze", help="Analyze one shop's inventory")
    analyze.add_argument("shop_id", type=int)
    train = commands.add_parser("train", help="Evaluate and persist forecast models")
    train.add_argument(
        "--output-dir", default="artifacts/models", help="Model artifact directory"
    )
    commands.add_parser("alerts", help="Refresh alerts using the database lease")
    serve = commands.add_parser("serve", help="Run the local FastAPI application")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--reload", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "serve":
        uvicorn.run(
            "stockmesh.api.app:app",
            host=args.host,
            port=args.port,
            reload=args.reload,
        )
        return 0

    database = Database()
    if args.command == "migrate":
        _print_json({"applied_migrations": migrate(database)})
    elif args.command == "seed":
        _print_json(seed_demo_data(database))
    elif args.command == "seed-fresh-demo":
        _print_json(seed_fresh_demo_data(database, args.dataset_dir))
    elif args.command == "analyze":
        _print_json(analyze_shop_inventory(database, args.shop_id))
    elif args.command == "train":
        data = load_training_data(database)
        if data["sales"].empty:
            parser.error("No historical sales are available; seed or import data first")
        report = train_and_evaluate(
            data["sales"],
            data["unmet_demand"],
            shops=data["shops"],
            products=data["products"],
            output_dir=args.output_dir,
        )
        _print_json(
            {
                "selected_method": report["selected_method"],
                "selection_horizon_days": report["selection_horizon_days"],
                "validation_cutoff_date": report["validation_cutoff_date"],
                "test_cutoff_date": report["cutoff_date"],
                "validation_metrics": report["validation_metrics"],
                "metrics": report["metrics"],
                "training_data_is_synthetic": report["training_data_is_synthetic"],
                "training_data": report["training_data"],
                "accuracy_warning": report["accuracy_warning"],
            }
        )
    elif args.command == "alerts":
        _print_json(run_scheduled_alert_refresh(database))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
