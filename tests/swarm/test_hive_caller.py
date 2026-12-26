import pytest

from scripts.hive import scope
from scripts.swarm import cli, idle
from scripts.swarm import store as store_module
from scripts.swarm.store import AgentRecord
from tests.swarm.test_cli import env, run  # noqa: F401


@pytest.mark.parametrize("placed", ["current", ""])
def test_wait_accepts_a_live_agent_as_the_member_hive_env_names_now(env, monkeypatch, tmp_path, placed):  # noqa: F811
    store, _, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = store.start_execution(
        "sw", AgentRecord(store.next_name("sw", "eng"), "eng", "t1", seat="eng-1@sw", hive=placed, started_at=1000)
    )
    (tmp_path / "hive.env").write_text("AGENTIHOOKS_HIVE_ID=current\nAGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=now\n")
    for name, value in {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "AGENTIHOOKS_DEPLOYMENT": "distributed",
        "AGENTIHOOKS_HIVE_URL": "https://hive.example:8770",
        "AGENTIHOOKS_HIVE_ID": "left",
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL": "before",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(store_module, "_pooled_client", lambda pid: store.redis)
    monkeypatch.setattr(cli, "connect", store_module.connect)
    monkeypatch.setattr(cli, "now_ms", lambda: 1_000)

    assert [a.hive for a in store.agents("sw") if a.name == agent.name] == [placed]
    assert run("sw", "--as", agent.name, "wait", "15", "--reason", "deploy run") == 0
    assert scope.member() == "current"
    assert idle.wait(store.redis, "sw", agent.name)["until"] == 1_000 + 15 * 60_000
