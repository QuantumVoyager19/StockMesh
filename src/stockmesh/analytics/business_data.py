import json
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from stockmesh.analytics.business_common import as_date, number, utc
from stockmesh.analytics.business_schemas import Period, ReportFilters


class ReportTooBroad(ValueError):
    pass


@dataclass
class Reader:
    db: object
    connection: object
    filters: ReportFilters
    period: Period
    shop: int | None

    def rows(self, sql, params=(), *, maximum=100_000):
        cursor = self.db.execute(self.connection, sql, params)
        rows = cursor.fetchmany(maximum + 1)
        if len(rows) > maximum:
            raise ReportTooBroad("Narrow the date range, shop, or product for this report")
        return [dict(row) for row in rows]

    def day(self, column):
        return f"DATE({column})" if self.db.is_sqlite else f"CAST(({column} AT TIME ZONE 'UTC') AS DATE)"

    def instant(self, column):
        return f"JULIANDAY({column})" if self.db.is_sqlite else column

    def epoch_day(self, column):
        return f"date({column}, 'unixepoch')" if self.db.is_sqlite else f"CAST((TO_TIMESTAMP({column}) AT TIME ZONE 'UTC') AS DATE)"

    def product_scope(self):
        terms, params = ["1 = 1"], []
        for field, value in (("p.shop_id", self.shop), ("p.canonical_product_id", self.filters.product_id),
                             ("LOWER(c.category)", self.filters.category.lower() if self.filters.category else None)):
            if value is not None:
                terms.append(f"{field} = ?")
                params.append(value)
        return " AND ".join(terms), params

    def products(self):
        terms, params = self.product_scope()
        return self.rows(
            "SELECT p.shop_product_id, p.shop_id, p.unit, p.canonical_product_id, p.procurement_cost, "
            "c.standard_name, c.category, s.name, i.current_stock, i.reserved_stock, "
            "i.outstanding_backorders, i.updated_at, g.stock, g.reserved, g.backorders, g.predicted, "
            "g.shortage, g.transferable, g.target_inventory, g.movement_version, g.captured_epoch, "
            "g.as_of_date, g.freshness, g.confidence, g.provenance, "
            "(SELECT COALESCE(MAX(m.movement_id),0) FROM inventory_movements m "
            " WHERE m.shop_product_id = p.shop_product_id) AS current_version "
            "FROM shop_products p JOIN canonical_products c USING (canonical_product_id) "
            "JOIN shops s USING (shop_id) LEFT JOIN inventory i USING (shop_product_id) "
            "LEFT JOIN geo_analytics g ON g.shop_product_id = p.shop_product_id AND g.horizon_days = ? "
            "AND g.recorded_day = (SELECT MAX(g2.recorded_day) FROM geo_analytics g2 "
            "WHERE g2.shop_product_id = p.shop_product_id AND g2.horizon_days = g.horizon_days) "
            f"WHERE {terms} ORDER BY p.shop_id, p.canonical_product_id",
            [self.filters.horizon, *params], maximum=5000,
        )

    def forecast_sales(self, product_ids):
        if not product_ids:
            return []
        terms, params = self.product_scope()
        keys = sorted(product_ids)
        rows = []
        for offset in range(0, len(keys), 400):
            cohort = keys[offset:offset + 400]
            limit = 100_000 - len(rows)
            rows.extend(self.rows(
                "SELECT h.shop_product_id, h.sale_date, h.quantity_sold FROM historical_sales h "
                "JOIN shop_products p USING (shop_product_id) JOIN canonical_products c USING (canonical_product_id) "
                f"WHERE {terms} AND h.sale_date BETWEEN ? AND ? AND h.shop_product_id IN "
                f"({','.join('?' for _ in cohort)})",
                [*params, self.period.start.isoformat(), self.period.end.isoformat(), *cohort], maximum=limit,
            ))
        return rows

    def sales_totals(self):
        terms, params = self.product_scope()
        return self.rows(
            "SELECT p.canonical_product_id, p.unit, h.sale_date, SUM(h.quantity_sold) AS quantity_sold "
            "FROM historical_sales h JOIN shop_products p USING (shop_product_id) "
            f"JOIN canonical_products c USING (canonical_product_id) WHERE {terms} "
            "AND h.sale_date BETWEEN ? AND ? GROUP BY p.canonical_product_id, p.unit, h.sale_date",
            [*params, self.period.start.isoformat(), self.period.end.isoformat()],
        )

    def retail_totals(self):
        terms, params = self.product_scope()
        return self.rows(
            "SELECT COUNT(*) AS observations, COUNT(h.sales_amount) AS priced, "
            "COALESCE(SUM(CAST(ROUND(h.sales_amount * 100) AS BIGINT)),0) AS value_paise, "
            "MAX(CASE WHEN h.is_synthetic THEN 1 ELSE 0 END) AS synthetic, "
            "MAX(CASE WHEN NOT h.is_synthetic THEN 1 ELSE 0 END) AS merchant "
            "FROM historical_sales h JOIN shop_products p USING (shop_product_id) "
            f"JOIN canonical_products c USING (canonical_product_id) WHERE {terms} AND h.sale_date BETWEEN ? AND ?",
            [*params, self.period.start.isoformat(), self.period.end.isoformat()],
        )[0]

    def unmet(self):
        terms, params = self.product_scope()
        day = self.day("u.occurred_at")
        instant, boundary = self.instant("u.occurred_at"), self.instant("?")
        start, end = (utc(epoch).isoformat() for epoch in self.period.bounds)
        return self.rows(
            f"SELECT u.shop_product_id, {day} AS day, SUM(u.requested_quantity) AS requested, "
            "SUM(u.fulfilled_quantity) AS fulfilled, SUM(u.unmet_quantity) AS unmet, "
            "COUNT(*) AS events, SUM(CASE WHEN u.reason = 'out_of_stock' THEN 1 ELSE 0 END) AS stockouts, "
            "MAX(CASE WHEN u.is_synthetic THEN 1 ELSE 0 END) AS synthetic, "
            "MAX(CASE WHEN NOT u.is_synthetic THEN 1 ELSE 0 END) AS merchant "
            "FROM unmet_demand u JOIN shop_products p USING (shop_product_id) JOIN canonical_products c USING (canonical_product_id) "
            f"WHERE {terms} AND {instant} >= {boundary} AND {instant} < {boundary} GROUP BY u.shop_product_id, {day}",
            [*params, start, end],
        )

    def forecast_history(self):
        terms, params = self.product_scope()
        start = self.period.start - timedelta(days=self.filters.horizon)
        return self.rows(
            "SELECT f.shop_product_id, f.as_of_date, f.generated_at, f.forecast_id, f.predicted_demand, "
            "f.contains_synthetic_data, f.data_freshness FROM forecasts f JOIN shop_products p USING (shop_product_id) "
            f"JOIN canonical_products c USING (canonical_product_id) WHERE {terms} "
            "AND f.horizon_days = ? AND f.as_of_date BETWEEN ? AND ?",
            [*params, self.filters.horizon, start.isoformat(), self.period.end.isoformat()],
        )

    def inventory_activity(self):
        terms, params = self.product_scope()
        start, end = (utc(epoch).isoformat() for epoch in self.period.bounds)
        instant, boundary = self.instant("m.occurred_at"), self.instant("?")
        history_start = (self.period.end - timedelta(days=self.filters.dead_days)).isoformat()
        purchases = self.rows(
            "SELECT o.shop_product_id, SUM(o.quantity_ordered - o.quantity_received) AS incoming "
            "FROM incoming_purchases o JOIN shop_products p USING (shop_product_id) "
            "JOIN canonical_products c USING (canonical_product_id) "
            f"WHERE {terms} AND o.status = 'confirmed' GROUP BY o.shop_product_id", params,
        )
        ageing = self.rows(
            "SELECT h.shop_product_id, MIN(h.sale_date) AS first_day, "
            "MAX(CASE WHEN h.quantity_sold > 0 THEN h.sale_date END) AS last_positive, "
            "SUM(CASE WHEN h.sale_date >= ? THEN 1 ELSE 0 END) AS observed_days "
            "FROM historical_sales h JOIN shop_products p USING (shop_product_id) "
            f"JOIN canonical_products c USING (canonical_product_id) WHERE {terms} "
            "AND h.sale_date <= ? GROUP BY h.shop_product_id",
            [history_start, *params, self.period.end.isoformat()],
        )
        movements = self.rows(
            "SELECT m.shop_product_id, SUM(m.quantity_delta) AS net, "
            f"SUM(CASE WHEN {instant} < {boundary} THEN m.quantity_delta ELSE 0 END) AS opening, "
            f"SUM(CASE WHEN {instant} < {boundary} THEN m.quantity_delta ELSE 0 END) AS closing, "
            f"SUM(CASE WHEN {instant} >= {boundary} AND {instant} < {boundary} AND m.quantity_delta > 0 "
            "THEN m.quantity_delta ELSE 0 END) AS inflow, "
            f"SUM(CASE WHEN {instant} >= {boundary} AND {instant} < {boundary} AND m.movement_type = 'waste' "
            "THEN -m.quantity_delta ELSE 0 END) AS waste, "
            f"SUM(CASE WHEN {instant} >= {boundary} AND {instant} < {boundary} AND m.movement_type = 'waste' "
            "THEN 1 ELSE 0 END) AS waste_events, "
            f"SUM(CASE WHEN {instant} >= {boundary} AND {instant} < {boundary} AND m.movement_type = 'sale' "
            "THEN -m.quantity_delta ELSE 0 END) AS ledger_sales, "
            "MIN(CASE WHEN m.movement_type = 'initial_stock' AND m.quantity_delta > 0 "
            f"AND {instant} < {boundary} THEN m.occurred_at END) AS opening_anchor "
            "FROM inventory_movements m JOIN shop_products p USING (shop_product_id) "
            f"JOIN canonical_products c USING (canonical_product_id) WHERE {terms} GROUP BY m.shop_product_id",
            [start, end, start, end, start, end, start, end, start, end, start, *params],
        )
        return tuple({row["shop_product_id"]: row for row in rows} for rows in (ageing, movements, purchases))

    def execution_scope(self):
        filters, params = ["1 = 1"], []
        if self.shop is not None:
            filters.append("(l.source_shop_id = ? OR l.destination_shop_id = ?)")
            params.extend((self.shop, self.shop))
        for field, value in (("l.canonical_product_id", self.filters.product_id), ("l.source_kind", self.filters.transaction_type),
                             ("t.transaction_id", self.filters.transaction_id),
                             ("LOWER(c.category)", self.filters.category.lower() if self.filters.category else None)):
            if value is not None:
                filters.append(f"{field} = ?")
                params.append(value)
        if self.filters.status == "approved":
            filters.extend(["t.state = 'awaiting_approval'", approval_test()])
        elif self.filters.status:
            filters.append("t.state = ?")
            params.append(self.filters.status)
        return (
            " FROM execution_lines l JOIN execution_transactions t USING (transaction_id) "
            "JOIN canonical_products c USING (canonical_product_id) WHERE " + " AND ".join(filters), params
        )


