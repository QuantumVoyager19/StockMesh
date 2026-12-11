import csv
import io
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from time import time

import pytest
from fastapi.testclient import TestClient

from stockmesh.analytics.business_demand import error_metrics, forecast_pairs
from stockmesh.analytics.business_exports import csv_cell
from stockmesh.analytics.business_finance import reconcile
from stockmesh.analytics.business_report import business_report
from stockmesh.analytics.business_schemas import Period, ReportFilters
from stockmesh.api.app import create_app
from stockmesh.api.execution_schemas import DeliveryRequest, ReturnRequest, SettlementRequest
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import PRODUCTS, generate_fresh_demo_dataset
from stockmesh.services.analysis import analyze_network_inventory, refresh_alerts

from test_execution import lifecycle
from test_fresh_demo import _catalog_database
from test_geo import ADMIN, refreshed
from test_optimization_integration import seeded_network


UTC = timezone.utc


def get_metric(report, section, key, *, product=None):
    return next(row for block in report.sections if block.name == section for row in block.metrics
                if row.key == key and (product is None or row.product_id == product))


def snapshot(db, tables):
    with db.connection() as connection:
        return {table: [dict(row) for row in db.execute(connection, "SELECT * FROM " + table).fetchall()]
                for table in tables}


def prepare_completed(db, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from demo_execution import proposal_request, run

    now = int(time())
    result = run(db, proposal_request(analyze_network_inventory(db), now), now)
    for shop in result["independent_shop_approvals"]:
        refresh_alerts(db, shop)
    return result


@pytest.fixture
def completed(refreshed, monkeypatch):
    return refreshed[0], prepare_completed(refreshed[0], monkeypatch)


def test_financial_arithmetic_and_zero_denominator():
    assert reconcile({"product": 4000, "freight": 200, "platform": 100, "payment": 4300,
                      "credit": 250, "refund": 200}) == (4050, 4100, 0, 50)
    assert reconcile({"product": 4000, "payment": 1000}) == (4000, 1000, 3000, 0)
    assert error_metrics([(Decimal(2), Decimal(0))]) == {
        "mae": Decimal(2), "rmse": Decimal(2), "wape": None, "bias": None,
    }
    assert csv_cell("  =SUM(A1:A3)") == "'  =SUM(A1:A3)"
    assert csv_cell(Decimal("-10.5")) == "-10.5"


def test_forecast_uses_only_pre_outcome_complete_windows():
    origin = date(2026, 5, 1)
    interval = Period(start=origin, end=origin + timedelta(days=4))
    valid = {"shop_product_id": 1, "forecast_id": 1, "as_of_date": origin,
             "generated_at": "2026-05-01T22:00:00+00:00", "data_freshness": "fresh", "predicted_demand": "5"}
    later = valid | {"forecast_id": 2, "generated_at": "2026-05-02T01:00:00+00:00", "predicted_demand": 999}
    sales = [{"shop_product_id": 1, "sale_date": origin + timedelta(days=offset), "quantity_sold": 2}
             for offset in (1, 2)]
    unmet = [{"shop_product_id": 1, "day": origin + timedelta(days=1), "unmet": 2}]
    args = (unmet, interval, 2, origin + timedelta(days=5))
    assert list(forecast_pairs([valid, later], sales, *args)) == [(1, origin + timedelta(days=1), Decimal(5), Decimal(6))]
    assert list(forecast_pairs([valid], sales[:1], *args))[0][-1] is None


def test_inventory_decimal_turnover_and_dead_stock(tmp_path):
    db = _catalog_database(tmp_path)
    today = datetime.now(UTC).date()
    with db.transaction() as connection:
        db.execute(connection, "INSERT INTO shops (name,city) VALUES ('=SYNTHETIC SAMPLE','Pune')")
        for product, unit, qty, cost in ((1001, "kg", "7.5", 10), (1004, "litre", "6.125", 20)):
            product_id = db.execute(connection,
                "INSERT INTO shop_products (shop_id, canonical_product_id, raw_name, unit, lead_time_days, reorder_point, "
                "selling_price, procurement_cost) VALUES (1, ?, 'Synthetic product', ?, 1, 0, 30, ?) RETURNING shop_product_id",
                (product, unit, cost)).fetchone()["shop_product_id"]
            db.execute(connection, "INSERT INTO inventory (shop_product_id,current_stock,reserved_stock) VALUES (?, ?, 0)",
                       (product_id, Decimal(qty)))
            if product == 1001:
                for movement, delta, days in (("initial_stock", 10, 100), ("sale", -2, 1), ("waste", Decimal("-.5"), 0)):
                    db.execute(connection, "INSERT INTO inventory_movements (shop_product_id,movement_type,quantity_delta,occurred_at) "
                               "VALUES (?,?,?,?)", (product_id, movement, delta, (today - timedelta(days=days)).isoformat() + " 06:00:00"))
            db.executemany(connection, "INSERT INTO historical_sales (shop_product_id,sale_date,quantity_sold,is_synthetic) "
                           "VALUES (?,?,?,TRUE)", [(product_id, (today - timedelta(days=age)).isoformat(),
                               1 if age == (92 if product == 1001 else 35) else 0) for age in range(100)])
    report = business_report(db, ReportFilters(start=today - timedelta(days=10), end=today), section="inventory")
    assert get_metric(report, "inventory", "valuation").value == 19750
    assert get_metric(report, "inventory", "blocked_capital").value == 19750
    assert get_metric(report, "inventory", "inventory_turnover").value == Decimal(2) / Decimal("8.75")
    assert get_metric(report, "inventory", "wastage_rate").value == Decimal(".05")
    assert get_metric(report, "inventory", "waste", product=1001).value == Decimal(".5")
    assert {(m.product_id, m.unit, m.value) for m in report.sections[0].metrics if m.key == "on_hand"} == {
        (1001, "kg", Decimal("7.5")), (1004, "l", Decimal("6.125")),
    }
    assert {r.values["stock_class"] for r in report.sections[0].records} == {"slow", "dead"}


def test_completed_fixture_reconciles_all_phases_and_stays_read_only(completed, monkeypatch):
    db, result = completed
    selected = ("inventory", "inventory_movements", "execution_events", "execution_finance", "forecasts", "geo_analytics")
    before = snapshot(db, selected)
    monkeypatch.setattr("stockmesh.services.analysis.analyze_network_inventory", lambda *a, **kw: pytest.fail("Read triggered forecasting"))
    with TestClient(create_app(db)) as client:
        response = client.get("/admin/analytics", headers=ADMIN)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "private, no-store"
        value = response.json()
        assert "includes_synthetic_data" in value["data_provenance"]
        assert client.get("/admin/geo/transactions?status=completed", headers=ADMIN).status_code == 200
    report = business_report(db, ReportFilters())
    assert get_metric(report, "finance", "obligations").value == result["obligations_paise"] == 129598
    assert get_metric(report, "finance", "settled").value == result["simulated_paid_paise"]
    assert get_metric(report, "finance", "outstanding").value == 0
    assert get_metric(report, "finance", "b2b_value").value == 113100
    assert get_metric(report, "finance", "capital_recovered").value == 113100
    assert get_metric(report, "finance", "realized_buyer_margin").value is None
    assert get_metric(report, "transactions", "redistributed").value == 39
    assert get_metric(report, "procurement", "fulfilled").value == 6
    assert get_metric(report, "logistics", "consolidated_trips").value == 1
    assert get_metric(report, "logistics", "logistics_savings").value == 251
    assert get_metric(report, "inventory", "on_hand", product=1001).value == 120
    assert snapshot(db, selected) == before


def test_auth_scoped_settlement_csv_filters_and_baseline(completed):
    db, result = completed
    donor, receiver = result["independent_shop_approvals"]
    with TestClient(create_app(db)) as client:
        key = client.post(f"/admin/shops/{donor}/api-keys", headers=ADMIN).json()["api_key"]
        owner = {"Authorization": "Bearer " + key}
        assert client.get("/admin/analytics", headers=owner).status_code == 401
        assert client.get(f"/shops/{receiver}/analytics", headers=owner).status_code == 401
        assert client.get(f"/shops/{donor}/analytics?shop_id={receiver}", headers=owner).status_code == 403
        assert client.get("/admin/analytics/reports/settlements.csv").status_code == 401
        own = client.get(f"/shops/{donor}/analytics/finance", headers=owner).json()
        assert all("obligations_paise" not in line["values"] for line in own["sections"][0]["records"])
        assert next(line for line in own["sections"][0]["metrics"] if line["key"] == "outstanding")["value"] is None
        assert next(line for line in own["sections"][0]["metrics"] if line["key"] == "capital_recovered")["value"] == "113100"
        assert client.get("/admin/analytics?start=2020-01-01&end=2020-10-01", headers=ADMIN).status_code == 422
        procurement = client.get("/admin/analytics/procurement?supplier=absent", headers=ADMIN).json()
        savings = next(line for line in procurement["sections"][0]["metrics"] if line["key"] == "procurement_savings")
        assert savings["value"] is None
        path = "/admin/analytics/reports/settlements.csv?product_id=1001"
        exported = client.get(path, headers=ADMIN)
        assert exported.status_code == 200
        assert exported.headers["cache-control"] == "private, no-store"
        rows = list(csv.DictReader(io.StringIO(exported.text)))
        assert next(row for row in rows if row["row_type"] == "metric" and row["key"] == "obligations")["value"] == "129598"
        assert all(row["source"] and row["from"] for row in rows)


def test_approval_duration_excludes_inconsistent_legacy_timestamps(completed):
    db, _ = completed
    with db.transaction() as connection:
        db.execute(connection, "UPDATE execution_approvals SET decided_epoch = "
                   "(SELECT t.created_epoch - 1 FROM execution_transactions t "
                   "WHERE t.transaction_id = execution_approvals.transaction_id)")
    report = business_report(db, ReportFilters(), section="transactions")
    assert get_metric(report, "transactions", "approved").value == 1
    timing = get_metric(report, "transactions", "approval_time")
    assert timing.value is None and timing.coverage.observed == 0


def test_partial_damage_returns_and_refund_are_posted_once(lifecycle):
    life, _ = lifecycle
    line = life.lines["transfer"]
    life.dispatch()
    when = line.delivery_epoch
    buyer = f"shop:{line.destination_shop_id}"
    seller = f"shop:{line.source_shop_id}"
    delivered = DeliveryRequest(line_id=line.line_id, token=life.token(line), canonical_product_id=line.canonical_product_id,
                                received=3, accepted=2, damaged=1, missing=1)
    life.command("deliver", delivered, buyer, key="bi-partial", now=when)
    life.command("deliver", delivered, buyer, key="bi-partial", now=when)
    returned = ReturnRequest(line_id=line.line_id, token=life.token(line, "return"), canonical_product_id=line.canonical_product_id,
                             quantity=1, resalable=True)
    life.command("return", returned, seller, now=when)
    due = life.lines["transfer"].outstanding_paise
    life.command("settle", SettlementRequest(line_id=line.line_id, operation="payment", amount_paise=due, reference="demo"),
                 key="bi-pay", now=when)
    for operation in ("credit", "refund"):
        life.command("settle", SettlementRequest(line_id=line.line_id, operation=operation, amount_paise=100, reference="demo"),
                     key="bi-" + operation, now=when)
    report = business_report(life.db, ReportFilters())
    assert get_metric(report, "transactions", "redistributed").value == 2
    assert get_metric(report, "transactions", "returned_quantity").value == 1
    assert get_metric(report, "logistics", "damaged").value == 1
    assert get_metric(report, "logistics", "missing").value == 1
    assert get_metric(report, "finance", "b2b_value").value == 5800
    assert get_metric(report, "finance", "settled").value == due - 100
    assert get_metric(report, "finance", "refund").value == 100


def test_scoped_environment_counterfactual_and_comparison(completed):
    db, _ = completed
    source = business_report(db, ReportFilters(), section="transactions")
    transaction = source.sections[0].records[0].values["transaction_id"]
    filters = ReportFilters(transaction_id=transaction, independent_distance_m=8000,
                            distance_baseline_source="Synthetic equal-service baseline",
                            co2e_grams_per_km=Decimal(200), factor_source="Synthetic test factor", compare_previous=True)
    report = business_report(db, filters)
    route = get_metric(report, "logistics", "estimated_distance")
    reduction = get_metric(report, "sustainability", "distance_reduction")
    co2 = get_metric(report, "sustainability", "co2e_reduction")
    assert reduction.value == 8000 - route.value
    assert co2.value == reduction.value / 5
    assert get_metric(report, "finance", "settled").comparison.previous_value is None
    with pytest.raises(ValueError, match="Network authorization"):
        business_report(db, filters, shop_scope=1)


def test_cancelled_proposal_releases_reservations_without_revenue(lifecycle):
    life, _ = lifecycle
    baseline = get_metric(business_report(life.db, ReportFilters()), "inventory", "reserved", product=1001).value
    assert baseline == 6
    life.approve()
    life.command("reserve")
    reserved = business_report(life.db, ReportFilters())
    assert get_metric(reserved, "inventory", "reserved", product=1001).value == baseline + 39
    assert get_metric(reserved, "inventory", "execution_reserved", product=1001).value == 39
    life.command("cancel")
    report = business_report(life.db, ReportFilters(status="cancelled"))
    assert get_metric(report, "inventory", "reserved", product=1001).value == baseline
    assert get_metric(report, "transactions", "cancelled").value == 1
    assert get_metric(report, "transactions", "cohort_completed").value == 0
    assert get_metric(report, "finance", "b2b_value").value == 0
    assert get_metric(report, "finance", "obligations").value == 0


def test_equal_length_closed_period_and_daily_trend(refreshed):
    db, shops = refreshed
    last_closed_day = datetime.now(UTC).date() - timedelta(days=1)
    filters = ReportFilters(start=last_closed_day - timedelta(days=1), end=last_closed_day, shop_id=shops[0],
                            product_id=1001, interval="day", compare_previous=True)
    result = business_report(db, filters, section="demand")
    sales = get_metric(result, "demand", "retail_sales_value")
    assert sales.value > 0 and sales.comparison.previous_value > 0
    assert sales.comparison.delta == sales.value - sales.comparison.previous_value
    observed = next(series for series in result.sections[0].trends if series.key == "sales_trend")
    assert [point.start for point in observed.points] == [filters.start, filters.end]
    assert all(point.value is not None for point in observed.points)


def test_native_postgresql_report(tmp_path, monkeypatch):
    url = os.getenv("STOCKMESH_TEST_ANALYTICS_POSTGRES_URL")
    if not url:
        pytest.skip("Set STOCKMESH_TEST_ANALYTICS_POSTGRES_URL to an empty disposable PostgreSQL database")
    db = Database(url)
    with db.connection() as connection:
        assert not db.is_sqlite and db.execute(connection, "SELECT to_regclass('shops') AS present").fetchone()["present"] is None
    monkeypatch.setenv("STOCKMESH_SPATIAL_BACKEND", "haversine")
    migrate(db)
    with db.transaction() as connection:
        for product in PRODUCTS:
            db.execute(connection, "INSERT INTO canonical_products (canonical_product_id,standard_name,brand,variant,"
                       "package_size,package_unit,category,base_unit) VALUES (?,?,?,?,?,?,?,'pack')",
                       tuple(product[key] for key in ("canonical_product_id", "standard_name", "brand", "variant",
                                                     "package_size", "package_unit", "category")))
    dataset = tmp_path / "pune"
    generate_fresh_demo_dataset(dataset, as_of_date=date.today(), seed=42)
    seed_fresh_demo_data(db, dataset)
    monkeypatch.setattr("stockmesh.services.analysis._load_model", lambda: (None, "moving_average"))
    result = prepare_completed(db, monkeypatch)
    report = business_report(db, ReportFilters())
    assert get_metric(report, "finance", "obligations").value == result["obligations_paise"]
    assert get_metric(report, "transactions", "redistributed").value == 39
    assert get_metric(report, "inventory", "on_hand", product=1001).value == 120
    from stockmesh.services.inventory import apply_inventory_operation

    with db.connection() as connection:
        donor = db.execute(connection, 'SELECT shop_product_id FROM shop_products WHERE shop_id=1 AND canonical_product_id=1001').fetchone()
    sale = apply_inventory_operation(db, donor['shop_product_id'], 'sale', 1, idempotency_key='postgres-sale-boolean')
    assert sale['current_stock'] > 0
    with db.connection() as connection:
        stored = db.execute(connection, 'SELECT is_synthetic FROM historical_sales WHERE shop_product_id=? AND sale_date=CURRENT_DATE',
                            (donor['shop_product_id'],)).fetchone()
        assert stored['is_synthetic'] is False
