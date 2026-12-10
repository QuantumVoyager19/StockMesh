from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from time import time

import pytest
from fastapi.testclient import TestClient

from stockmesh.api.app import create_app
from stockmesh.api.execution_schemas import (
    ApprovalRequest, DeliveryRequest, LineRequest, ResolutionRequest, ReturnRequest,
    RevisionRequest, SettlementRequest, TokenRequest,
)
from stockmesh.services import execution
from stockmesh.services.analysis import analyze_network_inventory
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN, ExecutionConflict
from stockmesh.services.execution_views import audit_history, transaction_view
from stockmesh.services.inventory import (
    IdempotencyConflict, InsufficientStock, InventoryNotFound, InventoryOperationError,
    apply_inventory_operation, receive_purchase,
)

from test_optimization_integration import seeded_network


def stock(db, product):
    with db.connection() as connection:
        row = db.execute(
            connection, "SELECT current_stock, reserved_stock FROM inventory WHERE shop_product_id = ?", (product,)
        ).fetchone()
        return tuple(Decimal(str(row[field])) for field in ("current_stock", "reserved_stock"))


class Life:
    def __init__(self, db, tx, at):
        self.db, self.tx, self.now = db, tx, at

    def view(self, actor=ADMIN):
        with self.db.connection() as connection:
            return transaction_view(self.db, connection, self.tx, actor)

    @property
    def lines(self):
        return {line.source_kind: line for line in self.view().lines}

    def command(self, action, body=None, actor=ADMIN, *, key=None, now=None):
        return execution.execute(self.db, self.tx, actor, action, body, key or f"{self.tx}:{action}:{actor}",
                                 now=self.now if now is None else now)

    def approve(self):
        view = self.view()
        shops = {shop for line in view.lines for shop in (line.source_shop_id, line.destination_shop_id) if shop}
        for shop_id in sorted(shops):
            self.command("approve", ApprovalRequest(version=view.version, decision="approved"), f"shop:{shop_id}")

    def schedule(self):
        self.approve()
        self.command("reserve")
        if "procurement" in self.lines:
            self.command("confirm-suppliers")
        self.command("schedule")

    def dispatch(self):
        self.schedule()
        for line in sorted(self.view().lines, key=lambda line: (line.pickup_epoch, line.line_id)):
            self.command("dispatch", LineRequest(line_id=line.line_id), key=f"dispatch:{line.line_id}",
                         now=line.pickup_epoch)

    def token(self, line, purpose="delivery", now=None):
        return issue_token(
            self.db, self.tx, TokenRequest(line_id=line.line_id, purpose=purpose),
            now=line.delivery_epoch if now is None else now,
        )["verification_token"]