def approval_test():
    return (
        "NOT EXISTS (SELECT 1 FROM execution_participants p WHERE p.transaction_id = t.transaction_id "
        "AND NOT EXISTS (SELECT 1 FROM execution_approvals a WHERE a.transaction_id = p.transaction_id "
        "AND a.version = t.version AND a.shop_id = p.shop_id AND a.decision = 'approved'))"
    )


def execution_data(reader):
    scope, params = reader.execution_scope()
    start, end = reader.period.bounds
    activity = (
        " AND t.created_epoch < ? AND (t.created_epoch >= ? OR "
        "EXISTS (SELECT 1 FROM execution_events e WHERE e.transaction_id = t.transaction_id "
        "AND e.occurred_epoch >= ? AND e.occurred_epoch < ?) OR "
        "EXISTS (SELECT 1 FROM execution_finance f WHERE f.transaction_id = l.transaction_id "
        "AND f.line_id = l.line_id AND f.occurred_epoch >= ? AND f.occurred_epoch < ?) OR "
        "EXISTS (SELECT 1 FROM execution_finance b WHERE b.transaction_id = l.transaction_id "
        "AND b.line_id = l.line_id AND b.occurred_epoch < ? GROUP BY b.transaction_id, b.line_id "
        "HAVING SUM(CASE WHEN b.kind IN ('product','freight','platform','refund') THEN b.amount_paise "
        "WHEN b.kind IN ('payment','credit') THEN -b.amount_paise ELSE 0 END) <> 0))"
    )
    keys = (
        "WITH selected AS (SELECT l.transaction_id, l.line_id" + scope + activity + ") "
    )
    args = [*params, end, start, start, end, start, end, end]
    lines = reader.rows(
        keys + "SELECT l.*, t.created_epoch, t.state, t.version, t.suppliers_confirmed, c.standard_name "
        "FROM selected k JOIN execution_lines l USING (transaction_id, line_id) "
        "JOIN execution_transactions t USING (transaction_id) JOIN canonical_products c USING (canonical_product_id) "
        "ORDER BY t.created_epoch DESC, l.transaction_id, l.line_id", args, maximum=6000,
    )
    snapshots = {}
    if lines:
        for row in reader.rows(
            keys + "SELECT v.transaction_id, v.snapshot FROM execution_versions v "
            "JOIN execution_transactions t USING (transaction_id) "
            "WHERE v.version = t.version AND v.transaction_id IN (SELECT transaction_id FROM selected)", args,
            maximum=6000,
        ):
            terms = json.loads(row["snapshot"])
            snapshots[row["transaction_id"]] = {
                **terms, "shipment_by_id": {
                    item["shipment_id"]: item for item in terms.get("logistics", {}).get("shipments", [])
                },
            }
    lines = [row for row in lines if reader.filters.supplier is None or (
        snapshots.get(row["transaction_id"], {}).get("shipment_by_id", {}).get(row["line_id"], {}).get("supplier_id")
        == reader.filters.supplier
    )]
    if not lines:
        return [], {}, {}, {}, {}, {}

    group_day = reader.epoch_day("f.occurred_epoch")
    finance = defaultdict(dict)
    period_finance = defaultdict(lambda: defaultdict(int))
    finance_days = defaultdict(list)
    for row in reader.rows(
        keys + f"SELECT f.transaction_id, f.line_id, f.kind, {group_day} AS day, SUM(f.amount_paise) AS amount "
        "FROM execution_finance f JOIN selected s USING (transaction_id,line_id) WHERE f.occurred_epoch < ? "
        f"GROUP BY f.transaction_id, f.line_id, f.kind, {group_day}", [*args, end],
    ):
        key = (row["transaction_id"], row["line_id"])
        day, amount, kind = as_date(row["day"]), int(row["amount"]), row["kind"]
        finance[key][kind] = finance[key].get(kind, 0) + amount
        if reader.period.start <= day:
            period_finance[key][kind] += amount
            finance_days[key].append((day, kind, amount))
    events = defaultdict(list)
    for row in reader.rows(
        keys + "SELECT e.transaction_id, e.event_type, e.detail, e.occurred_epoch "
        "FROM execution_events e WHERE e.occurred_epoch < ? AND e.event_type IN "
        "('delivery_verified','return_verified','transaction_completed','proposal_rejected','approved_route_scheduled',"
        "'group_cancelled_requires_fresh_procurement_and_routing','reservation_or_approval_expired','suppliers_confirmed_locally') "
        "AND e.transaction_id IN (SELECT transaction_id FROM selected) ORDER BY e.occurred_epoch, e.sequence",
        [*args, end],
    ):
        row["detail"] = json.loads(row["detail"])
        events[row["transaction_id"]].append(row)
    approvals = {
        row["transaction_id"]: row["approved_epoch"]
        for row in reader.rows(
            keys + "SELECT t.transaction_id, MAX(a.decided_epoch) AS approved_epoch FROM execution_transactions t "
            "JOIN execution_approvals a ON a.transaction_id=t.transaction_id AND a.version=t.version "
            "WHERE a.decision='approved' AND a.decided_epoch < ? AND t.transaction_id IN (SELECT transaction_id FROM selected) "
            "GROUP BY t.transaction_id HAVING COUNT(*) = (SELECT COUNT(*) FROM execution_participants p "
            "WHERE p.transaction_id=t.transaction_id)", [*args, end],
        )
    }
    return lines, snapshots, finance, period_finance, finance_days, (events, approvals)


