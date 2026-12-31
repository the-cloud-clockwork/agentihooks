import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hooks import config
from hooks.context import context_recycle, context_usage
from scripts.feature_checks import default_handover_limit
from scripts.swarm import fresh_proof, status
from scripts.swarm.store import SwarmConfig

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
VARIABLE = "AGENTIHOOKS_COMPACT_LIMIT"


def limit_with(home: Path, **setting: str) -> str:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    environ = {**kept, "AGENTIHOOKS_HOME": str(home), "PYTHONPATH": str(ROOT), **setting}
    code = "from hooks.context.context_recycle import COMPACT_LIMIT; print(COMPACT_LIMIT)"
    return subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=environ, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.feature("default-handover-limit")
def test_a_session_with_no_setting_is_asked_at_500_and_stopped_at_550() -> None:
    assert fresh_proof.CHECKS["default-handover-limit"] is default_handover_limit.check
    assert default_handover_limit.check() is True


@pytest.mark.feature("default-handover-limit")
@pytest.mark.parametrize("limit,passes", [(500, True), (600, False)])
def test_the_check_fails_on_another_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: int, passes: bool
) -> None:
    monkeypatch.delenv(VARIABLE, raising=False)
    for module in (context_recycle, context_usage):
        monkeypatch.setattr(module, "AGENTIHOOKS_HOME", tmp_path)
    monkeypatch.setattr(context_recycle, "HANDOFF_MARGIN", 50)
    monkeypatch.setattr(context_recycle, "COMPACT_LIMIT", limit)
    assert default_handover_limit.held() is passes


@pytest.mark.feature("default-handover-limit")
def test_a_new_swarm_shows_500_and_a_swarm_with_its_own_value_keeps_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(VARIABLE, raising=False)
    assert status.compact_limit(SwarmConfig("new", "/repo", 1, 1)) == 500
    assert status.compact_limit(SwarmConfig("own", "/repo", 1, 1, compact_limit=700)) == 700


@pytest.mark.feature("default-handover-limit")
def test_a_value_he_set_himself_wins(tmp_path: Path) -> None:
    assert limit_with(tmp_path) == "500"
    assert limit_with(tmp_path, **{VARIABLE: "650"}) == "650"
    (tmp_path / ".env").write_text(f"{VARIABLE}=700\n")
    assert limit_with(tmp_path) == "700"


@pytest.mark.feature("default-handover-limit")
def test_the_shipped_list_and_the_texts_name_the_one_default() -> None:
    default = config.DEFAULT_COMPACT_LIMIT
    shipped = json.loads((ROOT / "profiles/_base/env.defaults.json").read_text())
    assert shipped[VARIABLE] == str(default) == "500"
    skills = ROOT / "profiles/package/skills"
    for text in (ROOT / "docs/pillars/swarm.md", skills / "handoff/SKILL.md", skills / "agentihooks-toolbelt/SKILL.md"):
        words = " ".join(text.read_text().split())
        assert f"default {default})" in words
        assert "default 600)" not in words
