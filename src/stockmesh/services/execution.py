import secrets
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from time import time
from uuid import uuid4

from stockmesh.preprocessing.units import is_indivisible_unit
from stockmesh.services.analysis import analyze_shop_inventory
from stockmesh.services.execution_store import (
    ADMIN, ExecutionConflict, claim_command, digest, dump, event, finish_command,
    inventory_versions, load_lines, load_transaction, shop_actor, snapshot, ticks, units,
)
from stockmesh.services.inventory import InventoryNotFound, apply_inventory_operation, create_purchase_order


PRE_DISPATCH = {"proposed", "awaiting_approval", "reserved", "scheduled"}
ACTIVE = {"scheduled", "dispatched", "partially_delivered", "delivered", "disputed"}
TERMINAL = {"completed", "rejected", "cancelled", "expired", "failed", "returned"}
TRANSITIONS = {
    "awaiting_approval": {"reserved", "rejected", "cancelled", "expired"},
    "reserved": {"scheduled", "cancelled", "expired"},
    "scheduled": {"dispatched", "cancelled", "expired"},
    "dispatched": {"partially_delivered", "delivered", "disputed", "returned", "failed"},
    "partially_delivered": {"delivered", "disputed", "returned", "failed"},
    "delivered": {"disputed", "completed"},
    "disputed": {"dispatched", "partially_delivered", "delivered", "returned", "failed"},
}


def now_epoch():
    return int(time())


def _event(ctx, name, detail=None, state=None):
    current = ctx.tx["state"]
    if state is not None and state != current and state not in TRANSITIONS.get(current, set()):
        raise ExecutionConflict(f"Cannot transition from {current} to {state}")
    event(ctx.db, ctx.connection, ctx.tx, ctx.actor, name, ctx.now, detail, state=state)


class ExecutionContext:
    def __init__(self, db, connection, tx, actor, now, key):
        self.db, self.connection, self.tx = db, connection, tx
        self.actor, self.now, self.key = actor, now, key
        self.id = tx["transaction_id"]
        self.terms = snapshot(db, connection, tx)
        self.lines = load_lines(db, connection, self.id)

    def sql(self, query, params=()):
        return self.db.execute(self.connection, query, params)

    def line(self, line_id):
        row = next((line for line in self.lines if line["line_id"] == line_id), None)
        if row is None:
            raise InventoryNotFound("Shipment line not found")
        return row

    @property
    def shop(self):
        return shop_actor(self.actor)


def execute(db, transaction_id, actor, action, body, key, *, now=None):
    now = now_epoch() if now is None else now
    payload = body.model_dump(mode="json") if body is not None else {}
    if "token" in payload:
        payload["token"] = digest(body.token.get_secret_value())
    fingerprint = digest((transaction_id, action, payload))
    with db.transaction() as connection:
        if actor.startswith("dispatch:"):
            if action != "dispatch" or db.execute(
                connection, "SELECT grant_id FROM execution_dispatch_grants WHERE grant_id = ? "
                "AND transaction_id = ? AND line_id = ? AND expires_epoch > ? AND revoked_epoch IS NULL",
                (actor.removeprefix("dispatch:"), transaction_id, body.line_id, now),
            ).fetchone() is None:
                raise InventoryNotFound("Dispatch grant not found")
        previous = claim_command(db, connection, actor, key, fingerprint)
        if previous is not None:
            return previous
        tx = load_transaction(db, connection, transaction_id, ADMIN if actor.startswith("dispatch:") else actor, lock=True)
        ctx = ExecutionContext(db, connection, tx, actor, now, key)
        handlers = {
            "approve": _approve, "revise": _revise, "reserve": _reserve,
            "confirm-suppliers": _confirm_suppliers, "schedule": _schedule,
            "dispatch": _dispatch, "cancel": _cancel, "complete": _complete,
        }
        if action in handlers:
            error = handlers[action](ctx, body)
        else:
            from stockmesh.services.execution_handover import handle_handover

            error = handle_handover(ctx, action, body)
        result = command_result(ctx)
        if error:
            result["error"] = error
        finish_command(db, connection, actor, key, result)
        return result


