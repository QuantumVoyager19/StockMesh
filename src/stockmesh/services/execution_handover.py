import hmac
import secrets
from uuid import uuid4

from stockmesh.services.execution import (
    ACTIVE, ExecutionContext, _event, _inventory, _require, line_quantity, now_epoch, require_admin,
)
from stockmesh.services.execution_store import (
    ADMIN, ExecutionConflict, digest, inventory_versions, load_lines, load_transaction, units,
)
from stockmesh.services.inventory import InventoryNotFound, receive_purchase


def issue_token(db, transaction_id, request, *, now=None):
    now = now_epoch() if now is None else now
    with db.transaction() as connection:
        tx = load_transaction(db, connection, transaction_id, ADMIN, lock=True)
        ctx = ExecutionContext(db, connection, tx, ADMIN, now, "issue")
        _require(ctx, *ACTIVE)
        line = ctx.line(request.line_id)
        _check_handover_line(line, request.purpose)
        raw = secrets.token_urlsafe(24)
        expires = now + 900
        token_hash = _token_hash(ctx, line, request.purpose, raw)
        ctx.sql(
            "INSERT INTO execution_tokens VALUES (?, ?, ?, ?, ?, 5, NULL) "
            "ON CONFLICT (transaction_id, line_id, purpose) DO UPDATE SET "
            "token_hash = excluded.token_hash, expires_epoch = excluded.expires_epoch, attempts_left = 5, used_epoch = NULL",
            (ctx.id, line["line_id"], request.purpose, token_hash, expires),
        )
        _event(ctx, "handover_token_issued", {"line_id": line["line_id"], "purpose": request.purpose, "expires_epoch": expires})
        return {"line_id": line["line_id"], "purpose": request.purpose,
                "verification_token": raw, "expires_epoch": expires}


def handle_handover(ctx, action, body):
    functions = {
        "deliver": _delivery, "return": _return, "dispute": _open_dispute_command,
        "resolve": _resolve_dispute, "settle": _settlement,
    }
    if action not in functions:
        raise ValueError("Unknown transaction command")
    return functions[action](ctx, body)


def _check_handover_line(line, purpose):
    remaining = line["transit_ticks"] + (line["held_ticks"] if purpose == "return" else 0)
    if line["dispatched_epoch"] is None or not remaining:
        raise ExecutionConflict("No dispatched quantity is available for this handover")


def _token_hash(ctx, line, purpose, raw):
    return digest((ctx.id, line["line_id"], purpose, raw))


def _consume_token(ctx, line, purpose, raw):
    row = ctx.sql(
        "SELECT * FROM execution_tokens WHERE transaction_id = ? AND line_id = ? AND purpose = ?",
        (ctx.id, line["line_id"], purpose),
    ).fetchone()
    if row is None or row["used_epoch"] is not None or row["expires_epoch"] <= ctx.now or not row["attempts_left"]:
        return "Verification token is invalid, expired, used, or exhausted"
    if not hmac.compare_digest(row["token_hash"], _token_hash(ctx, line, purpose, raw)):
        ctx.sql(
            "UPDATE execution_tokens SET attempts_left = attempts_left - 1 "
            "WHERE transaction_id = ? AND line_id = ? AND purpose = ?",
            (ctx.id, line["line_id"], purpose),
        )
        _event(ctx, "handover_token_failed", {"line_id": line["line_id"], "purpose": purpose})
        return "Verification token is invalid, expired, used, or exhausted"
    ctx.sql(
        "UPDATE execution_tokens SET used_epoch = ? WHERE transaction_id = ? AND line_id = ? AND purpose = ?",
        (ctx.now, ctx.id, line["line_id"], purpose),
    )
    return None


