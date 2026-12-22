"""Members with a NATS account of their own beside members without one, on three servers that take signed accounts."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import pytest

from scripts.events import nkey, subjects
from scripts.hive import account_push, auth, nats_grant, nats_layout
from tests.hive.nats_answers import Answers, answer
from tests.hive.test_account_push_nats import NAMES, Cluster
from tests.hive.test_account_push_nats import admin as admin
from tests.hive.test_account_push_nats import three as three
from tests.hive.test_nats_grant import PUBLIC, _signed, _user_creds  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_nats_layout import LAYOUT

pytestmark = pytest.mark.unit

EVERYWHERE, NOWHERE = dict.fromkeys(NAMES, True), dict.fromkeys(NAMES, False)


async def _connected(url: str, credentials: str) -> Any:
    import nats as nats_client

    from scripts.events.nats import auth_options

    return await nats_client.connect(url, allow_reconnect=False, **auth_options(credentials))


async def _work(client: Any, member: str, api: str) -> list[Any]:
    """What a member does all day: write its record, read it back and ask the hub for a slot."""
    js = client.jetstream(prefix=api, timeout=5)
    stored = await js.publish(f"$KV.hives.{member}", member.encode(), stream="KV_hives")
    if api != "$JS.API":
        await js.publish(f"{api}.$KV.hives.{member}", member.encode(), stream="KV_hives")
    held = await js.get_last_msg("KV_hives", f"$KV.hives.{member}")
    granted = await client.request(subjects.slot_request("rig", member), b"slot", timeout=5)
    return [stored.stream, held.data.decode(), granted.data.decode()]


def _with_hub(cluster: Cluster, run: Callable[[], Awaitable[None]]) -> None:
    """Run beside a hub that keeps the hive records and answers slot requests under the controller's own rights
    and the one to answer a request from another account, which its users file entry gets with the layout."""

    async def act() -> None:
        signer = cluster.signer
        owner = await _connected(signer.url, _user_creds(signer.account, "owner"))
        claims = nats_grant.controller_claims()
        claims["pub"]["allow"].append("_R_.>")
        hub = await _connected(cluster.urls["three"], _signed(signer, "hub", claims))
        try:
            await owner.jetstream().add_stream(name="KV_hives", subjects=["$KV.hives.>"])

            async def grant(message: Any) -> None:
                await message.respond(b"granted " + message.data)

            await hub.subscribe(f"{subjects.SLOTS}.*.*", cb=grant)
            await hub.flush()
            await run()
        finally:
            await owner.close()
            await hub.close()

    asyncio.run(act())


@pytest.mark.feature("nats-accounts-of-their-own")
def test_moved_and_unmoved_members_work_side_by_side_through_every_push(three: Cluster, admin: Any) -> None:
    three.leader()
    moved, stays, leaves = (auth.mint(admin, name, PUBLIC)["id"] for name in ("h1", "h2", "h3"))
    swarms = dict.fromkeys((moved, stays, leaves), ("rig",))
    plain = replace(three.signer, member_swarms=swarms)
    signer = replace(plain, accounts=nats_layout.parse(LAYOUT), moved=frozenset({moved}))
    logins = {name: nats_grant.mint(signer, name, master=True) for name in swarms}
    assert [three.opens(logins[name]) for name in (moved, stays)] == [NOWHERE, EVERYWHERE]

    said = nats_grant.push_listed(admin, signer).splitlines()
    assert said == [f"{name}: confirmed by one, three, two" for name in ("SWARM", "MEMBERS", "WEBHOOK")]
    assert [three.opens(logins[name]) for name in (moved, stays)] == [EVERYWHERE, EVERYWHERE]

    async def together() -> None:
        first = await _connected(three.urls["two"], logins[moved])
        second = await _connected(three.urls["one"], logins[stays])
        try:

            async def both() -> None:
                assert await _work(first, moved, "JS.swarm.API") == ["KV_hives", moved, "granted slot"]
                assert await _work(second, stays, "$JS.API") == ["KV_hives", stays, "granted slot"]

            await both()
            assert await asyncio.to_thread(nats_grant.revoke, admin, signer, leaves)
            await both()
            with pytest.raises(auth.HiveError, match=r"would take away \$JS.ACK.> in exports, .* in exports; the hub"):
                await asyncio.to_thread(nats_grant.push_accounts, admin, plain)
            await both()
        finally:
            await first.close()
            await second.close()

    _with_hub(three, together)
    assert three.opens(logins[leaves]) == NOWHERE

    back = nats_grant.mint(replace(signer, moved=frozenset()), moved)
    assert [three.opens(back), three.opens(logins[moved])] == [EVERYWHERE, EVERYWHERE]
    nats_grant.revoke(admin, signer, moved)
    assert [three.opens(back), three.opens(logins[moved]), three.opens(logins[stays])] == [NOWHERE, NOWHERE, EVERYWHERE]


class Holding(Answers):
    """Servers that also say which account they hold: one answer each to a lookup, None for an empty one."""

    def __init__(self, held: list[str | None], servers: int) -> None:
        stats = {"active_servers": servers}
        super().__init__([[{"name": str(number), "statsz": stats} for number in range(servers)]], [[]])
        self.held = held

    async def publish(self, subject: str, payload: bytes, reply: str) -> None:
        if not subject.endswith(".CLAIMS.LOOKUP"):
            return await super().publish(subject, payload, reply)
        self.waiting = [answer(None) if jwt is None else jwt.encode() for jwt in self.held]


OPERATOR, SWARM = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)


def _swarm_jwt(*services: str) -> str:
    listed = [nats_layout.Account("MEMBERS", "JS.swarm.API", services, ("bells",))] if services else []
    return nats_grant.account_jwt(OPERATOR, SWARM, {}, listed)


def _checked(monkeypatch: pytest.MonkeyPatch, held: list[str | None], wanted: str) -> None:
    monkeypatch.setattr(account_push, "ROUND_S", 0.05)
    client = Holding(held, len(held) or 1)
    asyncio.run(account_push._keeps_all(client, wanted))  # pyright: ignore[reportPrivateUsage]
    assert client.open == 0


@pytest.mark.parametrize(
    ("held", "wanted"),
    [
        ([], ["a"]),
        ([None], ["a"]),
        ([[], []], []),
        ([["a"], ["a", "b.*"]], ["b.*", "a", "c"]),
        ([["a.b", "a.c.d"]], ["a.>"]),
    ],
    ids=["nobody knows it", "an empty answer", "it shares nothing", "all kept", "kept in a wider subject"],
)
@pytest.mark.feature("nats-accounts-of-their-own")
def test_an_update_that_keeps_what_the_servers_hold_is_pushed(
    monkeypatch: pytest.MonkeyPatch, held: list[list[str] | None], wanted: list[str]
) -> None:
    _checked(monkeypatch, [None if one is None else _swarm_jwt(*one) for one in held], _swarm_jwt(*wanted))


@pytest.mark.feature("nats-accounts-of-their-own")
def test_an_update_that_one_server_would_lose_a_subject_by_is_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    held: list[str | None] = [_swarm_jwt("a"), _swarm_jwt("a", "b.c")]
    with pytest.raises(auth.HiveError) as refused:
        _checked(monkeypatch, held, _swarm_jwt("a", "b.d"))
    assert str(refused.value) == (
        "refusing to push an update of the NATS account SWARM that would take away b.c in exports; "
        "the hub signer record or the users file it was signed from lists fewer accounts"
    )

    def taken(*services: str) -> str:
        member = nats_layout.Account("MEMBERS", "JS.swarm.API", services, ())
        return nats_grant.account_jwts(OPERATOR, SWARM, {}, [member])[member.pair(SWARM).public]

    _checked(monkeypatch, [taken("a")], taken("a", "$KV.b"))
    with pytest.raises(auth.HiveError, match=r"MEMBERS that would take away \$KV.b in imports, JS.swarm.API.\$KV.b in"):
        _checked(monkeypatch, [taken("a", "$KV.b")], taken("a"))


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_layout_of_the_test_is_valid_json_for_the_hive_endpoint() -> None:
    assert nats_layout.parse(json.loads(json.dumps(LAYOUT)))
