"""Replay an additive, date-anchored synthetic operations history in the demo only."""

import argparse
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
import json

from stockmesh.api.execution_schemas import ApprovalRequest, DeliveryRequest, LineRequest, ProposalRequest, SettlementRequest, TokenRequest
from stockmesh.db.database import Database
from stockmesh.services.analysis import analyze_shop_inventory, refresh_alerts
from stockmesh.services.execution import execute
from stockmesh.services.execution_handover import issue_token
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN, ExecutionConflict
from stockmesh.services.execution_views import transaction_view
from stockmesh.services.inventory import apply_inventory_operation, set_inventory_count
from stockmesh.services.replay_clock import ReplayClock, replay_clock
from stockmesh.services.unmet_demand import record_unmet_demand


PREFIX = 'synthetic-analytics-v1'
UTC = timezone.utc


class HistoryDatabase(Database):
    """Run service transactions on the replay connection and its private views."""

    def __init__(self, url, connection):
        super().__init__(url)
        self.replay_connection = connection

    @contextmanager
    def connection(self):
        yield self.replay_connection

    @contextmanager
    def transaction(self):
        with self.replay_connection.transaction():
            yield self.replay_connection

    def sql(self, query, params=()):
        return self.execute(self.replay_connection, query, params)


def instant(day, hour=3):
    return datetime.combine(day, time(hour), UTC)


@contextmanager
def replay_day(db, at):
    db.sql("SELECT set_config('stockmesh.replay_day', ?, true)", (at.date().isoformat(),))
    token = replay_clock.set(ReplayClock(lambda: at))
    try:
        yield
    finally:
        replay_clock.reset(token)


def set_replay_views(db):
    day = "current_setting('stockmesh.replay_day')::date"
    db.sql(f'CREATE TEMP VIEW historical_sales AS SELECT * FROM public.historical_sales WHERE sale_date < {day}')
    db.sql(f"CREATE TEMP VIEW unmet_demand AS SELECT * FROM public.unmet_demand WHERE occurred_at < {day}::timestamp AT TIME ZONE 'UTC'")
    db.sql(f"CREATE TEMP VIEW incoming_purchases AS SELECT * FROM public.incoming_purchases WHERE ordered_at < ({day} + 1)::timestamp AT TIME ZONE 'UTC'")


def position(db, shop_product):
    return db.sql('SELECT current_stock, reserved_stock FROM inventory WHERE shop_product_id = ?', (shop_product,)).fetchone()


def movement(db, product, operation, amount, at, key, note):
    if not amount:
        return
    apply_inventory_operation(db, product, operation, amount, idempotency_key=key, note=f'{PREFIX}: {note}',
                              recorded_at=at, synthetic=True)


def count_stock(db, product, target, at, key):
    if position(db, product)['current_stock'] != target:
        set_inventory_count(db, product, target, idempotency_key=key, note=f'{PREFIX}: seasonal physical count')
        db.sql('UPDATE inventory_movements SET occurred_at = ? WHERE shop_product_id = ? AND idempotency_key = ?',
               (at, product, key))


def retail_activity(db, shops, anchor, tag):
    for age in (68, 39, 12):
        day = anchor - timedelta(days=age)
        at = instant(day)
        for shop in shops:
            row = db.sql('SELECT p.shop_product_id, p.selling_price, s.quantity_sold '
                         'FROM shop_products p JOIN public.historical_sales s USING(shop_product_id) '
                         'WHERE p.shop_id=? AND s.sale_date=? AND s.quantity_sold>=1 '
                         'ORDER BY p.canonical_product_id LIMIT 1', (shop, day)).fetchone()
            if row is None:
                raise RuntimeError(f'No historical SKU for shop {shop} on {day}')
            product = row['shop_product_id']
            key = f'{tag}:retail:{shop}:{day}'
            waste = int((shop + age) % 5 != 0 and shop % 4 != 0)
            movement(db, product, 'purchase', 2 + waste, at, key + ':restock', 'small replenishment delivered')
            movement(db, product, 'waste', waste, at + timedelta(minutes=15), key + ':waste',
                     'one damaged or expired pack removed during stock rotation')
            # One recorded sale was part of the partially filled customer request.
            # The next day the customer returned for its remaining pack.
            event = record_unmet_demand(
                db, shop_id=shop, shop_product_id=product, requested_quantity=2, fulfilled_quantity=1,
                occurred_at=(at + timedelta(hours=10)).isoformat(), reason='partial_fill',
                source=PREFIX, confirmed_shared_id=key,
            )
            db.sql('UPDATE public.unmet_demand SET is_synthetic=TRUE WHERE unmet_demand_id=?', (event['unmet_demand_id'],))
            followup = day + timedelta(days=1)
            changed = db.sql('SELECT sale_id FROM public.historical_sales WHERE shop_product_id=? AND sale_date=? '
                             'AND is_synthetic AND sales_amount IS NOT NULL', (product, followup)).fetchone()
            if changed is None:
                raise RuntimeError(f'Missing synthetic follow-up sales row: {shop}, {followup}')
            movement(db, product, 'sale', 1, instant(followup, 13), key + ':followup',
                     f'follow-up pack for request {event["unmet_demand_id"]}; sale {changed["sale_id"]}')