def command_result(ctx):
    return {"transaction_id": ctx.id, "state": ctx.tx["state"], "version": ctx.tx["version"]}


def require_admin(ctx):
    if ctx.actor != ADMIN:
        raise InventoryNotFound("Operation not available to this actor")


def issue_dispatch_grant(db, transaction_id, body, *, now=None):
    now = now_epoch() if now is None else now
    with db.transaction() as connection:
        tx = load_transaction(db, connection, transaction_id, ADMIN, lock=True)
        ctx = ExecutionContext(db, connection, tx, ADMIN, now, "grant")
        _require(ctx, "scheduled", "dispatched", "partially_delivered", "disputed")
        _reservation_open(ctx)
        line = ctx.line(body.line_id)
        if line["voided"] or line["dispatched_epoch"] is not None:
            raise ExecutionConflict("Only a pending scheduled shipment can receive dispatch authority")
        expires = min(ctx.tx["reservation_expires"], ctx.terms["lines"][line["line_id"]]["dispatch_by"] + 1)
        if expires <= now:
            raise ExecutionConflict("The scheduled dispatch window expired")
        grant, raw = uuid4().hex, secrets.token_urlsafe(24)
        ctx.sql(
            "UPDATE execution_dispatch_grants SET revoked_epoch = ? WHERE transaction_id = ? AND line_id = ? AND revoked_epoch IS NULL",
            (now, ctx.id, line["line_id"]),
        )
        ctx.sql("INSERT INTO execution_dispatch_grants VALUES (?, ?, ?, ?, ?, NULL)",
                (grant, ctx.id, line["line_id"], digest(raw), expires))
        _event(ctx, "dispatch_grant_issued", {"line_id": line["line_id"], "expires_epoch": expires})
        return {"line_id": line["line_id"], "dispatch_token": raw, "expires_epoch": expires}


def dispatch_actor(db, transaction_id, line_id, token):
    with db.connection() as connection:
        row = db.execute(
            connection, "SELECT grant_id FROM execution_dispatch_grants WHERE transaction_id = ? "
            "AND line_id = ? AND token_hash = ? AND revoked_epoch IS NULL", (transaction_id, line_id, digest(token)),
        ).fetchone()
    return f"dispatch:{row['grant_id']}" if row else None


def _require(ctx, *states):
    if ctx.tx["state"] not in states:
        raise ExecutionConflict(f"Operation is unavailable in state {ctx.tx['state']}")


def _approve(ctx, body):
    if ctx.shop is None:
        raise InventoryNotFound("Approval requires the participating shop's credential")
    _require(ctx, "awaiting_approval")
    _review_open(ctx)
    if body.version != ctx.tx["version"]:
        raise ExecutionConflict("Approval refers to an obsolete proposal version")
    row = ctx.sql(
        "INSERT INTO execution_approvals VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (transaction_id, version, shop_id) DO NOTHING RETURNING shop_id",
        (ctx.id, body.version, ctx.shop, body.decision, ctx.now),
    ).fetchone()
    if row is None:
        raise ExecutionConflict("Shop already decided this proposal version")
    if body.decision == "rejected":
        _void_undispatched(ctx)
        _event(ctx, "proposal_rejected", {"requires_complete_replan": True}, "rejected")
    else:
        _event(ctx, "shop_approved", {"version": body.version})


def _review_open(ctx):
    if ctx.now >= ctx.tx["approval_deadline"]:
        raise ExecutionConflict("Approval window expired")


