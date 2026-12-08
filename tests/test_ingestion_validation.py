import pandas as pd

from stockmesh.ingestion.csv_loader import validate_dataframe
from stockmesh.preprocessing.units import convert_quantity, normalize_unit


def test_validation_returns_rejected_rows_and_normalizes_valid_values():
    frame = pd.DataFrame(
        {
            "shop_id": [1, 1, 1],
            "sale_date": ["2026-01-01", "not-a-date", "2026-01-01"],
            "quantity_sold": ["2", "3", "-1"],
            "unit": ["pcs", "pack", "pieces"],
            "source_sku": ["A", "B", "A"],
        }
    )

    result = validate_dataframe(
        frame,
        required_columns=["shop_id", "sale_date", "quantity_sold", "unit"],
        quantity_columns=["quantity_sold"],
        date_columns=["sale_date"],
        unit_columns=["unit"],
        unique_by=["shop_id", "source_sku"],
    )

    assert len(result.valid_rows) == 1
    assert result.valid_rows.iloc[0]["quantity_sold"] == 2
    assert result.valid_rows.iloc[0]["unit"] == "piece"
    assert len(result.rejected_rows) == 2
    assert len(result.issues) == 3
    assert any("invalid" in item for item in result.rejected_rows["validation_errors"])


def test_unit_normalization_and_conversion_keep_incompatible_units_separate():
    assert normalize_unit("LTR") == "l"
    assert convert_quantity(2, "kg", "g") == 2000

    try:
        convert_quantity(1, "pack", "piece")
    except ValueError as error:
        assert "Cannot convert" in str(error)
    else:
        raise AssertionError("Unrelated package and count units must not be converted")
