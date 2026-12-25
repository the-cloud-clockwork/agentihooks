"""The fresh session check that hive members live without Redis."""

from pathlib import Path

import pytest

from scripts.feature_checks import hive_members_without_redis as check
from scripts.hive import auth, cli
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-members-without-redis")
@pytest.mark.parametrize("fault", ["", "address saved", "not refused", "release unnamed", "client named"])
def test_the_member_check_fails_on_each_way_redis_comes_back(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    text = auth.env_text
    if fault == "address saved":
        monkeypatch.setattr(auth, "env_text", lambda *given: text(*given) + "AGENTIHOOKS_HIVE_REDIS_URL=redis://a\n")
    elif fault == "not refused":
        monkeypatch.setattr(cli, "main", lambda _: 0)
    elif fault == "release unnamed":
        monkeypatch.setattr(cli, "main", lambda _: 1)
    elif fault == "client named":
        monkeypatch.setattr(check, "clean", lambda: False)
    assert check.probe() is not bool(fault)


@pytest.mark.feature("hive-members-without-redis")
@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import json\n", True),
        ("import redis\n", False),
        ("from redis.exceptions import RedisError\n", False),
        ("from scripts.storage import redis_backend\n", False),
        ('client = import_module("redis")\n', False),
        ("import redis_like\n", True),
    ],
)
def test_the_scan_finds_the_client_in_either_folder(tmp_path: Path, source: str, expected: bool) -> None:
    assert not check.clean(tmp_path)
    for part, held in (("hive", "import json\n"), ("hub", source)):
        (tmp_path / "scripts" / part).mkdir(parents=True)
        (tmp_path / "scripts" / part / "module.py").write_text(held)
    assert check.clean(tmp_path) is expected


@pytest.mark.feature("hive-members-without-redis")
def test_the_member_check_is_registered_and_passes_in_its_own_process() -> None:
    assert fresh_proof._observe("hive-members-without-redis")  # pyright: ignore[reportPrivateUsage]
