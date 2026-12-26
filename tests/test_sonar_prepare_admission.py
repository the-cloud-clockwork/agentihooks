import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import ci_gate_queue, ci_reuse, ci_runner_trust, ci_wiring, gate_protected

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]
Workflows = dict[str, dict[str, Any]]
State = tuple[Workflows, ci_wiring.Wiring]
PREPARATION = "sonar-prepare"
REQUIRED = '+ (if has("sonar-prepare") and ."sonar-prepare".result != "skipped" then ["sonar-prepare"] else [] end)'
SKIPPED = ' or (.key == "sonar-prepare" and .value.result == "skipped" and $event != "pull_request")'


@pytest.fixture(scope="module")
def protected_state() -> State:
    workflows, config = gate_protected.load(ROOT, "HEAD")
    needs = workflows["test.yml"]["jobs"]["gate-required"]["needs"]
    if "unit-selected" not in needs:
        needs.insert(needs.index("unit-rerun") + 1, "unit-selected")
    return workflows, cast(ci_wiring.Wiring, config)


def _prepared(workflows: Workflows) -> Workflows:
    head = deepcopy(workflows)
    jobs = head["test.yml"]["jobs"]
    gate = jobs["gate-required"]
    if PREPARATION in gate["needs"]:
        return head
    gate["needs"].append(PREPARATION)
    jobs[PREPARATION] = {
        "if": "github.event_name == 'pull_request'",
        "needs": ["select", "collect"],
        "runs-on": jobs["sonar"]["runs-on"],
        "permissions": {"contents": "read"},
        "steps": [{"run": "exit 0"}],
    }
    *prefix, aggregation = gate["steps"]
    selected = '+ (if $scope == "full" then ["split", "unit", "shard-check"]'
    skipped = 'or (.key == "helm-kind" and .value.result == "skipped" and $kind == "false")'
    run = aggregation["run"]
    for before, after in ((selected, REQUIRED + "\n      " + selected), (skipped, skipped + SKIPPED)):
        assert run.count(before) == 1
        run = run.replace(before, after, 1)
    gate["steps"] = [*prefix, {**aggregation, "run": run}]
    return head


def _grade(state: State, head: Workflows, base: Workflows | None = None) -> list[str]:
    workflows, config = state
    actors = json.loads((ROOT / ci_runner_trust.ACTORS).read_text())
    return gate_protected.grade(workflows if base is None else base, config, head, config, actors)


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_the_existing_workflows_keep_their_protected_grade(protected_state: State) -> None:
    assert _grade(protected_state, protected_state[0]) == []


@pytest.mark.feature("sonar-preparation-protected-admission")
@pytest.mark.parametrize("variant", [0, 1, 2])
@pytest.mark.parametrize("prepared", [False, True])
def test_every_existing_inventory_accepts_only_the_optional_preparation(
    protected_state: State, variant: int, prepared: bool
) -> None:
    head = deepcopy(protected_state[0])
    expected = ci_gate_queue.REQUIRED | ci_gate_queue.SKIPPED | {"unit", "unit-lost", "unit-rerun", "queue-fail-fast"}
    announced = expected | ci_gate_queue.ANNOUNCED
    inventory = (expected, announced, announced | ci_gate_queue.SPLIT)[variant]
    if prepared:
        inventory = inventory | {PREPARATION}
    head["test.yml"]["jobs"]["gate-required"]["needs"] = sorted(inventory | ci_gate_queue.LAB_VERDICT)
    normalized = ci_gate_queue.normalize(head)
    assert set(normalized["test.yml"]["jobs"]["gate-required"]["needs"]) == inventory | ci_gate_queue.LAB_VERDICT


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_the_exact_preparation_inventory_and_aggregation_are_admitted(protected_state: State) -> None:
    assert _grade(protected_state, _prepared(protected_state[0])) == []


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_a_base_with_preparation_accepts_its_own_exact_form(protected_state: State) -> None:
    prepared = _prepared(protected_state[0])
    assert _grade(protected_state, prepared, prepared) == []


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_preparation_does_not_allow_an_unknown_inventory_job(protected_state: State) -> None:
    head = _prepared(protected_state[0])
    head["test.yml"]["jobs"]["gate-required"]["needs"].append("unreviewed-check")
    with pytest.raises(ValueError, match="reviewed graded inventory"):
        ci_gate_queue.normalize(head)


