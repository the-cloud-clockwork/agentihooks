import re
from pathlib import Path

import pytest

from scripts.swarm.cli import SETTABLE, build_parser
from scripts.swarm.store import SCALING

PAGE = Path(__file__).resolve().parents[2] / "docs" / "pillars" / "swarm.md"


def _text():
    return PAGE.read_text()


def test_page_has_front_matter_under_the_pillars():
    head = _text().split("---")[1]
    assert "parent: The Four Pillars" in head
    assert "permalink: /docs/pillars/swarm/" in head


def test_every_cli_command_is_documented():
    commands = next(a for a in build_parser()._actions if a.dest == "command").choices
    text = _text()
    for name in [*commands, "list", "tick", "templates"]:
        assert re.search(rf"agentihooks swarm (<id> )?{name}\b", text), name


def test_settable_caps_are_documented():
    for key in SETTABLE:
        assert key in _text()


def test_runtime_facts_are_documented():
    text = _text()
    for fact in ("AGENTIHOOKS_SWARM_REDIS_URL", "every minute", "one task", "eng", "ci", "master@<code>-<n>"):
        assert fact in text, fact


def test_the_one_push_gate_has_a_setting_row_beside_the_other_gates() -> None:
    text = _text()
    rows = [line for line in text.splitlines() if line.startswith("| `agentihooks swarm <id> set one-push-gate=")]
    assert rows, "no one-push-gate setting row"
    assert text.index(rows[0]) > text.index("| `agentihooks swarm <id> set nightwatch-gate=")
    for fact in (
        "`gh pr create`",
        "`git push`",
        "unless a check is red",
        "`deny` (the default)",
        "lift <agent> one-push",
        "lift the one-push gate",
    ):
        assert fact in rows[0], fact


@pytest.mark.feature("swarm-pace-docs")
def test_the_agent_cap_and_quota_scaling_are_documented() -> None:
    text = _text()
    rows = {
        key: next((line for line in text.splitlines() if line.startswith(f"| `agentihooks swarm <id> set {key}=")), "")
        for key in ("max-agents", "scaling")
    }
    for fact in ("Default 50", "masters and slaves not counted", "Automatic scaling", "launch", "hive", "`0`"):
        assert fact in rows["max-agents"], fact
    for mode in SCALING:
        assert f"`{mode}`" in rows["scaling"], mode
    assert "(#quota-paced-scaling)" in rows["scaling"]
    section = text.partition("\n## Quota paced scaling\n")[2].partition("\n## ")[0]
    for fact in (
        "load-balancing.md#master-accounts-and-reserved-headroom",
        "two hours",
        "paced budget",
        "plus one seat for each lane",
        "`AGENTIHOOKS_HIVE_SESSION_CEILING`",
    ):
        assert fact in section, fact
