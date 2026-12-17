"""Item 12 kept rulings: each deleted side of a contradiction pair stays out of the rule texts."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROSE = ("README.md", "CLAUDE.md", "docs", "profiles/package", "scripts", "hooks")
SUFFIXES = {".md", ".py", ".yaml", ".yml", ".json", ".conf", ".timer", ".service"}


def _files() -> list[Path]:
    found = []
    for name in PROSE:
        path = ROOT / name
        found.extend([path] if path.is_file() else [p for p in path.rglob("*") if p.suffix in SUFFIXES])
    return [p for p in found if p.is_file() and "changelog" not in p.parts]


def _hits(pattern: str) -> list[str]:
    compiled = re.compile(pattern, re.IGNORECASE)
    hits = []
    for path in _files():
        text = " ".join(path.read_text(errors="ignore").split())
        hits.extend(f"{path.relative_to(ROOT)}: {m.group(0)}" for m in compiled.finditer(text))
    return hits


def _text(relative: str) -> str:
    return " ".join((ROOT / relative).read_text().split())


@pytest.mark.feature("local-tests-while-troubleshooting")
def test_no_text_promises_local_tests_while_troubleshooting() -> None:
    assert (
        _hits(
            r"touched tests may run locally|troubleshooting mode opens them|While troubleshooting, touched tests"
            r"|ALLOW_LOCAL_TEST_RUN=true` or while troubleshooting|except touched tests while troubleshooting"
        )
        == []
    )
    assert "Set AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true to opt in to local runs." in _text(
        "hooks/context/local_test_guard.py"
    )


@pytest.mark.feature("pr-into-main-without-signal")
def test_no_text_makes_a_pr_into_main_wait_for_the_operator_phrase() -> None:
    assert _hits(r"PR into '\{base\}' needs the operator's PR phrase|CI alone opens promotion PRs") == []
    assert (
        _hits(
            r"(?:pull request|PR) into `main`, `master` or `v1` (?:only with|still needs|needs) the operator's PR phrase"
        )
        == []
    )
    assert "may open a pull request into `main`, `master` or `v1` whenever needed" in _text("CLAUDE.md")


@pytest.mark.feature("never-split-delivery-text")
def test_no_text_splits_a_delivery_above_twenty_files() -> None:
    assert _hits(r"split only above 20|at most 20 changed files|more than 20 files") == []
    assert "never split a delivery" in _text("profiles/package/skills/quick-swarm-master/SKILL.md")


@pytest.mark.feature("oversize-delivery-to-master")
def test_an_oversize_delivery_goes_to_the_master_not_the_operator() -> None:
    assert _hits(r"brings it to the operator|bring it to the operator") == []
    assert "delivery: send it to the master." in _text("scripts/ci_mutation/measured.py")


@pytest.mark.feature("tick-runs-until-it-finishes")
def test_no_text_holds_the_tick_to_a_minute() -> None:
    assert _hits(r"minute tick|the-minute-tick|tick every minute|ticks every 60 seconds|runs it every minute") == []
    assert (
        _hits(r"tick (?:runs|passes) every minute|scheduler runs (?:the host tick |)every (?:60 seconds|minute)") == []
    )
