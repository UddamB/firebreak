import pytest

from firebreak.graph.guardrails import verify_recovery
from firebreak.sim import SCENARIOS, World
from firebreak.sim.analysis import find_onset

ALL = pytest.mark.parametrize("scenario", SCENARIOS.values(), ids=SCENARIOS.keys())


@ALL
@pytest.mark.parametrize("seed", range(5))
def test_onset_is_detected_within_three_minutes(scenario, seed):
    onset = find_onset(World(scenario, seed=seed).sli())
    assert onset is not None
    assert 0 <= onset - scenario.onset_min <= 3


@ALL
def test_metrics_unrelated_to_the_fault_have_no_onset(scenario):
    world = World(scenario)
    for m in scenario.metrics:
        if m.amplitude == 0 and m.drift is None:
            assert find_onset(world.series(m.service, m.name)) is None, m


@ALL
def test_the_true_fix_resolves_and_nothing_else_does(scenario):
    expected = {"resolves": "resolved", "temporary": "relapsed", "partial": "unresolved"}
    world = World(scenario)
    kind, target = scenario.truth.fix
    assert verify_recovery(world.apply(kind, target)).status == "resolved"
    for (kind, target), effect in scenario.effects.items():
        assert verify_recovery(world.apply(kind, target)).status == expected[effect]


@ALL
def test_rolling_back_a_red_herring_changes_nothing(scenario):
    from firebreak.sim.world import ACTION_FOR_CHANGE

    world = World(scenario)
    for change_id in scenario.truth.red_herrings:
        kind = ACTION_FOR_CHANGE[world.change(change_id).kind]
        assert verify_recovery(world.apply(kind, change_id)).status == "unresolved"


def test_world_is_a_pure_function_of_its_actions():
    scenario = SCENARIOS["recommendations-oom"]
    kind, target = scenario.truth.fix
    before = World(scenario)
    snapshot = before.sli()
    after = before.apply(kind, target)
    assert before.sli() == snapshot
    assert after.sli() == World(scenario, after.actions).sli()
    assert after.sli().points[: len(snapshot.points)] == snapshot.points


def test_actions_need_a_real_target():
    world = World(SCENARIOS["checkout-latency"])
    with pytest.raises(ValueError, match="cannot target"):
        world.apply("rollback_deploy", "dep-imaginary")