def planning_payload(db, at, shops, product, kind, products):
    donor = shops[0] if kind == 'transfer' else None
    receivers = shops[1:] if donor else shops
    first = products[shops[0]]
    policy = {'sourcing_radius_km': 10, 'transfer_quotes': {}, 'transport_base_inr': 0,
              'transport_per_km_inr': 0, 'platform_fee_rate': '0.01', 'minimum_supplier_margin': '0.01',
              'minimum_receiver_margin': '0.01', 'include_demo_data': True}
    sell_through = {}
    if donor:
        quote = (first['procurement_cost'] + products[receivers[0]]['selling_price']) / 2
        policy['transfer_quotes'] = {product: {'unit': 'pack', 'price_per_unit_inr': quote}}
        sell_through = {product: '0.99'}
    supplier = 'analytics-fictional-pune-wholesale'
    suppliers = []
    if not donor:
        price = int(min(row['procurement_cost'] for row in products.values()) * 100) - 300
        suppliers = [
            {'supplier_id': name, 'provenance': 'synthetic', 'covered_shop_ids': receivers,
             'fixed_delivery_paise': fixed, 'platform_fee_paise': 10,
             'catalogue': [{'quote_id': f'{name}-{product}', 'canonical_product_id': product, 'unit': 'pack',
                            'valid_from': at.date(), 'valid_until': at.date() + timedelta(days=2),
                            'unit_price_paise': rate, 'available_quantity': 100, 'pack_size': 1,
                            'variable_delivery_paise_per_unit': 5, 'lead_days': 0,
                            'tiers': [{'threshold': 12, 'unit_price_paise': rate - 100}] if name == supplier else []}]}
            for name, rate, fixed in ((supplier, price, 250), (supplier + '-backup', price + 250, 180))
        ]
    scope = [f'shop:{shop}' for shop in shops]
    supplier_places = [f'supplier:{entry["supplier_id"]}' for entry in suppliers]
    window = {'start_seconds': 0, 'end_seconds': 3600}
    stop = {'window': window, 'service_seconds': 60, 'handling_paise': 10}
    latitude, longitude = float(first['latitude']), float(first['longitude'])
    locations = {'analytics-depot': {'latitude': latitude, 'longitude': longitude + .002}}
    locations.update({name: {'latitude': latitude + .004, 'longitude': longitude - .003 * (index + 1)}
                      for index, name in enumerate(supplier_places)})
    planning = {
        'procurement': {'allocation': {'policy': policy, 'expected_sell_through': sell_through,
                                       'transport_per_unit_km_inr': '0.05'},
                        'suppliers': suppliers, 'budgets': [{'shop_id': shop, 'budget_paise': 200000} for shop in receivers] if suppliers else [],
                        'requirements': [{'shop_product_id': products[shop]['shop_product_id'],
                                          'deadline': at.date() + timedelta(days=1), 'expected_sell_through': '0.99'}
                                         for shop in receivers] if suppliers else [],
                        'allow_synthetic_suppliers': True, 'mode': 'individual' if kind == 'individual' else 'collective'},
        'planning_start': at + timedelta(minutes=3), 'locations': locations,
        'stop_terms': {name: {'pickup': stop, 'delivery': stop} for name in scope + supplier_places},
        'cargo': {product: {'unit': 'pack', 'weight_grams_per_unit': 600, 'volume_ml_per_unit': 750, 'storage': 'chilled'}},
        'fleet': [{'vehicle_id': f'analytics-van-{i}', 'start_location_id': 'analytics-depot', 'end_location_id': 'analytics-depot',
                   'capacity_grams': 40000, 'capacity_ml': 40000, 'storage': 'chilled', 'availability': window,
                   'max_distance_m': 35000, 'max_duration_seconds': 3600, 'activation_paise': 100,
                   'distance_paise_per_km': 30, 'time_paise_per_minute': 4} for i in (1, 2)],
        'matrix': {'provider': 'haversine', 'approximate_speed_kmph': 30}, 'search_seconds': .2,
    }
    return ProposalRequest.model_validate({'planning': planning, 'approval_deadline': at + timedelta(minutes=2),
                                          'reservation_minutes': 90, 'payment_terms': f'{PREFIX}: fictional {kind} terms'})