def _revise(ctx, body):
    require_admin(ctx)
    _require(ctx, "awaiting_approval")
    _review_open(ctx)
    if body.expected_version != ctx.tx["version"]:
        raise ExecutionConflict("Proposal version has changed")
    deadline = int(body.approval_deadline.timestamp())
    if (
        not ctx.now < deadline <= ctx.tx["created_epoch"] + 3600
        or deadline > min(line["dispatch_by"] for line in ctx.terms["lines"].values())
    ):
        raise ExecutionConflict("Revised deadline exceeds recommendation or dispatch validity")
    version = ctx.tx["version"] + 1
    ctx.terms.update(payment_terms=body.payment_terms, approval_deadline=deadline)
    ctx.sql("INSERT INTO execution_versions VALUES (?, ?, ?)", (ctx.id, version, dump(ctx.terms)))
    ctx.sql(
        "UPDATE execution_transactions SET version = ?, approval_deadline = ? WHERE transaction_id = ?",
        (version, deadline, ctx.id),
    )
    ctx.tx.update(version=version, approval_deadline=deadline)
    _event(ctx, "terms_revised_approvals_reset", {"version": version})


def _require_approvals(ctx):
    missing = ctx.sql(
        "SELECT p.shop_id FROM execution_participants p LEFT JOIN execution_approvals a "
        "ON a.transaction_id = p.transaction_id AND a.shop_id = p.shop_id AND a.version = ? "
        "WHERE p.transaction_id = ? AND (a.decision IS NULL OR a.decision <> 'approved')",
        (ctx.tx["version"], ctx.id),
    ).fetchone()
    if missing:
        raise ExecutionConflict("All participating businesses must approve the current version")


def _live_inventory(ctx, lines, *, at_reservation=False):
    products = {
        key for line in lines for key in (line["source_product_id"], line["destination_product_id"])
        if key is not None
    }
    current = inventory_versions(ctx.db, ctx.connection, products)
    versioned = ctx.terms["inventory_versions"]
    for key in sorted(current):
        previous, live = versioned[key], current[key]
        stable = ("shop_id", "canonical_product_id", "unit", "procurement_cost", "selling_price")
        if any(previous[field] != live[field] for field in stable) or (at_reservation and previous != live):
            raise ExecutionConflict("Stock snapshot or catalog terms changed. Generate and approve a fresh plan")
    reports = {}

    def shop_report(shop_id):
        if shop_id not in reports:
            result = analyze_shop_inventory(ctx.db, shop_id, requested_horizon_days=ctx.terms["horizon_days"])
            reports[shop_id] = {row["shop_product_id"]: row for row in result["products"]}
        return reports[shop_id]

    required, incoming, buyers = defaultdict(int), defaultdict(int), {}
    for line in lines:
        donor = line["source_product_id"]
        if donor is not None:
            required[donor] += line["quantity_ticks"]
        if at_reservation:
            buyer = shop_report(line["destination_shop_id"]).get(line["destination_product_id"])
            if buyer is None or not buyer["actionable"]:
                raise ExecutionConflict("Receiving shop forecast is stale or the inventory snapshot is invalid")
            incoming[line["destination_product_id"]] += line["quantity_ticks"]
            buyers[line["destination_product_id"]] = buyer
    for product, quantity in incoming.items():
        committed = ctx.sql(
            "SELECT COALESCE(SUM(l.quantity_ticks - l.accepted_ticks - l.held_ticks - "
            "l.returned_ticks - l.lost_ticks), 0) AS ticks FROM execution_lines l "
            "JOIN execution_transactions t ON t.transaction_id = l.transaction_id "
            "WHERE l.destination_product_id = ? AND l.voided = 0 AND l.purchase_id IS NULL "
            "AND t.state IN ('reserved','scheduled','dispatched','partially_delivered','disputed')",
            (product,),
        ).fetchone()["ticks"]
        cap = Decimal(str(buyers[product]["shortage"])) + Decimal(ctx.terms["approved_overstock"].get(str(product), "0"))
        if units(quantity + committed) > cap + Decimal("0.000001"):
            raise ExecutionConflict("Recipient shortage no longer supports the approved incoming quantities")
    for product, quantity in required.items():
        row = shop_report(current[str(product)]["shop_id"]).get(product)
        if row is None or not row["actionable"]:
            raise ExecutionConflict("Donor forecast is stale or inventory snapshot is invalid")
        if at_reservation:
            if units(quantity) > Decimal(str(row["transferable_surplus"])):
                raise ExecutionConflict("Fresh transferable surplus cannot cover the reservation")
        elif (
            current[str(product)]["reserved_stock"] < quantity
            or Decimal(str(row["inventory_position"])) + Decimal("0.000001")
            < Decimal(str(row["target_inventory"]))
        ):
            raise ExecutionConflict("Reservation or protected demand no longer supports dispatch")


