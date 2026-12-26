"""The fresh session check of the published chart answers no once it installs a Redis or takes one, and says when this
machine cannot tell."""

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof, lab_start_check

pytestmark = pytest.mark.unit
CHECK = "chart-refuses-redis"
PLAIN = (
    "- name: AGENTIHOOKS_SWARM_STORE\n  value: records\n"
    '- name: AGENTIHOOKS_SWARM_OLD_VOLUME\n  value: "apps/data-swarm-agentihooks-swarm-redis-0"\n'
    "    resources: [persistentvolumeclaims]\n"
)
REFUSED = "Error: redis.url names a Redis, and the chart keeps its keys in NATS: move the keys with release 2.17.1581"
SERVICE_CHARTS = [
    "oci://ghcr.io/the-cloud-clockwork/charts/agentihooks-swarm",
    "--version",
    ">0.1.0-dev.0 <0.1.0",
]
Answer = Callable[..., Any]


def helm(
    plain: str = PLAIN, code: int = 0, refused: str = REFUSED, named_code: int = 1, pulled: int = 0, charts: int = 1
) -> Answer:
    def run(command: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        if command[1] == "pull":
            assert command[2:5] == SERVICE_CHARTS
            for number in range(charts):
                (Path(command[command.index("--destination") + 1]) / f"agentihooks-swarm-{number}.tgz").touch()
            return subprocess.CompletedProcess(command, pulled, "", "a login helper printed this")
        assert Path(command[3]).is_file()
        if any(part.startswith("redis.url=") for part in command):
            return subprocess.CompletedProcess(command, named_code, "", refused)
        return subprocess.CompletedProcess(command, code, plain, "")

    return run


def stuck(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
    if command[1] == "template":
        raise subprocess.TimeoutExpired(command, 1)
    return helm()(command, **options)


def absent(*_command: Any, **_options: Any) -> None:
    raise FileNotFoundError("helm")


def silent(command: list[str], **_options: Any) -> None:
    raise subprocess.TimeoutExpired(command, 1)


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize(
    ("answer", "passes"),
    [
        (helm(), True),
        (helm(code=1), False),
        (helm(plain=""), False),
        (helm(plain=PLAIN + "kind: StatefulSet\nname: swarm-Redis\n"), False),
        (helm(named_code=0), False),
        (helm(refused="Error: another fault"), False),
        (helm(refused="Error: redis.url names a Redis"), False),
        (helm(refused="Error: nats needs release 2.17.1581"), False),
    ],
    ids=["holds", "plain-fails", "no-store", "plain-redis", "taken", "other-fault", "no-release", "no-setting"],
)
def test_the_published_chart_check_fails_once_the_chart_holds_or_takes_a_redis(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, passes: bool
) -> None:
    monkeypatch.setattr(subprocess, "run", answer)
    assert fresh_proof.CHECKS[CHECK]() is passes


@pytest.mark.feature("stack-starts-on-records")
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (absent, "FileNotFoundError"),
        (silent, "TimeoutExpired"),
        (stuck, "TimeoutExpired"),
        (helm(pulled=1), "helm pull exited 1 "),
        (helm(charts=0), "left 0 charts$"),
        (helm(charts=2), "left 2 charts$"),
    ],
    ids=["no-helm", "no-answer", "no-render", "no-registry", "no-chart", "two-charts"],
)
def test_a_machine_that_cannot_read_the_published_chart_says_it_cannot_tell(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, reason: str
) -> None:
    monkeypatch.setattr(subprocess, "run", answer)
    with pytest.raises(lab_start_check.CannotTell, match=reason):
        fresh_proof.CHECKS[CHECK]()
