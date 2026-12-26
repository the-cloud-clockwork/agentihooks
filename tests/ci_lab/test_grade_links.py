"""The fresh session check of the grade links the CI lab prints, and the page those links open."""

from collections.abc import Callable
from urllib.parse import urlsplit

import pytest

from scripts.ci_lab import contract, relay
from scripts.ci_lab.remote import post_receive
from scripts.feature_checks import lab_grade_links
from scripts.swarm import fresh_proof, lab_wait
from tests.ci_lab.test_grades_port import _asked
from tests.ci_lab.test_relay import BRANCH, Calls, grade
from tests.ci_lab.test_scheduler import HEAD_A, Run
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_snapshot import _listening, _started

lab = _lab


@pytest.mark.feature("lab-grade-links-open-port")
def test_the_link_of_a_relayed_check_opens_the_grade_on_a_served_metrics_port(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _started(lab)
    with _listening(run, [1000]) as (api, exposition):
        monkeypatch.setattr(contract, "METRICS_PORT", urlsplit(exposition).port)
        state, calls = grade("success"), Calls()
        state.head = HEAD_A
        relay.relay(state, BRANCH, calls.ports(), api)
        [link] = {output.details for output in calls.outputs}
        assert _asked("GET", link) == _asked("GET", f"{api}/grades/{HEAD_A}")
        assert lab_wait.address(link) == link


@pytest.mark.feature("lab-grade-links-open-port")
@pytest.mark.parametrize("module", [contract, post_receive])
def test_the_fresh_check_fails_once_a_printed_link_keeps_the_lease_port(
    module: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert fresh_proof.CHECKS["lab-grade-links-open-port"] is lab_grade_links.open_port
    assert lab_grade_links.open_port() is True
    monkeypatch.setattr(module, "grade_url", lambda lab, sha: f"{lab}/grades/{sha}")
    assert lab_grade_links.open_port() is False
