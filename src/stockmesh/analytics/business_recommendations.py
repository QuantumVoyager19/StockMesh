from collections import defaultdict

from stockmesh.analytics.business_common import number
from stockmesh.analytics.business_schemas import Recommendation


def recommendations(inventory, unmet, lines, snapshots, procurement):
    output = []
    seen = set()
    missed_days = defaultdict(set)
    for row in unmet:
        missed_days[row["shop_product_id"]].add(row["day"])

    def add(values, action, priority, metric, evidence, quality, reference, benefit=None):
        key = values["shop_id"], values["product_id"], action
        if key not in seen:
            seen.add(key)
            output.append(Recommendation(
                shop_id=key[0], product_id=key[1], action=action, priority=priority,
                metric=metric, evidence=evidence, data_quality=quality, reference=reference, benefit_paise=benefit,
            ))

    inventories = {}
    for row in inventory.records:
        value = row.values
        if not value.get("unit"):
            continue
        inventories[value["shop_id"], value["product_id"]] = value
        provenance = str(value["provenance"])
        if value["freshness"] != "fresh":
            add(value, "Refresh the forecast and stock record", "medium", "fresh_coverage",
                f"Selected horizon status is {str(value['freshness']).replace('_', ' ')}.",
                provenance, "/dashboard")
        elif number(value["shortage"]) > 0:
            add(value, "Review replenishment before the forecast shortage", "high", "shortage",
                f"Latest reconciled forecast estimates a shortage of {value['shortage']} {value['unit']}.",
                provenance, "/dashboard/map")
        elif value["stock_class"] in {"dead", "slow"} and number(value["surplus"]) > 0:
            add(value, "Review redistribution of slow stock", "medium", "surplus",
                f"{value['surplus']} {value['unit']} transferable and no positive sale for {value['age_since_sale_days']} days.",
                provenance, "/dashboard/map")
            add(value, "Review replenishment and safety stock settings", "low", "blocked_capital",
                "The product has slow sales and transferable surplus. Check reorder settings against expected demand.",
                provenance, "/dashboard")
        days = len(missed_days[value["shop_product_id"]])
        if days >= 2:
            add(value, "Investigate recurring unmet demand", "high", "unmet_quantity",
                f"Unmet demand was recorded on {days} distinct days.", provenance, "/dashboard/map")

    delayed = defaultdict(set)
    for row in procurement.records:
        value = row.values
        if value["supplier_id"] and value["state"] in {"disputed", "failed", "returned"}:
            delayed[value["buyer_shop_id"], value["product_id"], value["supplier_id"]].add(value["transaction_id"])
    for (shop_id, product_id, supplier), groups in delayed.items():
        identity = inventories.get((shop_id, product_id))
        if identity and len(groups) >= 2:
            add(identity, "Review recurring supplier delivery exceptions", "medium", "supplier_fulfilment",
                f"Supplier {supplier} has {len(groups)} groups with a dispute, failure or return. Verify the causes.",
                str(identity["provenance"]), "/dashboard/analytics#procurement")

    for line in lines:
        if line["state"] not in {"proposed", "awaiting_approval", "reserved", "scheduled"} or line["voided"]:
            continue
        identity = inventories.get((line["destination_shop_id"], line["canonical_product_id"]))
        if not identity or identity["freshness"] != "fresh":
            continue
        plan = snapshots[line["transaction_id"]]
        route = next((item for item in plan.get("logistics", {}).get("routes", [])
                      if item["route_id"] == line["route_id"]), {})
        charge = next((item for item in route.get("charges", []) if item["shipment_id"] == line["line_id"]), {})
        baseline = charge.get("independent_paise")
        if baseline is not None and len(route.get("charges", [])) > 1 and baseline > charge["total_paise"]:
            add(identity, "Review the consolidated delivery proposal", "low", "logistics_savings",
                "The planned charge for this shipment is below its stored independent-delivery estimate.",
                str(identity["provenance"]), "/dashboard/map", baseline - charge["total_paise"])
        if line["source_kind"] == "procurement":
            comparison = next((item for item in plan.get("procurement", {}).get("shops", [])
                               if item["shop_id"] == identity["shop_id"]), {})
            savings = comparison.get("savings_paise")
            if savings is not None and savings > 0 and comparison.get("expected_profit_paise", 0) > 0:
                add(identity, "Review the collective procurement proposal", "medium", "procurement_savings",
                    "The saved whole-shop basket saves money against the equivalent individual quote and projects positive profit.",
                    str(identity["provenance"]), "/dashboard/map", savings)
    priority = {"high": 0, "medium": 1, "low": 2}
    return sorted(output, key=lambda item: (priority[item.priority], item.shop_id, item.product_id, item.action))
