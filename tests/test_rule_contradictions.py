"""Item 12 kept rulings: each deleted side of a contradiction pair stays out of the rule texts."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROSE = ("README.md", "CLAUDE.md", "docs", "profiles/package", "profiles/default", "scripts", "hooks")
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
    assert _hits(r"split only above 20|at most 20 changed files|more than 20 files|split it into new tasks") == []
    assert (
        _hits(
            r"can declare two to four halves|Declare the split \*\*before recording"
            r"|Declare a code or CI task's pull request halves"
        )
        == []
    )
    assert "Halves are not declared for new work." in _text("docs/pillars/swarm.md")
    assert "never split a delivery" in _text("profiles/package/skills/quick-swarm-master/SKILL.md")
    assert "(never split it)" in _text("profiles/package/roles/master/.claude/skills/swarm-master/SKILL.md")


@pytest.mark.feature("oversize-delivery-to-master")
def test_an_oversize_delivery_goes_to_the_master_not_the_operator() -> None:
    assert _hits(r"brings it to the operator|bring it to the operator") == []
    assert "delivery: send it to the master." in _text("scripts/ci_mutation/measured.py")


@pytest.mark.feature("system-dependency-in-a-pane-text")
def test_no_text_stops_for_sudo_or_hands_the_operator_the_command() -> None:
    assert (
        _hits(
            r"Do NOT attempt `sudo`|the operator must do it|STOP, ask operator|requiring `sudo` → STOP"
            r"|`sudo`/elevation required"
        )
        == []
    )
    assert "the operator only types the password there" in _text("profiles/package/skills/run-in-terminal/SKILL.md")
    assert "install it in a pane you open; the operator only types the password there" in _text(
        "profiles/default/CLAUDE.md"
    )
    assert (
        _hits(
            r"is missing and needs the operator|System dependencies need the operator|need operator intervention"
            r"|STOP and ask|system installation requires operator approval"
        )
        == []
    )
    assert "install it in a pane you open, where the operator only types the sudo password" in _text(
        "docs/reference/cli-commands.md"
    )
    assert "where the operator only types the sudo password" in _text("profiles/package/skills/rig-doctor/SKILL.md")


@pytest.mark.feature("queue-front-only-for-outage-text")
def test_no_text_puts_a_pull_request_first_except_for_an_outage() -> None:
    assert _hits(r"queue priority for green|operator decides a lift|green critical pull request") == []
    assert "put a pull request first in the queue only for an outage fix" in _text(
        "profiles/package/roles/master/.claude/skills/swarm-master/SKILL.md"
    )
    assert "A master lifts on its own only for an outage fix" in _text("docs/reference/delivery-tiers.md")


@pytest.mark.feature("master-loop-stall-drive-crons-retired")
def test_no_text_names_the_retired_master_loop_or_stall_drive_cron() -> None:
    assert _hits(r"stall drive|master loop seat cron|master loop, progress email") == []
    skill = _text("profiles/package/roles/master/.claude/skills/swarm-master/SKILL.md")
    assert "The tick sends the master loop duties" in skill
    assert "an operator ordered focus is never cleared without them" in skill
    assert "Only his words clear an order" in skill


@pytest.mark.feature("red-once-per-delivery")
def test_no_text_orders_a_red_run_per_seam() -> None:
    assert _hits(r"red then green per seam|seen red per seam") == []


@pytest.mark.feature("tick-runs-until-it-finishes")
def test_no_text_holds_the_tick_to_a_minute() -> None:
    assert _hits(r"minute tick|the-minute-tick|tick every minute|ticks every 60 seconds|runs it every minute") == []
    assert (
        _hits(r"tick (?:runs|passes) every minute|scheduler runs (?:the host tick |)every (?:60 seconds|minute)") == []
    )
    assert (
        _hits(
            r"A tick is 60 seconds|pass each minute|plus one tick \(60 seconds\)|\| Tick \| 60 seconds"
            r"|three minute controller interval|merge pass` every 60 seconds|one tick interval|once per tick interval"
            r"|lease for three ticks|three ticks \(180|Redis for three ticks|two ticks, 120 seconds"
            r"|scheduler fires every minute"
        )
        == []
    )
    assert (
        _hits(
            r"`agentihooks controller run`, every `AGENTIHOOKS_CONTROLLER_TICK_SECONDS`|below two controller ticks"
            r"|Tick cadence in whole minutes|for the 450 second tick deadline,|after the controller's interval"
        )
        == []
    )
    assert "its pass starts paced at least `AGENTIHOOKS_CONTROLLER_TICK_SECONDS` apart" in _text(
        "docs/reference/deployment-modes.md"
    )
    assert "wakes the tick holder, which starts an `agentihooks swarm tick` pass when none runs" in _text(
        "docs/pillars/swarm.md"
    )


@pytest.mark.feature("pr-into-dev-without-signal-text")
def test_no_text_blocks_a_pull_request_into_dev() -> None:
    assert _hits(r"PRs to branches other than main are now blocked|Dev work pushes directly, no PR needed") == []
    assert "a PR into `dev`, `main`, `master` or `v1` needs no signal" in _text("docs/pillars/guardrails.md")


@pytest.mark.feature("regression-contract-marks-only-text")
def test_no_text_asks_a_regression_task_for_more_than_its_test_and_feature_map_entry() -> None:
    assert (
        _hits(
            r"done needs a feature map entry naming a Semgrep rule|A task with the regression contract; optional otherwise"
        )
        == []
    )
    assert "marks the task as a regression fix; done checks nothing more for it" in _text(
        "scripts/swarm_ledger/ledger.py"
    )
    assert "Optional for every origin, the regression contract included" in _text("docs/reference/feature-map.md")


@pytest.mark.feature("no-verdict-per-finding-text")
def test_no_text_has_the_master_or_the_operator_judge_each_finding() -> None:
    assert _hits(r"gives every new one a verdict|The master diagnoses them; the operator decides") == []
    toolbelt = _text("profiles/package/skills/agentihooks-toolbelt/SKILL.md")
    assert "Each kind is counted and the slave acts when a count rises." in toolbelt
    assert (
        "Health findings show as counts per kind; the slave acts on a rising count and no finding gets a verdict of "
        "its own." in toolbelt
    )
