from pathlib import Path

import pytest

from scripts import install, runtime_env


@pytest.mark.feature("hive-launch-profile-override")
@pytest.mark.parametrize("swarm", ["rig-grade-swarm", "proof-123abc-profile-1"])
@pytest.mark.parametrize("profile", ["dispatcher", "", None])
def test_claude_keeps_exported_profile_over_companion_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, swarm: str, profile: str | None
) -> None:
    from scripts.routing import claude_ai

    env_file = tmp_path / ".env"
    env_file.write_text("AGENTIHOOKS_PROFILE=base\nAGENTIHOOKS_MIN_QUOTA_PCT=99\n")
    (tmp_path / "hive-container.env").write_text("AGENTIHOOKS_PROFILE=anton,brain\n")
    monkeypatch.setattr(install, "_ENV_FILE_DST", env_file)
    monkeypatch.setattr("scripts.deps_preflight.ensure", lambda: None)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)
    monkeypatch.setenv("AGENTIHOOKS_MIN_QUOTA_PCT", "5")
    monkeypatch.delenv("AGENTIHOOKS_PROFILE", raising=False)
    if profile is not None:
        monkeypatch.setenv("AGENTIHOOKS_PROFILE", profile)
    started: dict[str, str] = {}

    def launch(binary: str, args: list[str], environ: dict[str, str], report: str) -> None:
        started.update(environ)

    monkeypatch.setattr(claude_ai, "launch_claude", launch)
    install.cmd_claude(["--route", "claude-ai", "--name", "dispatcher"])

    assert started["AGENTIHOOKS_PROFILE"] == ("anton,brain" if profile is None else profile)
    assert started["AGENTIHOOKS_MIN_QUOTA_PCT"] == "99"


@pytest.mark.feature("hive-launch-profile-override")
@pytest.mark.parametrize("swarm", [None, "rig-grade-swarm", "proof-123abc-profile-1"])
@pytest.mark.parametrize("profile", [None, "dispatcher", ""])
def test_shell_kept_preserves_only_exported_profile_and_proof_redis(swarm: str | None, profile: str | None) -> None:
    environ = {"AGENTIHOOKS_SWARM_REDIS_URL": "redis://shared:6379/0", "OTHER": "shell"}
    if swarm is not None:
        environ["AGENTIHOOKS_SWARM"] = swarm
    if profile is not None:
        environ["AGENTIHOOKS_PROFILE"] = profile
    expected = {"AGENTIHOOKS_PROFILE"} if profile is not None else set()
    if swarm == "proof-123abc-profile-1":
        expected.add("AGENTIHOOKS_SWARM_REDIS_URL")

    assert runtime_env.shell_kept(environ) == expected
