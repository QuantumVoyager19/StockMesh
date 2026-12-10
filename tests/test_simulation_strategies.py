from dataclasses import replace

from stockmesh.simulation.strategies import observed_rows, prediction, predictive, traditional
from stockmesh.simulation.twin import Twin
from stockmesh.simulation.world import Experiment, Scenario, build_world


def test_paired_strategies_replay_same_demand_and_reconcile(tmp_path):
    config = Experiment(scenario=Scenario(days=3), replications=1)
    world = build_world(config.scenario, config.seed, tmp_path)
    observed = []
    for index, policy in enumerate((traditional, lambda twin: predictive(twin, config),
                                   lambda twin: predictive(twin, config, redistribute=True))):
        twin = Twin(world)
        assert all(twin.run(policy).values())
        observed.append([(time, key, demand) for time, key, demand, _ in twin.demand_journal])
        assert twin.counts["served"] <= twin.counts["requested"]
        if index < 2:
            assert twin.counts["supplier_deliveries"] > 0
    assert observed[0] == observed[1] == observed[2]
    assert twin.counts["candidate_edges"] > 0 and twin.counts["successful_transfers"] > 0


def test_predictor_cannot_see_current_or_future_demand(tmp_path):
    world = build_world(Scenario(days=3), 2, tmp_path)
    altered = replace(world, demand=tuple(replace(event, quantity=100_000) for event in world.demand))
    one, two = Twin(world), Twin(altered)
    key = (world.shops[0].id, world.products[0].id)
    two.history[key][0] = (100_000, 100_000)
    two.history[key][1] = (100_000, 100_000)
    assert observed_rows(one, key) == observed_rows(two, key)
    assert prediction(one, key) == prediction(two, key)


def test_participation_gate_and_high_freight_do_not_force_a_transfer(tmp_path):
    for scenario in (Scenario(days=2, participation=0), Scenario(days=2, freight_paise_per_km=20_000)):
        config = Experiment(scenario=scenario, replications=1)
        twin = Twin(build_world(scenario, config.seed, tmp_path))
        twin.run(lambda state: predictive(state, config, redistribute=True))
        assert twin.counts["successful_transfers"] == 0