def run_case(db, at, shops, product, kind, outcome, key):
    products = {shop: db.sql('SELECT p.*, s.latitude, s.longitude FROM shop_products p JOIN shops s USING(shop_id) '
                             'WHERE p.shop_id=? AND p.canonical_product_id=?', (shop, product)).fetchone() for shop in shops}
    staged = {}
    with replay_day(db, at):
        for shop, item in products.items():
            pid = item['shop_product_id']
            live = position(db, pid)
            past = db.sql('SELECT COALESCE(SUM(quantity_delta),0) AS stock, COALESCE(SUM(reserved_delta),0) AS reserved '
                          'FROM inventory_movements WHERE shop_product_id=? AND occurred_at<?', (pid, at)).fetchone()
            if not 0 <= past['reserved'] <= past['stock']:
                raise RuntimeError(f'Historical ledger does not reconcile for product {pid}')
            staged[pid] = live, past['stock'], past['reserved']
            db.sql('UPDATE inventory SET current_stock=?, reserved_stock=? WHERE shop_product_id=?',
                   (past['stock'], past['reserved'], pid))
            row = next(row for row in analyze_shop_inventory(db, shop)['products'] if row['shop_product_id'] == pid)
            target = int(row['target_inventory'])
            aiming = target + 17 if kind == 'transfer' and shop == shops[0] else max(0, target - 12)
            count_stock(db, pid, max(past['reserved'], aiming), at - timedelta(seconds=2), f'{key}:opening:{pid}')

        request = planning_payload(db, at, shops, product, kind, products)
        opening = sum(position(db, pid)['current_stock'] for pid in staged)
        now = int(at.timestamp())
        result = create_proposal(db, request, key, now, shop_scope=frozenset(shops))
        tx = result['transaction_id']

        def view():
            return transaction_view(db, db.replay_connection, tx, ADMIN)

        def command(action, body=None, *, actor=ADMIN, offset=1, suffix='', timestamp=None):
            last = db.sql('SELECT COALESCE(MAX(movement_id), 0) AS id FROM inventory_movements').fetchone()['id']
            when = timestamp if timestamp is not None else now + offset
            answer = execute(db, tx, actor, action, body, f'{key}:{action}:{suffix}', now=when)
            db.sql('UPDATE inventory_movements SET occurred_at=?, note=? || COALESCE(note, \'\') WHERE movement_id>?',
                   (datetime.fromtimestamp(when, UTC), PREFIX + ': ', last))
            return answer

        if outcome != 'awaiting_approval':
            participants = db.sql('SELECT shop_id FROM execution_participants WHERE transaction_id=? ORDER BY shop_id', (tx,)).fetchall()
            for participant in participants:
                shop = participant['shop_id']
                command('approve', ApprovalRequest(version=1, decision='approved'), actor=f'shop:{shop}', suffix=str(shop))
            command('reserve', offset=15)
        quantities = {}
        if outcome == 'cancelled':
            command('cancel', offset=45)
        elif outcome in {'completed', 'delivered'}:
            if any(line.source_kind == 'procurement' for line in view().lines):
                command('confirm-suppliers', offset=20)
                db.sql('UPDATE public.incoming_purchases SET ordered_at=? WHERE purchase_id IN '
                       '(SELECT purchase_id FROM execution_lines WHERE transaction_id=?)', (at + timedelta(seconds=20), tx))
            command('schedule', offset=25)
            lines = sorted(view().lines, key=lambda line: (line.pickup_epoch, line.line_id))
            for line in lines:
                command('dispatch', LineRequest(line_id=line.line_id), timestamp=line.pickup_epoch, suffix=line.line_id)
            for line in sorted(lines, key=lambda line: (line.delivery_epoch, line.line_id)):
                token = issue_token(db, tx, TokenRequest(line_id=line.line_id, purpose='delivery'), now=line.delivery_epoch)
                command('deliver', DeliveryRequest(line_id=line.line_id, token=token['verification_token'],
                        canonical_product_id=line.canonical_product_id, received=line.quantity, accepted=line.quantity,
                        batch_reference=PREFIX), actor=f'shop:{line.destination_shop_id}', timestamp=line.delivery_epoch,
                        suffix=line.line_id)
                quantities[line.source_kind] = quantities.get(line.source_kind, Decimal(0)) + line.quantity
            last = max(line.delivery_epoch for line in lines)
            current = view()
            if outcome == 'completed':
                for line in current.lines:
                    command('settle', SettlementRequest(line_id=line.line_id, operation='payment', amount_paise=line.outstanding_paise,
                            reference=f'{PREFIX}:{line.line_id}'), timestamp=last + 60, suffix=line.line_id)
                command('complete', timestamp=last + 61)
                assert command('complete', timestamp=last + 62)['state'] == 'completed'
                try:
                    command('complete', timestamp=last + 63, suffix='duplicate')
                except ExecutionConflict:
                    pass
                else:
                    raise RuntimeError('A duplicate completion was accepted')
            else:
                line = current.lines[0]
                command('settle', SettlementRequest(line_id=line.line_id, operation='payment', amount_paise=line.outstanding_paise // 2,
                        reference=f'{PREFIX}:partial-payment'), timestamp=last + 60, suffix=line.line_id)

        final = view()
        if final.state != outcome:
            raise RuntimeError(f'Expected {outcome}, reached {final.state}')
        assert sum(position(db, pid)['current_stock'] for pid in staged) - opening == quantities.get('procurement', 0)
        # Close the market-event stock cycle to the already-recorded end-of-event
        # base balance. These balanced count adjustments preserve later base sales.
        released = sum(line.reserved for line in final.lines)
        assert not released
        after_time = at + timedelta(hours=2)
        for pid, (live, stock, reserved) in staged.items():
            assert position(db, pid)['reserved_stock'] == reserved
            count_stock(db, pid, stock, after_time, f'{key}:closing:{pid}')
            db.sql('UPDATE inventory SET current_stock=?, reserved_stock=? WHERE shop_product_id=?',
                   (live['current_stock'], live['reserved_stock'], pid))
        return {'transaction': tx, 'date': at.date(), 'shops': shops, 'product': product,
                'state': final.state, 'accepted': quantities, 'due_paise': sum(line.outstanding_paise for line in final.lines)}


