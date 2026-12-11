from collections import defaultdict

from stockmesh.analytics.business_common import ZERO, metric, number, paise, ratio, trend, utc
from stockmesh.analytics.business_schemas import ReportRecord, Section
from stockmesh.services.execution_store import units


FINANCE = "execution_finance"


def reconcile(amounts):
    gross = sum(amounts.get(kind, 0) for kind in ("product", "freight", "platform"))
    obligations = gross - amounts.get("credit", 0)
    paid = amounts.get("payment", 0) - amounts.get("refund", 0)
    return obligations, paid, max(0, obligations - paid), max(0, paid - obligations)


def finance_report(lines, snapshots, balances, flows, days, events, period, filters, shop, retail):
    sums = defaultdict(int)
    records, payment_days = [], []
    projection = []
    completions = {
        transaction for transaction, items in events.items()
        if any(event["event_type"] == "transaction_completed" and period.start <= utc(event["occurred_epoch"]).date()
               for event in items)
    }
    for line in lines:
        key = line["transaction_id"], line["line_id"]
        amounts, flow = balances.get(key, {}), flows.get(key, {})
        buyer = shop is None or shop == line["destination_shop_id"]
        seller = shop is None or shop == line["source_shop_id"]
        obligations, paid, due, refund_due = reconcile(amounts)
        if buyer:
            sums["buyer_lines"] += 1
            sums["obligations"] += obligations
            sums["outstanding"] += due
            sums["refund_due"] += refund_due
            sums["settled"] += flow.get("payment", 0) - flow.get("refund", 0)
            for kind in ("freight", "platform", "refund", "credit"):
                sums[kind] += flow.get(kind, 0)
            for day, kind, amount in days.get(key, []):
                if kind in {"payment", "refund"}:
                    payment_days.append((day, amount if kind == "payment" else -amount))
        terms = snapshots.get(key[0], {})
        frozen = terms.get("lines", {}).get(key[1], {})
        created = period.start <= utc(line["created_epoch"]).date() <= period.end
        group_completed = key[0] in completions
        product = amounts.get("product", 0)
        if not line["voided"] and line["state"] in {
            "reserved", "scheduled", "dispatched", "partially_delivered", "delivered", "completed", "disputed", "returned",
        } and created:
            sums["approved"] += line["product_paise"] + (line["freight_paise"] + line["platform_paise"] if buyer else 0)
        if line["source_kind"] == "transfer":
            sums["b2b_value"] += flow.get("product", 0)
            if seller:
                if group_completed:
                    sums["completed_revenue"] += product
                    sums["eligible_recovery"] += bool(product)
                    if product and not due and not refund_due and not amounts.get("credit") and not amounts.get("refund"):
                        sums["recovered"] += product
                        sums["known_recovery"] += 1
                    costs = terms.get("inventory_versions", {}).get(str(line["source_product_id"]), {})
                    cost = costs.get("procurement_cost")
                    if product and cost is not None:
                        sums["estimated_gross"] += product - paise(number(cost) * units(line["accepted_ticks"]))
                        sums["known_gross"] += 1
            if buyer:
                sums["buyer_transfer"] += flow.get("product", 0)
            if buyer and created and frozen.get("buyer_margin") is not None and not line["voided"]:
                projection.append(number(frozen["buyer_margin"]))
        elif buyer:
            sums["procurement"] += flow.get("product", 0)
        if amounts or flow:
            records.append(ReportRecord(label=line["standard_name"], values={
                "transaction_id": key[0], "shipment_id": key[1], "kind": line["source_kind"],
                "product_id": line["canonical_product_id"], "status": line["state"],
                "posted_product_paise": product,
                **({
                    "posted_freight_paise": amounts.get("freight", 0), "posted_platform_paise": amounts.get("platform", 0),
                    "gross_payments_paise": amounts.get("payment", 0), "credit_paise": amounts.get("credit", 0),
                    "refund_paise": amounts.get("refund", 0), "obligations_paise": obligations,
                    "settled_paise": paid, "outstanding_paise": due, "refund_due_paise": refund_due,
                } if buyer else {}),
            }))

    def money(key, label, description, basis="recorded", source=FINANCE, **kwargs):
        paid_scope = {"obligations", "outstanding", "refund_due", "settled", "freight", "platform", "refund", "credit"}
        private = key in paid_scope and shop is not None and not sums["buyer_lines"]
        return metric(key, label, None if private else sums[key], "paise", basis, source, description,
                      reason=("Settlement and freight details require the receiving shop scope" if records else
                              "No receiving shipment lines qualify for this report") if private else None,
                      observed=len(records), observation="shipment lines with ledger entries", **kwargs)

    metrics = [
        money("b2b_value", "B2B transfer value", "Posted transfer-product debits during the window. Counted once per shipment line."),
        money("completed_revenue", "Completed supplying-shop transfer revenue",
              "Gross product charges on transfer groups completed in the window. Internal redistribution value at network scope."),
        money("buyer_transfer", "Stock purchased from peers", "Period product amounts for lines where the shop is the receiver."),
        money("approved", "Approved face value of proposal terms",
              "Frozen full product, freight and fees for qualifying proposals created in the period; excludes voided lines.",
              "projected", "execution_lines"),
        money("obligations", "Posted payment obligations", "Through period end: product + freight + platform − credits."),
        money("outstanding", "Outstanding obligations", "Through period end: total per-line positive balances after net payments."),
        money("refund_due", "Refunds due", "Through period end: total per-line overpayments after credits."),
        money("settled", "Net payments recorded", "Payments minus refunds posted within the period. Phase 5 payment confirmations are simulated."),
        money("procurement", "Posted external procurement product cost", "Period procurement product charges. Each receipt is counted once."),
        money("freight", "Posted transportation expenses", "Phase 5 freight posted at dispatch. The ledger records the agreed allocation."),
        money("platform", "Posted platform fees", "Period platform charges accrued on accepted stock."),
        money("refund", "Refunds recorded", "Refunds posted within the period; part of the net payments calculation."),
        money("credit", "Credits and adjustments", "Credits posted within the period; credited amounts are not attributed to individual charge types."),
        metric("capital_recovered", "Product proceeds on settled transfers", sums["recovered"] if sums["known_recovery"] else None,
               "paise", "recorded", FINANCE, "Transfer product charges for completed, fully settled lines without refunds or credits.",
               observed=sums["known_recovery"], eligible=sums["eligible_recovery"], observation="completed supplying lines",
               partial=sums["known_recovery"] < sums["eligible_recovery"]),
        metric("seller_gross_estimate", "Supplying gross margin amount at catalogue cost",
               sums["estimated_gross"] if sums["known_gross"] else None, "paise", "estimated",
               (FINANCE, "execution_versions"), "Gross transfer product charge less accepted quantity × frozen catalogue cost.",
               observed=sums["known_gross"], eligible=sums["eligible_recovery"], observation="completed supplying lines",
               partial=sums["known_gross"] < sums["eligible_recovery"]),
        metric("buyer_projected_retail_margin", "Projected buyer retail margin", ratio(sum(projection, ZERO), len(projection)),
               "ratio", "projected", "execution_versions", "Mean frozen receiving margin per proposed transfer line.",
               observed=len(projection)),
        metric("realized_seller_margin", "Realized supplying margin at acquisition cost", None, "paise", "recorded",
               (FINANCE, "inventory_movements"), "An attributable lot acquisition cost is required."),
        metric("realized_buyer_margin", "Realized retail margin on redistributed stock", None, "paise", "recorded",
               ("historical_sales", FINANCE), "Requires retail sale-to-receipt matching and acquisition costs.",
               reason="Sales records contain no receipt or lot reference"),
        retail,
    ]
    charts = [trend("net_payments_trend", "Net payments", "paise", FINANCE, payment_days, period,
                    filters.interval, missing_zero=True)] if shop is None or sums["buyer_lines"] else []
    return Section(name="finance", metrics=metrics, records=records, trends=charts)
