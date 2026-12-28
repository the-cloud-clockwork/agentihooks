"""The live check of shell forms answers no once the hooks let one form through or refuse an ordinary command."""

from pathlib import Path

import pytest

from scripts.feature_checks import folder_search
from scripts.feature_checks.registered import guard_shell_forms_refused as forms
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "guard-shell-forms-refused"
REFUSED = (*forms.READS, *forms.DUMPS)
PASSED = (*forms.AWK_LOOPS, *forms.COUNTS)


def _answer_wrongly(monkeypatch: pytest.MonkeyPatch, wrong: str) -> None:
    def answered(_place: Path, _tool: str, given: dict[str, str], _mode: str) -> tuple[dict[str, str], str]:
        command = given["command"]
        if (command in REFUSED) == (command == wrong):
            return given, ""
        return {}, forms.DUMP_REFUSAL if command in forms.DUMPS else folder_search.LAUNCHED_REFUSAL

    monkeypatch.setattr(folder_search, "asked", answered)


@pytest.mark.feature("credential-guard-shell-forms")
def test_the_registered_check_sees_the_hooks_refuse_every_shell_form() -> None:
    assert fresh_proof.CHECKS[CHECK] is forms.refuses_shell_forms
    assert forms.refuses_shell_forms()


@pytest.mark.feature("credential-guard-shell-forms")
def test_the_registered_check_passes_on_the_right_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer_wrongly(monkeypatch, "")
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("credential-guard-shell-forms")
@pytest.mark.parametrize("wrong", [*REFUSED, *PASSED])
def test_the_registered_check_fails_on_one_wrong_answer(monkeypatch: pytest.MonkeyPatch, wrong: str) -> None:
    _answer_wrongly(monkeypatch, wrong)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("credential-guard-shell-forms")
def test_the_check_asks_about_seven_ordinary_awk_loops() -> None:
    assert len(set(forms.AWK_LOOPS)) == 7
