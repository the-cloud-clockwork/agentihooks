import pytest

from scripts.tick import cpu_worker, registry
from scripts.tick.ports.records import RevisionConflict


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_notice() -> None:
    steps = {step.name: step for wave in registry.waves() for step in wave}
    quota = steps["quota notice"]

    assert not getattr(quota, "placing", False)
    assert quota.needs >= {"codex hook order", "master down", "tick master", "master scale", "seat alarm"}
    assert "quota notice" in steps["dispatch seat"].needs
    assert quota.group == "placement notices"


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_quota_notice_uses_its_named_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.swarm import quota_notice
    from scripts.tick.steps import DEADLINE, budgets, place

    child = object()
    deadline = SimpleNamespace(child=Mock(return_value=child))
    floor = Mock(return_value=5)
    bounded = Mock(return_value=7)
    monkeypatch.setattr(budgets, "floor_of", floor)
    monkeypatch.setattr(budgets, "floored", bounded)
    values = {key: object() for key in ("slug", "config", "store", "ledger", "runtime", "now_ms")}
    values[DEADLINE] = deadline
    invoke = Mock(return_value=["quota refreshed"])
    tick = SimpleNamespace(skip_refused=invoke)

    actions = getattr(place, "_quota_notice")(tick, values.__getitem__)

    assert actions == ["quota refreshed"]
    floor.assert_called_once_with("quota notice")
    bounded.assert_called_once_with("quota notice", 5)
    deadline.child.assert_called_once_with(7)
    invoke.assert_called_once_with(
        quota_notice.refresh,
        *(values[key] for key in ("slug", "config", "store", "ledger", "runtime", "now_ms")),
        child,
    )


@pytest.mark.feature("quota-step-failure-keeps-the-pass")
@pytest.mark.parametrize(
    "failure",
    [
        cpu_worker.Expired("quota snapshot deadline ended"),
        cpu_worker.WorkerTimeout("job quota gave no reply before its deadline"),
        RevisionConflict("quota placement authority changed"),
    ],
)
def test_a_quota_step_out_of_time_or_overtaken_leaves_the_pass_on_the_stored_decision(
    failure: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.tick.steps import DEADLINE, place

    values = {key: object() for key in ("slug", "config", "store", "ledger", "runtime", "now_ms")}
    values[DEADLINE] = SimpleNamespace(child=Mock())
    tick = SimpleNamespace(skip_refused=Mock(side_effect=failure))

    actions = getattr(place, "_quota_notice")(tick, values.__getitem__)

    assert actions == ["skipped quota notice: the pass keeps the last stored quota decision"]
    assert str(failure) in capsys.readouterr().err


@pytest.mark.feature("quota-step-failure-keeps-the-pass")
def test_any_other_quota_step_error_still_ends_on_the_pass() -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.tick.steps import DEADLINE, place

    values = {key: object() for key in ("slug", "config", "store", "ledger", "runtime", "now_ms")}
    values[DEADLINE] = SimpleNamespace(child=Mock())
    tick = SimpleNamespace(skip_refused=Mock(side_effect=cpu_worker.WorkerError("the worker is closed")))

    with pytest.raises(cpu_worker.WorkerError, match="the worker is closed"):
        getattr(place, "_quota_notice")(tick, values.__getitem__)
