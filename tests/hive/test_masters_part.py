"""A masters member belongs to a hive: made by its own invite, listed inside its hive, removed with it."""

import time
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest

from scripts import openbao_kv
from scripts.events import bus, state
from scripts.hive import auth, cli, fold, hive_names, invite, launch, names, registry, remove
from scripts.storage.errors import NotPermitted, StoreSilent
from scripts.swarm import status
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.codex_fakes import BAO_TOKEN, BAO_URL
from tests.hive.test_invite import LIKE, SHARED_DEFINITION, TokenBao, _bao, _definition, _env, _hive_token_bao
from tests.hive.test_remove import Bao as RemovalBao
from tests.hive.test_remove import Clock, Run, _host

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

pytestmark = pytest.mark.unit

HIVE = "hive-ab23"
RECORD = invite.default_path(HIVE)
SLUG = "sw"


@pytest.fixture
def held() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(cast(Any, StoreDouble()))
    store.create(SwarmConfig(SLUG, "agentihooks", 1, 1))
    return store


@pytest.fixture
def redis(held: RedisStore) -> "StoreClient":
    return held.redis


@pytest.fixture
def bao(redis: "StoreClient", monkeypatch: pytest.MonkeyPatch) -> TokenBao:
    fake = _hive_token_bao()
    monkeypatch.setenv("OPENBAO_URL", BAO_URL)
    monkeypatch.setenv("OPENBAO_TOKEN", BAO_TOKEN)
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: "")
    monkeypatch.setattr(openbao_kv, "from_env", lambda _environ: _bao(fake))
    monkeypatch.setattr(invite.subprocess, "run", _definition(SHARED_DEFINITION))
    return fake


def _invited(*words: str) -> int:
    return cli.main(["invite", *words, "--like", LIKE])


def _pair(redis: "StoreClient") -> tuple[str, str]:
    """The ids of the one hive and its one part that holds a login."""
    [(part, hive)] = [(part, hive) for part, hive in auth.parts(redis).items() if auth.member(redis, part)]
    return hive, part


def _beat(redis: "StoreClient", hive_id: str, name: str, at: int) -> None:
    registry.update(redis, hive_id, ["ui=no", f"name={name}"])
    registry.beat(redis, hive_id, {"heartbeat_at": at, "version": "2.17.1"})


def _started(store: RedisStore, lane: str, hive_id: str) -> None:
    name = store.next_name(SLUG, lane)
    record = AgentRecord(name, lane, lane, harness="claude", seat=f"{lane}-{name}@{SLUG}", hive=hive_id)
    store.start_execution(SLUG, record)


@pytest.mark.feature("hive-masters-part")
def test_the_masters_invite_makes_a_second_member_linked_to_its_hive(redis: "StoreClient", bao: TokenBao) -> None:
    assert _invited(HIVE) == 0
    [hive] = auth.members(redis)
    before = dict(bao.records[RECORD])

    assert _invited(HIVE, "--masters") == 0

    assert _pair(redis)[0] == hive
    part = _pair(redis)[1]
    name = str((auth.member(redis, part) or {})["name"])
    assert set(auth.members(redis)) == {hive, part}
    assert names.valid(name)
    assert name != HIVE
    assert bao.records[RECORD] == before
    env = _env(bao.records[invite.default_path(name)]["credential"])
    assert (env["AGENTIHOOKS_HIVE_ID"], env["AGENTIHOOKS_HIVE_NAME"]) == (part, name)
    assert list(bao.tokens.values()) == [env[openbao_kv.TOKEN_ENV]]


@pytest.mark.feature("hive-masters-part")
def test_a_second_masters_invite_replaces_the_part_and_keeps_its_name(redis: "StoreClient", bao: TokenBao) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    hive, first = _pair(redis)
    name = (auth.member(redis, first) or {})["name"]

    assert _invited(HIVE, "--masters") == 0

    again, second = _pair(redis)
    assert again == hive
    assert second != first
    assert set(auth.members(redis)) == {hive, second}
    assert (auth.member(redis, second) or {})["name"] == name
    assert auth.parts(redis) == {first: hive, second: hive}


