import pandas as pd
import pytest

from stockmesh.preprocessing.cleaning import clean_nonnegative_quantity
from stockmesh.preprocessing.product_standardization import (
    normalize_product_name,
    standardize_product_name,
)


def test_clean_quantity_converts_values_without_mutating_input():
    original = pd.DataFrame({"quantity_sold": ["2", "0", "3.5"]})

    cleaned = clean_nonnegative_quantity(original, "quantity_sold")

    assert cleaned["quantity_sold"].tolist() == [2.0, 0.0, 3.5]
    assert original["quantity_sold"].tolist() == ["2", "0", "3.5"]


@pytest.mark.parametrize("value", ["not-a-number", None])
def test_clean_quantity_rejects_missing_or_non_numeric_values(value):
    frame = pd.DataFrame({"quantity_sold": [1, value]})

    with pytest.raises(ValueError, match="row"):
        clean_nonnegative_quantity(frame, "quantity_sold")


def test_clean_quantity_rejects_infinite_values():
    frame = pd.DataFrame({"quantity_sold": [1, float("inf")]})

    with pytest.raises(ValueError, match="non-finite"):
        clean_nonnegative_quantity(frame, "quantity_sold")


def test_clean_quantity_rejects_negative_values():
    frame = pd.DataFrame({"quantity_sold": [2, -1]})

    with pytest.raises(ValueError, match="negative"):
        clean_nonnegative_quantity(frame, "quantity_sold")


def test_standardize_product_name_uses_normalized_alias_and_fallback():
    aliases = {"Amul Milk 500 ml": "Amul Toned Milk 500 ml"}

    assert (
        standardize_product_name("AMUL toned-milk, 500ml", aliases)
        == "amul toned milk 500ml"
    )
    assert (
        standardize_product_name("AMUL Milk 500 ml", aliases)
        == "Amul Toned Milk 500 ml"
    )
    assert normalize_product_name("  Rice - 1 KG ") == "rice 1 kg"
    assert normalize_product_name("दूध 1L") == "दूध 1l"
