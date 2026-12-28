import re
from pathlib import Path

import pytest

from scripts.swarm import effort_range, model_pick
from scripts.swarm.cli import SETTABLE, build_parser
from scripts.swarm.store import SCALING, SwarmConfig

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


@pytest.mark.feature("master-model-setting")
def test_the_pages_name_the_master_launch_model_and_efforts_the_launch_code_gives() -> None:
    fallback = model_pick.master(SwarmConfig("sw", "/repo", 1, 1), "claude").model
    front, other = (effort_range.master(seat)[0] for seat in (True, False))
    lines = _text().splitlines()
    settings = next(line for line in lines if line.startswith("| `model`, `effort` |"))
    for fact in (
        "`master-model`",
        f"`{fallback}` while it is `auto`",
        "`codex-model`",
        f"front door master launches at `{front}`",
        f"every other master at `{other}`",
    ):
        assert fact in settings, fact
    passage = " ".join((PAGE.parents[1] / "reference" / "classifier.md").read_text().split())
    passage = passage.partition("Explicit lane efforts never consult the classifier")[2].partition(
        "records `frontier`"
    )[0]
    for fact in (
        "`master-model`",
        f"{fallback.title()} while it is automatic",
        "`codex-model`",
        f"{front} in the front door seat and {other} in every other master seat",
    ):
        assert fact in passage, fact
    rows = [
        next(line for line in lines if line.startswith(f"| `agentihooks swarm <id> {command}"))
        for command in ("master up", "restore [", "set master-agent=")
    ]
    for text in (settings, passage, *rows):
        assert "`master-model`" in text and "frontier model" not in text, text[:80]
    assert "at frontier effort" not in _text()
