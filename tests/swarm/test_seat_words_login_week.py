import contextlib
import json
from argparse import Namespace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts import master_logins, openbao_kv
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.store_double import StoreDouble, StoreServer


@pytest.fixture
def quota_logins(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, float], list[int]]:
    used = dict[str, float]()
    locks = list[int]()
    records = {
        number: {
            "grant": json.dumps({"accessToken": name, "refreshToken": "fixture", "expiresAt": hours * 3_600_000}),
            "account": json.dumps({"emailAddress": f"{name}@example.com"}),
        }
        for number, name, hours in ((1, "long", 5), (2, "fallback", 3), (3, "spare", 2))
    }

    def holding(_slug: str, _pid: int, *, alone: bool, number: int) -> contextlib.AbstractContextManager[None]:
        assert alone
        locks.append(number)
        return contextlib.nullcontext()

    monkeypatch.setattr(openbao_kv, "from_env", lambda _environ: None)
    monkeypatch.setattr(login, "numbers", lambda: range(1, 4))
    monkeypatch.setattr(login, "stored", lambda _bao, number: records[number])
    monkeypatch.setattr(login, "logins", lambda: {})
    monkeypatch.setattr(login, "failed", lambda _number: False)
    monkeypatch.setattr(login, "holding", holding)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, used.get(account, 0.0), now))
    return used, locks


@pytest.fixture
def store() -> Any:
    found = RedisStore(StoreDouble(StoreServer()))
    found.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    return found


@pytest.mark.parametrize(
    ("ceiling", "used_week", "expected", "locked"),
    [(98.0, 97.9, "long", 1), (98.0, 98.0, "fallback", 2), (91.0, 90.9, "long", 1), (91.0, 91.0, "fallback", 2)],
)
@pytest.mark.feature("seat-words-login-week")
def test_the_run_uses_the_same_week_boundary_as_master_start(
    store: Any,
    quota_logins: tuple[dict[str, float], list[int]],
    monkeypatch: pytest.MonkeyPatch,
    ceiling: float,
    used_week: float,
    expected: str,
    locked: int,
) -> None:
    used, locks = quota_logins
    used["longatexample_com"] = used_week
    monkeypatch.setattr(login.hooks_config, "QUOTA_HANDOFF_WEEK_PCT", ceiling)

    with smoke.lent(store, {}, 0.0) as seeded:
        assert seeded[login.GRANT]["accessToken"] == expected
    assert locks == [locked]


@pytest.mark.feature("seat-words-login-week")
def test_the_run_names_every_exhausted_week_without_playing_or_taking_a_slot(
    store: Any,
    quota_logins: tuple[dict[str, float], list[int]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    used, locks = quota_logins
    used.update({"longatexample_com": 98.0, "fallbackatexample_com": 99.0, "spareatexample_com": 100.0})
    monkeypatch.setattr(login.hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 98.0)
    monkeypatch.setattr(smoke, "time", SimpleNamespace(time=lambda: 0.0))
    monkeypatch.setattr(smoke, "image", lambda: "quota-fixture")
    played, report = Mock(), Mock()
    monkeypatch.setattr(smoke, "played", played)
    monkeypatch.setattr(smoke, "report", report)
    claim = smoke.claim(store, "quota-fixture")
    store.redis.set(claim, "sw")

    smoke.command(store, Namespace(slug="sw", kind=None))

    said = capsys.readouterr().out
    for account in used:
        assert f"{account} has no week left for a master" in said
    assert "the hive tries again later" in said
    assert locks == []
    played.assert_not_called()
    report.assert_not_called()
    assert store.redis.get(claim) is None
    assert store.redis.get(store.key("sw", smoke.KEY)) is None


@pytest.mark.parametrize("account", ["longatexample_com", ""])
@pytest.mark.feature("seat-words-login-week")
def test_a_held_or_unknown_master_login_keeps_its_refusal_before_any_slot_lock(
    store: Any,
    quota_logins: tuple[dict[str, float], list[int]],
    monkeypatch: pytest.MonkeyPatch,
    account: str,
) -> None:
    _, locks = quota_logins

    def agents(_slug: str) -> list[Any]:
        return [SimpleNamespace(lane=login.LANE, state="working", account=account, harness="claude")]

    monkeypatch.setattr(store, "agents", agents)

    if account:
        with smoke.lent(store, {}, 0.0) as seeded:
            assert seeded[login.GRANT]["accessToken"] == "fallback"
        assert locks == [2]
    else:
        with pytest.raises(smoke.Refused, match="held by a live master"):
            with smoke.lent(store, {}, 0.0):
                pytest.fail("an unknown master login must hold every candidate")
        assert locks == []