def _inventory(ctx, line, product, operation, quantity, operation_key, *, managed=False):
    return apply_inventory_operation(
        ctx.db, product, operation, units(quantity), connection=ctx.connection,
        idempotency_key=f"execution:{digest((ctx.id, line['line_id'], operation_key))}",
        note=f"Execution {ctx.id} line {line['line_id']} {operation}",
        managed_reservation=managed,
    )


def _reserve(ctx, _body):
    require_admin(ctx)
    _require(ctx, "awaiting_approval")
    _review_open(ctx)
    _require_approvals(ctx)
    _live_inventory(ctx, ctx.lines, at_reservation=True)
    for line in ctx.lines:
        if line["source_product_id"] is None:
            continue
        _inventory(ctx, line, line["source_product_id"], "reserve", line["quantity_ticks"], "reserve")
        ctx.sql("UPDATE execution_lines SET reserved_ticks = quantity_ticks WHERE transaction_id = ? AND line_id = ?",
                (ctx.id, line["line_id"]))
    expiry = ctx.now + ctx.terms["reservation_minutes"] * 60
    ctx.sql("UPDATE execution_transactions SET reservation_expires = ? WHERE transaction_id = ?", (expiry, ctx.id))
    _event(ctx, "stock_reserved", {"reservation_expires": expiry}, "reserved")


def _reservation_open(ctx):
    if ctx.tx["reservation_expires"] is None or ctx.now >= ctx.tx["reservation_expires"]:
        raise ExecutionConflict("Reservation expired. Release or replan before dispatch")


def _confirm_suppliers(ctx, _body):
    require_admin(ctx)
    _require(ctx, "reserved")
    _reservation_open(ctx)
    _require_approvals(ctx)
    if ctx.tx["suppliers_confirmed"]:
        raise ExecutionConflict("Supplier confirmation is already recorded")
    procurement = [line for line in ctx.lines if line["source_kind"] == "procurement"]
    if not procurement:
        raise ExecutionConflict("This proposal has no supplier orders")
    from stockmesh.services.execution_plan import verify_supplier_group

    verify_supplier_group(ctx.terms, procurement, ctx.now)
    for line in procurement:
        terms = ctx.terms["lines"][line["line_id"]]
        if ctx.now > terms["dispatch_by"]:
            raise ExecutionConflict("Supplier quotation or pickup window is no longer usable")
        amount = units(line["quantity_ticks"])
        unit_cost_paise = Decimal(line["product_paise"]) / amount
        price = unit_cost_paise / 100 if unit_cost_paise == unit_cost_paise.to_integral_value() else None
        po = create_purchase_order(
            ctx.db, line["destination_shop_id"], line["destination_product_id"], amount,
            datetime.fromtimestamp(terms["delivery_epoch"], timezone.utc).isoformat(),
            f"exec-{digest((ctx.id, line['line_id']))[:36]}", connection=ctx.connection, unit_cost=price,
        )
        ctx.sql("UPDATE execution_lines SET purchase_id = ? WHERE transaction_id = ? AND line_id = ?",
                (po["purchase_id"], ctx.id, line["line_id"]))
    ctx.sql("UPDATE execution_transactions SET suppliers_confirmed = 1 WHERE transaction_id = ?", (ctx.id,))
    _event(ctx, "suppliers_confirmed_locally")


