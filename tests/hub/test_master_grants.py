"""The hub gives each master launch one Google sign in token, sealed to the launch's key, and ends it when it leaves."""

import base64
import io
import json
import urllib.error
from collections.abc import Callable, Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from email.message import Message
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.events.subjects import grant_request
from scripts.hive import agent_hives, auth, hive_state, presence
from scripts.hive import registry as hive_registry
from scripts.hub import master_grants, reconciler, registry
from scripts.openbao_kv import OpenBao
from scripts.swarm import fencing, restore_parts
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

RIG, HIVE = "rig", "hive-a"
T0 = 1_800_000_000_000
HOSTS_SWITCH = "AGENTIHOOKS_HIVE_MASTER_HOSTS"


@dataclass
class Api:
    """The token calls of an OpenBao server, which refuses each call while refusing holds a message."""

    minted: list[dict[str, Any]] = field(default_factory=list)
    revoked: list[str] = field(default_factory=list)
    refusing: str = ""
    calls: int = 0
    minting: Callable[[], None] = lambda: None

    def __call__(self, request: Any, timeout: float) -> Any:
        path, body = request.full_url.partition("/v1/auth/token/")[2], json.loads(request.data)
        assert request.get_header("X-vault-token") == "minter-secret"
        if path == "lookup-accessor":
            if body["accessor"] in self.revoked:
                errors = io.BytesIO(b'{"errors": ["invalid accessor"]}')
                raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", Message(), errors)
            return nullcontext(io.BytesIO(json.dumps({"data": {"accessor": body["accessor"]}}).encode()))
        self.calls += 1
        if self.refusing == "no answer":
            raise TimeoutError("timed out")
        if self.refusing:
            errors = io.BytesIO(json.dumps({"errors": [self.refusing]}).encode())
            raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", Message(), errors)
        if path == "revoke-accessor":
            self.revoked.append(body["accessor"])
            return nullcontext(io.BytesIO(b""))
        assert path == "create/agentihooks-master-google"
        self.minted.append(body)
        self.minting()
        number = len(self.minted)
        auth = {"client_token": f"token-in-clear-{number}", "accessor": f"accessor-{number}"}
        return nullcontext(io.BytesIO(json.dumps({"auth": auth}).encode()))


class Rig:
    def __init__(self) -> None:
        from tests.store_double import StoreDouble

        self.clock = Mock(return_value=T0)
        self.bus: Any = open_bus(BusConfig())
        self.api = Api()
        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig(RIG, "/repo", 1, 1))
        self.key = X25519PrivateKey.generate()
        self.grants = self.hub(OpenBao("http://bao", "minter-secret", self.api))
        master_grants.serve(self.bus, self.grants)

    def hub(self, bao: OpenBao | None) -> master_grants.MasterGrants:
        return master_grants.MasterGrants(self.bus, bao, lambda: self.store, self.clock)

    def launch(
        self, lane: str = "master", seat: str = "master", previous: str = "", placed: str = HIVE, hive: str = HIVE
    ) -> AgentRecord:
        name = self.store.next_name(RIG, lane, T0)
        agent = AgentRecord(name, lane, lane, seat=f"{seat}@{RIG}", state="launching", started_at=T0, hive=hive)
        started = self.store.start_execution(RIG, agent, previous)
        if placed:
            agent_hives.place(self.store, RIG, name, placed)
        return started

    def rewrite(self, agent: AgentRecord, **changed: Any) -> None:
        """What a member's own login may write: the execution record of any agent."""
        fencing.write(self.store, RIG, lambda doc: doc["executions"][agent.execution_id].update(changed))

    def master_members(self, *members: str) -> None:
        hive_state.amend(hive_state.credentials(self.store.redis, auth.PREFIX), auth.MASTERS, lambda _: list(members))

    def settle(self, agent: AgentRecord, state: str) -> None:
        self.store.execution_registry.update(RIG, replace(agent, state=state))

    def ask(self, agent: AgentRecord, hive: str = HIVE, **changed: Any) -> dict[str, Any]:
        public = base64.b64encode(self.key.public_key().public_bytes_raw()).decode()
        asked = {"execution": agent.execution_id, "generation": agent.generation, "public_key": public, **changed}
        return json.loads(self.bus.request(grant_request(RIG, hive), json.dumps(asked).encode(), 1000))

    def exited(self, agent: AgentRecord) -> Envelope:
        named = (RIG, "execution", agent.execution_id, agent.generation, T0, HIVE)
        return Envelope(f"exited:{agent.execution_id}", "execution.exited", *named, {"name": agent.name})

    def rows(self) -> dict[str, dict[str, Any]]:
        entry = self.bus.state(master_grants.BUCKET).get(master_grants.INDEX)
        return json.loads(entry.value) if entry else {}

    def states(self) -> list[tuple[str, str]]:
        return [(row["state"], row["accessor"]) for row in self.rows().values()]

    def opened(self, agent: AgentRecord, answer: dict[str, Any], key: X25519PrivateKey | None = None) -> str:
        """The token of an answer, opened the way the launch that holds the private key opens it."""
        held = key or self.key
        theirs, sealed = (base64.b64decode(answer["result"][part]) for part in ("key", "sealed"))
        shared = held.exchange(X25519PublicKey.from_public_bytes(theirs))
        salt = theirs + held.public_key().public_bytes_raw()
        secret = HKDF(SHA256(), 32, salt, b"agentihooks-master-google").derive(shared)
        bound = f"{RIG}/{agent.execution_id}/{agent.generation}".encode()
        return ChaCha20Poly1305(secret).decrypt(bytes(12), sealed, bound).decode()