@pytest.mark.feature("hive-masters-part")
def test_a_failed_invite_revokes_its_member_also_when_the_links_cannot_be_put_back(
    redis: "StoreClient", bao: TokenBao, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _invited(HIVE)
    members, link = auth.members(redis), auth.link
    bao.fail_writes = True

    def once(client: Any, changes: dict[str, str]) -> None:
        monkeypatch.setattr(auth, "link", refused)
        link(client, changes)

    def refused(client: Any, changes: dict[str, str]) -> None:
        raise auth.HiveError("the store refused the link")

    monkeypatch.setattr(auth, "link", once)
    assert _invited(HIVE, "--masters") == 1

    assert "the masters member links were not put back (the store refused the link)" in capsys.readouterr().err
    assert auth.members(redis) == members
    assert bao.tokens == {}


@pytest.mark.feature("hive-masters-part")
def test_a_part_follows_its_hive_to_the_member_that_replaces_it(redis: "StoreClient", bao: TokenBao) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    first, part = _pair(redis)

    assert _invited(HIVE) == 0

    second = _pair(redis)[0]
    assert second != first
    assert set(auth.members(redis)) == {second, part}


@pytest.mark.parametrize("masters", [False, True])
@pytest.mark.feature("hive-masters-part")
def test_an_invite_whose_record_is_not_written_leaves_every_link_as_it_was(
    redis: "StoreClient", bao: TokenBao, masters: bool
) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    links, members = auth.parts(redis), auth.members(redis)
    bao.fail_writes = True

    assert _invited(HIVE, *(["--masters"] if masters else [])) == 1

    assert auth.parts(redis) == links
    assert auth.members(redis) == members


@pytest.mark.feature("hive-masters-part")
def test_a_masters_invite_without_its_hive_is_refused_before_any_member_is_made(
    redis: "StoreClient", bao: TokenBao, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _invited(HIVE, "--masters") == 1
    assert "invite the hive first" in capsys.readouterr().err
    assert _invited("--masters") == 1
    assert auth.members(redis) == {}
    assert bao.created == []


@pytest.mark.feature("hive-masters-part")
def test_a_part_is_never_invited_as_a_hive_or_written_over_its_hives_record(
    redis: "StoreClient", bao: TokenBao, capsys: pytest.CaptureFixture[str]
) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    hive, part = _pair(redis)
    name = str((auth.member(redis, part) or {})["name"])

    assert _invited(name) == 1
    assert f"{name} is the masters member of another hive" in capsys.readouterr().err
    assert _invited(name, "--masters") == 1
    assert _invited(HIVE, "--masters", "--path", RECORD) == 1

    assert set(auth.members(redis)) == {hive, part}


def _listed(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(cli, "_local_agents", lambda *_: {})
    capsys.readouterr()
    assert cli.main(["list"]) == 0
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(("quiet_ms", "state"), [(0, "live"), (registry.LIVE_MS + 60_000, "lost")])
@pytest.mark.feature("hive-masters-part")
def test_the_hive_list_shows_a_part_and_its_state_inside_its_hive(
    held: RedisStore,
    bao: TokenBao,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    quiet_ms: int,
    state: str,
) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    hive, part = _pair(held.redis)
    name, now = str((auth.member(held.redis, part) or {})["name"]), int(time.time() * 1000)
    _beat(held.redis, hive, HIVE, now)
    _beat(held.redis, part, name, now - quiet_ms)
    for lane, home in (("eng", hive), ("master", part), ("slave", part)):
        _started(held, lane, home)

    lines = _listed(capsys, monkeypatch)

    [row] = [line for line in lines if not line.startswith(" ")]
    assert row.startswith(f"{hive}\tname={HIVE}\tlive\t")
    assert "\tagents=3\t" in row
    assert [line for line in lines if line.startswith("  masters member")] == [
        f"  masters member {name}\t{part}\t{state}\trelease=2.17.1"
    ]


@pytest.mark.feature("hive-masters-part")
def test_a_part_whose_hive_is_gone_is_listed_as_a_hive_of_its_own(
    held: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "redis_client", lambda: held.redis)
    auth.link(held.redis, {"part": "gone"})
    _beat(held.redis, "part", HIVE, int(time.time() * 1000))

    assert [line.split("\t")[0] for line in _listed(capsys, monkeypatch)] == ["part"]


@pytest.mark.feature("hive-masters-part")
def test_a_message_names_a_part_by_its_hive(redis: "StoreClient") -> None:
    _beat(redis, "main", HIVE, 1)
    _beat(redis, "part", "hive-cd45", 1)
    assert hive_names.by_id(redis) == {"main": HIVE, "part": "hive-cd45"}
    auth.link(redis, {"part": "main"})
    assert hive_names.by_id(redis) == {"main": HIVE, "part": HIVE}


@pytest.mark.feature("hive-masters-part")
def test_a_login_that_may_not_read_the_links_folds_nothing(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_: object) -> dict[str, str]:
        raise bus.StateRefused("no permission")

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "hive-credentials")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.setattr(auth, "parts", refused)
    assert fold.owners(redis, [{"id": "main"}]) == {}


LISTED = [{"id": "main"}]


class Links:
    """The links as a store answers them: each answer once, an error raised, and the last one from then on."""

    def __init__(self, *answers: dict[str, str] | Exception) -> None:
        self.answers = list(answers)
        self.asked: list[object] = []

    def __call__(self, client: object) -> dict[str, str]:
        self.asked.append(client)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.mark.feature("swarm-status-asks-refused-links-once")
def test_a_timeout_that_is_no_refusal_is_raised_and_asked_again(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch
) -> None:
    links = Links(StoreSilent("no answer"), {"part": "main"})
    monkeypatch.setattr(auth, "parts", links)
    with status.one_run():
        with pytest.raises(StoreSilent):
            fold.owners(redis, LISTED)
        assert fold.owners(redis, LISTED) == {"part": "main"}
    assert len(links.asked) == 2


@pytest.mark.feature("swarm-status-asks-refused-links-once")
def test_a_login_that_may_read_the_links_sees_one_made_during_the_run(redis: "StoreClient") -> None:
    with status.one_run():
        assert fold.owners(redis, LISTED) == {}
        auth.link(redis, {"part": "main"})
        assert fold.owners(redis, LISTED) == {"part": "main"}


@pytest.mark.feature("swarm-status-asks-refused-links-once")
def test_a_refusal_of_one_client_is_not_taken_for_another(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.store_double import StoreDouble

    links = Links(NotPermitted("no permission"), {"part": "main"})
    monkeypatch.setattr(auth, "parts", links)
    with status.one_run():
        assert fold.owners(redis, LISTED) == {}
        assert fold.owners(cast(Any, StoreDouble()), LISTED) == {"part": "main"}
        assert fold.owners(redis, LISTED) == {}


@pytest.mark.feature("swarm-status-asks-refused-links-once")
def test_a_refused_client_without_a_hash_is_known_by_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    client, twin = SimpleNamespace(), SimpleNamespace()
    links = Links(NotPermitted("no permission"), {"part": "main"})
    monkeypatch.setattr(auth, "parts", links)
    with status.one_run():
        assert fold.owners(client, LISTED) == {}
        assert fold.owners(client, LISTED) == {}
        assert fold.owners(twin, LISTED) == {"part": "main"}
    assert fold.owners(client, LISTED) == {"part": "main"}
    assert [asked is client for asked in links.asked] == [True, False, True]


@pytest.mark.feature("swarm-status-asks-refused-links-once")
def test_a_refusal_outside_a_status_run_is_asked_again(redis: "StoreClient", monkeypatch: pytest.MonkeyPatch) -> None:
    links = Links(NotPermitted("no permission"), {"part": "main"})
    monkeypatch.setattr(auth, "parts", links)
    assert fold.owners(redis, LISTED) == {}
    assert fold.owners(redis, LISTED) == {"part": "main"}


@pytest.mark.feature("hive-masters-part")
def test_placement_reads_the_two_members_apart(held: RedisStore) -> None:
    now = int(time.time() * 1000)
    _beat(held.redis, "main", HIVE, now)
    _beat(held.redis, "part", "hive-cd45", now)
    auth.link(held.redis, {"part": "main"})
    for lane, home in (("eng", "main"), ("eng", "main"), ("ci", "part")):
        _started(held, lane, home)

    assert {hive["id"]: hive["agents"] for hive in launch.loaded_hives(held)} == {"main": 2, "part": 1}


def _removed(held: RedisStore, tmp_path: Path, dry_run: bool) -> tuple[list[str], list[str]]:
    """The member lines of removing the hive, and the OpenBao records it deleted."""
    hive, part = _pair(held.redis)
    _beat(held.redis, hive, HIVE, 1)
    _beat(held.redis, part, str((auth.member(held.redis, part) or {})["name"]), 1)
    opener = RemovalBao()
    lines = remove.remove(
        held,
        openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, opener),
        remove.Plan(hive, HIVE, RECORD, wait_s=60, dry_run=dry_run),
        _host(Clock(held, hive, 1), Run(), tmp_path),
    )
    deleted = [url.partition("/metadata/")[2] for method, url in opener.requests if method == "DELETE"]
    return [line for line in lines if line.startswith("member:")], deleted


@pytest.mark.feature("hive-masters-part")
def test_removing_a_hive_removes_its_part_first(held: RedisStore, bao: TokenBao, tmp_path: Path) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    hive, part = _pair(held.redis)
    name = str((auth.member(held.redis, part) or {})["name"])

    lines, deleted = _removed(held, tmp_path, False)

    assert lines == [f"member: revoked member {part}", f"member: revoked member {hive}"]
    assert auth.members(held.redis) == {}
    assert auth.parts(held.redis) == {}
    assert registry.hives(held.redis) == []
    assert deleted == [invite.default_path(name), RECORD]


@pytest.mark.feature("hive-masters-part")
def test_a_dry_run_of_removing_a_hive_names_its_part_and_keeps_both(
    held: RedisStore, bao: TokenBao, tmp_path: Path
) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    hive, part = _pair(held.redis)
    before = auth.members(held.redis)

    lines, deleted = _removed(held, tmp_path, True)

    assert lines == [f"member: would revoke member {part}", f"member: would revoke member {hive}"]
    assert auth.members(held.redis) == before
    assert auth.parts(held.redis) == {part: hive}
    assert deleted == []


@pytest.mark.feature("hive-masters-part")
def test_removing_a_part_alone_leaves_its_hive(held: RedisStore, bao: TokenBao, tmp_path: Path) -> None:
    _invited(HIVE)
    _invited(HIVE, "--masters")
    hive, part = _pair(held.redis)
    name = str((auth.member(held.redis, part) or {})["name"])
    plan = remove.Plan(part, name, invite.default_path(name), wait_s=60)

    remove.remove(
        held,
        openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, RemovalBao()),
        plan,
        _host(Clock(held, part, 1), Run(), tmp_path),
    )

    assert set(auth.members(held.redis)) == {hive}
    assert auth.parts(held.redis) == {}
