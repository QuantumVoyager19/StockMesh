import csv
import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

import pandas as pd

from stockmesh.preprocessing.units import normalize_unit


@dataclass(frozen=True)
class ValidationIssue:
    row_number: int
    column: str
    message: str


@dataclass
class CsvValidationResult:
    valid_rows: pd.DataFrame
    rejected_rows: pd.DataFrame
    issues: list[ValidationIssue]


def load_csv(path: str | Path, required_columns: Iterable[str]) -> pd.DataFrame:
    """Read a CSV and reject missing, duplicate, or absent required headers."""
    path = Path(path)
    return load_csv_bytes(path.read_bytes(), required_columns, source=str(path))


def load_csv_bytes(
    content: bytes,
    required_columns: Iterable[str],
    *,
    source: str = "uploaded CSV",
) -> pd.DataFrame:
    headers = next(csv.reader(io.StringIO(content.decode("utf-8-sig"))), [])
    trimmed_headers = [header.strip() for header in headers]
    duplicate_headers = sorted(
        header for header in set(trimmed_headers) if trimmed_headers.count(header) > 1
    )
    if duplicate_headers:
        raise ValueError(
            f"{source} contains duplicate column(s): {', '.join(duplicate_headers)}"
        )

    frame = pd.read_csv(io.BytesIO(content), encoding="utf-8-sig")
    frame.columns = [str(column).strip() for column in frame.columns]
    missing_columns = sorted(set(required_columns) - set(frame.columns))
    if missing_columns:
        missing = ", ".join(missing_columns)
        raise ValueError(f"{source} is missing required column(s): {missing}")
    return frame


def validate_dataframe(
    frame: pd.DataFrame,
    required_columns: Sequence[str],
    quantity_columns: Sequence[str] = (),
    optional_quantity_columns: Sequence[str] = (),
    date_columns: Sequence[str] = (),
    timestamp_columns: Sequence[str] = (),
    unit_columns: Sequence[str] = (),
    unique_by: Sequence[str] = (),
) -> CsvValidationResult:
    """Normalize supported fields and return invalid rows rather than dropping them."""
    missing_columns = sorted(set(required_columns) - set(frame.columns))
    if missing_columns:
        raise ValueError("Missing required column(s): " + ", ".join(missing_columns))

    normalized = frame.copy()
    errors: list[list[str]] = [[] for _ in range(len(frame))]

    def add_errors(mask, column: str, message: str):
        for position, invalid in enumerate(mask.tolist()):
            if invalid:
                errors[position].append(f"{column}: {message}")

    for column in required_columns:
        blank = normalized[column].isna() | normalized[column].astype(str).str.strip().eq("")
        add_errors(blank, column, "value is required")

    for column in quantity_columns:
        if column not in normalized:
            raise ValueError(f"Quantity column is missing: {column}")
        values = pd.to_numeric(normalized[column], errors="coerce")
        invalid = values.isna() | values.isin([math.inf, -math.inf]) | (values < 0)
        add_errors(invalid, column, "quantity must be finite and nonnegative")
        normalized[column] = values

    for column in optional_quantity_columns:
        if column not in normalized:
            raise ValueError(f"Optional quantity column is missing: {column}")
        raw_values = normalized[column]
        blank = raw_values.isna() | raw_values.astype(str).str.strip().eq("")
        values = pd.to_numeric(raw_values, errors="coerce")
        invalid = ~blank & (
            values.isna() | values.isin([math.inf, -math.inf]) | (values < 0)
        )
        add_errors(invalid, column, "value must be finite and nonnegative when provided")
        normalized[column] = values

    for column in date_columns:
        if column not in normalized:
            raise ValueError(f"Date column is missing: {column}")
        parsed = pd.to_datetime(normalized[column], errors="coerce", format="mixed", utc=True)
        add_errors(parsed.isna(), column, "date is invalid")
        normalized[column] = parsed.dt.strftime("%Y-%m-%d")

    for column in timestamp_columns:
        if column not in normalized:
            raise ValueError(f"Timestamp column is missing: {column}")
        parsed = pd.to_datetime(normalized[column], errors="coerce", format="mixed", utc=True)
        add_errors(parsed.isna(), column, "timestamp is invalid")
        normalized[column] = parsed.dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    for column in unit_columns:
        if column not in normalized:
            raise ValueError(f"Unit column is missing: {column}")
        values = []
        invalid = []
        for value in normalized[column]:
            try:
                values.append(normalize_unit(value))
                invalid.append(False)
            except ValueError:
                values.append(value)
                invalid.append(True)
        add_errors(pd.Series(invalid, index=normalized.index), column, "unit is unrecognized")
        normalized[column] = values

    for column in unique_by:
        if column not in normalized:
            raise ValueError(f"Duplicate-check column is missing: {column}")
    if unique_by:
        add_errors(
            normalized.duplicated(subset=list(unique_by), keep="first"),
            ", ".join(unique_by),
            "duplicate row",
        )

    rejected_mask = pd.Series([bool(row_errors) for row_errors in errors], index=frame.index)
    rejected = frame.loc[rejected_mask].copy()
    rejected["validation_errors"] = [
        "; ".join(error_list)
        for error_list, is_rejected in zip(errors, rejected_mask.tolist())
        if is_rejected
    ]
    valid = normalized.loc[~rejected_mask].copy()
    issues = [
        ValidationIssue(position + 2, column, message)
        for position, error_list in enumerate(errors)
        for error in error_list
        for column, message in [error.split(": ", 1)]
    ]
    return CsvValidationResult(valid, rejected, issues)


def load_validated_csv(
    path: str | Path,
    required_columns: Sequence[str],
    **validation_options,
) -> CsvValidationResult:
    frame = load_csv(path, required_columns)
    return validate_dataframe(frame, required_columns, **validation_options)


def validate_csv_bytes(
    content: bytes,
    required_columns: Sequence[str],
    **validation_options,
) -> CsvValidationResult:
    frame = load_csv_bytes(content, required_columns)
    return validate_dataframe(frame, required_columns, **validation_options)
