"""An ended rule of the operator rule register leaves the rendered persona; a forced one stays."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import ttl
from scripts.instruction_register import operator_rules
from tests.instruction_register.test_operator_rules import RECORDS, rule
from tests.test_profile_render import world as world

SHIPPED = 1_798_070_400_000
DAY = ttl.DAY_MS
ENDED = "- Never merge on a Friday."
FORCED = "- Workers stop at 70 percent."
PLACE = "Apply the register to every task."


@pytest.fixture(autouse=True)
def real_end_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttl, "STANDING_SHIPPED_AT_MS", SHIPPED)


def _clock(monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    monkeypatch.setattr(operator_rules, "_now_ms", lambda: SHIPPED + days * DAY)


def _register(bundle: Path, *rules: dict[str, Any]) -> None:
    (bundle / operator_rules.REGISTER).write_text(json.dumps({"version": 1, "rules": rules}))


def _dated(rule_id: str, words: str, source: str, **end: str) -> dict[str, Any]:
    return {**rule(rule_id, words, source), "at": "2026-12-24", **end}


FOREVER = {"ends_at": "2027-12-18", "forced": "stop at 70 percent for the year"}


@pytest.mark.feature("standing-instructions-end")
def test_an_ended_rule_leaves_the_rendered_home_and_a_forced_one_stays(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    persona = world["role"] / "CLAUDE.md"
    persona.write_text(f"{PLACE}\n\n{ENDED}\n{FORCED}\n")
    ended = _dated("operator-ended", ENDED, "profiles/rb-role/CLAUDE.md")
    ended["places"].append({"path": "profiles/rb-role/CLAUDE.md", "text": PLACE})
    _register(world["bundle"], ended, _dated("operator-forced", FORCED, "profiles/rb-role/CLAUDE.md", **FOREVER))
    _clock(monkeypatch, 6)
    first = render.render_claude("rb-role")
    assert first is not None
    assert ENDED in (first / "CLAUDE.md").read_text()
    assert render.render_claude("rb-role") is None

    _clock(monkeypatch, 7)
    second = render.render_claude("rb-role")

    assert second is not None
    text = (second / "CLAUDE.md").read_text()
    assert ENDED not in text
    assert FORCED in text
    assert PLACE in text
    assert render.render_claude("rb-role") is None


@pytest.mark.feature("standing-instructions-end")
def test_an_ended_rule_never_takes_package_doctrine_or_the_words_of_a_live_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clock(monkeypatch, 30)
    doctrine = "Review closes after one reading."
    _register(
        tmp_path,
        _dated("operator-package", doctrine, "package:manifestos/DEVELOPMENT-MANIFESTO.md"),
        _dated("operator-part", "stop at 70 percent", "a.md"),
        _dated("operator-whole", FORCED, "a.md", **FOREVER),
    )
    text = f"{doctrine}\n{FORCED}\nAlso stop at 70 percent here.\n"

    kept = operator_rules.lapsed(tmp_path).drop(text)

    assert kept == f"{doctrine}\n{FORCED}\nAlso  here.\n"


@pytest.mark.feature("standing-instructions-end")
def test_an_ended_rule_never_cuts_inside_another_word(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clock(monkeypatch, 30)
    _register(tmp_path, _dated("operator-ended", "Use ruff", "a.md"))

    kept = operator_rules.lapsed(tmp_path).drop("Use ruffled paper. Reuse ruff. Use ruff.")

    assert kept == "Use ruffled paper. Reuse ruff. ."


@pytest.mark.feature("standing-instructions-end")
def test_the_culture_check_skips_an_ended_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    records = operator_rules.RECORDS.as_posix()
    (tmp_path / records).parent.mkdir(parents=True)
    (tmp_path / records).write_text(RECORDS)
    _register(
        tmp_path,
        _dated("operator-ended", "Close every probe pane you open.", records),
        _dated("operator-forced", "Operator mantra: scale and ship in priority order.", records, **FOREVER),
    )
    _clock(monkeypatch, 7)
    assert [found.id for found, _ in operator_rules.recorded(tmp_path)] == ["operator-forced"]


@pytest.mark.feature("standing-instructions-end")
def test_a_malformed_register_drops_nothing(tmp_path: Path) -> None:
    (tmp_path / operator_rules.REGISTER).write_text("{")
    assert operator_rules.lapsed(tmp_path).drop(ENDED) == ENDED
    assert operator_rules.lapsed(None).ids == ()
