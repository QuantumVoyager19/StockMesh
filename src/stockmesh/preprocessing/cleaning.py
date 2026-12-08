import pandas as pd


def clean_nonnegative_quantity(
    frame: pd.DataFrame, column: str
) -> pd.DataFrame:
    """Return a copy with a required, nonnegative quantity column as numbers."""
    if column not in frame.columns:
        raise ValueError(f"Required quantity column is missing: {column}")

    cleaned = frame.copy()
    values = pd.to_numeric(cleaned[column], errors="coerce")
    invalid_rows = values.isna() | values.isin([float("inf"), float("-inf")])
    if invalid_rows.any():
        rows = ", ".join(str(index) for index in cleaned.index[invalid_rows])
        raise ValueError(
            f"{column} contains missing, non-numeric, or non-finite "
            f"value(s) at row(s): {rows}"
        )

    negative_rows = values < 0
    if negative_rows.any():
        rows = ", ".join(str(index) for index in cleaned.index[negative_rows])
        raise ValueError(f"{column} contains negative value(s) at row(s): {rows}")

    cleaned[column] = values
    return cleaned
