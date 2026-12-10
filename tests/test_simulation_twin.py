from dataclasses import replace

from stockmesh.simulation.twin import Order, Twin
from stockmesh.simulation.world import DAY, Demand, Scenario, build_world


def test_world_replay_is_byte_stable_and_uses_existing_seed(tmp_path):
    config = Scenario(days=3, shops=2, products=1)
    first = build_world(config, 42, tmp_path / "one")
    again = build_world(config, 42, tmp_path / "two")
    different = build_world(config, 43, tmp_path / "three")
    assert first.fingerprint == again.fingerprint != different.fingerprint
    assert [row.quantity for row in first.opening] == [112, 2]
    assert len(first.opening[0].history) == 180


def test_twin_reconciles_observed_demand_transfers_purchases_and_expiry(tmp_path):
    world = build_world(Scenario(days=2), 3, tmp_path)
    opening = tuple(replace(row, quantity=6 if row.shop == 1 else 0, reserved=0, expiry_day=1)
                    for row in world.opening)
    product = world.products[0].id
    demands = (Demand(8 * 3600 + 30, 2, product, 3, False), Demand(12 * 3600, 2, product, 6, True))
    twin = Twin(replace(world, opening=opening, demand=demands))

    def policy(state):
        if state.day == 0:
            assert state.dispatch_peer("peer", 1, 2, product, 2, 5000, 200, 20, 9 * 3600)
            assert state.place(Order(2, product, "local", 2, 4800, 150))
            assert not state.place(Order(2, product, "local", 1, 999_000_000, 1))

    assert all(twin.run(policy).values())
    assert twin.counts["requested"] == 9 and twin.counts["served"] == 4
    assert twin.history[(2, product)][0] == (4, 2)
    assert twin.counts["expired"] == 4
    assert twin.counts["successful_transfers"] == 1
    assert twin.supplier_receipts[product] == 2
    assert sum(twin.cash.values()) == 2 * world.scenario.actual_budget + 4 * world.products[0].retail - 5170
    assert twin.statistics["stockout_seconds"] > 0


def test_supplier_cancel_releases_budget_and_arrivals_respect_order(tmp_path):
    world = build_world(Scenario(days=3), 1, tmp_path)
    product = world.products[0].id
    supply = tuple(replace(row, cancelled=True, delay_days=1) if (row.day, row.supplier) == (0, "local") else row
                   for row in world.supply)
    twin = Twin(replace(world, supply=supply, demand=()))

    def policy(state):
        if state.day == 0:
            assert state.place(Order(2, product, "local", 5, 10_000, 100))
        if state.day == 1:
            assert state.available_cash(2) == world.scenario.actual_budget - 10_100

    assert all(twin.run(policy).values())
    assert twin.counts["supplier_cancellations"] == 1
    assert twin.available_cash(2) == world.scenario.actual_budget
    assert twin.supplier_receipts[product] == 0
