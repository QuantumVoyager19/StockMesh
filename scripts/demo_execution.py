"""Run the synthetic pending-approval to settlement lifecycle in disposable SQLite."""

import argparse
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time
from unittest.mock import patch

from stockmesh.api.execution_schemas import ApprovalRequest, DeliveryRequest, LineRequest, ProposalRequest, SettlementRequest, TokenRequest
from stockmesh.db.database import Database
from stockmesh.optimization.graph import build_business_graph
from stockmesh.services.analysis import analyze_network_inventory
from stockmesh.services.execution import execute
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN, inventory_versions, units
from stockmesh.services.execution_views import audit_history, transaction_view


def proposal_request(network, now):
    from benchmark_logistics import scenario

    payload = scenario(network, start_date=date.today())
    payload["planning_start"] = datetime.fromtimestamp(now + 120, timezone(timedelta(hours=5, minutes=30)))
    return ProposalRequest.model_validate({
        "planning": payload, "approval_deadline": datetime.fromtimestamp(now + 90, timezone.utc),
        "payment_terms": "Synthetic demonstration only. Simulated paise settlement after verified receipt.",
    })


def run(db, request, now):
    network = analyze_network_inventory(db)
    _, candidates = build_business_graph(network, request.planning.procurement.allocation.policy)
    result = create_proposal(db, request, "demo-propose", now)
    transaction_id = result["transaction_id"]

    def command(action, body=None, *, actor=ADMIN, selected_time=now, suffix=""):
        return execute(db, transaction_id, actor, action, body, f"demo-{action}-{suffix}", now=selected_time)

    def view():
        with db.connection() as connection:
            return transaction_view(db, connection, transaction_id, ADMIN)

    initial = view()
    shops = sorted({shop for line in initial.lines for shop in (line.source_shop_id, line.destination_shop_id) if shop})
    with db.connection() as connection:
        product_ids = [
            row["shop_product_id"] for row in db.execute(
                connection, "SELECT shop_product_id FROM execution_participants p "
                "JOIN shop_products s ON s.shop_id = p.shop_id WHERE p.transaction_id = ?", (transaction_id,),
            ).fetchall()
        ]
        before = inventory_versions(db, connection, product_ids, lock=False)
    for shop in shops:
        command("approve", ApprovalRequest(version=1, decision="approved"), actor=f"shop:{shop}", suffix=str(shop))
    command("reserve")
    reserved = view()
    command("confirm-suppliers")
    command("schedule")
    lines = sorted(view().lines, key=lambda item: (item.pickup_epoch, item.line_id))
    for line in lines:
        command("dispatch", LineRequest(line_id=line.line_id), selected_time=line.pickup_epoch, suffix=line.line_id)
    in_transit = view()
    for line in lines:
        token = issue_token(db, transaction_id, TokenRequest(line_id=line.line_id, purpose="delivery"), now=line.delivery_epoch)
        command("deliver", DeliveryRequest(
            line_id=line.line_id, token=token["verification_token"], canonical_product_id=line.canonical_product_id,
            received=line.quantity, accepted=line.quantity, batch_reference="synthetic-demo",
        ), actor=f"shop:{line.destination_shop_id}", selected_time=line.delivery_epoch, suffix=line.line_id)
    last = max(line.delivery_epoch for line in lines)
    for line in view().lines:
        command("settle", SettlementRequest(
            line_id=line.line_id, operation="payment", amount_paise=line.outstanding_paise,
            reference=f"simulated:{line.line_id}",
        ), selected_time=last, suffix=line.line_id)
    command("complete", selected_time=last)
    final = view()
    with db.connection() as connection:
        after = inventory_versions(db, connection, product_ids, lock=False)
    with db.connection() as connection:
        movement_totals = {}
        for product_id, original in before.items():
            current = after[product_id]
            if current["current_stock"] != original["current_stock"]:
                row = db.execute(connection, "SELECT canonical_product_id, shop_id FROM shop_products WHERE shop_product_id = ?",
                                 (int(product_id),)).fetchone()
                movement_totals[f"shop:{row['shop_id']}:product:{row['canonical_product_id']}"] = {
                    "before": units(original["current_stock"]), "after": units(current["current_stock"]),
                    "change": units(current["current_stock"] - original["current_stock"]),
                }
    delta = sum(units(after[key]["current_stock"] - value["current_stock"]) for key, value in before.items())
    received_external = sum(line.accepted for line in final.lines if line.source_kind == "procurement")
    charged, paid = sum(line.obligations_paise for line in final.lines), sum(line.amount_paid_paise for line in final.lines)
    assert final.state == "completed"
    assert delta == received_external
    assert all(not line.in_transit and not line.reserved for line in final.lines)
    assert charged == paid and sum(line.outstanding_paise for line in final.lines) == 0
    return {
        "data": "synthetic", "transaction_id": transaction_id, "phase_1_candidates": len(candidates.candidates),
        "transfer_and_procurement_quantities": {
            kind: sum(line.quantity for line in final.lines if line.source_kind == kind)
            for kind in sorted({line.source_kind for line in final.lines})
        },
        "routes": len({line.route_id for line in final.lines}),
        "independent_shop_approvals": shops, "reserved_quantity": sum(line.reserved for line in reserved.lines),
        "in_transit_after_dispatch": sum(line.in_transit for line in in_transit.lines),
        "inventory_changes": movement_totals,
        "inventory_delta_matches_procurement_receipts": delta,
        "obligations_paise": charged, "simulated_paid_paise": paid,
        "outstanding_paise": 0, "final_state": final.state,
        "audit_history": [event.event_type for event in audit_history(db, transaction_id, ADMIN)],
    }


def main():
    import benchmark_allocation

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--temp-parent", type=Path, default=Path.cwd())
    args = parser.parse_args()
    with TemporaryDirectory(prefix="stockmesh-execution-", dir=args.temp_parent) as temporary:
        directory = Path(temporary)
        with patch.object(benchmark_allocation, "ANCHOR", date.today()):
            benchmark_allocation.load_pune_network(directory)
        db = Database(f"sqlite:///{(directory / 'benchmark.sqlite').as_posix()}")
        with patch("stockmesh.services.analysis._load_model", return_value=(None, "moving_average")):
            now = int(time())
            request = proposal_request(analyze_network_inventory(db), now)
            print(json.dumps(run(db, request, now), default=str, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
