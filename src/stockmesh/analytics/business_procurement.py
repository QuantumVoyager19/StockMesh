from collections import defaultdict

from stockmesh.analytics.business_common import as_date, metric, number, quantity_metrics, ratio
from stockmesh.analytics.business_schemas import ReportRecord, Section
from stockmesh.services.execution_store import units


def procurement_report(lines, snapshots, verified, events, period, filters, shop):
    records, quantities = [], defaultdict(lambda: defaultdict(list))
    created_baskets = defaultdict(set)
    line_count = voided = expired = 0
    due_by_product = defaultdict(list)
    lead_seconds = []
    start, end = period.bounds
    for line in lines:
        if line["source_kind"] != "procurement" or shop is not None and line["destination_shop_id"] != shop:
            continue
        tx, line_id = line["transaction_id"], line["line_id"]
        plan = snapshots[tx]
        shipment = plan["shipment_by_id"].get(line_id, {})
        key = line["canonical_product_id"], line["unit"]
        created = start <= line["created_epoch"] < end
        handovers = [row for row in verified[tx, line_id] if row["event_type"] == "delivery_verified"]
        fulfilled = sum(row["detail"]["accepted_ticks"] for row in handovers)
        accepted_in_period = sum(row["detail"]["accepted_ticks"] for row in handovers if start <= row["occurred_epoch"] < end)
        if accepted_in_period:
            quantities["fulfilled"][key].append(units(accepted_in_period))
        expected = plan.get("lines", {}).get(line_id, {})
        due = expected.get("delivery_deadline", end) < end
        confirmations = [row["occurred_epoch"] for row in events.get(tx, [])
                         if row["event_type"] == "suppliers_confirmed_locally"]
        if created:
            line_count += 1
            voided += bool(line["voided"])
            quantities["proposed"][key].append(units(line["quantity_ticks"]))
            if confirmations:
                quantities["approved"][key].append(units(line["quantity_ticks"]))
            if confirmations and due:
                due_by_product[key].append((fulfilled, line["quantity_ticks"]))
            if not line["voided"]:
                created_baskets[tx, line["destination_shop_id"]].add(line_id)
        if accepted_in_period and handovers and confirmations and fulfilled == line["quantity_ticks"]:
            lead_seconds.append(max(row["occurred_epoch"] for row in handovers if row["detail"]["accepted_ticks"]) - min(confirmations))
        matched_quote = next((
            item for order in plan.get("procurement", {}).get("orders", [])
            if order["supplier_id"] == shipment.get("supplier_id")
            for item in order["products"] if item["quote"]["quote_id"] == shipment.get("supplier_quote_id")
        ), {})
        expiry = matched_quote.get("quote", {}).get("valid_until")
        is_expired = bool(expiry and as_date(expiry) < period.end)
        expired += is_expired and created
        records.append(ReportRecord(label=line["standard_name"], values={
            "transaction_id": tx, "shipment_id": line_id, "buyer_shop_id": line["destination_shop_id"],
            "product_id": key[0], "unit": key[1], "supplier_id": shipment.get("supplier_id"), "state": line["state"],
            "proposed": str(units(line["quantity_ticks"])), "fulfilled_in_period": str(units(accepted_in_period)),
            "locally_confirmed_by_period_end": bool(confirmations), "accepted_by_period_end": str(units(fulfilled)),
            "remaining_contract_quantity": str(units(line["quantity_ticks"] - fulfilled)),
            "proposed_merchandise_paise": line["product_paise"], "allocated_freight_paise": line["freight_paise"],
            "platform_paise": line["platform_paise"], "quotation_valid_until": expiry,
            "bulk_tier_count": len(matched_quote.get("applied_tiers", [])),
        }))
    comparable = []
    for (tx, buyer), selected in created_baskets.items():
        plan = snapshots[tx]
        expected = {key for key, row in plan.get("shipment_by_id", {}).items()
                    if row.get("recipient_shop_id") == buyer and row.get("source") == "procurement"}
        if not filters.supplier:
            for row in plan.get("procurement", {}).get("shortages", []):
                item = row["snapshot"]
                if item["shop_id"] != buyer or filters.product_id and item["canonical_product_id"] != filters.product_id:
                    continue
                if filters.category and not any(line["line_id"] in selected and line["canonical_product_id"] == item["canonical_product_id"]
                                                for line in lines):
                    continue
                stream = item["canonical_product_id"], item["unit"]
                quantities["required"][stream].append(number(row["remaining_after_proposed_transfers"]))
                quantities["unfulfilled"][stream].append(number(row["unfulfilled_quantity"]))
        if selected != expected:
            continue
        row = next((item for item in plan.get("procurement", {}).get("shops", []) if item["shop_id"] == buyer), None)
        if row and row["individual_landed_paise"] is not None and row["savings_paise"] is not None:
            independent, collective = row["individual_landed_paise"], row["landed_paise"]
            if independent - collective == row["savings_paise"]:
                comparable.append((independent, collective))
    metrics = [
        metric("voided_procurement_rate", "Voided proposal-line rate", ratio(voided, line_count), "ratio", "recorded",
               "execution_lines", "Voided lines ÷ procurement lines in created-window proposals. Includes buyer-side cancellation.",
               observed=voided, eligible=line_count, observation="planned procurement lines"),
        metric("supplier_cancellation_rate", "Supplier-caused cancellation rate", None, "ratio", "recorded", "execution_lines",
               "Requires a durable supplier-attributed cancellation reason."),
        metric("supplier_lead_time", "Mean verified supplier lead time", ratio(sum(lead_seconds), len(lead_seconds) * 3600),
               "hours", "recorded", "execution_events", "Local confirmation to complete acceptance of procurement shipments.",
               observed=len(lead_seconds), observation="fully accepted procurement lines"),
        metric("expired_quotes", "Quotation-linked lines past validity", expired, "count", "recorded", "execution_versions",
               "Created-cohort procurement lines whose frozen quotation validity ended before period end.",
               observed=expired, eligible=line_count, observation="procurement lines"),
        metric("realized_procurement_savings", "Realized procurement savings", None, "paise", "recorded",
               "execution_finance", "Requires a contemporaneous comparable actual alternative and verified external settlement."),
    ]
    for (product, unit), amounts in sorted(due_by_product.items()):
        received, ordered = map(sum, zip(*amounts))
        metrics.append(metric("supplier_fulfilment", "Supplier fulfilment by due product", ratio(received, ordered),
                              "ratio", "recorded", ("execution_lines", "execution_events"),
                              f"Accepted {unit} ÷ ordered {unit} for due, locally confirmed lines created in the period.",
                              observed=len(amounts), product_id=product, cohort_unit=unit, observation="due shipment lines"))
    independent, collective = (sum(values) for values in zip(*comparable)) if comparable else (None, None)
    for key, label, value in (
        ("independent_procurement", "Comparable independent procurement cost", independent),
        ("collective_procurement", "Comparable collective procurement cost", collective),
        ("procurement_savings", "Estimated procurement savings", independent - collective if comparable else None),
    ):
        metrics.append(metric(key, label, value, "paise", "projected", "execution_versions",
                              "Frozen Phase 3 whole-basket comparison. Uses equivalent fulfilled quantities and quoted delivery terms.",
                              observed=len(comparable), eligible=len(created_baskets), observation="buyer baskets",
                              partial=len(comparable) < len(created_baskets)))
    for key, label in (
        ("required", "Requirement after proposed redistribution"), ("proposed", "Proposed supplier purchases"),
        ("approved", "Supplier purchases confirmed locally"), ("fulfilled", "Supplier quantity accepted in period"),
        ("unfulfilled", "Projected remaining requirement"),
    ):
        metrics.extend(quantity_metrics(key, label, quantities[key], "recorded" if key in {"fulfilled", "approved"} else "projected",
                                        ("execution_events", "execution_versions"), "Product and standardized unit held constant."))
    return Section(name="procurement", metrics=metrics, records=records)
