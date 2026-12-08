import numpy as np
import pandas as pd


def analyze_unmet_demand(
    events: pd.DataFrame,
    *,
    minimum_occurrences: int = 3,
    selling_prices: dict[int, float] | None = None,
) -> pd.DataFrame:
    """Summarize explicitly recorded events; never infer unrecorded lost sales."""
    if minimum_occurrences < 1:
        raise ValueError("minimum_occurrences must be positive")
    required = {"shop_id", "shop_product_id", "unmet_quantity"}
    missing = required - set(events.columns)
    if missing:
        raise ValueError("Missing unmet-demand column(s): " + ", ".join(sorted(missing)))
    if events.empty:
        return pd.DataFrame(
            columns=[
                "shop_id", "shop_product_id", "event_count",
                "unmet_quantity", "recurring_demand",
                "estimated_revenue_opportunity",
            ]
        )
    normalized = events.copy()
    normalized["unmet_quantity"] = pd.to_numeric(
        normalized["unmet_quantity"], errors="coerce"
    )
    if (
        normalized["unmet_quantity"].isna().any()
        or not np.isfinite(normalized["unmet_quantity"].to_numpy(dtype=float)).all()
        or (normalized["unmet_quantity"] <= 0).any()
    ):
        raise ValueError("Recorded unmet quantities must be positive and non-missing")

    group_columns = ["shop_id", "shop_product_id"]
    if "unresolved_product_name" in normalized:
        group_columns.append("unresolved_product_name")
    summary = (
        normalized.groupby(group_columns, as_index=False, dropna=False)
        .agg(
            event_count=("unmet_quantity", "size"),
            unmet_quantity=("unmet_quantity", "sum"),
        )
    )
    summary["recurring_demand"] = summary["event_count"] >= minimum_occurrences
    prices = selling_prices or {}
    summary["estimated_revenue_opportunity"] = summary.apply(
        lambda row: (
            float(row["unmet_quantity"]) * float(prices[row["shop_product_id"]])
            if pd.notna(row["shop_product_id"])
            and row["shop_product_id"] in prices
            else None
        ),
        axis=1,
    )
    return summary
