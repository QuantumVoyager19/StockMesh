import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from math import floor, radians, sin

from stockmesh.api.geo_schemas import Bounds, HeatFilters, MapFilters
from stockmesh.optimization.geography import EARTH_RADIUS_KM
from stockmesh.preprocessing.units import normalize_unit
from stockmesh.services.geo_features import collection, point, polygon, position
from stockmesh.services.spatial import missing_coordinate_count, search_shops
from stockmesh.services.replay_clock import replay_clock


def read_products(db, connection, shop_ids, filters: MapFilters):
    if not shop_ids:
        return []
    # Bound the SQLite parameter list and lookup by shop FK rather than
    # refetching an entire network after a viewport change.
    ids = sorted(set(shop_ids))
    output = []
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        placeholders = ", ".join("?" for _ in chunk)
        parameters = [filters.horizon, *chunk]
        where = ""
        for name, value in (
            ("p.canonical_product_id", filters.product_id),
            ("LOWER(c.category)", filters.category.lower() if filters.category else None),
        ):
            if value is not None:
                where += f" AND {name} = ?"
                parameters.append(value)
        rows = db.execute(
            connection, "SELECT p.shop_id, p.shop_product_id, p.canonical_product_id, p.unit, "
            "c.standard_name, c.category, i.current_stock, i.reserved_stock, i.outstanding_backorders, "
            "g.stock, g.reserved, g.backorders, g.captured_epoch, g.as_of_date, g.freshness, g.confidence, g.provenance, "
            "g.predicted, g.shortage, g.transferable, g.target_inventory, g.recorded_day, "
            "g.movement_version, (SELECT COALESCE(MAX(m.movement_id),0) FROM inventory_movements m "
            "WHERE m.shop_product_id = p.shop_product_id) AS current_version "
            "FROM shop_products p JOIN canonical_products c USING (canonical_product_id) "
            "LEFT JOIN inventory i USING (shop_product_id) LEFT JOIN geo_analytics g "
            "ON g.shop_product_id = p.shop_product_id AND g.horizon_days = ? AND g.recorded_day = "
            "(SELECT MAX(n.recorded_day) FROM geo_analytics n WHERE n.shop_product_id = p.shop_product_id "
            " AND n.horizon_days = g.horizon_days) "
            f"WHERE p.shop_id IN ({placeholders}){where} ORDER BY p.shop_id, p.canonical_product_id",
            parameters,
        ).fetchall()
        output.extend(dict(row) for row in rows)
    return output


def _number(value):
    return float(value) if value is not None else None


def _product(row, filters):
    try:
        unit = normalize_unit(row["unit"])
    except ValueError:
        unit = None
    freshness = row["freshness"] or "missing"
    if row["as_of_date"]:
        as_of = date.fromisoformat(row["as_of_date"])
        clock = replay_clock.get()
        today = clock.now().date() if clock else date.today()
        if freshness == "fresh":
            if as_of > today:
                freshness = "future_dated"
            elif (today - as_of).days > 2:
                freshness = "stale"
            elif (
                row["movement_version"] != row["current_version"]
                or any(
                    row[current] is None or abs(float(row[current]) - float(row[saved])) > 0.000001
                    for current, saved in (("current_stock", "stock"), ("reserved_stock", "reserved"),
                                           ("outstanding_backorders", "backorders"))
                )
            ):
                freshness = "inventory_changed"
        if filters.start and not filters.start <= as_of <= filters.end:
            freshness = "outside_date_range"
    fresh = freshness == "fresh" and unit is not None
    shortage = _number(row["shortage"]) if fresh else None
    transferable = _number(row["transferable"]) if fresh else None
    target = _number(row["target_inventory"]) if fresh else None
    severity = min(shortage / target, 1) if target and shortage is not None else (0 if fresh else None)
    status = (
        "missing" if freshness == "missing" or unit is None else "stale" if not fresh
        else "shortage" if shortage else "surplus" if transferable else "balanced"
    )
    return {
        "shop_product_id": row["shop_product_id"], "canonical_product_id": row["canonical_product_id"],
        "product_name": row["standard_name"], "category": row["category"], "unit": unit,
        "observed_stock": _number(row["current_stock"]),
        "predicted": _number(row["predicted"]) if fresh else None,
        "shortage": shortage, "surplus": transferable, "severity": severity,
        "horizon_days": filters.horizon, "freshness": freshness, "status": status,
        "as_of_date": row["as_of_date"],
        "captured_at": datetime.fromtimestamp(row["captured_epoch"] / 1000, timezone.utc).isoformat()
        if row["captured_epoch"] is not None else None,
        "confidence": row["confidence"], "provenance": row["provenance"] or "unknown",
    }


