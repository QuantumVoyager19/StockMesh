import os
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from shutil import copyfile
from threading import Barrier
from time import time

import pytest

from stockmesh.api.execution_schemas import DeliveryRequest, LineRequest, SettlementRequest
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import PRODUCTS, generate_fresh_demo_dataset
from stockmesh.services import execution_plan
from stockmesh.services.analysis import analyze_network_inventory
from stockmesh.services.execution_store import ExecutionConflict

from test_execution import Life, stock


@pytest.fixture(params=["sqlite", "postgresql"])
def execution_database(request, tmp_path, monkeypatch):
    if request.param == "postgresql":
        url = os.environ.get("STOCKMESH_TEST_EXECUTION_POSTGRES_URL")
        if not url:
            pytest.skip("Set STOCKMESH_TEST_EXECUTION_POSTGRES_URL to an empty disposable database")
        db = Database(url)
        assert not db.is_sqlite
        with db.connection() as connection:
            assert db.execute(connection, "SELECT to_regclass('schema_migrations') AS present").fetchone()["present"] is None
    else:
        db = Database(f"sqlite:///{(tmp_path / 'execution.sqlite').as_posix()}")
    # Upgrade a populated Phase 4 schema without recreating existing rows.
    from stockmesh.db import migrate as migration_module

    old = tmp_path / "old-migrations"
    old.mkdir()
    for path in migration_module.MIGRATIONS_DIR.glob("*.sql"):
        if path.name[:3] < "006":
            copyfile(path, old / path.name)
    with monkeypatch.context() as isolated:
        isolated.setattr(migration_module, "MIGRATIONS_DIR", old)
        assert migrate(db) == ["001", "002", "003", "004", "005"]
        with db.transaction() as connection:
            for product in PRODUCTS:
                db.execute(
                    connection, "INSERT INTO canonical_products "
                    "(canonical_product_id, standard_name, brand, variant, package_size, package_unit, category, base_unit) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 'pack')",
                    tuple(product[key] for key in (
                        "canonical_product_id", "standard_name", "brand", "variant", "package_size", "package_unit", "category",
                    )),
                )
        fixture = tmp_path / "fixture"
        generate_fresh_demo_dataset(fixture, as_of_date=date.today(), seed=42)
        seed_fresh_demo_data(db, fixture)
    assert migrate(db) == ["006", "007", "009"]
    assert migrate(db) == []
    with db.connection() as connection:
        assert db.execute(connection, "SELECT COUNT(*) AS count FROM historical_sales").fetchone()["count"] == 1080
    monkeypatch.setattr("stockmesh.services.analysis._load_model", lambda: (None, "moving_average"))
    return db


def _clone_receiver(db, buyer):
    with db.transaction() as connection:
        shop_id = db.execute(
            connection, "INSERT INTO shops (name, city, timezone, latitude, longitude, size_tier) "
            "SELECT '[SYNTHETIC DEMO] Second Receiving Shop', city, timezone, latitude, longitude, size_tier "
            "FROM shops WHERE shop_id = ? RETURNING shop_id", (buyer["shop_id"],),
        ).fetchone()["shop_id"]
        product = db.execute(
            connection, "INSERT INTO shop_products (shop_id, canonical_product_id, source_sku, raw_name, unit, "
            "lead_time_days, reorder_point, selling_price, procurement_cost) "
            "SELECT ?, canonical_product_id, source_sku, raw_name, unit, lead_time_days, reorder_point, selling_price, "
            "procurement_cost FROM shop_products WHERE shop_product_id = ? RETURNING shop_product_id",
            (shop_id, buyer["shop_product_id"]),
        ).fetchone()["shop_product_id"]
        db.execute(connection, "INSERT INTO inventory (shop_product_id, current_stock, reserved_stock) VALUES (?, 2, 0)",
                   (product,))
        db.execute(
            connection, "INSERT INTO historical_sales "
            "(shop_product_id, sale_date, quantity_sold, sales_amount, is_local_event, is_synthetic) "
            "SELECT ?, sale_date, quantity_sold, sales_amount, is_local_event, is_synthetic "
            "FROM historical_sales WHERE shop_product_id = ?", (product, buyer["shop_product_id"]),
        )
    return shop_id


def test_competing_distinct_proposals_reserve_shared_donor_only_once(execution_database, monkeypatch):
    db = execution_database
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from demo_execution import proposal_request

    initial = analyze_network_inventory(db)["recommendations"]
    donor = next(row for row in initial if row["canonical_product_id"] == 1001 and row["transferable_surplus"] > 0)
    buyer = next(row for row in initial if row["canonical_product_id"] == 1001 and row["shortage"] > 0)
    second_shop = _clone_receiver(db, buyer)
    rows = analyze_network_inventory(db)["recommendations"]
    original = stock(db, donor["shop_product_id"])
    at = int(time())
    plans = []
    for index, recipient in enumerate((buyer["shop_id"], second_shop), start=1):
        network = {"recommendations": [
            row for row in rows if row["shop_id"] in (donor["shop_id"], recipient)
        ]}
        # Each approved plan has its own independently selected buyer. Both
        # snapshots and all quantities originate from the real database.
        monkeypatch.setattr(execution_plan, "analyze_network_inventory", lambda *_args, **_kw: network)
        proposal = proposal_request(network, at)
        tx = execution_plan.create_proposal(db, proposal, f"competing:{index}", at)
        life = Life(db, tx["transaction_id"], at)
        life.approve()
        plans.append(life)

    barrier = Barrier(2)

    def reserve(life):
        barrier.wait()
        try:
            return life.command("reserve")["state"]
        except ExecutionConflict:
            return "conflict"

    with ThreadPoolExecutor(2) as pool:
        states = list(pool.map(reserve, plans))
    assert sorted(states) == ["conflict", "reserved"]
    winner = plans[states.index("reserved")]
    quantity = winner.lines["transfer"].quantity
    assert stock(db, donor["shop_product_id"]) == (original[0], original[1] + quantity)
    assert all(not line.reserved for line in plans[states.index("conflict")].view().lines)
    # Exercise the full delivery/settlement workflow on the winning database
    # too, including the PostgreSQL execution path.
    winner.command("confirm-suppliers")
    winner.command("schedule")
    for line in sorted(winner.view().lines, key=lambda item: (item.pickup_epoch, item.line_id)):
        winner.command("dispatch", LineRequest(line_id=line.line_id), key=f"dispatch:{line.line_id}",
                       now=line.pickup_epoch)
    for line in winner.view().lines:
        winner.command(
            "deliver", DeliveryRequest(
                line_id=line.line_id, token=winner.token(line), canonical_product_id=line.canonical_product_id,
                received=line.quantity, accepted=line.quantity,
            ), f"shop:{line.destination_shop_id}", key=f"receive:{line.line_id}", now=line.delivery_epoch,
        )
    last = max(line.delivery_epoch for line in winner.view().lines)
    for line in winner.view().lines:
        winner.command("settle", SettlementRequest(
            line_id=line.line_id, operation="payment", amount_paise=line.outstanding_paise, reference="Synthetic race winner",
        ), key=f"payment:{line.line_id}", now=last)
    assert winner.command("complete", now=last)["state"] == "completed"
