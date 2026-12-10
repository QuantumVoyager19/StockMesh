from collections import defaultdict
from math import ceil

from stockmesh.analytics.business_common import ZERO, as_date, metric, number, paise, product_unit, quantity_metrics, ratio
from stockmesh.analytics.business_schemas import ReportRecord, Section
from stockmesh.preprocessing.units import normalize_unit


STOCK = "inventory"
SNAPSHOT = "geo_analytics"
MOVEMENTS = "inventory_movements"


def forecast_freshness(row, today):
    if row["captured_epoch"] is None:
        return "missing"
    if row["freshness"] != "fresh":
        return row["freshness"]
    age = (today - as_date(row["as_of_date"])).days
    if age < 0 or age > 2:
        return "stale"
    keys = (("current_stock", "stock"), ("reserved_stock", "reserved"), ("outstanding_backorders", "backorders"))
    if row["movement_version"] != row["current_version"] or any(
        row[current] is None or abs(number(row[current]) - number(row[saved])) > number("0.000001")
        for current, saved in keys
    ):
        return "inventory_changed"
    return "fresh"


def classify_age(history, as_of, filters):
    if not history:
        return None, None
    first_day = as_date(history["first_day"])
    last_day = as_date(history["last_positive"]) if history["last_positive"] else None
    days = (as_of - last_day).days if last_day else (as_of - first_day).days
    if last_day and days < filters.slow_days:
        return "active", days
    if (as_of - first_day).days < filters.slow_days or history["observed_days"] < ceil(filters.slow_days * .8):
        return None, None
    if days >= filters.dead_days and history["observed_days"] >= ceil(filters.dead_days * .8):
        return "dead", days
    return "slow", days