def business_layer(db, filters, *, visible_shop=None):
    with db.connection() as connection:
        shops, more, status = search_shops(db, connection, filters, visible_shop=visible_shop)
        by_shop = defaultdict(list)
        for row in read_products(db, connection, [shop["shop_id"] for shop in shops], filters):
            item = _product(row, filters)
            if not filters.freshness or item["freshness"] == filters.freshness:
                by_shop[row["shop_id"]].append(item)
        missing = missing_coordinate_count(db, connection, filters, visible_shop)
    features = []
    for shop in shops:
        products = by_shop[shop["shop_id"]]
        if filters.freshness and not products:
            continue
        states = {item["status"] for item in products}
        classification = states.pop() if len(states) == 1 else "mixed" if states else "missing"
        features.append(point(
            f"shop:{shop['shop_id']}", position(shop), kind="shop", shop_id=shop["shop_id"],
            label=shop["name"], city=shop["city"], status=classification,
            distance_m=_number(shop["distance_m"]), products=products,
            synthetic=any(
                item["provenance"] in {"synthetic", "mixed_synthetic_merchant"} for item in products
            ),
        ))
    return collection(
        features, spatial_backend=status.backend, spatial_index=status.indexed, diagnostic=status.diagnostic,
        missing_locations=missing, has_more=more, offset=filters.offset, horizon_days=filters.horizon,
        as_of_semantics="Latest stored UTC daily snapshot; stale quantities withheld; observed stock is current.",
    )


def _period(filters):
    return filters.start or date.today() - timedelta(days=29), filters.end or date.today()


def _observations(db, connection, ids, start, end):
    observations, snapshots = {}, defaultdict(set)
    next_day = (end + timedelta(days=1)).isoformat()
    ids = sorted(set(ids))
    for offset in range(0, len(ids), 400):
        chunk = ids[offset:offset + 400]
        pattern = ", ".join("?" for _ in chunk)
        for row in db.execute(
            connection, "SELECT shop_product_id, SUM(unmet_quantity) AS quantity, "
            "COUNT(DISTINCT SUBSTR(CAST(occurred_at AS TEXT),1,10)) AS days, "
            "MAX(CASE WHEN is_synthetic THEN 1 ELSE 0 END) AS synthetic "
            f"FROM unmet_demand WHERE shop_product_id IN ({pattern}) AND occurred_at >= ? AND occurred_at < ? "
            "GROUP BY shop_product_id", [*chunk, start.isoformat(), next_day],
        ).fetchall():
            observations[row["shop_product_id"]] = dict(row)
        for row in db.execute(
            connection, "SELECT shop_product_id, recorded_day FROM geo_analytics "
            f"WHERE shop_product_id IN ({pattern}) AND recorded_day BETWEEN ? AND ? "
            "AND freshness = 'fresh' AND shortage > 0",
            [*chunk, start.isoformat(), end.isoformat()],
        ).fetchall():
            snapshots[row["shop_product_id"]].add(row["recorded_day"])
    return observations, snapshots


