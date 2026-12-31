import copy
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from scripts import compaction_limit, native_settings
from scripts.feature_checks import compaction_handoff
from scripts.profiles import render
from scripts.swarm import fresh_proof
from scripts.targets._common import _install_module

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "profiles/_base"
VARIABLE = "AGENTIHOOKS_AUTO_COMPACT_AT"


def claude_base() -> dict[str, Any]:
    return json.loads((BASE / "settings.base.json").read_text())


def codex_base() -> dict[str, Any]:
    return tomllib.loads((BASE / "config.base.toml").read_text())


def limit_with(home: Path, **setting: str) -> str:
    kept = {name: value for name, value in os.environ.items() if not name.startswith("AGENTIHOOKS_")}
    environ = {**kept, "AGENTIHOOKS_HOME": str(home), "PYTHONPATH": str(ROOT), **setting}
    code = "from hooks.config import AUTO_COMPACT_AT; print(AUTO_COMPACT_AT)"
    return subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, env=environ, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.mark.feature("compaction-handoff")
def test_a_claude_session_compacts_at_600_thousand_and_never_while_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", config.DEFAULT_AUTO_COMPACT_AT)
    doc = compaction_limit.apply(claude_base(), "claude")
    assert doc["autoCompactWindow"] == 633_000
    assert doc["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "633000"
    assert doc["env"]["DISABLE_AUTO_COMPACT"] == "0"
    assert "DISABLE_COMPACT" not in doc["env"]
    assert doc["idleCompaction"] is False


@pytest.mark.feature("compaction-handoff")
def test_a_codex_session_compacts_at_600_thousand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", config.DEFAULT_AUTO_COMPACT_AT)
    assert compaction_limit.apply(codex_base(), "codex")["model_auto_compact_token_limit"] == 600_000


@pytest.mark.feature("compaction-handoff")
def test_the_codex_limit_stands_before_every_table() -> None:
    doc = compaction_limit.apply({"notice": {"kept": True}, "model_auto_compact_token_limit": 1}, "codex")
    assert list(doc) == ["model_auto_compact_token_limit", "notice"]
    assert next(iter(compaction_limit.apply(codex_base(), "codex"))) == "model_auto_compact_token_limit"


@pytest.mark.feature("compaction-handoff")
def test_the_base_files_name_no_limit_of_their_own() -> None:
    claude = claude_base()
    assert not {"autoCompactWindow", "idleCompaction"} & set(claude)
    assert not {"CLAUDE_CODE_AUTO_COMPACT_WINDOW", "DISABLE_AUTO_COMPACT", "DISABLE_COMPACT"} & set(claude["env"])
    assert "model_auto_compact_token_limit" not in codex_base()


@pytest.mark.feature("compaction-handoff")
def test_a_layer_can_neither_raise_the_window_nor_turn_idle_compaction_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", config.DEFAULT_AUTO_COMPACT_AT)
    layered = {
        "autoCompactWindow": 933_000,
        "idleCompaction": True,
        "env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "933000", "DISABLE_AUTO_COMPACT": "1", "KEPT": "yes"},
    }
    given = copy.deepcopy(layered)
    doc = compaction_limit.apply(layered, "claude")
    assert (doc["autoCompactWindow"], doc["idleCompaction"]) == (633_000, False)
    assert doc["env"] == {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "633000", "DISABLE_AUTO_COMPACT": "0", "KEPT": "yes"}
    assert layered == given
    assert compaction_limit.apply({"model_auto_compact_token_limit": 900_000}, "codex") == {
        "model_auto_compact_token_limit": 600_000
    }


@pytest.mark.feature("compaction-handoff")
def test_the_setting_moves_the_limit_of_both_harnesses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", 400)
    claude = compaction_limit.apply(claude_base(), "claude")
    assert (claude["autoCompactWindow"], claude["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"]) == (433_000, "433000")
    assert claude["idleCompaction"] is False
    assert compaction_limit.apply(codex_base(), "codex")["model_auto_compact_token_limit"] == 400_000


@pytest.mark.feature("compaction-handoff")
def test_another_harness_is_left_as_it_is() -> None:
    assert compaction_limit.apply({"kept": 1}, "copilot") == {"kept": 1}


@pytest.mark.feature("compaction-handoff")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_both_ways_of_rendering_the_settings_write_the_limit(monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", 450)
    monkeypatch.setattr(_install_module(), "_bundle_roots", list)
    key = "autoCompactWindow" if target == "claude" else "model_auto_compact_token_limit"
    wanted = 483_000 if target == "claude" else 450_000
    assert native_settings.native_settings(target, [], None, say=lambda _line: None)[key] == wanted
    assert render._settings(target, None, [])[key] == wanted


@pytest.mark.feature("compaction-handoff")
def test_a_value_he_set_himself_wins(tmp_path: Path) -> None:
    assert limit_with(tmp_path) == "600"
    assert limit_with(tmp_path, **{VARIABLE: "400"}) == "400"
    (tmp_path / ".env").write_text(f"{VARIABLE}=700\n")
    assert limit_with(tmp_path) == "700"


@pytest.mark.feature("compaction-handoff")
def test_the_check_is_registered_and_holds_on_this_code() -> None:
    assert fresh_proof.CHECKS["compaction-handoff"] is compaction_handoff.check
    assert compaction_handoff.check() is True


@pytest.mark.feature("compaction-handoff")
@pytest.mark.parametrize("limit,passes", [(600, True), (900, False)])
def test_the_check_fails_on_another_limit(monkeypatch: pytest.MonkeyPatch, limit: int, passes: bool) -> None:
    monkeypatch.setattr(config, "AUTO_COMPACT_AT", limit)
    assert compaction_handoff.held() is passes


@pytest.mark.feature("compaction-handoff")
def test_the_shipped_list_and_the_docs_name_the_one_default() -> None:
    default = config.DEFAULT_AUTO_COMPACT_AT
    shipped = json.loads((BASE / "env.defaults.json").read_text())
    assert shipped[VARIABLE] == str(default) == "600"
    words = " ".join((ROOT / "docs/reference/compaction-handoff.md").read_text().split())
    assert f"`{VARIABLE}`" in words
    assert f"default {default}" in words
