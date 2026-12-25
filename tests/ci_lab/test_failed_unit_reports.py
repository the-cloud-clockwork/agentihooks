from collections.abc import Callable

import pytest

from scripts.ci_lab import checks, outcomes, scheduler
from scripts.ci_lab.objects import unit_path
from scripts.ci_lab.store import Verdict
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_scheduler import BASE, HEAD_A, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_static_check_logs import GITHUB, finish, output

lab = _lab
FAILURE = "FAILED tests/demo/test_a.py::test_a - AssertionError: assert 'left' == 'right'\n"


def failed(run: Run, item: Unit, log: bytes) -> None:
    run.store.put(Verdict(item.kind, item.key, False, False, 1.0), {}, log)


def posted(run: Run, gate: str) -> dict[str, str]:
    return checks.render(output(run, gate))


def summary(units: int, gate: str) -> str:
    return f"{units} units of {gate} on {HEAD_A} against {BASE}"


@pytest.mark.feature("lab-test-check-failure-report")
def test_a_failed_test_unit_s_gate_check_carries_the_redacted_tail_of_its_log(lab: Callable[..., Run]) -> None:
    broken, passed = unit(1, "test"), unit(2, "test")
    run = lab({HEAD_A: plan({"unit": (broken, passed)})})
    run.push(HEAD_A)
    run.tick(1000)
    log = "x" * 5000 + f"\ntoken {GITHUB}\n{FAILURE}"
    finish(run, {broken: (scheduler.FAILED, log.encode()), passed: (scheduler.PASSED, b"passed unit log\n")})
    run.tick(1100)
    tail = log.replace(GITHUB, "[REDACTED:github_token]")[-4096:]
    listing = f"- test `{broken.key}`\n- test `{passed.key}`\n"
    assert run.lab.poster.moves(HEAD_A, "unit")[-1] == ("completed", "failure")
    assert [item for item, _ in output(run, "unit").logs] == [broken]
    assert posted(run, "unit")["text"] == f"Log tail of test `{broken.key}`:\n```\n{tail}\n```\n{listing}"
    assert output(run, "unit").summary == summary(2, "unit")
    assert "FAILED" not in posted(run, scheduler.REQUIRED)["text"]


@pytest.mark.feature("lab-test-check-failure-report")
def test_a_failed_unit_without_a_readable_log_is_named_with_the_reason(lab: Callable[..., Run]) -> None:
    unlogged, empty, unserved, passed = unit(1, "test"), unit(2, "test"), unit(3), unit(4, "test")
    run = lab({HEAD_A: plan({"unit": (unlogged, empty, passed), "lint": (unserved,)})})
    failed(run, empty, b"")
    run.cache(passed)
    run.push(HEAD_A)
    run.tick(1000)
    finish(run, {unlogged: (scheduler.FAILED, None), unserved: (outcomes.UNSERVED, None)})
    run.tick(1100)
    assert output(run, "unit").logs == ()
    assert output(run, "unit").summary == (
        f"{summary(3, 'unit')}\n2 failed units show no log: "
        f"test `{unlogged.key}` (no log is stored for it), test `{empty.key}` (its stored log is empty)."
    )
    assert output(run, "lint").summary == (
        f"{summary(1, 'lint')}\n1 failed units show no log: "
        f"static `{unserved.key}` (it never ran, the remote no longer serves its commit)."
    )
    assert output(run, scheduler.REQUIRED).summary == summary(4, scheduler.REQUIRED)


@pytest.mark.feature("lab-test-check-failure-report")
def test_a_gate_with_many_unlogged_failures_names_ten_and_counts_the_rest(lab: Callable[..., Run]) -> None:
    units = tuple(unit(number, "test") for number in range(1, 13))
    run = lab({HEAD_A: plan({"unit": units})})
    for item in units:
        failed(run, item, b"")
    run.push(HEAD_A)
    run.tick(1000)
    line = output(run, "unit").summary.removeprefix(summary(12, "unit"))
    named = ", ".join(f"test `{item.key}` (its stored log is empty)" for item in units[:10])
    assert line == f"\n12 failed units show no log: {named} and 2 more."


@pytest.mark.feature("lab-test-check-failure-report")
def test_logs_past_the_share_a_check_shows_are_counted_but_not_read(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    units = tuple(unit(number, "test") for number in range(1, 13))
    run = lab({HEAD_A: plan({"unit": units})})
    for item in units:
        failed(run, item, b"y" * 5000)
    read, objects = [], run.lab.objects
    original = objects.read

    def reading(path: str) -> bytes:
        read.append(path)
        return original(path)

    monkeypatch.setattr(objects, "read", reading)
    run.push(HEAD_A)
    run.tick(1000)
    logs = {unit_path(item.kind, item.key, "log") for item in units}
    assert [path for path in read if path in logs] == [unit_path(i.kind, i.key, "log") for i in units[:8]]
    text = posted(run, "unit")["text"]
    assert text.count("Log tail of test") == 7
    assert "Log tails of 12 failed units exceed half of GitHub's limit; the later ones are left out.\n" in text