def _delivery(ctx, body):
    line = ctx.line(body.line_id)
    if ctx.shop != line["destination_shop_id"]:
        raise InventoryNotFound("Shipment line not found")
    _require(ctx, *ACTIVE)
    _check_handover_line(line, "delivery")
    if line["canonical_product_id"] != body.canonical_product_id:
        raise ExecutionConflict("Confirmed canonical product does not match the shipment")
    accepted, damaged, rejected, missing = (
        line_quantity(line, getattr(body, field)) for field in ("accepted", "damaged", "rejected", "missing")
    )
    held = damaged + rejected + missing
    if accepted + held > line["transit_ticks"]:
        raise ExecutionConflict("Handover exceeds the in-transit quantity")
    late = ctx.now > ctx.terms["lines"][line["line_id"]]["delivery_deadline"]
    if ctx.now < ctx.terms["lines"][line["line_id"]]["delivery_not_before"]:
        raise ExecutionConflict("The authorized delivery window has not started")
    if late and accepted:
        raise ExecutionConflict("Delivery window expired. Record discrepancies or verify a return")
    error = _consume_token(ctx, line, "delivery", body.token.get_secret_value())
    if error:
        return error
    if accepted:
        _verify_product(ctx, line, "destination")
        if line["purchase_id"] is not None:
            receive_purchase(
                ctx.db, line["purchase_id"], units(accepted), connection=ctx.connection, managed_receipt=True,
                idempotency_key=f"execution:{digest((ctx.id, line['line_id'], 'receive', ctx.key))}",
            )
        else:
            _inventory(ctx, line, line["destination_product_id"], "purchase", accepted, f"receive:{ctx.key}")
        old, new, total = line["accepted_ticks"], line["accepted_ticks"] + accepted, line["quantity_ticks"]
        for kind in ("product", "platform"):
            paise = line[f"{kind}_paise"]
            finance_entry(ctx, line, kind, paise * new // total - paise * old // total)
    ctx.sql(
        "UPDATE execution_lines SET transit_ticks = transit_ticks - ?, accepted_ticks = accepted_ticks + ?, "
        "held_ticks = held_ticks + ? WHERE transaction_id = ? AND line_id = ?",
        (accepted + held, accepted, held, ctx.id, line["line_id"]),
    )
    if held:
        category = "missing" if missing else "damaged" if damaged else "rejected"
        _open_dispute(ctx, line, category, "Discrepancy recorded at verified handover")
    _sync_purchase(ctx, line)
    _event(ctx, "delivery_verified", {
        "line_id": line["line_id"], "accepted_ticks": accepted, "damaged_ticks": damaged,
        "rejected_ticks": rejected, "missing_ticks": missing, "late": late, "batch_reference": body.batch_reference,
    })
    refresh_state(ctx)
    return None


def _return(ctx, body):
    line = ctx.line(body.line_id)
    authorized = ctx.actor == ADMIN if line["source_kind"] == "procurement" else ctx.shop == line["source_shop_id"]
    if not authorized:
        raise InventoryNotFound("Shipment line not found")
    _require(ctx, *ACTIVE)
    _check_handover_line(line, "return")
    if line["canonical_product_id"] != body.canonical_product_id:
        raise ExecutionConflict("Returned canonical product does not match the shipment")
    amount = line_quantity(line, body.quantity)
    from_held = min(line["held_ticks"], amount)
    from_transit = amount - from_held
    if from_transit > line["transit_ticks"]:
        raise ExecutionConflict("Return exceeds unresolved inventory")
    error = _consume_token(ctx, line, "return", body.token.get_secret_value())
    if error:
        return error
    if line["source_product_id"] and body.resalable:
        if ctx.now > ctx.terms["lines"][line["line_id"]]["delivery_deadline"]:
            raise ExecutionConflict("A return beyond its usable delivery window cannot re-enter saleable inventory")
        _verify_product(ctx, line, "source")
        _inventory(ctx, line, line["source_product_id"], "purchase", amount, f"verified_return:{ctx.key}")
    ctx.sql(
        "UPDATE execution_lines SET transit_ticks = transit_ticks - ?, held_ticks = held_ticks - ?, "
        "returned_ticks = returned_ticks + ? WHERE transaction_id = ? AND line_id = ?",
        (from_transit, from_held, amount, ctx.id, line["line_id"]),
    )
    _sync_purchase(ctx, line)
    _event(ctx, "return_verified", {
        "line_id": line["line_id"], "quantity_ticks": amount,
        "restocked": bool(body.resalable and line["source_product_id"]),
    })
    refresh_state(ctx)
    return None


def _sync_purchase(ctx, original):
    if original["purchase_id"] is None:
        return
    line = ctx.sql(
        "SELECT * FROM execution_lines WHERE transaction_id = ? AND line_id = ?", (ctx.id, original["line_id"]),
    ).fetchone()
    # Disputed or returned goods are no longer counted as expected receipts.
    collectible = line["accepted_ticks"] + line["transit_ticks"]
    if collectible == 0:
        ctx.sql("UPDATE incoming_purchases SET status = 'cancelled' WHERE purchase_id = ?", (line["purchase_id"],))
    else:
        status = "confirmed" if line["transit_ticks"] else (
            "received" if collectible == line["quantity_ticks"] else "cancelled"
        )
        ctx.sql("UPDATE incoming_purchases SET quantity_ordered = ?, status = ? WHERE purchase_id = ?",
                (units(collectible), status, line["purchase_id"]))


def _verify_product(ctx, line, role):
    product = line[f"{role}_product_id"]
    live = inventory_versions(ctx.db, ctx.connection, [product])[str(product)]
    original = ctx.terms["inventory_versions"][str(product)]
    if any(live[field] != original[field] for field in ("shop_id", "canonical_product_id", "unit")):
        raise ExecutionConflict("The destination inventory product identity changed")


def _open_dispute_command(ctx, body):
    line = ctx.line(body.line_id)
    if ctx.actor != ADMIN and ctx.shop not in {line["source_shop_id"], line["destination_shop_id"]}:
        raise InventoryNotFound("Shipment line not found")
    _require(ctx, *ACTIVE)
    if line["dispatched_epoch"] is None:
        raise ExecutionConflict("Disputes require a dispatched shipment")
    _open_dispute(ctx, line, body.category, body.evidence)
    refresh_state(ctx)


def _open_dispute(ctx, line, category, evidence):
    dispute_id = uuid4().hex
    ctx.sql(
        "INSERT INTO execution_disputes VALUES (?, ?, ?, ?, ?, ?, NULL)",
        (dispute_id, ctx.id, line["line_id"], category, ctx.actor, ctx.now),
    )
    _event(ctx, "dispute_opened", {"line_id": line["line_id"], "dispute_id": dispute_id,
                                   "category": category, "evidence": evidence})


def _resolve_dispute(ctx, body):
    require_admin(ctx)
    _require(ctx, "disputed")
    dispute = ctx.sql(
        "SELECT * FROM execution_disputes WHERE transaction_id = ? AND dispute_id = ? AND resolved_epoch IS NULL",
        (ctx.id, body.dispute_id),
    ).fetchone()
    if dispute is None:
        raise InventoryNotFound("Open dispute not found")
    line = ctx.line(dispute["line_id"])
    loss = line_quantity(line, body.lost_quantity)
    if loss > line["transit_ticks"] + line["held_ticks"]:
        raise ExecutionConflict("Documented loss exceeds unresolved inventory")
    from_held = min(line["held_ticks"], loss)
    if line["held_ticks"] > from_held:
        raise ExecutionConflict("Resolve the held quantity through a verified return or documented loss")
    if loss:
        ctx.sql(
            "UPDATE execution_lines SET transit_ticks = transit_ticks - ?, held_ticks = held_ticks - ?, "
            "lost_ticks = lost_ticks + ? WHERE transaction_id = ? AND line_id = ?",
            (loss - from_held, from_held, loss, ctx.id, line["line_id"]),
        )
        _sync_purchase(ctx, line)
    ctx.sql("UPDATE execution_disputes SET resolved_epoch = ? WHERE dispute_id = ?", (ctx.now, body.dispute_id))
    _event(ctx, "dispute_resolved", {"line_id": line["line_id"], "dispute_id": body.dispute_id,
                                     "lost_ticks": loss, "resolution": body.resolution})
    refresh_state(ctx)


def refresh_state(ctx):
    lines = [line for line in load_lines(ctx.db, ctx.connection, ctx.id) if not line["voided"]]
    if not lines:
        return
    open_dispute = ctx.sql(
        "SELECT dispute_id FROM execution_disputes WHERE transaction_id = ? AND resolved_epoch IS NULL",
        (ctx.id,),
    ).fetchone()
    pending = any(line["dispatched_epoch"] is None or line["transit_ticks"] for line in lines)
    accounted = any(line["accepted_ticks"] or line["returned_ticks"] or line["lost_ticks"] for line in lines)
    if open_dispute or any(line["held_ticks"] for line in lines):
        new = "disputed"
    elif pending:
        new = "partially_delivered" if accounted else "dispatched"
    elif any(line["accepted_ticks"] for line in lines):
        new = "delivered"
    elif any(line["returned_ticks"] for line in lines):
        new = "returned"
    else:
        new = "failed"
    if ctx.tx["state"] != new:
        _event(ctx, "fulfilment_state_reconciled", state=new)


def finance_entry(ctx, line, kind, amount):
    if not amount and kind != "payment_failed":
        return
    ctx.sql(
        "INSERT INTO execution_finance VALUES (?, ?, ?, ?, ?, ?)",
        (uuid4().hex, ctx.id, line["line_id"], kind, amount, ctx.now),
    )


def finance_summary(ctx, line_id):
    rows = ctx.sql(
        "SELECT kind, SUM(amount_paise) AS total, COUNT(*) AS entries FROM execution_finance "
        "WHERE transaction_id = ? AND line_id = ? GROUP BY kind",
        (ctx.id, line_id),
    ).fetchall()
    amounts = {row["kind"]: int(row["total"]) for row in rows}
    gross = sum(amounts.get(kind, 0) for kind in ("product", "freight", "platform"))
    obligation = gross - amounts.get("credit", 0)
    paid = amounts.get("payment", 0) - amounts.get("refund", 0)
    if amounts.get("refund") and not paid and not obligation:
        status = "refunded"
    elif paid >= obligation and gross:
        status = "paid"
    elif paid:
        status = "partially_paid"
    elif "payment_failed" in amounts:
        status = "failed"
    else:
        status = "pending"
    return {
        "obligations_paise": obligation, "amount_paid_paise": paid,
        "outstanding_paise": max(0, obligation - paid), "refund_due_paise": max(0, paid - obligation),
        "accrued_product_paise": amounts.get("product", 0), "incurred_logistics_paise": amounts.get("freight", 0),
        "charged_platform_paise": amounts.get("platform", 0), "credited_paise": amounts.get("credit", 0),
        "refunded_paise": amounts.get("refund", 0),
        "payment_status": status,
    }


def _settlement(ctx, body):
    line = ctx.line(body.line_id)
    if ctx.actor != ADMIN and (
        ctx.shop != line["destination_shop_id"] or body.operation not in {"payment", "payment_failed"}
    ):
        raise InventoryNotFound("Settlement operation is not available")
    _require(ctx, "dispatched", "partially_delivered", "delivered", "disputed", "returned", "failed", "completed")
    if line["dispatched_epoch"] is None:
        raise ExecutionConflict("Shipment has no executed obligations")
    if ctx.tx["state"] == "completed" and body.operation not in {"credit", "refund"}:
        raise ExecutionConflict("Completed transactions only accept authorized compensating entries")
    balance = finance_summary(ctx, line["line_id"])
    limit = {
        "payment": balance["outstanding_paise"],
        "payment_failed": 0,
        "credit": balance["obligations_paise"],
        "refund": balance["refund_due_paise"],
    }[body.operation]
    if body.amount_paise > limit:
        raise ExecutionConflict("Settlement amount exceeds the reconciled balance")
    finance_entry(ctx, line, body.operation, body.amount_paise)
    _event(ctx, "simulated_settlement_recorded", {
        "line_id": line["line_id"], "kind": body.operation, "amount_paise": body.amount_paise,
        "reference": body.reference,
    })