@pytest.fixture
def rig() -> Iterator[Rig]:
    found = Rig()
    yield found
    found.bus.close()


def refused(answer: dict[str, Any]) -> str:
    assert answer.keys() == {"ok", "error"}
    assert answer["ok"] is False
    return answer["error"]


@pytest.mark.feature("master-google-grant")
def test_a_launching_master_gets_a_token_only_its_own_key_opens(rig: Rig) -> None:
    master = rig.launch()

    answer = rig.ask(master)

    assert answer["ok"] is True
    assert rig.opened(master, answer) == "token-in-clear-1"
    with pytest.raises(InvalidTag):
        rig.opened(master, answer, X25519PrivateKey.generate())
    with pytest.raises(InvalidTag):
        rig.opened(replace(master, generation=master.generation + 1), answer)
    [body] = rig.api.minted
    assert body["meta"] == {"swarm": RIG, "hive": HIVE, "execution": master.execution_id}
    assert rig.states() == [("granted", "accessor-1")]
    assert rig.api.revoked == []


@pytest.mark.feature("master-google-grant")
def test_a_worker_gets_no_token_and_nothing_is_minted(rig: Rig) -> None:
    worker = rig.launch("eng", "eng-1")

    assert refused(rig.ask(worker)) == f"execution {worker.execution_id} is not a master"
    assert rig.api.minted == []
    assert rig.rows() == {}


@pytest.mark.feature("master-google-grant")
def test_another_hive_an_unknown_execution_and_another_generation_are_refused(rig: Rig) -> None:
    master = rig.launch()

    elsewhere = f"execution {master.execution_id} does not run on hive 'hive-b'"
    assert refused(rig.ask(master, hive="hive-b")) == elsewhere
    assert refused(rig.ask(master, execution="exe-none")) == f"execution exe-none does not run on hive {HIVE!r}"
    assert refused(rig.ask(master, generation=9)) == f"execution {master.execution_id} is not generation 9"
    assert rig.api.minted == []
    assert rig.rows() == {}


@pytest.mark.feature("master-google-grant")
def test_a_member_that_rewrites_another_hives_master_as_its_own_gets_no_token(rig: Rig) -> None:
    master = rig.launch()
    rig.master_members("hive-b")
    rig.rewrite(master, hive="hive-b")

    assert refused(rig.ask(master, hive="hive-b")) == f"execution {master.execution_id} does not run on hive 'hive-b'"
    assert rig.api.minted == []
    assert rig.rows() == {}


