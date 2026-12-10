from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from stockmesh.analytics.business_report import business_report
from stockmesh.analytics.business_schemas import ReportFilters
from stockmesh.api.execution_schemas import ApprovalRequest, DeliveryRequest, LineRequest, ProposalRequest, SettlementRequest, TokenRequest
from stockmesh.api.geo_schemas import MapFilters, TransactionFilters
from stockmesh.db.database import Database
from stockmesh.db.migrate import migrate
from stockmesh.demo_data import INDIA_TZ, PRODUCTS
from stockmesh.optimization.allocation_schemas import DeliveryWindow
from stockmesh.optimization.graph import build_business_graph
from stockmesh.services.analysis import analyze_network_inventory, refresh_alerts
from stockmesh.services.execution import execute
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN, ExecutionConflict, load_transaction, snapshot
from stockmesh.services.execution_views import transaction_view
from stockmesh.services.geo_layers import business_layer
from stockmesh.services.geo_plans import transaction_layer
from stockmesh.simulation.strategies import allocation_request, individual_procurement, participating_shops, product_key, rupees
from stockmesh.simulation.twin import Order, Twin
from stockmesh.simulation.world import ANCHOR, DAY, Experiment, epoch


class ReplayDatabase(Database):
    def __init__(self, directory: Path, twin: Twin):
        directory.mkdir()
        if directory.is_symlink():
            raise ValueError("Experimental storage must be a new local directory")
        super().__init__(f"sqlite:///{(directory.resolve() / 'ledger.sqlite').as_posix()}")
        self.twin = twin

    def connect(self):
        connection = super().connect()
        connection.create_function("current_timestamp", 0, lambda: datetime.fromtimestamp(
            epoch(self.twin.at), timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))
        return connection


