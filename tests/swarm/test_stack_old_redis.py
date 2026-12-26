"""swarm init on a stack whose Redis still holds the swarm's keys, and the settings a new stack gets instead of one."""

import io
from pathlib import Path

import pytest

from scripts.swarm import stack_env, stack_init
from tests.swarm.test_stack_init import Docker, page

OLD = "SWARM_DEPLOYMENT=compose\nSWARM_PORT=8766\nSWARM_REDIS_PORT=6380\nSWARM_REDIS_PASSWORD=kept\n"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(stack_init.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(stack_env.secrets, "token_urlsafe", lambda: "pw-test")
    monkeypatch.setattr(stack_env, "free_port", lambda preferred: preferred + 1)
    return tmp_path


def init(home: Path, *argv: str) -> tuple[int, str, Docker]:
    out, docker = io.StringIO(), Docker()
    code = stack_init.init([*argv], {"AGENTIHOOKS_HOME": str(home)}, docker, page, out, "demo-swarm")
    return code, out.getvalue(), docker


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize("argv", [(), ("--no-start",), ("--adopt",)])
def test_an_older_stack_on_redis_is_refused_and_left_as_it_was(home: Path, argv: tuple[str, ...]) -> None:
    folder = home / "swarm-stack"
    folder.mkdir()
    (folder / ".env").write_text(OLD)
    (folder / "compose.yaml").write_text("the stack that still runs\n")
    code, out, docker = init(home, *argv)
    assert code == 1
    assert "keeps its keys in Redis" in out and "release 2.17.1581" in out
    assert (folder / ".env").read_text() == OLD
    assert (folder / "compose.yaml").read_text() == "the stack that still runs\n"
    assert sorted(path.name for path in folder.iterdir()) == [".env", "compose.yaml"]
    assert not [call for call in docker.calls if "up" in call]


@pytest.mark.feature("stack-starts-on-records")
def test_a_new_stack_gets_a_nats_login_and_a_client_that_names_no_redis(home: Path) -> None:
    code, out, docker = init(home)
    assert code == 0, out
    folder = home / "swarm-stack"
    settings = stack_env.read_env(folder / ".env")
    assert settings["SWARM_NATS_PASSWORD"] == "swarm-pw-test"
    assert settings["SWARM_NATS_PORT"] == "4223"
    assert settings["SWARM_BUS_URL"] == "nats://swarm:swarm-pw-test@nats:4222"
    assert not [name for name in settings if "REDIS" in name]
    client = stack_env.read_env(folder / "client.env")
    assert client["AGENTIHOOKS_SWARM_STORE"] == "records"
    assert client["AGENTIHOOKS_BUS"] == "nats"
    assert client["AGENTIHOOKS_BUS_URL"] == "nats://swarm:swarm-pw-test@127.0.0.1:4223"
    assert "AGENTIHOOKS_SWARM_REDIS_URL" not in client
    up = next(call for call in docker.calls if "up" in call)
    assert str(folder / "deploy/compose/host.yaml") in up


@pytest.mark.feature("stack-starts-on-records")
def test_a_shell_on_records_may_name_a_redis_and_the_stack_never_gets_its_address(home: Path) -> None:
    named = "rediss://keys.example:6379/0"
    environ = {
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_SWARM_REDIS_URL": named,
    }
    out = io.StringIO()
    assert stack_init.init(["--no-start"], environ, Docker(), page, out, "demo-swarm") == 0, out.getvalue()
    for name in (".env", "client.env"):
        written = (home / "swarm-stack" / name).read_text()
        assert "REDIS" not in written and named not in written