def _schedule(ctx, _body):
    require_admin(ctx)
    _require(ctx, "reserved")
    _reservation_open(ctx)
    _require_approvals(ctx)
    if any(line["source_kind"] == "procurement" and line["purchase_id"] is None for line in ctx.lines):
        raise ExecutionConflict("Simulated supplier confirmation is required before scheduling")
    for line in ctx.lines:
        term = ctx.terms["lines"][line["line_id"]]
        if ctx.now > term["dispatch_by"] or term["pickup_epoch"] >= ctx.tx["reservation_expires"]:
            raise ExecutionConflict("The approved route and reservation windows no longer align")
        if line["source_kind"] == "transfer" and line["reserved_ticks"] != line["quantity_ticks"]:
            raise ExecutionConflict("The shipment does not own the required reservation")
    _live_inventory(ctx, ctx.lines)
    _event(ctx, "approved_route_scheduled", state="scheduled")


def _dispatch(ctx, body):
    if ctx.actor.startswith("dispatch:"):
        if ctx.sql(
            "SELECT grant_id FROM execution_dispatch_grants WHERE grant_id = ? AND transaction_id = ? AND line_id = ? "
            "AND expires_epoch > ? AND revoked_epoch IS NULL",
            (ctx.actor.removeprefix("dispatch:"), ctx.id, body.line_id, ctx.now),
        ).fetchone() is None:
            raise InventoryNotFound("Dispatch grant not found")
    else:
        require_admin(ctx)
    _require(ctx, "scheduled", "dispatched", "partially_delivered", "disputed")
    _reservation_open(ctx)
    _require_approvals(ctx)
    line = ctx.line(body.line_id)
    if line["voided"] or line["dispatched_epoch"] is not None:
        raise ExecutionConflict("Shipment is already dispatched or voided")
    term = ctx.terms["lines"][line["line_id"]]
    if not term["pickup_epoch"] <= ctx.now <= term["dispatch_by"]:
        raise ExecutionConflict("Current time is outside the approved pickup window")
    previous_delay = max((
        other["dispatched_epoch"] - ctx.terms["lines"][other["line_id"]]["pickup_epoch"]
        for other in ctx.lines if other["route_id"] == line["route_id"] and other["dispatched_epoch"] is not None
    ), default=0)
    if ctx.now < term["pickup_epoch"] + previous_delay:
        raise ExecutionConflict("An earlier pickup delayed this route")
    offset = ctx.now - term["pickup_epoch"]
    for other in ctx.lines:
        if other["route_id"] != line["route_id"] or other["voided"] or other["dispatched_epoch"] is not None:
            continue
        pending = ctx.terms["lines"][other["line_id"]]
        if pending["pickup_epoch"] + offset > pending["dispatch_by"]:
            raise ExecutionConflict("Dispatch delay would invalidate another pickup on the approved route")
    if any(
        other["route_id"] == line["route_id"] and other["dispatched_epoch"] is None
        and not other["voided"] and ctx.terms["lines"][other["line_id"]]["pickup_epoch"] < term["pickup_epoch"]
        for other in ctx.lines
    ):
        raise ExecutionConflict("An earlier pickup on this route is still pending")
    _live_inventory(ctx, [line])
    if line["source_kind"] == "transfer":
        if line["reserved_ticks"] != line["quantity_ticks"]:
            raise ExecutionConflict("Reservation is missing or incomplete")
        _inventory(ctx, line, line["source_product_id"], "release", line["reserved_ticks"], "dispatch_release", managed=True)
        _inventory(ctx, line, line["source_product_id"], "adjustment", -line["quantity_ticks"], "dispatch_stock")
    elif line["purchase_id"] is None:
        raise ExecutionConflict("Procurement team has not confirmed the expected purchase")
    ctx.sql(
        "UPDATE execution_lines SET reserved_ticks = 0, transit_ticks = quantity_ticks, dispatched_epoch = ? "
        "WHERE transaction_id = ? AND line_id = ?", (ctx.now, ctx.id, line["line_id"]),
    )
    from stockmesh.services.execution_handover import finance_entry

    finance_entry(ctx, line, "freight", line["freight_paise"])
    _event(ctx, "shipment_dispatched", {"line_id": line["line_id"]},
           "dispatched" if ctx.tx["state"] == "scheduled" else None)


