from datetime import date, timedelta

from stockmesh.services.analysis import (
    analyze_shop_inventory,
    _forecast_freshness,
    _incoming_purchase_quantities,
    refresh_alerts,
)
from stockmesh.services.scheduler import run_scheduled_alert_refresh

from test_inventory_service import make_database


def test_refreshing_alerts_deactivates_old_shop_alerts(tmp_path):
    database = make_database(tmp_path)
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO inventory_alerts "
            "(shop_product_id, alert_type, as_of_date, message, active) "
            "VALUES (11, 'surplus', '2020-01-01', 'old alert', 1)",
        )

    created = refresh_alerts(database, 1)

    assert created == 1
    with database.connection() as connection:
        row = database.execute(
            connection,
            "SELECT active FROM inventory_alerts "
            "WHERE shop_product_id = 11 AND as_of_date = '2020-01-01'",
        ).fetchone()
    assert row["active"] == 0
    with database.connection() as connection:
        current_alerts = database.execute(
            connection,
            "SELECT COUNT(*) AS count FROM inventory_alerts "
            "WHERE shop_product_id = 11 AND active = 1",
        ).fetchone()
    assert current_alerts["count"] == 1
    with database.connection() as connection:
        current_alert = database.execute(
            connection,
            "SELECT alert_type FROM inventory_alerts "
            "WHERE shop_product_id = 11 AND active = 1",
        ).fetchone()
        forecast = database.execute(
            connection,
            "SELECT data_freshness, horizon_days FROM forecasts "
            "WHERE shop_product_id = 11",
        ).fetchone()
    assert current_alert["alert_type"] == "stale_forecast"
    assert forecast["data_freshness"] == "no_history"
    assert forecast["horizon_days"] == 7


def test_fresh_demand_data_keeps_transfer_and_forecast_alerts_enabled(monkeypatch, tmp_path):
    database = make_database(tmp_path)
    monkeypatch.setattr(
        "stockmesh.services.analysis._load_model",
        lambda: (None, "moving_average"),
    )
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO historical_sales "
            "(shop_product_id, sale_date, quantity_sold, is_synthetic) "
            "VALUES (11, ?, 0, 0)",
            (date.today().isoformat(),),
        )

    created = refresh_alerts(database, 1)
    with database.connection() as connection:
        alerts = database.execute(
            connection,
            "SELECT alert_type FROM inventory_alerts "
            "WHERE shop_product_id = 11 AND active = 1",
        ).fetchall()
    report = analyze_shop_inventory(database, 1)

    assert created == 1
    assert [row["alert_type"] for row in alerts] == ["surplus"]
    assert report["products"][0]["forecast_freshness"] == "fresh"
    assert report["products"][0]["transferable_surplus"] == 8


def test_demand_freshness_uses_two_calendar_days_and_detects_missing_or_future_data():
    today = date(2026, 12, 8)

    assert _forecast_freshness(today - timedelta(days=2), today) == (2, "fresh")
    assert _forecast_freshness(today - timedelta(days=3), today) == (3, "stale")
    assert _forecast_freshness(None, today) == (None, "no_history")
    assert _forecast_freshness(today + timedelta(days=1), today) == (-1, "future_dated")


def test_only_future_orders_inside_fresh_protection_period_count_as_incoming():
    today = date(2026, 12, 8)
    rows = [
        {"quantity_ordered": 5, "quantity_received": 1, "expected_at": "2026-12-08T12:00:00+00:00"},
        {"quantity_ordered": 7, "quantity_received": 2, "expected_at": "2026-12-09T12:00:00+00:00"},
        {"quantity_ordered": 11, "quantity_received": 0, "expected_at": "2026-12-14T12:00:00+00:00"},
        {"quantity_ordered": 13, "quantity_received": 0, "expected_at": "2026-12-15T12:00:00+00:00"},
    ]

    incoming, overdue = _incoming_purchase_quantities(
        rows,
        last_day=today - timedelta(days=1),
        expected_by=today + timedelta(days=6),
        today=today,
        forecast_freshness="fresh",
    )
    assert incoming == 16
    assert overdue == 4


def test_stale_forecast_does_not_count_historical_due_orders_as_incoming():
    rows = [
        {"quantity_ordered": 47, "quantity_received": 0, "expected_at": "2026-07-03T00:00:00+00:00"},
        {"quantity_ordered": 9, "quantity_received": 2, "expected_at": "2026-12-10T00:00:00+00:00"},
    ]

    incoming, overdue = _incoming_purchase_quantities(
        rows,
        last_day=date(2026, 6, 29),
        expected_by=date(2026, 7, 6),
        today=date(2026, 12, 8),
        forecast_freshness="stale",
    )

    assert incoming == 0
    assert overdue == 47


def test_data_provenance_includes_synthetic_unmet_demand(monkeypatch, tmp_path):
    database = make_database(tmp_path)
    today = date.today()
    monkeypatch.setattr(
        "stockmesh.services.analysis._load_model",
        lambda: (None, "moving_average"),
    )
    with database.transaction() as connection:
        database.execute(
            connection,
            "INSERT INTO historical_sales "
            "(shop_product_id, sale_date, quantity_sold, is_synthetic) "
            "VALUES (11, ?, 1, 0)",
            (today.isoformat(),),
        )
        database.execute(
            connection,
            "INSERT INTO unmet_demand "
            "(shop_id, shop_product_id, requested_quantity, fulfilled_quantity, "
            "unmet_quantity, occurred_at, reason, is_synthetic) "
            "VALUES (1, 11, 2, 1, 1, ?, 'stockout', 1)",
            (f"{today.isoformat()}T12:00:00+00:00",),
        )

    product = analyze_shop_inventory(database, 1)["products"][0]

    assert product["data_provenance"] == "mixed_synthetic_merchant"
    assert product["data_quality_flag"] == "low_history"


def test_scheduled_refresh_is_repeatable_without_duplicate_alerts(tmp_path):
    database = make_database(tmp_path)

    first = run_scheduled_alert_refresh(database)
    second = run_scheduled_alert_refresh(database)

    assert first["acquired"] is True
    assert first["shops_processed"] == 1
    assert first["alerts_created"] == 1
    assert second["acquired"] is True
    assert second["alerts_created"] == 0
    with database.connection() as connection:
        count = database.execute(
            connection,
            "SELECT COUNT(*) AS count FROM inventory_alerts "
            "WHERE shop_product_id = 11 AND active = TRUE",
        ).fetchone()["count"]
        forecast_count = database.execute(
            connection,
            "SELECT COUNT(*) AS count FROM forecasts WHERE shop_product_id = 11",
        ).fetchone()["count"]
    assert count == 1
    assert forecast_count == 1
