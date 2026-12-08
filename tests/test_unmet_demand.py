import pandas as pd
import pytest

from stockmesh.analytics.unmet_demand import analyze_unmet_demand
from stockmesh.services.analysis import analyze_shop_unmet_demand
from stockmesh.services.unmet_demand import record_unmet_demand

from test_inventory_service import make_database


def test_unresolved_product_events_are_grouped_by_name_without_merging():
    events = pd.DataFrame(
        {
            "shop_id": [1, 1, 1],
            "shop_product_id": [None, None, None],
            "unresolved_product_name": ["green tea", "coffee", "green tea"],
            "unmet_quantity": [2, 1, 3],
        }
    )

    summary = analyze_unmet_demand(events)

    assert len(summary) == 2
    amounts = dict(
        zip(summary["unresolved_product_name"], summary["unmet_quantity"])
    )
    assert amounts == {"coffee": 1, "green tea": 5}


def test_unmet_demand_rejects_nonfinite_quantities():
    events = pd.DataFrame(
        {"shop_id": [1], "shop_product_id": [11], "unmet_quantity": [float("inf")]}
    )

    with pytest.raises(ValueError, match="positive"):
        analyze_unmet_demand(events)


def test_unresolved_unmet_demand_uses_json_safe_nulls(tmp_path):
    database = make_database(tmp_path)
    record_unmet_demand(
        database,
        shop_id=1,
        requested_quantity=2,
        fulfilled_quantity=0,
        occurred_at="2026-12-08T09:00:00+00:00",
        reason="stockout",
        unresolved_product_name="Unknown item",
    )

    report = analyze_shop_unmet_demand(database, 1)

    assert report["products"][0]["shop_product_id"] is None
    assert report["products"][0]["estimated_revenue_opportunity"] is None
    assert report["products"][0]["revenue_opportunity_is_estimate"] is False
    assert report["neighborhood"][0]["canonical_product_id"] is None
