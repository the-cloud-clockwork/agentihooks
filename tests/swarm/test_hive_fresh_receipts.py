import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.hive import account_slots, scope
from scripts.hub import slots
from scripts.storage.errors import NotPermitted
from scripts.swarm import fresh_proof
from tests.hub.test_fresh_receipts import Rig
from tests.swarm.test_fresh_proof import published
from tests.swarm.test_fresh_proof import source as source

pytestmark = [pytest.mark.unit, pytest.mark.feature("hive-fresh-receipts-through-hub")]


class HiveLogin:
    def __init__(self, redis: Any) -> None:
        self.redis = redis
        self.refused = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self.redis, name)

    def hset(self, name: str, *args: Any, **kwargs: Any) -> Any:
        if name in (fresh_proof.RECEIPTS, fresh_proof.BUILDS, fresh_proof.PENDING):
            self.refused += 1
            raise NotPermitted("hive cannot write global proofs")
        return self.redis.hset(name, *args, **kwargs)


@pytest.fixture
def local(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope, "member", lambda: "")


@pytest.mark.usefixtures("local")
@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_workstation_answers_keep_their_session_build_and_cannot_tell(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig()
    try:
        rig.entry["pr_url"] = "https://github.com/O/r/pull/12"
        rig.store.redis.hset(fresh_proof.PENDING, "rig/t1", json.dumps(rig.entry))
        monkeypatch.setattr(fresh_proof, "_answer", lambda check: {"passed": False, "cannot_tell": "away"})
        started = published(source) + 1
        [answer] = fresh_proof.record(rig.store.redis, "session", "startup", started, source)
        assert answer["cannot_tell"] == "away"
        assert answer["session"] == "session" and answer["started_ms"] == started
        assert answer["revision"] and answer["repo"] == "o/r"
        assert rig.store.redis.hget(fresh_proof.PENDING, "rig/t1")
    finally:
        rig.bus.close()


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_a_hive_login_sends_locally_observed_answers_through_the_hub(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig()
    try:
        rig.entry["pr_url"] = "https://github.com/O/r/pull/12"
        rig.store.redis.hset(fresh_proof.PENDING, "rig/t1", json.dumps(rig.entry))
        admitter: Any = SimpleNamespace(store=rig.store)
        slots.serve(rig.bus, admitter=admitter)
        monkeypatch.setattr(scope, "member", lambda: "m1")
        monkeypatch.setenv("AGENTIHOOKS_SWARM", "rig")
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", rig.agent.name)
        monkeypatch.setattr(factory, "open_bus", lambda config: rig.bus)
        observed = Mock(return_value={"passed": True})
        monkeypatch.setattr(fresh_proof, "_answer", observed)
        login = HiveLogin(rig.store.redis)
        [answer] = fresh_proof.record(login, "session", "startup", published(source) + 1, source)
        assert answer["passed"] and observed.call_count == 1
        assert json.loads(rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t1")) == answer
        assert not rig.store.redis.hget(fresh_proof.PENDING, "rig/t1")
        assert login.refused == 0
    finally:
        rig.bus.close()


@pytest.mark.usefixtures("local")
@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_one_refused_answer_does_not_stop_the_next_or_erase_the_retry(
    source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig()
    try:
        for task in ("t1", "t2"):
            entry = {**rig.entry, "task": task, "pr_url": "https://github.com/O/r/pull/12"}
            rig.store.redis.hset(fresh_proof.PENDING, f"rig/{task}", json.dumps(entry))
        monkeypatch.setattr(fresh_proof, "_answer", lambda check: {"passed": True})
        original = rig.store.redis.hset

        def write(name: str, key: str, value: str) -> Any:
            if name == fresh_proof.RECEIPTS and key == "rig/t1":
                raise NotPermitted("first answer refused")
            return original(name, key, value)

        monkeypatch.setattr(rig.store.redis, "hset", write)
        with pytest.raises(NotPermitted, match="first answer refused"):
            fresh_proof.record(rig.store.redis, "session", "startup", published(source) + 1, source)
        assert rig.store.redis.hget(fresh_proof.RECEIPTS, "rig/t2")
        assert rig.store.redis.hget(fresh_proof.PENDING, "rig/t1")
        assert not rig.store.redis.hget(fresh_proof.PENDING, "rig/t2")
    finally:
        rig.bus.close()


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_a_signed_hive_login_uses_only_its_own_hub_subject(signer: Any, caplog: pytest.LogCaptureFixture) -> None:
    from nats.errors import TimeoutError as NatsTimeout

    from scripts.events import nats
    from scripts.events.bus import StateRefused
    from scripts.events.record_names import BUCKET
    from scripts.hive import buckets
    from scripts.inbox.record_layout import head_of
    from tests.hive.test_nats_grant import _unscoped, _user_creds

    rig = Rig()
    hub: Any = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    member = nats.open_bus(
        BusConfig(backend="nats", url=signer.url, credentials=_unscoped(signer, "m1"), provision=False)
    )
    admitter: Any = SimpleNamespace(store=rig.store)
    try:
        buckets.provision(hub)
        slots.serve(hub, admitter=admitter)
        hub.state(BUCKET)
        with pytest.raises((StateRefused, NatsTimeout)):
            member.state(BUCKET).create(head_of(fresh_proof.RECEIPTS), b"forbidden")
        assert any(
            "permissions violation for publish" in record.message and "fresh-proof.receipts" in record.message
            for record in caplog.records
        )
        ask = account_slots.asker(member, "rig", "m1", 1000)
        request = {"op": "fresh_receipt", "hive": "m1", "agent": rig.agent.name, "receipt": rig.receipt}
        assert ask(request) is True
        assert ask(request) is True
        assert fresh_proof.passed(
            rig.store.redis, "rig", {"id": "t1", "pr_url": "landing", "fresh_check": rig.entry["check"]}
        )
        with pytest.raises(TimeoutError):
            account_slots.asker(member, "rig", "m2", 250)({**request, "hive": "m2"})
    finally:
        member.close()
        hub.close()
        rig.bus.close()


@pytest.mark.feature("hive-fresh-receipts-through-hub")
def test_the_installed_check_observes_hub_delivery_and_session_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import hive_fresh_receipts

    assert hive_fresh_receipts.holds()
    monkeypatch.setattr(slots, "_answer", lambda *args: True)
    assert not hive_fresh_receipts.holds()


from tests.hive.test_nats_grant import signer as signer