def current_custody(reader):
    scope, params = reader.execution_scope()
    # Supplier IDs are properties of the frozen shipment, not of the ledger line.
    if reader.filters.supplier:
        rows = reader.rows(
            "SELECT l.canonical_product_id, l.unit, l.transit_ticks, l.held_ticks, l.reserved_ticks, "
            "(SELECT v.snapshot FROM execution_versions v WHERE v.transaction_id=t.transaction_id "
            "AND v.version=t.version) AS snapshot, l.line_id" + scope
            + " AND (l.transit_ticks > 0 OR l.held_ticks > 0 OR l.reserved_ticks > 0)", params, maximum=6000,
        )
        return [
            row for row in rows if any(
                item["shipment_id"] == row["line_id"] and item.get("supplier_id") == reader.filters.supplier
                for item in json.loads(row["snapshot"]).get("logistics", {}).get("shipments", [])
            )
        ]
    return reader.rows(
        "SELECT l.canonical_product_id, l.unit, SUM(l.transit_ticks) AS transit_ticks, "
        "SUM(l.held_ticks) AS held_ticks, SUM(l.reserved_ticks) AS reserved_ticks" + scope
        + " AND (l.transit_ticks > 0 OR l.held_ticks > 0 OR l.reserved_ticks > 0) "
        "GROUP BY l.canonical_product_id, l.unit", params,
    )
