"""Populate the date-specific, isolated PostgreSQL hackathon stack."""

import argparse
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
from pathlib import Path
from shutil import copytree
from time import time
from urllib.request import Request, urlopen

from demo_execution import proposal_request, run
from generate_sample_data import generate_dataset
from stockmesh.api.execution_schemas import ProposalRequest
from stockmesh.db.database import Database
from stockmesh.db.seed import seed_demo_data
from stockmesh.db.seed_fresh_demo import seed_fresh_demo_data
from stockmesh.demo_data import generate_fresh_demo_dataset
from stockmesh.services.analysis import analyze_network_inventory, refresh_alerts
from stockmesh.services.execution import execute
from stockmesh.services.execution_plan import create_proposal
from stockmesh.services.execution_store import ADMIN, ExecutionConflict
from stockmesh.services.inventory import set_inventory_count
from stockmesh.services.scheduler import run_scheduled_alert_refresh


OUTPUT = Path('/app/data/hackathon')
CENTRES = (('Pune', 18.528, 73.860), ('Mumbai', 19.078, 72.881),
           ('Nashik', 19.998, 73.790), ('Nagpur', 21.146, 79.088))


def write(name, value):
    (OUTPUT / name).write_text(json.dumps(value, indent=2, default=str) + '\n', encoding='utf-8')


def build_dataset(db, anchor):
    profiles, assortments = [], []
    sizes = (('small', 0.72), ('medium', 1.0), ('large', 1.22))
    for index in range(22):
        city, latitude, longitude = CENTRES[index % len(CENTRES)]
        tier, multiplier = sizes[index % len(sizes)]
        profiles.append((city, tier, multiplier, latitude, longitude))
        assortment = {1005 + (index * 7 + step) % 46 for step in range(6 + index % 5)}
        if index in (0, 4, 8, 12):
            assortment.update((1002, 1003))
        assortments.append(assortment)
    # Two competing donor–recipient pairs use milk product 1002. Product 1003 has
    # two depleted buyers and no supplier stock at either participating shop.
    targets = {(1, 1002): 90, (5, 1002): 76, (9, 1002): 0, (13, 1002): 0,
               (9, 1003): 0, (13, 1003): 0}
    base = OUTPUT / 'retail-csv'
    generate_dataset(
        base, 20261210, first_day=anchor - timedelta(days=179), profiles=profiles,
        events={anchor - timedelta(days=days): (label, spike) for days, label, spike in (
            (120, 'Synthetic neighbourhood fair', 1.4), (40, 'Synthetic festival', 1.6),
            (8, 'Synthetic weekend market', 1.5),
        )}, assortments=assortments, name_prefix='[SYNTHETIC DEMO] ', snapshot_targets=targets,
    )
    seeded = seed_demo_data(db, base)
    fresh = OUTPUT / 'paired-csv'
    generate_fresh_demo_dataset(fresh, as_of_date=anchor, seed=42)
    return seeded, seed_fresh_demo_data(db, fresh, today=date.today())


def api(path, data=None):
    headers = {'X-Admin-Token': os.environ['STOCKMESH_ADMIN_TOKEN']}
    if data is not None:
        headers['Content-Type'] = 'application/json'
        data = json.dumps(data, default=str).encode()
    with urlopen(Request(f'http://127.0.0.1:8000{path}', data=data, headers=headers), timeout=180) as response:
        return json.load(response)


def procurement_payload(allocation, network, today):
    buyers = [row for row in network['recommendations'] if row['canonical_product_id'] == 1003
              and row['shop_id'] in (9, 13)]
    need = [int(float(row['shortage'])) for row in buyers]
    if len(need) != 2 or min(need) < 2:
        raise RuntimeError(f'Expected two genuine procurement shortages, got {need}')
    empty_allocation = deepcopy(allocation)
    empty_allocation['policy']['transfer_quotes'] = {}
    empty_allocation['expected_sell_through'] = {}
    suppliers = []
    for index, (price, delivery, lead, capacity) in enumerate((
        (4000, 650, 1, sum(need)), (4700, 850, 1, sum(need)), (4900, 500, 1, sum(need)),
        (4550, 400, 4, sum(need)), (4400, 1000, 2, max(need)),
    ), start=1):
        supplier = {
            'supplier_id': f'synthetic-pune-supplier-{index}', 'provenance': 'synthetic',
            'covered_shop_ids': [row['shop_id'] for row in buyers], 'fixed_delivery_paise': delivery,
            'platform_fee_paise': 50, 'catalogue': [{
                'quote_id': f'quote-{index}-taaza', 'canonical_product_id': 1003, 'unit': 'pack',
                'valid_from': today, 'valid_until': today + timedelta(days=3), 'unit_price_paise': price,
                'available_quantity': capacity, 'pack_size': 1, 'variable_delivery_paise_per_unit': 5,
                'lead_days': lead,
            }],
        }
        if index == 1:
            minimum = max(need) + 1
            supplier.update(minimum_order_quantity=minimum, minimum_order_unit='pack')
            supplier['catalogue'][0]['tiers'] = [{'threshold': minimum, 'unit_price_paise': price - 150}]
        suppliers.append(supplier)
    return {
        'allocation': empty_allocation, 'suppliers': suppliers,
        'budgets': [{'shop_id': row['shop_id'], 'budget_paise': 500000} for row in buyers],
        'requirements': [{'shop_product_id': row['shop_product_id'], 'deadline': today + timedelta(days=2),
                          'expected_sell_through': '0.99'} for row in buyers],
        'allow_synthetic_suppliers': True,
    }


