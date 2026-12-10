from datetime import datetime

from stockmesh.demo_data import INDIA_TZ
from stockmesh.services.replay_clock import ReplayClock, replay_clock
from stockmesh.simulation.execution import ExecutionReplay
from stockmesh.simulation.twin import Twin
from stockmesh.simulation.world import Experiment, Scenario, build_world, epoch


def test_production_replay_settles_transfers_and_procurement(tmp_path, monkeypatch):
    operational = tmp_path / "operational.sqlite"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{operational.as_posix()}")
    setup = Experiment(scenario=Scenario(days=4), replications=1, search_seconds=.3)
    world = build_world(setup.scenario, setup.seed, tmp_path / "fixture")
    twin = Twin(world)
    token = replay_clock.set(ReplayClock(lambda: datetime.fromtimestamp(epoch(twin.at), INDIA_TZ)))
    try:
        execution = ExecutionReplay(twin, setup, tmp_path / "private")
        assert all(twin.run(execution.plan).values())
        audit = execution.audit()
    finally:
        replay_clock.reset(token)
    assert audit["map_shops"] == 2 and audit["ledger_reconciled"]
    assert audit["completed_map_features"] and audit["phase7_settled_paise"] > 0
    assert twin.counts["successful_transfers"] > 0 and twin.counts["supplier_deliveries"] > 0, twin.counts
    assert sum(execution.transfers.values()) == twin.counts["redistributed"]
    assert any(kind == "managed_supplier_receipt" for _, kind, *_ in twin.stock_journal)
    assert not operational.exists()
