"""A retired rule of the operator rule register leaves the rendered persona and the culture check; no date ever
retires one on its own."""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from scripts.instruction_register import operator_rules
from tests.instruction_register.test_operator_rules import RECORDS, rule
from tests.test_profile_render import world as world

ENDED = "- Never merge on a Friday."
LIVE = "- Workers stop at 70 percent."
PLACE = "Apply the register to every task."


def _register(bundle: Path, *rules: dict[str, Any]) -> None:
    (bundle / operator_rules.REGISTER).write_text(json.dumps({"version": 1, "rules": rules}))


def _retired(rule_id: str, words: str, source: str) -> dict[str, Any]:
    return {**rule(rule_id, words, source), "ended": "his words of 7 December replaced it"}


def _old(rule_id: str, words: str, source: str) -> dict[str, Any]:
    return {**rule(rule_id, words, source), "at": "2016-01-01", "ends_at": "2016-06-01"}


@pytest.fixture
def ten_years_ahead(monkeypatch: pytest.MonkeyPatch) -> None:
    """Advance the only wall clock a rule's end could once have read, to show none of this is read any more."""
    ahead = time.time() + 10 * 365 * 86_400
    monkeypatch.setattr(time, "time", lambda: ahead)


@pytest.mark.feature("standing-entries-never-end")
def test_a_retired_rule_leaves_the_rendered_home_and_a_rule_with_an_old_end_stays(world: dict[str, Any]) -> None:
    from scripts.profiles import render

    persona = world["role"] / "CLAUDE.md"
    persona.write_text(f"{PLACE}\n\n{ENDED}\n{LIVE}\n")
    retired = _retired("operator-retired", ENDED, "profiles/rb-role/CLAUDE.md")
    retired["places"].append({"path": "profiles/rb-role/CLAUDE.md", "text": PLACE})
    _register(world["bundle"], retired, _old("operator-old-live", LIVE, "profiles/rb-role/CLAUDE.md"))

    out = render.render_claude("rb-role")

    assert out is not None
    text = (out / "CLAUDE.md").read_text()
    assert ENDED not in text
    assert LIVE in text
    assert PLACE in text
    assert render.render_claude("rb-role") is None


@pytest.mark.feature("standing-entries-never-end")
def test_a_retired_rule_never_takes_package_doctrine_or_the_words_of_a_live_rule(tmp_path: Path) -> None:
    doctrine = "Review closes after one reading."
    _register(
        tmp_path,
        _retired("operator-package", doctrine, "package:manifestos/DEVELOPMENT-MANIFESTO.md"),
        _retired("operator-part", "stop at 70 percent", "a.md"),
        rule("operator-whole", LIVE, "a.md"),
    )
    text = f"{doctrine}\n{LIVE}\nAlso stop at 70 percent here.\n"

    kept = operator_rules.lapsed(tmp_path).drop(text)

    assert kept == f"{doctrine}\n{LIVE}\nAlso  here.\n"


@pytest.mark.feature("standing-entries-never-end")
def test_a_retired_rule_never_cuts_inside_another_word(tmp_path: Path) -> None:
    _register(tmp_path, _retired("operator-retired", "Use ruff", "a.md"))

    kept = operator_rules.lapsed(tmp_path).drop("Use ruffled paper. Reuse ruff. Use ruff.")

    assert kept == "Use ruffled paper. Reuse ruff. ."


@pytest.mark.feature("standing-entries-never-end")
def test_the_culture_check_skips_a_retired_rule(tmp_path: Path) -> None:
    records = operator_rules.RECORDS.as_posix()
    (tmp_path / records).parent.mkdir(parents=True)
    (tmp_path / records).write_text(RECORDS)
    _register(
        tmp_path,
        _retired("operator-retired", "Close every probe pane you open.", records),
        rule("operator-live", "Operator mantra: scale and ship in priority order.", records),
    )

    assert [found.id for found, _ in operator_rules.recorded(tmp_path)] == ["operator-live"]


@pytest.mark.feature("standing-entries-never-end")
def test_a_malformed_register_drops_nothing(tmp_path: Path) -> None:
    (tmp_path / operator_rules.REGISTER).write_text("{")

    assert operator_rules.lapsed(tmp_path).drop(ENDED) == ENDED
    assert operator_rules.lapsed(None).ids == ()


@pytest.mark.feature("standing-entries-never-end")
def test_a_retired_rule_leaves_the_rendered_home_with_the_clock_ten_years_ahead(
    world: dict[str, Any], ten_years_ahead: None
) -> None:
    from scripts.profiles import render

    persona = world["role"] / "CLAUDE.md"
    persona.write_text(f"{PLACE}\n\n{ENDED}\n{LIVE}\n")
    retired = _retired("operator-retired", ENDED, "profiles/rb-role/CLAUDE.md")
    retired["places"].append({"path": "profiles/rb-role/CLAUDE.md", "text": PLACE})
    _register(world["bundle"], retired, _old("operator-old-live", LIVE, "profiles/rb-role/CLAUDE.md"))

    out = render.render_claude("rb-role")

    assert out is not None
    text = (out / "CLAUDE.md").read_text()
    assert ENDED not in text
    assert LIVE in text
    assert PLACE in text


@pytest.mark.feature("standing-entries-never-end")
def test_the_culture_check_skips_only_a_retired_rule_with_the_clock_ten_years_ahead(
    tmp_path: Path, ten_years_ahead: None
) -> None:
    records = operator_rules.RECORDS.as_posix()
    (tmp_path / records).parent.mkdir(parents=True)
    (tmp_path / records).write_text(RECORDS)
    _register(
        tmp_path,
        _retired("operator-retired", "Close every probe pane you open.", records),
        _old("operator-old-live", "Operator mantra: scale and ship in priority order.", records),
    )

    assert [found.id for found, _ in operator_rules.recorded(tmp_path)] == ["operator-old-live"]