def validate_routes(routing, independent, planning):
    assert not routing['unscheduled'] and not independent['unscheduled']
    vehicle_by_id = {vehicle['vehicle_id']: vehicle for vehicle in planning['fleet']}
    covered = []
    for result in (routing, independent):
        result_shipments = set()
        for route in result['routes']:
            picked_up = set()
            vehicle = vehicle_by_id[route['vehicle_id']]
            assert route['peak_load_grams'] <= vehicle['capacity_grams']
            assert route['peak_load_ml'] <= vehicle['capacity_ml']
            for stop in route['stops']:
                shipment = stop['shipment_id']
                if stop['kind'] == 'pickup':
                    assert shipment not in picked_up
                    picked_up.add(shipment)
                elif stop['kind'] == 'delivery':
                    assert shipment in picked_up and shipment not in result_shipments
                    result_shipments.add(shipment)
        covered.append(result_shipments)
    assert covered[0] and covered[0] == covered[1]
    assert routing['total_logistics_paise'] <= independent['total_logistics_paise']


def cancelled_example(db, reports):
    if 'cancelled_transaction_id' in reports:
        return
    planning = json.loads((OUTPUT / 'planning.json').read_text())
    allocation = json.loads((OUTPUT / 'contested.json').read_text())
    planning['procurement'] = {**planning['procurement'], 'allocation': allocation,
                               'suppliers': [], 'budgets': [], 'requirements': []}
    stop = {'window': {'start_seconds': 0, 'end_seconds': 14400}, 'service_seconds': 120, 'handling_paise': 15}
    planning['stop_terms'] = {f'shop:{shop}': {'pickup': stop, 'delivery': stop} for shop in (1, 5, 9, 13)}
    planning['cargo']['1002'] = planning['cargo'].pop('1001')
    for vehicle in planning['fleet']:
        vehicle.update(capacity_grams=60000, capacity_ml=60000)
    now = int(time())
    planning['planning_start'] = datetime.fromtimestamp(now + 120, timezone.utc)
    proposal = ProposalRequest.model_validate({
        'planning': planning, 'approval_deadline': datetime.fromtimestamp(now + 90, timezone.utc),
        'payment_terms': 'Synthetic cancellation example. No stock should be dispatched.',
    })
    created = create_proposal(db, proposal, 'hackathon-cancelled-example-proposal', now)
    transaction = created['transaction_id']
    cancelled = execute(db, transaction, ADMIN, 'cancel', None, 'hackathon-cancelled-example', now=now)
    assert cancelled['state'] == 'cancelled'
    reports['cancelled_transaction_id'] = transaction


