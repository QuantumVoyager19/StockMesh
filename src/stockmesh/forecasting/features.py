import pandas as pd


FEATURE_COLUMNS = [
    "lag_1",
    "lag_7",
    "lag_14",
    "rolling_mean_7",
    "rolling_mean_14",
    "rolling_std_14",
    "unmet_rolling_mean_7",
    "stockout_rate_14",
    "day_of_week",
    "is_weekend",
    "month",
    "is_local_event",
    "shop_id",
    "canonical_product_id",
    "shop_size_factor",
    "category_code",
]


def build_feature_frame(
    sales: pd.DataFrame,
    unmet_demand: pd.DataFrame | None = None,
    shops: pd.DataFrame | None = None,
    products: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Build next-day features using only observations strictly before each date."""
    required = {"shop_id", "shop_product_id", "sale_date", "quantity_sold"}
    missing = required - set(sales.columns)
    if missing:
        raise ValueError("Missing sales column(s): " + ", ".join(sorted(missing)))

    daily = sales.copy()
    daily["sale_date"] = pd.to_datetime(
        daily["sale_date"], errors="coerce"
    ).dt.normalize()
    daily["quantity_sold"] = pd.to_numeric(daily["quantity_sold"], errors="coerce")
    if daily["sale_date"].isna().any():
        raise ValueError("Sales data contains invalid dates")
    if (
        daily["quantity_sold"].isna().any()
        or (daily["quantity_sold"] < 0).any()
        or not daily["quantity_sold"].map(lambda value: abs(float(value)) != float("inf")).all()
    ):
        raise ValueError("Sales quantities must be finite and nonnegative")
    if daily.duplicated(["shop_product_id", "sale_date"]).any():
        raise ValueError("Sales data has duplicate shop-product dates")

    if "canonical_product_id" not in daily:
        daily["canonical_product_id"] = daily["shop_product_id"]
    if "is_local_event" not in daily:
        daily["is_local_event"] = False
    elif daily["is_local_event"].dtype == object:
        event_values = daily["is_local_event"].astype(str).str.casefold().map(
            {"true": 1, "false": 0, "1": 1, "0": 0}
        )
        if event_values.isna().any():
            raise ValueError("is_local_event must contain true/false values")
        daily["is_local_event"] = event_values.astype(bool)
    daily["recorded_unmet"] = 0.0
    daily["shop_size_factor"] = 1.0
    daily["category_code"] = 0

    if shops is not None and {"shop_id", "size_tier"}.issubset(shops.columns):
        size_factors = {"small": 0.7, "medium": 1.0, "large": 1.3}
        shop_factors = shops.set_index("shop_id")["size_tier"].map(size_factors)
        daily["shop_size_factor"] = (
            daily["shop_id"].map(shop_factors).fillna(1.0).astype(float)
        )

    if products is not None and {"shop_product_id", "category"}.issubset(products.columns):
        categories = sorted(products["category"].dropna().astype(str).unique())
        category_ids = {name: index + 1 for index, name in enumerate(categories)}
        product_categories = products.set_index("shop_product_id")["category"].map(
            category_ids
        )
        daily["category_code"] = (
            daily["shop_product_id"].map(product_categories).fillna(0).astype(int)
        )

    if unmet_demand is not None and not unmet_demand.empty:
        required_unmet = {"shop_product_id", "occurred_at", "unmet_quantity"}
        missing_unmet = required_unmet - set(unmet_demand.columns)
        if missing_unmet:
            raise ValueError(
                "Missing unmet-demand column(s): " + ", ".join(sorted(missing_unmet))
            )
        events = unmet_demand.copy()
        events["sale_date"] = pd.to_datetime(
            events["occurred_at"].astype(str).str.slice(0, 10), errors="coerce"
        )
        events["unmet_quantity"] = pd.to_numeric(
            events["unmet_quantity"], errors="coerce"
        )
        if (
            events["sale_date"].isna().any()
            or events["unmet_quantity"].isna().any()
            or (events["unmet_quantity"] < 0).any()
            or not events["unmet_quantity"].map(
                lambda value: abs(float(value)) != float("inf")
            ).all()
        ):
            raise ValueError("Unmet-demand data contains invalid dates or quantities")
        daily_unmet = events.groupby(
            ["shop_product_id", "sale_date"], as_index=False
        )["unmet_quantity"].sum()
        daily = daily.merge(
            daily_unmet,
            on=["shop_product_id", "sale_date"],
            how="outer",
            validate="one_to_one",
        )
        daily["quantity_sold"] = daily["quantity_sold"].fillna(0)
        daily["is_local_event"] = daily["is_local_event"].fillna(False)
        daily["recorded_unmet"] = daily["unmet_quantity"].fillna(0)
        daily = daily.drop(columns=["unmet_quantity"])
        if products is not None and "shop_product_id" in products:
            product_lookup = products.drop_duplicates("shop_product_id").set_index(
                "shop_product_id"
            )
            for column in ("shop_id", "canonical_product_id"):
                if column in product_lookup and column in daily:
                    daily[column] = daily[column].fillna(
                        daily["shop_product_id"].map(product_lookup[column])
                    )
            if "category" in product_lookup:
                category_ids = {
                    name: index + 1
                    for index, name in enumerate(
                        sorted(product_lookup["category"].dropna().astype(str).unique())
                    )
                }
                product_codes = product_lookup["category"].map(category_ids)
                daily["category_code"] = daily["category_code"].fillna(
                    daily["shop_product_id"].map(product_codes)
                )
            if shops is not None and "size_tier" in shops:
                factors = {"small": 0.7, "medium": 1.0, "large": 1.3}
                shop_factors = shops.set_index("shop_id")["size_tier"].map(factors)
                daily["shop_size_factor"] = daily["shop_size_factor"].fillna(
                    daily["shop_id"].map(shop_factors)
                )

    daily["demand_target"] = daily["quantity_sold"] + daily["recorded_unmet"]
    daily = daily.sort_values(["shop_product_id", "sale_date"]).reset_index(drop=True)
    feature_rows = []

    for shop_product_id, group in daily.groupby("shop_product_id", sort=False):
        group = group.sort_values("sale_date").set_index("sale_date")
        calendar = pd.date_range(group.index.min(), group.index.max(), freq="D")
        group = group.reindex(calendar)
        group.index.name = "sale_date"
        group["shop_product_id"] = shop_product_id
        group["shop_id"] = group["shop_id"].ffill().bfill()
        group["canonical_product_id"] = group["canonical_product_id"].ffill().bfill()
        group["is_local_event"] = group["is_local_event"].fillna(False)
        group["recorded_unmet"] = group["recorded_unmet"].fillna(0)
        group["shop_size_factor"] = group["shop_size_factor"].ffill().bfill()
        group["category_code"] = group["category_code"].ffill().bfill()
        prior_demand = group["demand_target"].shift(1)
        prior_unmet = group["recorded_unmet"].shift(1)
        group["lag_1"] = prior_demand
        group["rolling_mean_7"] = prior_demand.rolling(7, min_periods=1).mean()
        group["rolling_mean_14"] = prior_demand.rolling(14, min_periods=1).mean()
        group["lag_7"] = group["demand_target"].shift(7).fillna(group["rolling_mean_7"])
        group["lag_14"] = group["demand_target"].shift(14).fillna(group["rolling_mean_14"])
        group["rolling_std_14"] = prior_demand.rolling(14, min_periods=2).std().fillna(0)
        group["unmet_rolling_mean_7"] = prior_unmet.rolling(7, min_periods=1).mean()
        prior_stockout = (prior_unmet.fillna(0) > 0).astype(float)
        group["stockout_rate_14"] = prior_stockout.rolling(14, min_periods=1).mean()
        group["sale_date"] = group.index
        group["day_of_week"] = group.index.day_of_week
        group["is_weekend"] = (group["day_of_week"] >= 5).astype(int)
        group["month"] = group["sale_date"].dt.month
        group["is_local_event"] = group["is_local_event"].astype(bool).astype(int)
        group["canonical_product_id"] = group["canonical_product_id"].astype(int)
        group["shop_id"] = group["shop_id"].astype(int)
        group["shop_product_id"] = shop_product_id
        feature_rows.append(group)

    if not feature_rows:
        return pd.DataFrame(columns=[
            "shop_product_id", "sale_date", "target", *FEATURE_COLUMNS,
        ])
    result = pd.concat(feature_rows, ignore_index=True)
    result = result.rename(columns={"demand_target": "target"})
    result = result.dropna(subset=["lag_1", "target"])
    return result[
        [
            "shop_product_id",
            "sale_date",
            "target",
            *FEATURE_COLUMNS,
        ]
    ]
