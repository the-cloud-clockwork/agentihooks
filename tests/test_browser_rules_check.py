"""The fresh session check that the browser rule is told beside the browser tools and a resize is refused."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import browser_rules
from scripts.swarm import fresh_proof
from tests.test_bundle_digests import digested_home
from tests.test_bundle_rules_guard import loaded_bundle

JUDGE = """
import json, sys
server, _, action = json.load(sys.stdin)["tool_name"].rpartition("__")
sys.exit(2 if {refused} else 0)
"""
GUARD = JUDGE.format(refused='"playwright" in server and action == "browser_resize"')
SERVERS = "mcp__playwright-cmd+mcp__playwright_cmd"
STANDING: dict[str, Any] = {"id": "bundle-how-we-work", "message": "The swarm is open.", "at": "2099-01-01"}


def with_browser_guard(root: Path, guard: str | None = GUARD) -> None:
    """Give the bundle its guard of the browser tabs, or none."""
    folder = root / ".claude" / "conditions"
    folder.mkdir(parents=True, exist_ok=True)
    if guard is not None:
        (folder / "pre-mcp-blank_tab_guard.py").write_text(guard)


def with_browser_rule(home: Path, triggers: tuple[str, ...] = (SERVERS,)) -> Path:
    """Add the browser rule's digest to the doctrine a home keeps, told on these tools."""
    index = home / "doctrine" / "index.json"
    record = json.loads(index.read_text())
    section = {"digest": "Never resize.", "triggers": [*triggers], "enforcements": [], "assets": {}}
    record["sidecar"]["sections"]["rule/playwright"] = section
    index.write_text(json.dumps(record))
    return home


@pytest.mark.feature("browser-rules-told-once")
@pytest.mark.parametrize(
    ("listed", "triggers", "guard", "expected"),
    [
        ([], (SERVERS,), GUARD, True),
        ([{"matcher": "edit+write"}], (SERVERS,), GUARD, True),
        ([{"matcher": "mcp__playwright-cmd"}], (SERVERS,), GUARD, False),
        *(([{"id": name}], (SERVERS,), GUARD, False) for name in sorted(browser_rules.RETIRED)),
        ([], (), GUARD, False),
        ([], ("mcp__playwright-ext-other",), GUARD, False),
        ([], (SERVERS,), None, False),
        ([], (SERVERS,), JUDGE.format(refused="False"), False),
        ([], (SERVERS,), JUDGE.format(refused='"playwright" in server'), False),
        ([], (SERVERS,), JUDGE.format(refused='action == "browser_resize"'), False),
    ],
    ids=[
        "landed",
        "enforcement-of-another-tool",
        "enforcement-on-the-browser",
        *(f"{name}-back" for name in sorted(browser_rules.RETIRED)),
        "rule-without-trigger",
        "rule-on-another-server",
        "no-guard",
        "resize-passes",
        "every-browser-call-refused",
        "resize-of-another-server-refused",
    ],
)
def test_the_check_passes_only_when_the_rule_alone_is_told_and_only_a_resize_is_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listed: list[dict[str, str]],
    triggers: tuple[str, ...],
    guard: str | None,
    expected: bool,
) -> None:
    bundle = tmp_path / "bundle"
    loaded_bundle(bundle)
    with_browser_guard(bundle, guard)
    added = [{**STANDING, "id": "bundle-added", **row} for row in listed]
    (bundle / "enforcements.json").write_text(json.dumps({"enforcements": [STANDING, *added]}))
    home = with_browser_rule(digested_home(tmp_path / "homes", bundle), triggers)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(home))
    assert fresh_proof.CHECKS["browser-rules-told-once"]() is expected
