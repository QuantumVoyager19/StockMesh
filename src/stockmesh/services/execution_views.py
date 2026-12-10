import json
from decimal import Decimal

from stockmesh.api.execution_schemas import AuditEvent, LineView, TransactionView
from stockmesh.services.execution import ExecutionContext
from stockmesh.services.execution_handover import finance_summary
from stockmesh.services.execution_store import ADMIN, load_transaction, shop_actor, snapshot, units


def transaction_view(db, connection, transaction_id, actor):
    tx = load_transaction(db, connection, transaction_id, actor)
    ctx = ExecutionContext(db, connection, tx, actor, 0, "read")
    lines = []
    for line in ctx.lines:
        buyer = ctx.shop == line["destination_shop_id"] or actor == ADMIN
        supplier = ctx.shop == line["source_shop_id"]
        if not buyer and not supplier:
            continue
        term = ctx.terms["lines"][line["line_id"]]
        margin = term["buyer_margin"] if buyer else term["seller_margin"]
        financial = finance_summary(ctx, line["line_id"])
        if not buyer:
            financial = {
                key: value if key == "accrued_product_paise" else None for key, value in financial.items()
            }
        lines.append(LineView(
            line_id=line["line_id"], route_id=line["route_id"], source_kind=line["source_kind"],
            source_shop_id=line["source_shop_id"], destination_shop_id=line["destination_shop_id"],
            canonical_product_id=line["canonical_product_id"], unit=line["unit"],
            quantity=units(line["quantity_ticks"]), reserved=units(line["reserved_ticks"]),
            in_transit=units(line["transit_ticks"]), accepted=units(line["accepted_ticks"]),
            held=units(line["held_ticks"]), returned=units(line["returned_ticks"]), lost=units(line["lost_ticks"]),
            shipment_status=_shipment_state(line, tx), purchase_id=line["purchase_id"] if buyer else None,
            product_paise=line["product_paise"], freight_paise=line["freight_paise"] if buyer else None,
            platform_paise=line["platform_paise"] if buyer else None,
            own_expected_margin=Decimal(margin) if margin is not None else None,
            pickup_epoch=term["pickup_epoch"], delivery_epoch=term["delivery_epoch"],
            **financial,
        ))
    approvals = {
        row["shop_id"]: row["decision"] for row in ctx.sql(
            "SELECT shop_id, decision FROM execution_approvals WHERE transaction_id = ? AND version = ?",
            (transaction_id, tx["version"]),
        ).fetchall() if actor == ADMIN or row["shop_id"] == ctx.shop
    }
    return TransactionView(
        transaction_id=transaction_id, state=tx["state"], version=tx["version"],
        approval_deadline=tx["approval_deadline"], reservation_expires=tx["reservation_expires"],
        payment_terms=ctx.terms["payment_terms"], suppliers_confirmed=bool(tx["suppliers_confirmed"]),
        lines=lines, approvals=approvals, recommendation_hash=tx["recommendation_hash"],
    )


def _shipment_state(line, tx):
    if line["voided"]:
        return "voided"
    if line["held_ticks"]:
        return "disputed"
    if line["transit_ticks"]:
        return "partially_delivered" if line["accepted_ticks"] else "in_transit"
    if line["accepted_ticks"]:
        return "delivered"
    if line["returned_ticks"]:
        return "returned"
    if line["lost_ticks"]:
        return "loss_reconciled"
    if tx["state"] in {"scheduled", "dispatched", "partially_delivered", "disputed"}:
        return "scheduled"
    return "reserved" if line["reserved_ticks"] else "proposed"


def list_transactions(db, actor, limit):
    with db.connection() as connection:
        if actor == ADMIN:
            rows = db.execute(
                connection, "SELECT transaction_id FROM execution_transactions ORDER BY created_epoch DESC, transaction_id LIMIT ?",
                (limit,),
            ).fetchall()
        else:
            rows = db.execute(
                connection, "SELECT t.transaction_id FROM execution_transactions t JOIN execution_participants p "
                "ON p.transaction_id = t.transaction_id WHERE p.shop_id = ? "
                "ORDER BY t.created_epoch DESC, t.transaction_id LIMIT ?", (shop_actor(actor), limit),
            ).fetchall()
        return [transaction_view(db, connection, row["transaction_id"], actor) for row in rows]


def audit_history(db, transaction_id, actor):
    with db.connection() as connection:
        view = transaction_view(db, connection, transaction_id, actor)
        buyers = {line.line_id for line in view.lines if line.destination_shop_id == shop_actor(actor)}
        visible = {line.line_id for line in view.lines}
        rows = db.execute(
            connection, "SELECT * FROM execution_events WHERE transaction_id = ? ORDER BY sequence", (transaction_id,),
        ).fetchall()
        result = []
        for row in rows:
            detail = json.loads(row["detail"])
            line_id = detail.get("line_id")
            if actor != ADMIN:
                if line_id and line_id not in visible:
                    continue
                if row["event_type"] == "simulated_settlement_recorded" and line_id not in buyers:
                    continue
                if row["event_type"] in {"shop_approved", "proposal_rejected"} and row["actor"] != actor:
                    continue
                detail = {key: value for key, value in detail.items() if key not in {"evidence", "resolution", "reference"}}
            result.append(AuditEvent(
                sequence=row["sequence"], actor=row["actor"], event_type=row["event_type"],
                from_state=row["from_state"], to_state=row["to_state"], occurred_epoch=row["occurred_epoch"],
                detail=detail,
            ))
        return result


def admin_snapshot(db, transaction_id):
    with db.connection() as connection:
        tx = load_transaction(db, connection, transaction_id, ADMIN)
        return snapshot(db, connection, tx)