def minimum_participants():
    value = int(os.getenv("STOCKMESH_GEO_MIN_PARTICIPANTS", "3"))
    if not 3 <= value <= 100:
        raise ValueError("STOCKMESH_GEO_MIN_PARTICIPANTS must be between 3 and 100")
    return value


def _indices(longitude, latitude, step):
    return min(floor((longitude + 180) / step), floor((360 - 1e-9) / step)), min(
        floor((latitude + 90) / step), floor((180 - 1e-9) / step)
    )


def _cell_bounds(x, y, step):
    return Bounds(west=x * step - 180, south=y * step - 90, east=min(180, (x + 1) * step - 180),
                  north=min(90, (y + 1) * step - 90))


def _whole_cells(filters: MapFilters, step) -> MapFilters:
    viewport = filters.bounds
    if viewport is None:
        return filters
    x, y = _indices(viewport.west, viewport.south, step)
    right, top = _indices(viewport.east, viewport.north, step)
    left_bounds = _cell_bounds(x, y, step)
    right_bounds = _cell_bounds(right, top, step)
    west, east = left_bounds.west, right_bounds.east
    if viewport.west > viewport.east and west <= east:
        west, east = -180, 180
    return filters.model_copy(update={"west": west, "south": left_bounds.south, "east": east, "north": right_bounds.north})


def heat_layer(db, filters: HeatFilters, *, visible_shop=None, neighbourhood=False, opportunity=False):
    if filters.metric == "expiry_surplus" and not opportunity:
        return collection([], metric="expiry_surplus", diagnostic="No batch expiry data is available in existing inventory")
    grouped = filters.grouped or opportunity or neighbourhood
    if neighbourhood:
        # Stable whole-cell cohorts prevent subtracting competitor records
        # by moving the viewport or toggling named-store and date filters.
        filters = HeatFilters(
            product_id=filters.product_id, horizon=filters.horizon,
            west=filters.west, south=filters.south, east=filters.east, north=filters.north,
            limit=filters.limit, offset=filters.offset, cell_degrees=0.05, grouped=True,
            metric="severity",
        )
    query = _whole_cells(filters, filters.cell_degrees) if grouped else filters
    start_day, end_day = _period(filters)
    with db.connection() as connection:
        shops, more, status = search_shops(
            db, connection, query, visible_shop=None if neighbourhood else visible_shop,
            scope_limit=10000 if grouped else None,
        )
        if grouped and more:
            raise ValueError("Aggregation exceeds the maximum cohort. Narrow the map bounds")
        scope = {shop["shop_id"]: shop for shop in shops if not neighbourhood or shop["shop_id"] != visible_shop}
        rows = read_products(db, connection, scope, filters)
        observations, snapshot_days = _observations(
            db, connection, [row["shop_product_id"] for row in rows], start_day, end_day,
        ) if grouped or filters.metric == "unmet" else ({}, {})
    records = []
    for row in rows:
        item = _product(row, filters)
        if filters.freshness and item["freshness"] != filters.freshness:
            continue
        observation = observations.get(row["shop_product_id"])
        item["unmet"] = _number(observation["quantity"]) if observation else None
        item["observed_unmet_days"] = observation["days"] if observation else 0
        item["snapshot_shortage_days"] = len(snapshot_days.get(row["shop_product_id"], ()))
        if observation:
            item["unmet_provenance"] = "includes_synthetic" if observation["synthetic"] else "recorded_merchant"
        if item["unit"]:
            records.append((scope[row["shop_id"]], item))
    if grouped:
        all_features, suppressed = _aggregate(records, filters, neighbourhood, opportunity)
        features = all_features[filters.offset:filters.offset + filters.limit]
        more = filters.offset + filters.limit < len(all_features)
    else:
        features = []
        suppressed = 0
        for shop, item in records:
            value = item[filters.metric]
            if value is not None:
                features.append(point(
                    f"{filters.metric}:{item['shop_product_id']}", position(shop),
                    kind="intensity", label=shop["name"], shop_id=shop["shop_id"], **item,
                    value=value, intensity=value if filters.metric == "severity" else value / (value + 10),
                ))
    return collection(
        features, spatial_backend=status.backend, metric=filters.metric,
        grouped=grouped, has_more=more, offset=filters.offset,
        suppressed_cells=suppressed if not neighbourhood else None,
        horizon_days=filters.horizon, period_start=start_day.isoformat(), period_end=end_day.isoformat(),
        legend={"minimum_intensity": 0, "maximum_intensity": 1,
                "normalization": "shortage / target, capped at 1; absolute point metrics use quantity / (quantity + 10 units)"},
        coverage="Participating businesses only. Cells report observed sites, with no interpolation.",
        diagnostic="No matching refreshed observations" if not features else None,
    )


