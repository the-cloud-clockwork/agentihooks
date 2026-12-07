"""The lab's required check keeps the exact `Gate — Required` name through check naming and the Lab check dispatch."""

import pytest

from scripts.ci_lab import checks
from tests.ci_lab.test_checks import HEAD, OUTPUT, PAYLOAD, STAMP, answer, dispatcher

GATE = "Gate — Required"


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize(("shadow", "posted"), [(True, "lab-shadow/required"), (False, "lab/required")])
def test_the_lab_required_check_keeps_its_lab_names(shadow: bool, posted: str) -> None:
    assert checks.name("required", shadow) == posted


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize("shadow", [True, False])
def test_the_gate_required_name_is_kept_whatever_the_shadow_choice(shadow: bool) -> None:
    assert checks.GATE_REQUIRED == GATE
    assert checks.name(GATE, shadow) == GATE


@pytest.mark.feature("lab-posts-gate-required")
def test_a_dispatched_gate_required_move_becomes_the_check_run_of_its_head(monkeypatch: pytest.MonkeyPatch) -> None:
    poster, request, _ = dispatcher(monkeypatch, answer(204))
    poster.post(HEAD, GATE, "completed", "success", OUTPUT, True)
    head, check, body = checks.dispatched(request.call_args.kwargs["json"]["client_payload"], STAMP)
    assert (head, check, body["conclusion"]) == (HEAD, GATE, "success")


@pytest.mark.feature("lab-posts-gate-required")
@pytest.mark.parametrize("named", ["Gate — Required later", "Gate — Protected", "gate — required"])
def test_a_dispatch_naming_any_other_check_outside_the_lab_is_still_refused(named: str) -> None:
    with pytest.raises(ValueError, match="names a lab check run"):
        checks.dispatched({**PAYLOAD, "name": named}, STAMP)