@pytest.mark.feature("sonar-preparation-protected-admission")
@pytest.mark.parametrize("removed", ["unit", "unit-selected", "collect"])
def test_preparation_does_not_allow_removing_an_existing_producer(protected_state: State, removed: str) -> None:
    head = _prepared(protected_state[0])
    head["test.yml"]["jobs"]["gate-required"]["needs"].remove(removed)
    assert _grade(protected_state, head)


@pytest.mark.feature("sonar-preparation-protected-admission")
@pytest.mark.parametrize("fault", ["only-required", "only-skip", "wrong-name", "failure", "unrelated"])
def test_only_the_complete_exact_preparation_body_is_admitted(protected_state: State, fault: str) -> None:
    head = _prepared(protected_state[0])
    step = head["test.yml"]["jobs"]["gate-required"]["steps"][-1]
    run = step["run"]
    if fault == "only-required":
        run = run.replace(SKIPPED, "", 1)
    elif fault == "only-skip":
        run = run.replace(REQUIRED + "\n      ", "", 1)
    elif fault == "wrong-name":
        run = run.replace(PREPARATION, "unreviewed-check")
    elif fault == "failure":
        run = run.replace('."sonar-prepare".result != "skipped"', '."sonar-prepare".result != "failure"')
    else:
        run += "\nexit 0\n"
    step["run"] = run
    assert _grade(protected_state, head)


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_the_preparation_body_cannot_be_used_without_its_direct_need(protected_state: State) -> None:
    head = _prepared(protected_state[0])
    head["test.yml"]["jobs"]["gate-required"]["needs"].remove(PREPARATION)
    assert _grade(protected_state, head)


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_an_adopted_preparation_need_cannot_be_dropped(protected_state: State) -> None:
    base = _prepared(protected_state[0])
    head = deepcopy(base)
    head["test.yml"]["jobs"]["gate-required"]["needs"].remove(PREPARATION)
    assert any("drops the base need sonar-prepare" in problem for problem in _grade(protected_state, head, base))


@pytest.mark.feature("sonar-preparation-protected-admission")
@pytest.mark.parametrize("fault", ["watcher", "reuse", "plain-name"])
def test_preparation_does_not_relax_other_protected_fields(protected_state: State, fault: str) -> None:
    head = _prepared(protected_state[0])
    jobs = head["test.yml"]["jobs"]
    if fault == "watcher":
        jobs["queue-fail-fast"]["timeout-minutes"] = 1
    elif fault == "reuse":
        jobs["reuse"]["if"] = True
    else:
        jobs["gate-required"]["name"] = "Gate — Required"
    assert _grade(protected_state, head)


@pytest.mark.feature("sonar-preparation-protected-admission")
def test_the_active_preparation_transform_keeps_its_inputs_and_round_trip(protected_state: State) -> None:
    steps = _prepared(protected_state[0])["test.yml"]["jobs"]["gate-required"]["steps"]
    steps = getattr(gate_protected, "_without_lab_refresh")(steps)
    original = deepcopy(steps)
    plain = getattr(ci_reuse, "sonar_preparation")(steps, reverse=True)
    assert plain is not None
    assert steps == original
    assert getattr(ci_reuse, "sonar_preparation")(plain) == steps


@pytest.mark.feature("sonar-preparation-protected-admission")
@pytest.mark.parametrize("steps", [None, [], "bad", [False], [{}], [{"run": 3}], [{"run": ""}]])
def test_malformed_preparation_steps_are_not_an_admitted_form(steps: Any) -> None:
    assert getattr(ci_reuse, "sonar_preparation")(steps, reverse=True) is None