def _void_undispatched(ctx):
    lines = [line for line in ctx.lines if line["dispatched_epoch"] is None and not line["voided"]]
    inventory_versions(ctx.db, ctx.connection, [
        line["source_product_id"] for line in lines if line["reserved_ticks"]
    ])
    for line in lines:
        if line["reserved_ticks"]:
            _inventory(ctx, line, line["source_product_id"], "release", line["reserved_ticks"], "void_release", managed=True)
        if line["purchase_id"]:
            ctx.sql("UPDATE incoming_purchases SET status = 'cancelled' WHERE purchase_id = ?", (line["purchase_id"],))
        ctx.sql("UPDATE execution_lines SET reserved_ticks = 0, voided = 1 WHERE transaction_id = ? AND line_id = ?",
                (ctx.id, line["line_id"]))
    if not any(line["dispatched_epoch"] is not None for line in ctx.lines):
        ctx.sql("DELETE FROM execution_claims WHERE transaction_id = ?", (ctx.id,))


def _cancel(ctx, _body):
    _require(ctx, *PRE_DISPATCH)
    if any(line["dispatched_epoch"] is not None for line in ctx.lines):
        raise ExecutionConflict("A dispatched shipment requires verified return or dispute resolution")
    _void_undispatched(ctx)
    _event(ctx, "group_cancelled_requires_fresh_procurement_and_routing",
           {"requires_complete_replan": True}, "cancelled")


def _complete(ctx, _body):
    require_admin(ctx)
    _require(ctx, "delivered")
    from stockmesh.services.execution_handover import finance_summary

    for line in ctx.lines:
        money = finance_summary(ctx, line["line_id"])
        if money["outstanding_paise"] or money["refund_due_paise"]:
            raise ExecutionConflict("Financial obligations and refunds must reconcile before completion")
    _event(ctx, "transaction_completed", state="completed")


def line_quantity(line, quantity):
    amount = ticks(quantity)
    if is_indivisible_unit(line["unit"]) and amount % 1000:
        raise ValueError("Quantity must be a whole number in this unit")
    return amount


def expire_transactions(db, *, now=None):
    from stockmesh.services.job_lease import acquire_job_lease, release_job_lease

    now = now_epoch() if now is None else now
    lease_owner = uuid4().hex
    job = "execution-expiration"
    if not acquire_job_lease(db, job, lease_owner, lease_seconds=120, now=now):
        return 0
    try:
        with db.connection() as connection:
            ids = db.execute(
                connection, "SELECT transaction_id FROM execution_transactions "
                "WHERE (state = 'awaiting_approval' AND approval_deadline <= ?) OR "
                "(state IN ('reserved','scheduled','dispatched','partially_delivered','disputed') AND reservation_expires <= ?) "
                "ORDER BY transaction_id", (now, now),
            ).fetchall()
        expired = 0
        for row in ids:
            with db.transaction() as connection:
                tx = load_transaction(db, connection, row["transaction_id"], ADMIN, lock=True)
                ctx = ExecutionContext(db, connection, tx, ADMIN, now, "expiry")
                pre_review = tx["state"] == "awaiting_approval" and now >= tx["approval_deadline"]
                elapsed = (tx["state"] in ACTIVE | {"reserved"} and tx["reservation_expires"] is not None
                           and now >= tx["reservation_expires"])
                if not (pre_review or elapsed) or not any(
                    line["dispatched_epoch"] is None and not line["voided"] for line in ctx.lines
                ):
                    continue
                _void_undispatched(ctx)
                if any(line["dispatched_epoch"] is not None for line in ctx.lines):
                    _event(ctx, "remaining_reservations_expired_after_partial_dispatch", {"requires_complete_replan": True})
                    from stockmesh.services.execution_handover import refresh_state

                    refresh_state(ctx)
                else:
                    _event(ctx, "reservation_or_approval_expired", state="expired")
                expired += 1
        return expired
    finally:
        release_job_lease(db, job, lease_owner)
