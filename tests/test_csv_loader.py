from pathlib import Path

import pytest

from stockmesh.ingestion.csv_loader import load_csv


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_load_csv_reads_sample_and_checks_columns():
    frame = load_csv(
        PROJECT_ROOT / "data" / "sample" / "shops.csv",
        required_columns=["shop_id", "name", "city"],
    )

    assert len(frame) == 10
    assert frame["name"].iloc[0] == "Pune Neighborhood Market 01"


def test_load_csv_reports_missing_required_columns(tmp_path):
    csv_path = tmp_path / "incomplete.csv"
    csv_path.write_text("shop_id,name\n1,Corner Mart\n", encoding="utf-8")

    with pytest.raises(ValueError, match="city"):
        load_csv(csv_path, required_columns=["shop_id", "city"])
