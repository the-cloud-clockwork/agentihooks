"""swarm init points host shells at the stack's NATS, and leaves a stack that still keeps its swarm in Redis alone."""

import io
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from scripts.swarm import stack_env, stack_init

pytestmark = [pytest.mark.unit, pytest.mark.feature("stack-starts-on-records")]


def files(home: Path) -> dict[str, bytes]:
    return {str(path.relative_to(home)): path.read_bytes() for path in home.rglob("*") if path.is_file()}


@pytest.mark.parametrize("option", [[], ["--adopt"], ["--no-start"]])
@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("swarm-stack/.env", "SWARM_PORT=8765\nSWARM_REDIS_PORT=6379\n"),
        ("swarm-client.env", "AGENTIHOOKS_SWARM_REDIS_URL=redis://127.0.0.1:6379/0\n"),
    ],
)
def test_a_stack_whose_keys_are_still_in_redis_is_refused_and_left_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, text: str, option: list[str]
) -> None:
    monkeypatch.setattr(stack_init.shutil, "which", lambda found: f"/usr/bin/{found}")
    (tmp_path / name).parent.mkdir(exist_ok=True)
    (tmp_path / name).write_text(text)
    held = files(tmp_path)
    asked: list[list[str]] = []

    def docker(argv: list[str], capture_output: bool, text: bool) -> subprocess.CompletedProcess[str]:
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    out = io.StringIO()
    code = stack_init.init(option, {"AGENTIHOOKS_HOME": str(tmp_path)}, docker, lambda *_: None, out, "demo-swarm")
    assert code == 1
    assert "still keeps its swarm in Redis" in out.getvalue()
    assert files(tmp_path) == held
    assert not any("up" in argv for argv in asked)


def test_a_host_shell_reaches_the_swarm_through_the_stack_nats_with_its_login(tmp_path: Path) -> None:
    values = stack_env.settings(tmp_path / ".env")
    login = values["SWARM_NATS_PASSWORD"]
    assert login[0].isalpha() and login.isalnum() and len(login) > 32
    inside = urlsplit(values["SWARM_BUS_URL"])
    assert (inside.scheme, inside.username, inside.password, inside.hostname) == ("nats", "swarm", login, "nats")
    told = dict(line.split("=", 1) for line in stack_env.client_env(values, tmp_path).splitlines())
    assert (told["AGENTIHOOKS_SWARM_STORE"], told["AGENTIHOOKS_BUS"]) == ("records", "nats")
    outside = urlsplit(told["AGENTIHOOKS_BUS_URL"])
    assert (outside.username, outside.password, outside.hostname) == ("swarm", login, "127.0.0.1")
    assert str(outside.port) == values["SWARM_NATS_PORT"]
    assert "AGENTIHOOKS_SWARM_REDIS_URL" not in told