@pytest.fixture
def lifecycle(seeded_network, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from demo_execution import proposal_request

    at = int(time())
    body = proposal_request(analyze_network_inventory(seeded_network), at)
    created = create_proposal(seeded_network, body, "create", at)
    return Life(seeded_network, created["transaction_id"], at), body


def test_approval_version_replay_and_duplicate_conversion(lifecycle):
    life, body = lifecycle
    assert life.view().state == "awaiting_approval"
    assert create_proposal(life.db, body, "create", life.now)["transaction_id"] == life.tx
    with pytest.raises(ExecutionConflict, match="already converted"):
        create_proposal(life.db, body, "duplicate", life.now)
    transfer = life.lines["transfer"]
    seller, buyer = f"shop:{transfer.source_shop_id}", f"shop:{transfer.destination_shop_id}"
    vote = ApprovalRequest(version=1, decision="approved")
    life.command("approve", vote, seller)
    with pytest.raises(ExecutionConflict, match="participating"):
        life.command("reserve")
    with pytest.raises(InventoryNotFound):
        life.command("approve", vote, "shop:999")
    life.command("revise", RevisionRequest(
        expected_version=1, approval_deadline=datetime.fromtimestamp(life.now + 95, timezone.utc),
        payment_terms="Revised payment timing",
    ))
    assert life.view().approvals == {}
    with pytest.raises(ExecutionConflict, match="obsolete"):
        life.command("approve", vote, buyer)
    life.command("approve", ApprovalRequest(version=2, decision="rejected"), buyer)
    assert life.view().state == "rejected"


def test_reservation_ownership_and_cancelled_procurement_group(lifecycle):
    life, _ = lifecycle
    transfer, purchase = life.lines["transfer"], life.lines["procurement"]
    with life.db.connection() as connection:
        donor_product = life.db.execute(
            connection, "SELECT source_product_id FROM execution_lines WHERE transaction_id = ? AND line_id = ?",
            (life.tx, transfer.line_id),
        ).fetchone()["source_product_id"]
    old = stock(life.db, donor_product)
    life.approve()
    response = life.command("reserve")
    assert life.command("reserve") == response
    assert stock(life.db, donor_product) == (old[0], old[1] + transfer.quantity)
    with pytest.raises(InsufficientStock):
        apply_inventory_operation(life.db, donor_product, "release", transfer.quantity)
    with pytest.raises(ExecutionConflict, match="Supplier|supplier"):
        life.command("schedule")
    life.command("confirm-suppliers")
    purchase_id = life.lines["procurement"].purchase_id
    assert purchase_id is not None
    with pytest.raises(InventoryOperationError, match="shipment delivery"):
        receive_purchase(life.db, purchase_id, 1, idempotency_key="external-receipt")
    life.command("schedule")
    assert life.command("cancel", actor=f"shop:{purchase.destination_shop_id}")["state"] == "cancelled"
    assert stock(life.db, donor_product) == old
    with life.db.connection() as connection:
        assert life.db.execute(
            connection, "SELECT status FROM incoming_purchases WHERE purchase_id = ?", (purchase_id,)
        ).fetchone()["status"] == "cancelled"
    assert any("requires_fresh_procurement" in item.event_type for item in audit_history(life.db, life.tx, ADMIN))


def test_stale_stock_and_forecast_prevent_reservation(lifecycle, monkeypatch):
    life, _ = lifecycle
    transfer = life.lines["transfer"]
    donor_product = int(transfer.line_id.split(":")[1])
    life.approve()
    original = execution.analyze_shop_inventory

    def stale(*args, **kwargs):
        report = original(*args, **kwargs)
        for item in report["products"]:
            item["actionable"] = False
        return report

    monkeypatch.setattr(execution, "analyze_shop_inventory", stale)
    with pytest.raises(ExecutionConflict, match="forecast is stale"):
        life.command("reserve")
    monkeypatch.setattr(execution, "analyze_shop_inventory", original)
    apply_inventory_operation(life.db, donor_product, "adjustment", -1)
    with pytest.raises(ExecutionConflict, match="snapshot"):
        life.command("reserve")
    assert not life.lines["transfer"].reserved


def test_reservation_expiry_and_no_dispatch(lifecycle):
    life, _ = lifecycle
    life.schedule()
    expiry = life.view().reservation_expires
    assert execution.expire_transactions(life.db, now=expiry) == 1
    assert execution.expire_transactions(life.db, now=expiry) == 0
    assert life.view().state == "expired"
    assert all(not line.reserved for line in life.view().lines)
    with pytest.raises(ExecutionConflict):
        life.command("dispatch", LineRequest(line_id=life.lines["transfer"].line_id), now=expiry)


def test_verified_partial_delivery_return_dispute_and_financial_reconciliation(lifecycle):
    life, _ = lifecycle
    primary = life.lines["transfer"]
    donor_product, buyer_product = (int(value) for value in primary.line_id.split(":")[1:])
    initial_donor, initial_buyer = stock(life.db, donor_product)[0], stock(life.db, buyer_product)[0]
    with pytest.raises(ExecutionConflict):
        life.command("dispatch", LineRequest(line_id=primary.line_id), now=primary.pickup_epoch)
    life.dispatch()
    assert stock(life.db, donor_product)[0] == initial_donor - primary.quantity
    assert stock(life.db, buyer_product)[0] == initial_buyer
    assert life.lines["transfer"].in_transit == primary.quantity
    assert life.command("dispatch", LineRequest(line_id=primary.line_id), key=f"dispatch:{primary.line_id}",
                        now=primary.pickup_epoch)["state"] == "dispatched"
    with pytest.raises(ExecutionConflict):
        life.command("cancel")
    when = primary.delivery_epoch
    receiver = f"shop:{primary.destination_shop_id}"
    donor = f"shop:{primary.source_shop_id}"
    raw = life.token(primary)
    body = DeliveryRequest(line_id=primary.line_id, token=raw, canonical_product_id=primary.canonical_product_id,
                           received=3, accepted=2, damaged=1, missing=1)
    with pytest.raises(InventoryNotFound):
        life.command("deliver", body, donor, now=when)
    delivered = life.command("deliver", body, receiver, now=when, key="partial")
    assert delivered["state"] == "disputed"
    assert life.command("deliver", body, receiver, now=when, key="partial") == delivered
    assert stock(life.db, buyer_product)[0] == initial_buyer + 2
    assert life.lines["transfer"].held == 2
    assert life.lines["transfer"].in_transit == primary.quantity - 4
    with pytest.raises(ExecutionConflict):
        life.command("complete", now=when)
    assert "error" in life.command("deliver", body, receiver, now=when, key="token-replay")
    ret = ReturnRequest(
        line_id=primary.line_id, token=life.token(primary, "return"), canonical_product_id=primary.canonical_product_id,
        quantity=1, resalable=True,
    )
    life.command("return", ret, donor, now=when)
    assert stock(life.db, donor_product)[0] == initial_donor - primary.quantity + 1
    dispute = next(entry.detail["dispute_id"] for entry in audit_history(life.db, life.tx, ADMIN)
                   if entry.event_type == "dispute_opened")
    life.command("resolve", ResolutionRequest(dispute_id=dispute, lost_quantity=1, resolution="Synthetic loss verified"),
                 now=when)
    for line in life.view().lines:
        if not line.in_transit:
            continue
        life.command("deliver", DeliveryRequest(
            line_id=line.line_id, token=life.token(line, now=max(line.delivery_epoch, when)),
            canonical_product_id=line.canonical_product_id, received=line.in_transit, accepted=line.in_transit,
        ), f"shop:{line.destination_shop_id}", key=f"receipt:{line.line_id}", now=max(line.delivery_epoch, when))
    final_transfer = life.lines["transfer"]
    assert final_transfer.accepted + final_transfer.returned + final_transfer.lost == primary.quantity
    assert final_transfer.lost == final_transfer.returned == 1
    assert life.view().state == "delivered"
    for line in life.view().lines:
        settlement = SettlementRequest(line_id=line.line_id, operation="payment", amount_paise=line.outstanding_paise,
                                       reference="Synthetic payment")
        once = life.command("settle", settlement, key=f"payment:{line.line_id}", now=when)
        assert life.command("settle", settlement, key=f"payment:{line.line_id}", now=when) == once
    assert life.command("complete", now=when)["state"] == "completed"
    for operation in ("credit", "refund"):
        body = SettlementRequest(line_id=primary.line_id, operation=operation, amount_paise=100,
                                 reference="Synthetic compensating adjustment")
        assert life.command("settle", body, key=f"post-completion:{operation}", now=when)["state"] == "completed"
    resolved = life.lines["transfer"]
    assert resolved.credited_paise == resolved.refunded_paise == 100
    assert resolved.amount_paid_paise == resolved.obligations_paise
    assert resolved.refund_due_paise == resolved.outstanding_paise == 0
    with pytest.raises(ExecutionConflict):
        life.command("cancel", key="completed-cancel", now=when)


def test_token_attempts_expiry_and_changed_idempotency_payload(lifecycle):
    life, _ = lifecycle
    life.dispatch()
    line = life.lines["transfer"]
    receiver = f"shop:{line.destination_shop_id}"
    when = line.delivery_epoch
    correct = life.token(line)
    body = DeliveryRequest(line_id=line.line_id, token="incorrect", canonical_product_id=line.canonical_product_id,
                           received=1, accepted=1)
    for attempt in range(5):
        assert "error" in life.command("deliver", body, receiver, now=when, key=f"invalid:{attempt}")
    valid = body.model_copy(update={"token": DeliveryRequest(
        line_id=line.line_id, token=correct, canonical_product_id=line.canonical_product_id,
        received=1, accepted=1,
    ).token})
    assert "error" in life.command("deliver", valid, receiver, now=when, key="exhausted")
    with pytest.raises(IdempotencyConflict):
        life.command("deliver", valid, receiver, now=when, key="invalid:0")
    token = life.token(line, now=when - 901)
    expired = DeliveryRequest(line_id=line.line_id, token=token, canonical_product_id=line.canonical_product_id,
                              received=1, accepted=1)
    assert "error" in life.command("deliver", expired, receiver, now=when, key="expired-token")
    assert life.lines["transfer"].accepted == 0


def test_simultaneous_reservation_and_dispatch_are_single_effect(lifecycle):
    life, _ = lifecycle
    life.approve()
    barrier = Barrier(2)

    def reserve(index):
        barrier.wait()
        try:
            return life.command("reserve", key=f"reserve-race:{index}")["state"]
        except ExecutionConflict:
            return "conflict"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(reserve, range(2))) == ["conflict", "reserved"]
    line = life.lines["transfer"]
    assert line.reserved == line.quantity
    life.command("confirm-suppliers")
    life.command("schedule")
    barrier = Barrier(2)

    def dispatch(index):
        barrier.wait()
        try:
            return life.command("dispatch", LineRequest(line_id=line.line_id),
                                key=f"dispatch-race:{index}", now=line.pickup_epoch)["state"]
        except ExecutionConflict:
            return "conflict"

    # Dispatch any earlier pickup on the route before racing this transfer.
    for earlier in life.view().lines:
        if earlier.pickup_epoch < line.pickup_epoch:
            life.command("dispatch", LineRequest(line_id=earlier.line_id), now=earlier.pickup_epoch)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(dispatch, range(2))) == ["conflict", "dispatched"]
    assert life.lines["transfer"].in_transit == line.quantity
    assert life.lines["transfer"].reserved == 0