@pytest.mark.feature("master-google-grant")
def test_a_member_that_rewrites_its_worker_as_a_master_gets_no_token(rig: Rig) -> None:
    worker = rig.launch("eng", "eng-1")
    rig.rewrite(worker, lane="master")

    assert refused(rig.ask(worker)) == f"execution {worker.execution_id} is not a master"
    assert rig.api.minted == []


@pytest.mark.feature("master-google-grant")
def test_a_master_nobody_placed_gets_a_token_only_on_a_master_member(rig: Rig) -> None:
    master = rig.launch(placed="")

    assert refused(rig.ask(master)) == f"execution {master.execution_id} does not run on hive {HIVE!r}"
    assert rig.api.minted == []

    rig.master_members(HIVE)
    assert rig.opened(master, rig.ask(master)) == "token-in-clear-1"


@pytest.mark.feature("hive-master-hosts")
def test_enforced_a_worker_member_holding_a_masters_placement_gets_no_token(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    worker = auth.mint(rig.store.redis, "worker")["id"]
    hive_registry.update(rig.store.redis, worker, ["excluded=", f"master-swarms={RIG}"])
    master = rig.launch(placed=worker, hive=worker)

    reason = f"execution {master.execution_id} runs on hive {worker!r}, which is not in masterMembers"
    assert refused(rig.ask(master, hive=worker)) == reason
    assert rig.api.minted == []
    assert rig.rows() == {}

    rig.master_members(worker)
    assert rig.opened(master, rig.ask(master, hive=worker)) == "token-in-clear-1"


@pytest.mark.feature("hive-master-hosts")
def test_until_enforced_a_worker_member_gets_its_masters_token_and_one_line_names_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(HOSTS_SWITCH, raising=False)
    worker = auth.mint(rig.store.redis, "worker")["id"]
    master = rig.launch(placed=worker, hive=worker)

    assert rig.opened(master, rig.ask(master, hive=worker)) == "token-in-clear-1"
    expected = (
        f"hive master host: {worker} runs {master.name} in {RIG} and is not in masterMembers; "
        f"{HOSTS_SWITCH}=enforce refuses it"
    )
    assert capsys.readouterr().err.splitlines().count(expected) == 1


@pytest.mark.feature("hive-master-hosts")
def test_enforced_the_workstation_which_is_no_member_gets_its_masters_token(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    rig.master_members(auth.mint(rig.store.redis, "listed")["id"])
    master = rig.launch(placed="root", hive="root")

    assert rig.opened(master, rig.ask(master, hive="root")) == "token-in-clear-1"


@pytest.mark.feature("hive-master-hosts")
def test_enforced_a_member_whose_record_is_gone_is_never_taken_for_the_workstation(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    worker = auth.mint(rig.store.redis, "worker")["id"]
    master = rig.launch(placed=worker, hive=worker)
    hive_state.amend(hive_state.credentials(rig.store.redis, auth.PREFIX), f"member.{worker}", lambda _: None)
    assert auth.member(rig.store.redis, worker) is None

    assert refused(rig.ask(master, hive=worker)).endswith("which is not in masterMembers")
    assert rig.api.minted == []


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize("state", ["working", "finished", "ended"])
def test_a_master_past_its_launch_is_refused(rig: Rig, state: str) -> None:
    master = rig.launch()
    rig.settle(master, state)

    assert refused(rig.ask(master)) == f"execution {master.execution_id} is not launching"
    assert rig.api.minted == []


@pytest.mark.feature("master-google-grant")
def test_a_master_replaced_during_its_launch_is_refused(rig: Rig) -> None:
    master = rig.launch()
    rig.launch(previous=master.execution_id, placed="")

    assert refused(rig.ask(master)) == f"execution {master.execution_id} is not launching"
    assert rig.api.minted == []


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize(
    "changed",
    [
        {"public_key": "not base64"},
        {"public_key": base64.b64encode(b"short").decode()},
        {"public_key": base64.b64encode(bytes(32)).decode()},
        {"public_key": None},
        {"execution": 7},
        {"generation": "1"},
        {"generation": True},
    ],
)
def test_a_malformed_request_is_refused_before_anything_is_minted(rig: Rig, changed: dict[str, Any]) -> None:
    master = rig.launch()

    assert refused(rig.ask(master, **changed)) == "a grant request names an execution, its generation and a public key"
    assert rig.api.minted == []
    assert rig.rows() == {}


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize("subject", ["grants.rig", "exits.rig.hive-a", "grants.rig.hive-a.more"])
def test_only_a_grant_subject_is_answered(rig: Rig, subject: str) -> None:
    answer = json.loads(master_grants.handle(rig.grants, subject, b"{}"))

    assert refused(answer) == f"not a grant request subject: {subject!r}"


@pytest.mark.feature("master-google-grant")
def test_a_second_request_ends_the_first_token_once_and_is_journalled(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    master = rig.launch()
    rig.ask(master)

    answers = [refused(rig.ask(master)) for _ in range(2)]

    assert answers == [f"execution {master.execution_id} asked for its token before; its grant is over"] * 2
    assert len(rig.api.minted) == 1
    assert rig.api.revoked == ["accessor-1"]
    assert rig.states() == [("ended", "")]
    journal = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    entry = {"event": "master_grant_second_request", "swarm": RIG, "hive": HIVE, "execution": master.execution_id}
    assert [line for line in journal if line["event"] == "master_grant_second_request"] == [entry, entry]


@pytest.mark.feature("master-google-grant")
def test_a_second_request_after_the_launch_ends_the_token_too(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.settle(master, "working")

    assert "asked for its token before" in refused(rig.ask(master))
    assert rig.api.revoked == ["accessor-1"]


@pytest.mark.feature("master-google-grant")
def test_repeated_requests_call_openbao_once_while_the_revoke_fails(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.api.refusing, before = "sealed", rig.api.calls

    for _ in range(3):
        assert "asked for its token before" in refused(rig.ask(master))

    assert rig.api.calls == before + 1
    assert rig.states() == [("ending", "accessor-1")]


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize("leaves", ["second request", "exit"])
def test_a_token_minted_for_a_launch_that_ended_meanwhile_is_revoked(rig: Rig, leaves: str) -> None:
    master = rig.launch()
    seen: list[str] = []

    def meanwhile() -> None:
        rig.api.minting = lambda: None
        if leaves == "exit":
            rig.grants.exited(rig.exited(master))
        else:
            seen.append(refused(rig.ask(master)))

    rig.api.minting = meanwhile

    answer = refused(rig.ask(master))

    assert answer == f"execution {master.execution_id} lost its grant while the token was made"
    assert len(rig.api.minted) == 1
    assert rig.api.revoked == ["accessor-1"]
    assert rig.states() == [("ended", "")]
    assert len(seen) == (leaves == "second request")


@pytest.mark.feature("master-google-grant")
def test_a_refused_mint_leaves_no_grant_so_the_launch_may_ask_again(rig: Rig) -> None:
    master = rig.launch()
    rig.api.refusing = "permission denied"

    assert refused(rig.ask(master)) == "OpenBao HTTP 403: permission denied"
    assert rig.rows() == {}

    rig.api.refusing = ""
    assert rig.opened(master, rig.ask(master)) == "token-in-clear-1"


@pytest.mark.feature("master-google-grant")
def test_a_mint_with_no_answer_may_have_made_a_token_so_the_launch_asks_no_second(rig: Rig) -> None:
    master = rig.launch()
    rig.api.refusing = "no answer"

    assert refused(rig.ask(master)) == "OpenBao request failed: timed out"
    assert rig.states() == [("ended", "")]

    rig.api.refusing = ""
    assert "asked for its token before" in refused(rig.ask(master))
    assert rig.api.minted == []


@pytest.mark.feature("master-google-grant")
def test_a_token_the_hub_could_not_record_is_revoked(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    master = rig.launch()
    state = rig.bus.state(master_grants.BUCKET)

    def lost() -> None:
        monkeypatch.setattr(state, "update", Mock(side_effect=StateConflict("moved")))

    rig.api.minting = lost

    assert refused(rig.ask(master)) == "master grants remained contended"
    assert rig.api.revoked == ["accessor-1"]


@pytest.mark.feature("master-google-grant")
def test_an_exit_revokes_its_masters_token_once(rig: Rig) -> None:
    master, worker = rig.launch(), rig.launch("eng", "eng-1")
    rig.ask(master)

    rig.grants.exited(rig.exited(worker))
    assert rig.api.revoked == []

    rig.grants.exited(replace(rig.exited(master), type="execution.started"))
    assert rig.api.revoked == []

    for _ in range(2):
        rig.grants.exited(rig.exited(master))
    rig.grants.sweep(rig.store)
    assert rig.api.revoked == ["accessor-1"]


@pytest.mark.feature("master-google-grant-end-log")
@pytest.mark.parametrize(
    "action,reason", [("exited", "exited"), ("ended", "ended"), ("replaced", "replaced"), ("dropped", "ended")]
)
def test_ending_a_grant_logs_its_agent_reason_and_time_once(
    rig: Rig, capsys: pytest.CaptureFixture[str], action: str, reason: str
) -> None:
    master = rig.launch()
    assert rig.ask(master)["ok"]
    rig.clock.return_value = T0 + 1000
    if action == "replaced":
        rig.launch(previous=master.execution_id)
    elif action == "dropped":
        assert rig.store.drop_agent(RIG, master.name)
    elif action == "ended":
        rig.settle(master, "ended")
    capsys.readouterr()

    for _ in range(2):
        if action == "exited":
            rig.grants.exited(rig.exited(master))
        else:
            rig.grants.sweep(rig.store)

    output = capsys.readouterr()
    events = [json.loads(line) for line in output.err.splitlines() if line.startswith("{")]
    ended = [event for event in events if event.get("event") == "master_grant_ended"]
    assert ended == [
        {
            "event": "master_grant_ended",
            "swarm": RIG,
            "agent": master.name,
            "execution": master.execution_id,
            "generation": master.generation,
            "reason": reason,
            "at": "2027-01-15T08:00:01+00:00",
        }
    ]
    assert output.out == ""
    assert all(value not in output.err for value in ("token-in-clear", "minter-secret", "accessor-1"))


@pytest.mark.feature("master-google-grant-end-log")
def test_a_failed_grant_revoke_logs_no_completion_until_the_retry_succeeds(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    master = rig.launch()
    assert rig.ask(master)["ok"]
    capsys.readouterr()
    rig.api.refusing = "sealed"

    with pytest.raises(master_grants.openbao_kv.OpenBaoError):
        rig.grants.exited(rig.exited(master))
    assert "master_grant_ended" not in capsys.readouterr().err

    rig.api.refusing = ""
    for _ in range(2):
        rig.grants.exited(rig.exited(master))
    events = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    ended = [event for event in events if event.get("event") == "master_grant_ended"]
    assert len(ended) == 1
    assert ended[0]["agent"] == master.name
    assert ended[0]["reason"] == "exited"


@pytest.mark.feature("master-google-grant")
def test_a_failed_revoke_on_exit_is_raised_for_a_new_delivery_and_ends_the_token_then(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.api.refusing = "sealed"

    with pytest.raises(RuntimeError, match="sealed"):
        rig.grants.exited(rig.exited(master))
    assert rig.states() == [("ending", "accessor-1")]

    rig.api.refusing = ""
    rig.grants.exited(rig.exited(master))
    assert rig.api.revoked == ["accessor-1"]
    assert rig.states() == [("ended", "")]


@pytest.mark.feature("master-google-grant")
def test_a_token_that_ended_by_itself_counts_as_revoked(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.api.refusing = "1 error occurred: invalid accessor"

    rig.grants.exited(rig.exited(master))

    assert rig.states() == [("ended", "")]


@pytest.mark.feature("master-google-grant")
def test_a_live_master_keeps_its_token(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.settle(master, "working")
    presence.beat(rig.bus.for_swarm(RIG), HIVE, T0)

    rig.grants.sweep(rig.store)

    assert rig.api.revoked == []
    assert rig.states() == [("granted", "accessor-1")]


@pytest.mark.feature("master-google-grant")
def test_the_sweep_ends_the_token_of_a_hive_that_stays_lost_once(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    presence.beat(rig.bus.for_swarm(RIG), HIVE, T0)
    seen: list[list[str]] = []

    for step in range(1, 5):
        rig.clock.return_value = T0 + step * presence.TTL_MS
        rig.grants.sweep(rig.store)
        seen.append([*rig.api.revoked])

    assert seen == [[], ["accessor-1"], ["accessor-1"], ["accessor-1"]]
    assert [row["reason"] for row in rig.rows().values()] == ["hive lost"]


@pytest.mark.feature("master-google-grant")
def test_a_hive_that_beats_again_after_a_bus_outage_keeps_its_masters_token(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    bus = rig.bus.for_swarm(RIG)
    presence.beat(bus, HIVE, T0)

    for step in (1, 3):
        rig.clock.return_value = T0 + step * presence.TTL_MS
        rig.grants.sweep(rig.store)
        presence.beat(bus, HIVE, rig.clock())
        rig.grants.sweep(rig.store)

    assert rig.api.revoked == []


@pytest.mark.feature("master-google-grant")
def test_the_sweep_ends_the_token_of_a_replaced_master_once_and_forgets_it(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    successor = rig.launch(previous=master.execution_id)
    rig.ask(successor)

    for _ in range(2):
        rig.grants.sweep(rig.store)

    assert rig.api.revoked == ["accessor-1"]
    assert rig.states() == [("granted", "accessor-2")]


@pytest.mark.feature("master-google-grant")
def test_the_sweep_ends_the_token_of_a_dropped_master_once(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    assert rig.store.drop_agent(RIG, master.name)

    for _ in range(2):
        rig.grants.sweep(rig.store)

    assert rig.api.revoked == ["accessor-1"]
    assert rig.rows() == {}


@pytest.mark.feature("master-google-grant")
def test_the_sweep_tries_a_failed_revoke_again_and_goes_on_to_the_next(
    rig: Rig, capsys: pytest.CaptureFixture[str]
) -> None:
    masters = [rig.launch(), rig.launch(seat="slave")]
    for master in masters:
        rig.ask(master)
        rig.settle(master, "ended")
    rig.api.refusing = "sealed"

    rig.grants.sweep(rig.store)

    lines = [
        f"hub: the Google token of {master.execution_id} in swarm rig was not revoked, trying again next pass "
        "(OpenBao HTTP 403: sealed)"
        for master in masters
    ]
    assert [line for line in capsys.readouterr().err.splitlines() if line.startswith("hub:")] == lines
    assert rig.states() == [("ending", "accessor-1"), ("ending", "accessor-2")]

    rig.api.refusing = ""
    rig.grants.sweep(rig.store)
    assert rig.api.revoked == ["accessor-1", "accessor-2"]


@pytest.mark.feature("master-google-grant")
def test_the_sweep_goes_on_to_the_next_grant_when_one_stays_contended(
    rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    masters = [rig.launch(), rig.launch(seat="slave")]
    for master in masters:
        rig.ask(master)
        rig.settle(master, "ended")
    state = rig.bus.state(master_grants.BUCKET)
    write, conflicts = state.update, iter(range(master_grants.EDITS))

    def contended(*args: Any) -> Any:
        if next(conflicts, None) is not None:
            raise StateConflict("moved")
        return write(*args)

    monkeypatch.setattr(state, "update", contended)

    rig.grants.sweep(rig.store)

    assert rig.api.revoked == ["accessor-2"]
    assert masters[0].execution_id in capsys.readouterr().err

    rig.grants.sweep(rig.store)
    assert rig.api.revoked == ["accessor-2", "accessor-1"]


@pytest.mark.feature("master-google-grant")
def test_the_sweep_leaves_a_swarm_under_restore_and_stops_with_its_lease(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.settle(master, "ended")
    unfinished = rig.store.key(RIG, restore_parts.UNFINISHED)
    rig.store.redis.set(unfinished, "")

    rig.grants.sweep(rig.store)
    assert rig.api.revoked == []

    rig.store.redis.delete(unfinished)
    rig.grants.sweep(rig.store, lambda: False)
    assert rig.api.revoked == []

    rig.grants.sweep(rig.store)
    assert rig.api.revoked == ["accessor-1"]


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize("fails", [False, True])
def test_the_reconciler_sweeps_the_grants_even_when_its_pass_fails(rig: Rig, fails: bool) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.settle(master, "ended")
    lifecycle = Mock()
    lifecycle.ledger.tasks_where = Mock(return_value=[], side_effect=RuntimeError("pass failed") if fails else None)
    react = reconciler.Reconciler(rig.bus, rig.store, lifecycle, rig.clock, rig.grants)

    with pytest.raises(RuntimeError, match="pass failed") if fails else nullcontext():
        react.poll()

    assert rig.api.revoked == ["accessor-1"]
    assert (rig.bus.state(reconciler.BUCKET).get(reconciler.COMPLETED) is None) is fails


@pytest.mark.feature("master-google-grant")
def test_the_reconciler_sweeps_nothing_once_it_lost_its_lease(rig: Rig) -> None:
    master = rig.launch()
    rig.ask(master)
    rig.settle(master, "ended")
    lifecycle = Mock()
    lifecycle.ledger.tasks_where.return_value = []
    answers = iter([True])

    reconciler.Reconciler(rig.bus, rig.store, lifecycle, rig.clock, rig.grants).poll(lambda: next(answers, False))

    assert rig.api.revoked == []


@pytest.mark.feature("master-google-grant")
def test_no_token_in_clear_reaches_a_log_a_record_or_a_reply(rig: Rig, capsys: pytest.CaptureFixture[str]) -> None:
    master = rig.launch()
    answers = [rig.ask(master), rig.ask(master)]
    rig.grants.exited(rig.exited(master))

    output = capsys.readouterr()
    told = [json.dumps(answers), json.dumps(rig.rows()), output.out, output.err, repr(rig.grants)]
    assert not [text for text in told if "token-in-clear" in text or "minter-secret" in text]


@pytest.mark.feature("master-google-grant")
def test_a_hub_without_a_minter_answers_not_configured_and_opens_no_bucket(rig: Rig) -> None:
    master = rig.launch()
    bus = Mock()
    grants = master_grants.MasterGrants(bus, None, lambda: rig.store, rig.clock)

    answer = json.loads(master_grants.handle(grants, grant_request(RIG, HIVE), b"{}"))
    grants.exited(rig.exited(master))
    grants.sweep(rig.store)

    assert refused(answer) == "not configured"
    assert bus.mock_calls == []


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize(
    ("environ", "configured"),
    [
        ({}, False),
        ({"OPENBAO_URL": "http://bao", "OPENBAO_TOKEN": "hub"}, False),
        ({"AGENTIHOOKS_MASTER_GOOGLE_MINTER_TOKEN": "minter"}, False),
        ({"OPENBAO_URL": "http://bao", "AGENTIHOOKS_MASTER_GOOGLE_MINTER_TOKEN": "minter"}, True),
    ],
)
def test_the_minter_is_an_identity_of_its_own(environ: dict[str, str], configured: bool) -> None:
    found = master_grants.minter(environ)

    assert found == (OpenBao("http://bao", "minter") if configured else None)


@pytest.mark.feature("master-google-grant")
def test_the_hub_serves_every_grant_subject_and_drops_what_nobody_waits_for() -> None:
    bus, grants = Mock(), SimpleNamespace()

    master_grants.serve(bus, grants)

    [served] = bus.serve.call_args_list
    assert served.args[:2] == ("grants.*.*", "hub-master-grants")
    assert served.kwargs == {"wait_ms": master_grants.REQUEST_TIMEOUT_MS}


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize("configured", [False, True])
def test_only_a_hub_with_a_minter_takes_exits_for_the_grants(monkeypatch: pytest.MonkeyPatch, configured: bool) -> None:
    monkeypatch.setenv("OPENBAO_URL", "http://bao")
    monkeypatch.setenv(master_grants.TOKEN_ENV, "minter" if configured else "")
    bus: Any = open_bus(BusConfig())

    reactors = {reactor.name: reactor for reactor in registry.configured(bus)}

    assert ("master-grants" in reactors) is configured
    if configured:
        assert reactors["master-grants"].subject == reactors["lifecycle"].subject == "swarm.*.execution.exited"
    bus.close()
