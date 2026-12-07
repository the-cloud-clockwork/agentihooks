"""The cron words rule: cron names the agentihooks scheduler, session cron names the harness timer."""

from pathlib import Path

import pytest

from scripts.scheduler import cli
from tests.test_profile_render import _flat

RULE = Path(__file__).resolve().parents[1] / "profiles" / "package" / "rules" / "cron-words.md"
DEFINITIONS = (
    "master, engineer, ci, planner, qa and dispatcher",
    "| **cron** | a job on the agentihooks scheduler, the swarm crons |",
    "`agentihooks cron add` (a seat cron with `--seat <seat>@<slug>`), listed with `agentihooks cron list`",
    "survives session restarts, handoffs and seat recycles",
    "| **session cron** | the running harness's own timer | in Claude Code the `CronCreate` tool, in Codex its "
    "equivalent | dies with the session |",
    "always means `agentihooks cron add`, never the harness timer",
    "Only the words session cron mean the harness timer.",
)


@pytest.mark.feature("cron-words-rule")
def test_rule_defines_cron_as_the_scheduler_and_session_cron_as_the_harness_timer() -> None:
    raw = RULE.read_text()
    head = raw.split("---")[1]
    text = _flat(raw)

    assert "priority: " in head and "description: " in head
    assert [line for line in DEFINITIONS if line not in text] == []


@pytest.mark.feature("cron-words-rule")
def test_scheduler_commands_the_rule_names_parse() -> None:
    parser = cli._parser("cron")

    added = parser.parse_args(["add", "--expr", "*/30 * * * *", "--seat", "master@slug", "sweep"])
    assert added.target == ("seat", "master@slug")
    assert parser.parse_args(["list"]).action == "list"
    assert parser.parse_args(["remove", "abc"]).id == "abc"