def inventory_report(products, activity, custody, filters, today, period):
    histories, movements, incoming = activity
    quantities = defaultdict(lambda: defaultdict(list))
    records = []
    values = blocked = valued = classified = fresh_count = waste_events = 0
    turnover_sales = turnover_stock = ZERO
    tracked = 0
    wastage_rates = []
    current = 0
    for row in products:
        key = row["shop_product_id"]
        identity = product_unit(row)
        if identity is None:
            records.append(ReportRecord(label=row["standard_name"], values={"shop_id": row["shop_id"],
                                        "product_id": row["canonical_product_id"], "issue": "Unsupported inventory unit"}))
            continue
        product, unit = identity
        movement = movements.get(key)
        in_stock = row["current_stock"] is not None
        if in_stock:
            stock, reserved = number(row["current_stock"]), number(row["reserved_stock"])
            current += 1
            quantities["on_hand"][product, unit].append(stock)
            quantities["available"][product, unit].append(stock - reserved)
            quantities["reserved"][product, unit].append(reserved)
        else:
            stock = reserved = None
        cost = row["procurement_cost"]
        value = paise(stock * number(cost)) if in_stock and cost is not None else None
        if value is not None:
            values += value
            valued += 1
        age, elapsed = classify_age(histories.get(key), period.end, filters)
        if stock and age and period.end == today:
            classified += 1
            if age in {"dead", "slow"}:
                quantities[age][product, unit].append(stock)
                if value is not None:
                    blocked += value
        else:
            age = elapsed = None
        if key in incoming:
            quantities["incoming"][product, unit].append(number(incoming[key]["incoming"]))
        freshness = forecast_freshness(row, today)
        days_cover = safety_cover = severity = None
        if freshness == "fresh":
            predicted, shortage = number(row["predicted"]), number(row["shortage"])
            available = stock - reserved
            safety = max(ZERO, number(row["target_inventory"]) - predicted)
            days_cover = ratio(available * filters.horizon, predicted)
            safety_cover = ratio(available, safety)
            severity = ratio(shortage, number(row["target_inventory"]))
            quantities["surplus"][product, unit].append(number(row["transferable"]))
            quantities["shortage"][product, unit].append(shortage)
            fresh_count += 1
        wastage_rate = turnover = None
        if movement:
            waste = number(movement["waste"])
            quantities["waste"][product, unit].append(waste)
            waste_events += movement["waste_events"]
            if stock is not None and movement["opening_anchor"] and abs(number(movement["net"]) - stock) < number("0.000001"):
                opening, closing = number(movement["opening"]), number(movement["closing"])
                if opening >= 0 and closing >= 0:
                    average = (opening + closing) / 2
                    wastage_rate = ratio(waste, opening + number(movement["inflow"]))
                    ledger_sales = number(movement["ledger_sales"])
                    turnover = ratio(ledger_sales, average)
                    if cost is not None and average:
                        turnover_sales += ledger_sales * number(cost)
                        turnover_stock += average * number(cost)
                        tracked += 1
                    if wastage_rate is not None:
                        wastage_rates.append(wastage_rate)
        records.append(ReportRecord(label=row["standard_name"], values={
            "shop_id": row["shop_id"], "shop": row["name"], "shop_product_id": key, "product_id": product, "unit": unit,
            "on_hand": str(stock) if stock is not None else None, "inventory_value_paise": value,
            "reserved": str(reserved) if reserved is not None else None, "stock_class": age, "age_since_sale_days": elapsed,
            "freshness": freshness, "shortage": str(row["shortage"]) if freshness == "fresh" else None,
            "surplus": str(row["transferable"]) if freshness == "fresh" else None,
            "days_of_coverage": str(days_cover) if days_cover is not None else None,
            "safety_stock_coverage": str(safety_cover) if safety_cover is not None else None,
            "shortage_severity": str(severity) if severity is not None else None,
            "turnover": str(turnover) if turnover is not None else None,
            "wastage_rate": str(wastage_rate) if wastage_rate is not None else None,
            "provenance": row["provenance"] or "unknown_stock_origin",
        }))
    for row in custody:
        key = row["canonical_product_id"], normalize_unit(row["unit"])
        quantities["in_transit"][key].append(number(row["transit_ticks"]) / 1000)
        quantities["held"][key].append(number(row["held_ticks"]) / 1000)
        quantities["execution_reserved"][key].append(number(row["reserved_ticks"]) / 1000)
    count = len(products)
    metrics = [
        metric("valuation", "Current inventory valuation", values if valued else None, "paise", "estimated", (STOCK, "shop_products"),
               "On-hand × current catalogue procurement price, rounded to paise per product. Replacement-cost proxy.",
               observed=valued, eligible=count, observation="shop products", partial=valued < count),
        metric("blocked_capital", "Capital in slow and dead stock", blocked if classified else None, "paise", "estimated",
               (STOCK, "historical_sales"), "Current catalogue valuation of classified slow or dead on-hand stock.",
               observed=classified, eligible=current, observation="shop products", partial=classified < current),
        metric("inventory_turnover", "Period stock turnover by value", ratio(turnover_sales, turnover_stock),
               "turns", "estimated", (MOVEMENTS, "shop_products"),
               "Sale movements ÷ average opening and closing stock, both weighted at current catalogue cost. Reconciled ledger only.",
               observed=tracked, eligible=count, observation="shop products", partial=tracked < count),
        metric("waste_events", "Recorded waste movements", waste_events, "events", "recorded", MOVEMENTS,
               "Count of waste movements within the date window.", observed=waste_events),
        metric("wastage_rate", "Mean product wastage rate", ratio(sum(wastage_rates, ZERO), len(wastage_rates)), "ratio",
               "recorded", MOVEMENTS, "Mean shop-product ratio of waste ÷ (opening stock + positive movements). Reconciled ledger only.",
               observed=len(wastage_rates), eligible=count, observation="shop products", partial=len(wastage_rates) < count),
        metric("fresh_coverage", "Fresh reconciled forecast coverage", ratio(fresh_count, count), "ratio", "current",
               SNAPSHOT, "Fresh snapshots at the selected horizon matching current inventory and movement version.",
               observed=fresh_count, eligible=count, observation="shop products"),
        metric("expiry_stock", "Expiry-sensitive inventory", None, "quantity", "current", STOCK,
               "Requires dated lots for on-hand inventory.", reason="Inventory has no reliable dated lot balances"),
        metric("batch_age", "Physical stock age", None, "days", "current", MOVEMENTS,
               "Requires receipt-to-current-stock attribution.", reason="Sale inactivity is available; physical lot age is unavailable"),
    ]
    for key, label, basis, source in (
        ("on_hand", "On-hand quantity", "current", STOCK), ("available", "Available stock", "current", STOCK),
        ("reserved", "Reserved stock", "current", STOCK), ("in_transit", "In-transit stock", "current", "execution_lines"),
        ("execution_reserved", "Reserved for execution proposals", "current", "execution_lines"),
        ("held", "Held stock", "current", "execution_lines"), ("incoming", "Confirmed incoming commitments", "current", "incoming_purchases"),
        ("surplus", "Transferable surplus", "projected", SNAPSHOT), ("shortage", "Predicted shortage", "projected", SNAPSHOT),
        ("dead", "Dead stock", "estimated", "historical_sales"), ("slow", "Slow-moving stock", "estimated", "historical_sales"),
        ("waste", "Recorded inventory wastage", "recorded", MOVEMENTS),
    ):
        notes = {
            "incoming": "Confirmed unreceived purchase quantities. May overlap stock in transit.",
            "execution_reserved": "The execution-managed portion of on-hand reservations.",
            "available": "On-hand stock minus reservations.",
            "waste": "Negative inventory movements recorded as waste during the period.",
        }
        metrics.extend(quantity_metrics(key, label, quantities[key], basis, source,
                                        notes.get(key, "Sum within the same canonical product and standardized unit.")))
    return Section(name="inventory", metrics=metrics, records=records)
