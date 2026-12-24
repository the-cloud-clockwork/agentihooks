import tempfile
import tomllib
from pathlib import Path

import pytest

from scripts.hive import daemon
from tests.swarm.test_runtime import _passed, _spawn_seen


@pytest.mark.feature("codex-planner-outbox")
def test_spawn_creates_and_grants_the_outbox_folder_and_not_the_home_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "state"
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(home))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tmp"))
    monkeypatch.setattr(daemon, "local_checkout", lambda repo: str(tmp_path / "repo"))
    passed = _passed(_spawn_seen(tmp_path, {"plan": {"agent": "codex"}}, lane="plan")["argv"])
    profile = next(arg for arg in passed if arg.startswith("permissions.planner="))
    granted = tomllib.loads(profile)["permissions"]["planner"]["filesystem"]
    assert granted[str(home / "inbox-outbox")] == "write"
    assert str(home) not in granted
    assert (home / "inbox-outbox").is_dir()