def _aggregate(records, filters, private, opportunity):
    cells = defaultdict(list)
    for shop, item in records:
        x, y = _indices(*position(shop), filters.cell_degrees)
        cells[x, y, item["canonical_product_id"], item["unit"]].append(item)
    features, suppressed = [], 0
    threshold = minimum_participants()
    for (x, y, product, unit), items in sorted(cells.items()):
        fresh = [item for item in items if item["freshness"] == "fresh"]
        observations = [item for item in items if item["unmet"] is not None]
        observed_required = opportunity or filters.metric == "unmet"
        contributors = len(observations if observed_required else fresh)
        if contributors < threshold:
            suppressed += 1
            continue
        persistent = sum(item["observed_unmet_days"] >= 2 for item in observations)
        if opportunity and not persistent:
            continue
        bounds = _cell_bounds(x, y, filters.cell_degrees)
        sample = items[0]
        severity = sum(item["severity"] for item in fresh) / len(fresh) if fresh else None
        properties = {
            "kind": "opportunity" if opportunity else "cell",
            "label": sample["product_name"], "canonical_product_id": product, "unit": unit,
            "severity_band": None if severity is None else
            "high" if severity >= 0.66 else "moderate" if severity >= 0.33 else "low",
            "synthetic": any(
                item["provenance"] in {"synthetic", "mixed_synthetic_merchant"}
                or item.get("unmet_provenance") == "includes_synthetic" for item in items
            ),
        }
        if private:
            properties["participation_band"] = "3–5" if contributors <= 5 else "6–10" if contributors <= 10 else "11+"
            properties["freshness_coverage"] = "limited" if len(fresh) * 2 < len(items) else "substantial"
        else:
            predicted = sum(item["predicted"] for item in fresh) if fresh else None
            shortage = sum(item["shortage"] for item in fresh) if fresh else None
            surplus = sum(item["surplus"] for item in fresh) if fresh else None
            area = EARTH_RADIUS_KM**2 * radians(bounds.east - bounds.west) * (
                sin(radians(bounds.north)) - sin(radians(bounds.south))
            )
            properties.update(
                participants=len(items), fresh_participants=len(fresh), forecast_coverage=len(fresh) / len(items),
                contributors=contributors, predicted=predicted, shortage=shortage, surplus=surplus,
                unmet=sum(item["unmet"] for item in observations) if observations else None,
                demand_per_km2=predicted / area if area > 0 and predicted is not None else None,
                area_km2=area, severity=severity, affected_businesses=len(observations),
                persistent_unmet_businesses=persistent, nearby_supply=surplus,
                imbalance=shortage - surplus if fresh else None,
                observed_unmet_business_days=sum(item["observed_unmet_days"] for item in items),
                predicted_shortage_business_days=sum(item["snapshot_shortage_days"] for item in items),
                high_confidence_forecasts=sum(item["confidence"] == "high" for item in fresh),
            )
        features.append(polygon(
            f"cell:{x}:{y}:{product}:{unit}", bounds.west, bounds.south, bounds.east, bounds.north, **properties,
        ))
    return features, suppressed
