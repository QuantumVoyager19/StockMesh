from stockmesh.simulation.studies import SCENARIOS, cases, study_run
from stockmesh.simulation.world import build_world


def test_all_scenarios_and_stress_sizes_are_explicit(tmp_path):
    assert [name for name, _ in cases("scenarios", 2)] == list(SCENARIOS)
    assert [case.shops for _, case in cases("stress", 1)] == [10, 20, 50, 100]
    for name, case in cases("scenarios", 6):
        world = build_world(case, 42, tmp_path / name)
        assert world.fingerprint
        if name == "dead_stock":
            assert not any(world.opening[0].history[-95:])
        if name == "supplier_disruption":
            assert any(row.delay_days or row.cancelled for row in world.supply)
        if name == "expiry":
            assert all(row.expiry_day <= 3 for row in world.opening)


def test_small_sensitivity_study_persists_every_case(tmp_path, monkeypatch):
    monkeypatch.setattr("stockmesh.simulation.studies.SENSITIVITY", {"participation": (0,)})
    result = study_run("sensitivity", tmp_path / "study", 1, 42, 1, .25, notify=lambda _: None)
    assert set(result) == {"control", "participation-0"}
    assert result["participation-0"]["summary"]["D"]["successful_transfers"]["mean"] == 0
    assert (tmp_path / "study" / "participation-0" / "report.json").is_file()
