import argparse
from datetime import date
from pathlib import Path

from stockmesh.demo_data import generate_fresh_demo_dataset
from stockmesh.db.database import PROJECT_ROOT


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a separate, reproducible recent synthetic StockMesh dataset."
    )
    parser.add_argument(
        "--output-dir",
        default=str(PROJECT_ROOT / "data" / "fresh_demo"),
    )
    parser.add_argument("--as-of-date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--seed", type=int, default=20261208)
    args = parser.parse_args()
    result = generate_fresh_demo_dataset(
        Path(args.output_dir),
        as_of_date=args.as_of_date,
        seed=args.seed,
    )
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