class ExecutionReplay:
    def __init__(self, twin: Twin, experiment: Experiment, directory: Path, *, variant="D"):
        self.twin, self.experiment, self.variant = twin, experiment, variant
        self.db = ReplayDatabase(directory, twin)
        self.movement_index = len(twin.stock_journal)
        self.synced_days = 0
        self.transfers = Counter()
        self.purchases = {}
        self.payment_by_line = {}
        self.routes = []
        self.used_funds = {}
        self._seed()

    def _seed(self):
        db, twin = self.db, self.twin
        migrate(db)
        with db.transaction() as link:
            for item in PRODUCTS:
                fields = ("canonical_product_id", "standard_name", "brand", "variant", "package_size", "package_unit", "category")
                if item["canonical_product_id"] in twin.products:
                    db.execute(link, "INSERT INTO canonical_products (canonical_product_id,standard_name,brand,variant,"
                               "package_size,package_unit,category,base_unit) VALUES (?,?,?,?,?,?,?,'pack')",
                               [item[field] for field in fields])
            db.executemany(link, "INSERT INTO shops (shop_id,name,city,latitude,longitude) VALUES (?,?,'Pune',?,?)",
                           [(shop.id, shop.name, shop.latitude, shop.longitude) for shop in twin.shops.values()])
            for row in twin.world.opening:
                key = row.shop, row.product
                item = twin.products[row.product]
                identity = product_key(*key)
                db.execute(link, "INSERT INTO shop_products (shop_product_id,shop_id,canonical_product_id,raw_name,unit,"
                           "lead_time_days,reorder_point,selling_price,procurement_cost) VALUES (?,?,?,?,'pack',1,0,?,?)",
                           (identity, *key, item.name, rupees(item.retail), rupees(item.reference_cost)))
                db.execute(link, "INSERT INTO inventory (shop_product_id,current_stock,reserved_stock) VALUES (?,?,?)",
                           (identity, row.quantity, row.reserved))
                if row.quantity:
                    db.execute(link, "INSERT INTO inventory_movements (shop_product_id,movement_type,quantity_delta,occurred_at) "
                               "VALUES (?,'initial_stock',?,?)", (identity, row.quantity, self.stamp(-1)))
                db.executemany(link, "INSERT INTO historical_sales (shop_product_id,sale_date,quantity_sold,sales_amount,is_synthetic) "
                               "VALUES (?,?,?,?,TRUE)", [(identity, (ANCHOR + timedelta(days=day)).isoformat(), sold,
                                                          rupees(sold * item.retail))
                                                         for day, (sold, _) in twin.history[key].items()])

    def stamp(self, second):
        return datetime.fromtimestamp(epoch(second), timezone.utc).isoformat()

    def sync(self, days_closed: int):
        db, twin = self.db, self.twin
        with db.transaction() as link:
            for second, kind, key, quantity in twin.stock_journal[self.movement_index:]:
                if kind in {"transfer_in", "transfer_out", "managed_supplier_receipt"}:
                    continue
                movement = {"sale": "sale", "expiry": "waste", "supplier_receipt": "purchase_received"}[kind]
                identity = product_key(*key)
                db.execute(link, "UPDATE inventory SET current_stock=current_stock+?, "
                           "reserved_stock=MIN(reserved_stock,current_stock+?), updated_at=? WHERE shop_product_id=?",
                           (quantity, quantity, self.stamp(second), identity))
                db.execute(link, "INSERT INTO inventory_movements (shop_product_id,movement_type,quantity_delta,occurred_at) "
                           "VALUES (?,?,?,?)", (identity, movement, quantity, self.stamp(second)))
            for day in range(self.synced_days, days_closed):
                reporting_day = (ANCHOR + timedelta(days=day)).isoformat()
                for key, history in twin.history.items():
                    sold, missed = history[day]
                    shop, product = key
                    identity = product_key(*key)
                    db.execute(link, "INSERT INTO historical_sales (shop_product_id,sale_date,quantity_sold,sales_amount,is_synthetic) "
                               "VALUES (?,?,?,?,TRUE)", (identity, reporting_day, sold, rupees(sold * twin.products[product].retail)))
                    if missed:
                        db.execute(link, "INSERT INTO unmet_demand (shop_id,shop_product_id,requested_quantity,fulfilled_quantity,"
                                   "unmet_quantity,occurred_at,reason,is_synthetic,source) "
                                   "VALUES (?,?,?,?,?,?,'out_of_stock',TRUE,'synthetic_replay')",
                                   (shop, identity, missed, 0, missed, self.stamp(day * DAY + 17 * 3600)))
            for key, count in twin.inbound.items():
                identity, reference = product_key(*key), f"replay-independent:{product_key(*key)}"
                open_quantity = db.execute(link, "SELECT COALESCE(SUM(quantity_ordered - quantity_received),0) AS quantity "
                                           "FROM incoming_purchases WHERE shop_product_id=? AND status='confirmed' "
                                           "AND (order_number IS NULL OR order_number<>?)", (identity, reference)).fetchone()["quantity"]
                independent = count - open_quantity
                if independent < 0:
                    raise AssertionError("External purchase and execution commitments do not reconcile")
                if independent:
                    db.execute(link, "INSERT INTO incoming_purchases (shop_id,shop_product_id,order_number,quantity_ordered,"
                               "ordered_at,expected_at,status) VALUES (?,?,?,?,?,?,'confirmed') "
                               "ON CONFLICT (shop_id,order_number) DO UPDATE SET quantity_ordered=excluded.quantity_ordered,"
                               "expected_at=excluded.expected_at,status='confirmed'",
                               (key[0], identity, reference, independent, self.stamp(twin.at), self.stamp(twin.at + DAY)))
                else:
                    db.execute(link, "UPDATE incoming_purchases SET status='cancelled' WHERE shop_id=? AND order_number=? "
                               "AND status='confirmed'", (key[0], reference))
        self.movement_index = len(twin.stock_journal)
        self.synced_days = days_closed
        self.check_stock()

    def check_stock(self):
        with self.db.connection() as link:
            stored = {row["shop_product_id"]: (row["current_stock"], row["reserved_stock"]) for row in self.db.execute(
                link, "SELECT shop_product_id,current_stock,reserved_stock FROM inventory"
            ).fetchall()}
        for key in self.twin.protected:
            expected = self.twin.stock(key), self.twin.protected[key] + self.twin.reserved[key]
            if stored.get(product_key(*key)) != expected:
                raise AssertionError(f"Production execution stock diverged from replay for {key}")

    def read(self, tx):
        with self.db.connection() as link:
            return transaction_view(self.db, link, tx, ADMIN), snapshot(
                self.db, link, load_transaction(self.db, link, tx, ADMIN))

    def command(self, tx, action, body=None, *, actor=ADMIN, suffix=""):
        return execute(self.db, tx, actor, action, body, f"replay:{tx}:{action}:{actor}:{suffix}", now=epoch(self.twin.at))

    def prepare(self, rows, participants):
        twin, config = self.twin, self.twin.world.scenario
        now = datetime.fromtimestamp(epoch(twin.at), INDIA_TZ)
        allocation = allocation_request(twin, self.experiment, allow_transfers=self.variant != "D_no_transfer", consolidated=True)
        expiry_windows = []
        for donor in rows:
            key = donor["shop_id"], donor["canonical_product_id"]
            expiry_day = twin.expiry(key)
            if donor["transferable_surplus"] <= 0 or expiry_day is None:
                continue
            for buyer in rows:
                if buyer["shortage"] > 0 and donor["canonical_product_id"] == buyer["canonical_product_id"]:
                    expiry_windows.append(DeliveryWindow(supplying_shop_product_id=donor["shop_product_id"],
                        receiving_shop_product_id=buyer["shop_product_id"], transit_days=0, latest_arrival_date=now.date(),
                        expiry_date=ANCHOR + timedelta(days=expiry_day)))
        allocation = allocation.model_copy(update={"delivery_windows": expiry_windows})
        stop = {"window": {"start_seconds": 0, "end_seconds": 5700}, "service_seconds": 40, "handling_paise": 0}
        fleet_size = min(30, max(2, (len(participants) + 1) // 2))
        # The execution reservation window supports suppliers that can load during this shift.
        fit = [item for item in twin.suppliers.values() if item.lead_days == 0]
        suppliers = []
        for supplier in fit:
            catalogue = []
            for product in twin.products.values():
                capacity = twin.capacity[twin.day, supplier.id, product.id]
                if capacity:
                    price = supplier.quote(product)
                    catalogue.append({
                        "quote_id": f"{supplier.id}-{product.id}-{twin.day}", "canonical_product_id": product.id,
                        "unit": "pack", "valid_from": now.date(), "valid_until": now.date(),
                        "unit_price_paise": price, "available_quantity": capacity, "pack_size": 1,
                        "minimum_quantity": config.supplier_moq, "lead_days": 0, "variable_delivery_paise_per_unit": 0,
                        "expiry_date": now.date() + timedelta(days=product.shelf_days),
                        "tiers": [{"threshold": supplier.discount_min, "unit_price_paise": int(price * (1 - supplier.discount_rate))}],
                    })
            if catalogue:
                suppliers.append({"supplier_id": supplier.id, "provenance": "synthetic", "covered_shop_ids": sorted(participants),
                                  "fixed_delivery_paise": supplier.fixed_freight, "platform_fee_paise": 10, "catalogue": catalogue})
        return ProposalRequest.model_validate({
            "approval_deadline": now + timedelta(seconds=90), "reservation_minutes": 120,
            "payment_terms": "Synthetic digital twin settlement",
            "planning": {
                "procurement": {"allocation": allocation, "suppliers": suppliers,
                    "budgets": [{"shop_id": shop, "budget_paise": twin.available_cash(shop),
                                 "minimum_margin_bps": int(config.minimum_margin * 10000)} for shop in sorted(participants)],
                    "requirements": [{"shop_product_id": item["shop_product_id"], "deadline": now.date(),
                                      "expected_sell_through": ".99"} for item in rows if item["shortage"] > 0],
                    "allow_synthetic_suppliers": True, "time_limit_seconds": self.experiment.search_seconds,
                    "random_seed": twin.world.seed % (2**31 - 1),
                    "mode": "individual" if self.variant == "D_individual_procurement" else "collective"},
                "planning_start": now + timedelta(minutes=3),
                "locations": {"depot": {"latitude": 18.520, "longitude": 73.852},
                    **{f"supplier:{supplier.id}": {"latitude": supplier.latitude, "longitude": supplier.longitude}
                       for supplier in fit}},
                "stop_terms": {**{f"shop:{shop}": {"pickup": stop, "delivery": stop} for shop in participants},
                                **{f"supplier:{supplier.id}": {"pickup": stop} for supplier in fit}},
                "cargo": {product.id: {"unit": "pack", "weight_grams_per_unit": 550, "volume_ml_per_unit": 650,
                                       "storage": "chilled"} for product in twin.products.values()},
                "fleet": [{"vehicle_id": f"twin-van-{index}", "start_location_id": "depot", "end_location_id": "depot",
                          "capacity_grams": 550 * config.vehicle_capacity_packs, "capacity_ml": 650 * config.vehicle_capacity_packs,
                          "storage": "chilled", "availability": stop["window"], "max_distance_m": 30_000,
                          "max_duration_seconds": 5700, "activation_paise": 160, "distance_paise_per_km": config.freight_rate,
                          "time_paise_per_minute": 0} for index in range(fleet_size)],
                "matrix": {"provider": "haversine", "approximate_speed_kmph": 25},
                "search_seconds": self.experiment.search_seconds, "solution_limit": 18, "max_reoptimization_rounds": 0,
                "method": "independent" if self.variant == "D_independent_routes" else "ortools",
            },
        })

    def plan(self, twin):
        self.sync(twin.day)
        participants = participating_shops(twin)
        network = analyze_network_inventory(self.db)
        rows = [item for item in network["recommendations"] if item["shop_id"] in participants]
        approved = set()
        if rows:
            body = self.prepare(rows, participants)
            graph, _ = build_business_graph({"recommendations": rows}, body.planning.procurement.allocation.policy,
                                            today=ANCHOR + timedelta(days=twin.day))
            twin.counts["candidate_edges"] += graph.number_of_edges()
            twin.counts["peak_candidate_edges"] = max(twin.counts["peak_candidate_edges"], graph.number_of_edges())
            try:
                created = create_proposal(
                    self.db, body, f"replay-proposal-{twin.day}", epoch(twin.at), shop_scope=frozenset(participants),
                    observe_plan=self.observe,
                )
            except ExecutionConflict as error:
                twin.counts["plan_declines"] += 1
                twin.counts[f"plan_decline:{error}"] += 1
            else:
                approved = self.approve(created["transaction_id"])
        targets = {(row["shop_id"], row["canonical_product_id"]): (row["predicted_demand"] / 7, row["safety_stock"])
                   for row in network["recommendations"]}
        if set(twin.shops) - approved:
            twin.counts["independent_fallback_shop_days"] += len(set(twin.shops) - approved)
            individual_procurement(twin, targets, only=set(twin.shops) - approved)

    def observe(self, network, allocation, procurement, routing):
        twin = self.twin
        for phase, result in (("allocation", allocation), ("procurement", procurement), ("routing", routing)):
            twin.counts[f"{phase}_{result.status.lower()}"] += 1
        for issue in [*routing.unscheduled, *routing.diagnostics]:
            twin.counts[f"routing_issue:{issue.reason.split(':')[0]}"] += 1
        twin.statistics["solver_seconds"] += (allocation.solver_time_ms + procurement.solver_time_ms + routing.solver_time_ms) / 1000

    def approve(self, tx):
        twin = self.twin
        view, plan = self.read(tx)
        shipments = {row["shipment_id"]: row for row in plan["logistics"]["shipments"]}
        participants, costs = set(), Counter()
        claims = Counter()
        for line in view.lines:
            buyer = line.destination_shop_id
            costs[buyer] += line.product_paise + line.freight_paise + line.platform_paise
            participants.add(buyer)
            if line.source_shop_id:
                participants.add(line.source_shop_id)
            else:
                supplier = shipments[line.line_id]["supplier_id"]
                claims[twin.day, supplier, line.canonical_product_id] += int(line.quantity)
        unaffordable = [shop for shop, cost in costs.items() if cost > twin.available_cash(shop)]
        if unaffordable:
            self.command(tx, "approve", ApprovalRequest(version=view.version, decision="rejected"), actor=f"shop:{unaffordable[0]}")
            twin.counts["budget_vetoes"] += 1
            return set()
        for shop in sorted(participants):
            self.command(tx, "approve", ApprovalRequest(version=view.version, decision="approved"), actor=f"shop:{shop}")
        self.command(tx, "reserve")
        if any(twin.supply[key].cancelled or twin.supply[key].delay_days or count > twin.capacity[key] for key, count in claims.items()):
            self.command(tx, "cancel")
            twin.counts["supplier_confirmation_vetoes"] += 1
            return set()
        if claims:
            self.command(tx, "confirm-suppliers")
            for key, quantity in claims.items():
                twin.capacity[key] -= quantity
        self.command(tx, "schedule")
        for line in view.lines:
            identity = tx, line.line_id
            cost = line.product_paise + line.freight_paise + line.platform_paise
            assert twin.commit(identity, line.destination_shop_id, cost)
            if line.source_shop_id:
                key = (line.source_shop_id, line.canonical_product_id)
                twin.reserved[key] += int(line.quantity)
                twin._stock_state(key)
            else:
                self.purchases[identity] = Order(line.destination_shop_id, line.canonical_product_id,
                                                 shipments[line.line_id]["supplier_id"], int(line.quantity),
                                                 line.product_paise, line.freight_paise, line.platform_paise)
                twin.track_order(self.purchases[identity])
            twin.call_at(line.pickup_epoch - epoch(0), self.dispatch, tx, line)
            twin.call_at(line.delivery_epoch - epoch(0), self.deliver, tx, line)
        self.routes.extend(plan["logistics"]["routes"])
        self.used_funds[tx] = len(view.lines)
        twin.counts["approved_groups"] += 1
        self.check_stock()
        return participants

    def dispatch(self, tx, line):
        self.sync(self.twinned_day())
        identity = tx, line.line_id
        self.command(tx, "dispatch", LineRequest(line_id=line.line_id), suffix=line.line_id)
        if line.source_shop_id:
            self.twin.start_peer(identity, line.source_shop_id, line.destination_shop_id, line.canonical_product_id,
                                 int(line.quantity), line.product_paise, line.freight_paise, line.platform_paise)
        self.check_stock()

    def twinned_day(self):
        return min(self.twin.day, self.twin.world.scenario.days)

    def deliver(self, tx, line):
        twin = self.twin
        self.sync(self.twinned_day())
        identity = tx, line.line_id
        token = issue_token(self.db, tx, TokenRequest(line_id=line.line_id, purpose="delivery"), now=epoch(twin.at))
        body = DeliveryRequest(line_id=line.line_id, token=token["verification_token"], canonical_product_id=line.canonical_product_id,
                               received=line.quantity, accepted=line.quantity, batch_reference="synthetic-replay")
        self.command(tx, "deliver", body, actor=f"shop:{line.destination_shop_id}", suffix=line.line_id)
        if line.source_shop_id:
            twin.finish_peer(identity)
            self.transfers[line.canonical_product_id] += int(line.quantity)
        else:
            order = self.purchases.pop(identity)
            twin.release(identity)
            twin.inbound[order.shop, order.product] -= order.quantity
            twin.receive_order(order, managed=True)
            twin.counts["supplier_outcomes"] += 1
            twin.counts["on_time"] += 1
        amount = line.product_paise + line.freight_paise + line.platform_paise
        if amount:
            self.command(tx, "settle", SettlementRequest(line_id=line.line_id, operation="payment",
                         amount_paise=amount, reference="synthetic-replay-settlement"), suffix=line.line_id)
            self.payment_by_line[identity] = amount
        self.used_funds[tx] -= 1
        if self.used_funds[tx] == 0:
            self.command(tx, "complete")
            twin.counts["completed_groups"] += 1
        self.check_stock()

    def audit(self):
        twin, db = self.twin, self.db
        self.sync(twin.world.scenario.days)
        if any(self.used_funds.values()):
            raise AssertionError("Experimental execution remained incomplete beyond the route window")
        with db.connection() as link:
            settled = db.execute(link, "SELECT transaction_id,line_id,COUNT(*) AS entries,SUM(amount_paise) AS total "
                                 "FROM execution_finance WHERE kind='payment' GROUP BY transaction_id,line_id").fetchall()
            if any(row["entries"] != 1 for row in settled) or {
                (row["transaction_id"], row["line_id"]): row["total"] for row in settled
            } != self.payment_by_line:
                raise AssertionError("Phase 5 ledger did not match replay settlement")
        for shop in twin.shops:
            refresh_alerts(db, shop)
        map_view = business_layer(db, MapFilters(limit=500))
        for feature in map_view.features:
            for product in feature.properties["products"]:
                if product["observed_stock"] != twin.stock((feature.properties["shop_id"], product["canonical_product_id"])):
                    raise AssertionError("Phase 6 map disagrees with reconciled stock")
        tx_map = transaction_layer(db, TransactionFilters(status="completed"))
        report = business_report(db, ReportFilters(start=ANCHOR,
                                 end=ANCHOR + timedelta(days=twin.world.scenario.days - 1)), section="finance")
        amounts = {metric.key: metric.value for metric in report.sections[0].metrics}
        if amounts["settled"] != sum(self.payment_by_line.values()) or amounts["outstanding"] != 0:
            raise AssertionError("Phase 7 analytics did not match execution ledger")
        return {
            "ledger_reconciled": True, "map_shops": len(map_view.features), "completed_map_features": len(tx_map.features),
            "phase7_settled_paise": int(amounts["settled"]), "phase7_outstanding_paise": int(amounts["outstanding"]),
            "routes": len(self.routes), "route_distance_m": sum(row["distance_m"] for row in self.routes),
        }