def test_rollback_keeps_all_inventory_and_event_changes_atomic(lifecycle, monkeypatch):
    life, _ = lifecycle
    life.approve()
    line = life.lines["transfer"]
    stock_id = int(line.line_id.split(":")[1])
    before = stock(life.db, stock_id)
    original = execution._event

    def fail_after_reservation(ctx, name, *args, **kwargs):
        if name == "stock_reserved":
            raise RuntimeError("Synthetic interrupted write")
        return original(ctx, name, *args, **kwargs)

    monkeypatch.setattr(execution, "_event", fail_after_reservation)
    with pytest.raises(RuntimeError, match="interrupted"):
        life.command("reserve")
    assert stock(life.db, stock_id) == before
    assert life.view().state == "awaiting_approval"
    assert not life.lines["transfer"].reserved
    monkeypatch.setattr(execution, "_event", original)
    assert life.command("reserve")["state"] == "reserved"


def test_withdrawn_business_excluded_from_recalculated_group(lifecycle):
    life, body = lifecycle
    buyer = life.lines["procurement"].destination_shop_id
    life.schedule()
    life.command("cancel", actor=f"shop:{buyer}")
    with pytest.raises(ExecutionConflict, match="complete validated routes"):
        create_proposal(life.db, body, "recalculate", life.now, replacement_of=life.tx)
    assert life.view().state == "cancelled"
    assert all(line.shipment_status == "voided" for line in life.view().lines)