def forecast_history(db, shops, anchor):
    for age in (60, 45, 24, 12):
        issued = instant(anchor - timedelta(days=age), 0)
        with replay_day(db, issued):
            for shop in shops:
                for row in analyze_shop_inventory(db, shop)['products']:
                    if row['forecast_freshness'] != 'fresh' or row['forecast_horizon_days'] != 7:
                        continue
                    db.sql('INSERT INTO forecasts (shop_product_id, as_of_date, generated_at, horizon_days, '
                           'predicted_demand, confidence, forecast_method, data_freshness, contains_synthetic_data) '
                           'VALUES (?,?,?,7,?,?,?,\'fresh\',TRUE) ON CONFLICT DO NOTHING',
                           (row['shop_product_id'], row['as_of_date'], issued, row['predicted_demand'],
                            row['forecast_confidence'], row['forecast_method']))


def refresh_live_horizons(db, shop_ids):
    for horizon in (14, 30, 7):
        for shop in shop_ids:
            refresh_alerts(db, shop, requested_horizon_days=horizon)
        print(f'Reconciled current {horizon}-day forecasts for {len(shop_ids)} shops.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of', type=date.fromisoformat, required=True)
    parser.add_argument('--refresh', action='store_true', help='Refresh current forecasts and alert snapshots after replay')
    args = parser.parse_args()
    anchor = args.as_of
    base = Database()
    if base.url.rsplit('@', 1)[-1] != 'db:5432/stockmesh_hackathon':
        raise SystemExit('This replay is restricted to the dedicated hackathon PostgreSQL database.')
    if anchor > datetime.now(UTC).date():
        raise SystemExit('Choose an as-of date no later than the current UTC date.')
    tag = f'{PREFIX}:{anchor}'
    with base.transaction() as connection:
        db = HistoryDatabase(base.url, connection)
        db.sql('SELECT pg_advisory_xact_lock(213449285)')
        shops = db.sql('SELECT shop_id, name FROM shops ORDER BY shop_id').fetchall()
        if len(shops) != 24 or any(not row['name'].startswith('[SYNTHETIC DEMO] ') for row in shops):
            raise SystemExit('Expected precisely the existing 24 synthetic demo shops.')
        shop_ids = [row['shop_id'] for row in shops]
        existing = db.sql('SELECT confirmed_shared_id FROM unmet_demand WHERE source=? LIMIT 1', (PREFIX,)).fetchone()
        if existing:
            if existing['confirmed_shared_id'].startswith(tag + ':'):
                print('Synthetic analytics history already committed; no records were duplicated.')
                if args.refresh:
                    refresh_live_horizons(base, shop_ids)
                return
            raise SystemExit('An earlier dated analytics history already exists in this volume.')
        db.sql('SELECT shop_product_id FROM inventory ORDER BY shop_product_id FOR UPDATE').fetchall()
        retail_activity(db, shop_ids, anchor, tag)
        set_replay_views(db)
        results = []
        for age, scope, product, kind, status in (
            (60, (1, 9), 1002, 'transfer', 'completed'), (43, (9, 13), 1003, 'collective', 'completed'),
            (28, (5, 13), 1002, 'transfer', 'cancelled'), (22, (1, 9), 1002, 'transfer', 'completed'),
            (17, (9, 13), 1003, 'collective', 'completed'), (9, (1,), 1003, 'individual', 'delivered'),
            (5, (13,), 1003, 'individual', 'completed'),
        ):
            when = instant(anchor - timedelta(days=age), 4)
            result = run_case(db, when, scope, product, kind, status, f'{tag}:{age}:{kind}')
            results.append(result)
            print(json.dumps(result, default=str), flush=True)
        forecast_history(db, shop_ids, anchor)
        # A current proposal uses ordinary current forecasts and real closing stock.
        db.sql("SELECT set_config('stockmesh.replay_day', '9999-12-30', true)")
        at = datetime.now(UTC).replace(microsecond=0)
        if at.date() == anchor:
            scope = (5, 13)
            products = {shop: db.sql('SELECT p.*,s.latitude,s.longitude FROM shop_products p JOIN shops s USING(shop_id) '
                                     'WHERE p.shop_id=? AND p.canonical_product_id=1002', (shop,)).fetchone() for shop in scope}
            request = planning_payload(db, at, scope, 1002, 'transfer', products)
            request = request.model_copy(update={'approval_deadline': at + timedelta(minutes=45)})
            pending = create_proposal(db, request, f'{tag}:pending', int(at.timestamp()), shop_scope=frozenset(scope))
            results.append(pending)
            print(json.dumps(pending), flush=True)
        invalid = db.sql('WITH sums AS (SELECT shop_product_id,SUM(quantity_delta) q,SUM(reserved_delta) r '
                         'FROM inventory_movements GROUP BY shop_product_id) SELECT COUNT(*) n FROM inventory i '
                         'JOIN sums USING(shop_product_id) WHERE current_stock<>q OR reserved_stock<>r OR reserved_stock>current_stock').fetchone()['n']
        if invalid:
            raise RuntimeError(f'{invalid} stock rows failed ledger reconciliation')
    print(f'Committed {len(results)} synthetic execution groups and 72 retail restock/fulfilment cycles.', flush=True)
    if args.refresh:
        refresh_live_horizons(base, shop_ids)


if __name__ == '__main__':
    main()