def capture_supported_demo_horizons(db, results):
    if 'prepared_forecast_horizons' in results:
        return
    with db.connection() as connection:
        shop_ids = [row['shop_id'] for row in db.execute(connection, 'SELECT shop_id FROM shops ORDER BY shop_id').fetchall()]
    for horizon in (14, 30):
        print(f'Capturing {horizon}-day forecasts and map coverage...', flush=True)
        for shop in shop_ids:
            refresh_alerts(db, shop, requested_horizon_days=horizon)
    # Restore the regular seven-day operational alert set after the extra snapshots.
    results['final_seven_day_refresh'] = run_scheduled_alert_refresh(db)
    results['prepared_forecast_horizons'] = [7, 14, 30]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('reference_date', type=date.fromisoformat)
    anchor = parser.parse_args().reference_date
    db = Database()
    if db.url.split('@')[-1] != 'db:5432/stockmesh_hackathon':
        raise SystemExit('This command requires the isolated stockmesh_hackathon Compose database.')
    model_dir = Path('/app/artifacts/models')
    if not (model_dir / 'metadata.json').is_file():
        copytree('/workspace/reference-model', model_dir, dirs_exist_ok=True)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    saved_results = OUTPUT / 'results.json'
    if saved_results.exists():
        results = json.loads(saved_results.read_text())
        cancelled_example(db, results)
        capture_supported_demo_horizons(db, results)
        write('results.json', results)
        print('Existing date-specific synthetic demo is ready.', flush=True)
        return
    with db.connection() as connection:
        if db.execute(connection, 'SELECT COUNT(*) AS count FROM shops WHERE name NOT LIKE ?',
                      ('[SYNTHETIC DEMO] %',)).fetchone()['count']:
            raise SystemExit('Unexpected existing shops in the demo database.')

    base, paired = build_dataset(db, anchor)
    print(f'Dataset loaded: {base}; fixture: {paired}', flush=True)
    network = analyze_network_inventory(db)
    primary = [row for row in network['recommendations'] if row['canonical_product_id'] == 1001]
    donor = next(row for row in primary if row['actionable'] and row['transferable_surplus'] > 0)
    buyer = next(row for row in primary if row['actionable'] and row['shortage'] > 0)
    now = int(time())
    proposal = proposal_request(network, now)
    planning = proposal.planning.model_dump(mode='json')
    allocation = planning['procurement']['allocation']
    negative = deepcopy(allocation)
    negative['transport_per_unit_km_inr'] = '100'
    contested = deepcopy(allocation)
    contested['policy']['transfer_quotes'] = {'1002': {'unit': 'pack', 'price_per_unit_inr': '31'}}
    contested['expected_sell_through'] = {'1002': '0.99'}
    procurement = procurement_payload(allocation, network, date.today())
    for name, payload in (('planning.json', planning), ('allocation.json', allocation),
                          ('unprofitable.json', negative), ('contested.json', contested), ('procurement.json', procurement)):
        write(name, payload)

    print('Executing planner HTTP routes and synthetic lifecycle...', flush=True)
    candidates = api('/admin/optimization/candidates', allocation['policy'])
    transfer = api('/admin/optimization/allocations', allocation)
    blocked = api('/admin/optimization/allocations', negative)
    multi = api('/admin/optimization/allocations', contested)
    pooled = api('/admin/optimization/procurement', procurement)
    solo = api('/admin/optimization/procurement', {**procurement, 'mode': 'individual'})
    unviable = deepcopy(procurement)
    for supplier in unviable['suppliers']:
        supplier['catalogue'][0].update(unit_price_paise=99999, tiers=[])
    no_purchase = api('/admin/optimization/procurement', unviable)
    routing = api('/admin/optimization/logistics', planning)
    independent = api('/admin/optimization/logistics', {**planning, 'method': 'independent'})
    assert transfer['allocations'] and not blocked['allocations']
    assert len({row['supplier']['shop_id'] for row in multi['allocations']}) > 1
    assert len({row['receiver']['shop_id'] for row in multi['allocations']}) > 1
    for row in multi['allocations']:
        supplier = row['supplier']['shop_product_id']
        allocated = sum(Decimal(edge['quantity']) for edge in multi['allocations']
                        if edge['supplier']['shop_product_id'] == supplier)
        assert allocated <= Decimal(str(next(item['transferable_surplus'] for item in network['recommendations']
                                             if item['shop_product_id'] == supplier)))
    assert pooled['orders'] and pooled['landed_paise'] < solo['landed_paise'] and not no_purchase['orders']
    validate_routes(routing, independent, planning)
    write('planning-results.json', {'candidates': candidates, 'transfer': transfer, 'unprofitable': blocked,
          'contested': multi, 'pooled': pooled, 'individual': solo, 'unviable': no_purchase,
          'routing': routing, 'independent': independent})
    # The clock is advanced only for this fictional transaction. The live API's
    # freshness window and the timestamps already in the database are untouched.
    now = int(time())
    lifecycle_file = OUTPUT / 'lifecycle.json'
    if lifecycle_file.exists():
        lifecycle = json.loads(lifecycle_file.read_text())
    else:
        lifecycle = run(db, proposal_request(network, now), now)
        write('lifecycle.json', lifecycle)
    transaction = lifecycle['transaction_id']
    execute(db, transaction, ADMIN, 'complete', None, 'demo-complete-', now=now)
    try:
        execute(db, transaction, ADMIN, 'complete', None, 'demo-duplicate-completion', now=now)
    except ExecutionConflict:
        lifecycle['duplicate_completion_rejected'] = True
    else:
        raise RuntimeError('A completed transaction accepted another completion.')
    for row in (donor, buyer):
        product = row['shop_product_id']
        set_inventory_count(db, product, row['current_stock'], idempotency_key=f'demo-next-cycle-{product}',
                            note='Synthetic next-cycle physical count after the completed demonstration')
    refresh = run_scheduled_alert_refresh(db)
    results = {
        'as_of_date': anchor, 'synthetic': True, 'primary_shops': {'donor': donor['shop_id'], 'buyer': buyer['shop_id']},
        'base_seed': base, 'paired_seed': paired, 'lifecycle': lifecycle, 'refresh': refresh,
    }
    cancelled_example(db, results)
    write('results.json', results)
    capture_supported_demo_horizons(db, results)
    write('results.json', results)
    print(f"Completed synthetic transaction {lifecycle['transaction_id']}", flush=True)


if __name__ == '__main__':
    main()