def test_api_requires_real_shop_key_and_hides_other_terms(lifecycle, monkeypatch):
    life, _ = lifecycle
    primary = life.lines["transfer"]
    monkeypatch.setenv("STOCKMESH_ALLOW_DEMO_HEADER", "true")
    monkeypatch.setattr(execution, "now_epoch", lambda: life.now)
    headers = {"X-Admin-Token": "optimizer-test-token"}
    with TestClient(create_app(life.db)) as client:
        root = f"/shops/{primary.source_shop_id}/execution/transactions/{life.tx}"
        assert client.get(root, headers={"X-Shop-Id": str(primary.source_shop_id)}).status_code == 401
        key_response = client.post(f"/admin/shops/{primary.source_shop_id}/api-keys", headers=headers)
        bearer = {"Authorization": f'Bearer {key_response.json()["api_key"]}', "Idempotency-Key": "shop-vote"}
        details = client.get(root, headers=bearer).json()
        assert len(details["lines"]) == 1
        assert details["lines"][0]["freight_paise"] is None
        assert client.get(f"/shops/{primary.destination_shop_id}/execution/transactions/{life.tx}",
                          headers=bearer).status_code == 401
        assert client.post(f"/admin/execution/transactions/{life.tx}/reserve", headers=bearer).status_code == 401
        assert client.post(root + "/approval", headers=bearer,
                           json={"version": 1, "decision": "approved"}).status_code == 200
        assert client.get(f"/admin/execution/transactions/{life.tx}/plan", headers=bearer).status_code == 401


