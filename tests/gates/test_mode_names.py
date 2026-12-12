from typing import Any

import pytest

from scripts.swarm import cli
from tests.swarm.test_cli import env  # noqa: F401


def run(*args):
    return cli.main(list(args))


@pytest.mark.parametrize(
    "mode,stored",
    [
        ("deny", "enforce"),
        ("log only", "observe"),
        ("skip", "off"),
        ("enforce", "enforce"),
        ("observe", "observe"),
        ("off", "off"),
    ],
)
def test_swarm_set_accepts_both_mode_names(env, monkeypatch, mode, stored):  # noqa: F811
    store, _, _ = env
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    run("sw", "create", "--repo", "/repo")
    assert run("sw", "set", f"watch-gate={mode}") == 0
    assert store.config("sw").gates == {"watch": stored}


@pytest.mark.feature("review-queue-gate")
@pytest.mark.parametrize("as_json", [False, True])
def test_status_uses_new_names_in_modes_and_decisions(
    env: tuple[Any, ...],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
) -> None:
    import json

    from scripts.gates import log
    from scripts.gates.base import Who

    _, _, _ = env
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    run("sw", "create", "--repo", "/repo")
    run("sw", "set", "watch-gate=observe")
    log.append("sw", log.Row.of("watch", "observe", Who(name="agent", task="work"), "Bash", "budget spent"))
    capsys.readouterr()
    assert run("sw", "status", *(["--json"] if as_json else [])) == 0
    output = capsys.readouterr().out
    if as_json:
        report = json.loads(output)
        assert report["gate_modes"]["identity"] == "deny"
        assert report["gate_modes"]["watch"] == "log only"
        assert report["gate_modes"]["review"] == "log only"
        assert report["gates"][0]["kind"] == "log only"
    else:
        lines = output.splitlines()
        assert lines[1] == (
            "gate modes  first-read=deny  identity=deny  watch=log only  subagents=deny  reruns=deny  intent=log only  "
            "recon=log only  "
            "build=log only  claim-stop=deny  expert-stop=deny  push-stop=deny  quiet=deny  one-push=deny  brain=log only  "
            "claims=deny  "
            "trace-plan=log only  "
            "window=log only  stall=log only  nightwatch=deny  reset=log only  "
            "feature=log only  review=log only  talk=log only  master-warrant=deny"
        )
        assert lines[-1] == "gate  log only  watch  agent  work  budget spent"