def test_dispatch_grant_only_authorizes_its_shipment(lifecycle, monkeypatch):
    life, _ = lifecycle
    life.schedule()
    first, second = sorted(life.view().lines, key=lambda line: (line.pickup_epoch, line.line_id))
    monkeypatch.setattr(execution, "now_epoch", lambda: first.pickup_epoch)
    admin = {"X-Admin-Token": "optimizer-test-token"}
    with TestClient(create_app(life.db)) as client:
        response = client.post(f"/admin/execution/transactions/{life.tx}/dispatch-grant",
                               json={"line_id": first.line_id}, headers=admin)
        assert response.status_code == 200
        grant = {"X-Dispatch-Token": response.json()["dispatch_token"], "Idempotency-Key": "driver-1"}
        path = f"/execution/shipments/{life.tx}/dispatch"
        assert client.post(path, json={"line_id": second.line_id}, headers=grant).status_code == 401
        assert client.get(f"/admin/execution/transactions/{life.tx}", headers=grant).status_code == 401
        response = client.post(path, json={"line_id": first.line_id}, headers=grant)
        assert response.status_code == 200 and response.json()["state"] == "dispatched"
        assert client.post(path, json={"line_id": first.line_id}, headers=grant).json() == response.json()


def test_multi_product_reservation_rolls_back_if_second_inventory_write_fails(seeded_network, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from demo_execution import proposal_request

    at = int(time())
    proposal = proposal_request(analyze_network_inventory(seeded_network), at).model_dump(mode="python")
    allocation = proposal["planning"]["procurement"]["allocation"]
    allocation["policy"]["transfer_quotes"][1004] = {"unit": "pack", "price_per_unit_inr": "28"}
    allocation["expected_sell_through"][1004] = "0.99"
    proposal["planning"]["cargo"][1004] = proposal["planning"]["cargo"][1001]
    for vehicle in proposal["planning"]["fleet"]:
        vehicle.update(capacity_grams=100000, capacity_ml=100000)
    from stockmesh.api.execution_schemas import ProposalRequest

    result = create_proposal(seeded_network, ProposalRequest.model_validate(proposal), "multi-create", at)
    life = Life(seeded_network, result["transaction_id"], at)
    life.approve()
    donors = [int(line.line_id.split(":")[1]) for line in life.view().lines if line.source_kind == "transfer"]
    assert len(donors) == 2
    original = {product: stock(life.db, product) for product in donors}
    mutate = execution._inventory
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise InsufficientStock("Synthetic failure on second donor product")
        return mutate(*args, **kwargs)

    monkeypatch.setattr(execution, "_inventory", fail_second)
    with pytest.raises(InsufficientStock, match="second"):
        life.command("reserve")
    assert {product: stock(life.db, product) for product in donors} == original
    assert all(not line.reserved for line in life.view().lines)
