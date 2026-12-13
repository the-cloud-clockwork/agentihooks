import json

import pytest

from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters
from scripts.swarm_v2.masters_channel import MastersChannel, Post

pytestmark = pytest.mark.unit

SLUG = "sw"
LEAD, SECOND, ENG = f"master@{SLUG}", f"master-2@{SLUG}", f"eng-1@{SLUG}"
CI, PLANNER = f"ci-1@{SLUG}", f"plan-1@{SLUG}"
OTHER = "master@ot"
HELD = {"sw-eng-1": ENG, "sw-ci-1": CI, "sw-plan-1": PLANNER, "ot-master-1": OTHER, "stranger": "no seat"}


@pytest.fixture
def channel():
    import fakeredis

    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    masters.MasterSeats(redis).set_count(SLUG, 2)
    seats = SeatRegistry(redis)
    seats.occupy(LEAD, "sw-master-1", 1)
    seats.occupy(SECOND, "sw-master-2", 1)
    seats.occupy(ENG, "sw-eng-1", 1)
    seats.occupy(CI, "sw-ci-1", 1)
    seats.occupy(PLANNER, "sw-plan-1", 1)
    masters.MasterSeats(redis).set_count("ot", 1)
    seats.occupy(OTHER, "ot-master-1", 1)
    return MastersChannel(redis)


def _inbox(channel):
    return InboxStore(channel.redis)


def _notice(post):
    return (
        f"masters channel post {post.number} from {post.seat}: "
        f"read it with agentihooks swarm {SLUG} masters-channel read"
    )


def test_two_masters_exchange_an_inbox_item_that_keeps_the_text_in_the_channel(channel):
    masters.MasterSeats(channel.redis).set_count(SLUG, 3)
    inbox = _inbox(channel)

    asked = channel.post(SLUG, "sw-master-1", "who holds the deploy phase", 10)

    [item] = inbox.inbox(SECOND)
    assert (item.sender, item.address, item.text, item.fyi) == ("sw-master-1", SECOND, _notice(asked), True)
    assert inbox.inbox(LEAD) == []
    assert inbox.inbox(f"master-3@{SLUG}") == []
    answered = channel.post(SLUG, "sw-master-2", "I hold it", 11)
    assert [(i.sender, i.text) for i in inbox.inbox(LEAD)] == [("sw-master-2", _notice(answered))]
    assert len(inbox.inbox(SECOND)) == 1
    assert [p.text for p in channel.unread(SLUG, "sw-master-2")] == ["who holds the deploy phase", "I hold it"]
    assert [p.text for p in channel.unread(SLUG, "sw-master-1")] == ["who holds the deploy phase", "I hold it"]


def _slave_of_second(channel: MastersChannel, state: str) -> str:
    slave = f"slave-2@{SLUG}"
    store = RedisStore(channel.redis)
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    store.put_agent(SLUG, AgentRecord("sw-slave-2", "slave", "slave", seat=slave, state=state))
    store.seats.occupy(slave, "sw-slave-2", at=1)
    return slave


@pytest.mark.feature("masters-channel-notice-skips-slave")
def test_a_post_reaches_the_master_and_never_its_live_slave(channel: MastersChannel) -> None:
    slave = _slave_of_second(channel, "working")
    inbox = _inbox(channel)

    posted = channel.post(SLUG, "sw-master-1", "who holds the deploy phase", 10)

    assert inbox.inbox(slave) == []
    [item] = inbox.inbox(SECOND)
    assert (item.sender, item.address, item.text, item.fyi) == ("sw-master-1", SECOND, _notice(posted), True)


@pytest.mark.feature("masters-channel-notice-skips-slave")
def test_a_post_with_a_finished_slave_still_reaches_the_master(channel: MastersChannel) -> None:
    slave = _slave_of_second(channel, "finished")
    inbox = _inbox(channel)

    posted = channel.post(SLUG, "sw-master-1", "who holds the deploy phase", 10)

    assert inbox.inbox(slave) == []
    [item] = inbox.inbox(SECOND)
    assert (item.sender, item.address, item.text, item.fyi) == ("sw-master-1", SECOND, _notice(posted), True)


@pytest.mark.feature("masters-channel")
def test_two_masters_post_and_read_each_others_posts(channel):
    channel.post(SLUG, "sw-master-1", "I take the deploy phase", 10)
    channel.post(SLUG, "sw-master-2", "agreed", 11)
    channel.post(SLUG, "sw-master-1", "starting", 12)

    expected = [
        Post(1, LEAD, "sw-master-1", "I take the deploy phase", 10),
        Post(2, SECOND, "sw-master-2", "agreed", 11),
        Post(3, LEAD, "sw-master-1", "starting", 12),
    ]
    assert channel.read(SLUG, "sw-master-1") == expected
    assert channel.read(SLUG, "sw-master-2") == expected


@pytest.mark.parametrize("name", list(HELD))
@pytest.mark.feature("masters-channel")
def test_an_engineer_ci_planner_or_unseated_session_can_neither_post_nor_read(channel, name):
    channel.post(SLUG, "sw-master-1", "private", 10)
    refusal = f"only master seats of {SLUG} read and write its masters channel; {name} holds {HELD[name]}"

    for act in (lambda: channel.post(SLUG, name, "let me in", 11), lambda: channel.read(SLUG, name)):
        with pytest.raises(masters.MasterError) as refused:
            act()
        assert str(refused.value) == refusal
    with pytest.raises(masters.MasterError):
        channel.unread(SLUG, name)
    assert [p.text for p in channel.read(SLUG, "sw-master-1")] == ["private"]
    inbox = _inbox(channel)
    assert inbox.inbox(LEAD) == []
    assert [i.sender for i in inbox.inbox(SECOND)] == ["sw-master-1"]
    assert all(inbox.inbox(seat) == [] for seat in (ENG, CI, PLANNER, OTHER, name))


def test_a_seat_beyond_the_master_count_is_refused(channel):
    masters.MasterSeats(channel.redis).set_count(SLUG, 1)

    with pytest.raises(masters.MasterError):
        channel.post(SLUG, "sw-master-2", "still here", 10)
    assert channel.post(SLUG, "sw-master-1", "alone now", 11).number == 1


def test_a_master_of_another_swarm_is_refused(channel):
    masters.MasterSeats(channel.redis).set_count("other", 2)
    SeatRegistry(channel.redis).occupy("master@other", "other-master-1", 1)

    with pytest.raises(masters.MasterError):
        channel.post(SLUG, "other-master-1", "hello", 10)
    with pytest.raises(masters.MasterError):
        channel.post("other", "sw-master-1", "hello", 10)


@pytest.mark.feature("masters-channel")
def test_posts_are_durable_with_no_expiry(channel):
    channel.post(SLUG, "sw-master-1", "kept", 10)

    assert channel.redis.ttl(channel.key(SLUG)) == -1
    assert json.loads(channel.redis.lrange(channel.key(SLUG), 0, -1)[0])["text"] == "kept"
    assert MastersChannel(channel.redis).read(SLUG, "sw-master-2")[0].text == "kept"


def test_unread_moves_each_seats_cursor_and_a_successor_continues(channel):
    channel.post(SLUG, "sw-master-1", "one", 10)
    assert [p.text for p in channel.unread(SLUG, "sw-master-2")] == ["one"]
    assert channel.unread(SLUG, "sw-master-2") == []
    channel.post(SLUG, "sw-master-1", "two", 11)

    SeatRegistry(channel.redis).occupy(SECOND, "sw-master-3", 2)

    assert [(p.number, p.text) for p in channel.unread(SLUG, "sw-master-3")] == [(2, "two")]
    assert [p.text for p in channel.unread(SLUG, "sw-master-1")] == ["one", "two"]
    with pytest.raises(masters.MasterError):
        channel.read(SLUG, "sw-master-2")


def test_an_empty_post_is_refused(channel):
    with pytest.raises(masters.MasterError) as refused:
        channel.post(SLUG, "sw-master-1", "  ", 10)
    assert str(refused.value) == "a masters channel post needs text"
    assert channel.read(SLUG, "sw-master-1") == []


@pytest.mark.feature("masters-channel")
def test_channel_publish_refuses_a_masters_channel(monkeypatch):
    from hooks.mcp import channels

    tools = {}

    class Mcp:
        def tool(self):
            def keep(fn):
                tools[fn.__name__] = fn
                return fn

            return keep

    saved = _broadcast_file(monkeypatch)
    channels.register(Mcp())

    answer = json.loads(tools["channel_publish"]("masters.sw", "secret"))

    assert answer == {"success": False, "error": REFUSAL}
    assert saved == []
    assert json.loads(tools["channel_publish"]("brain", "hello"))["success"] is True
    assert [m["channel"] for m in saved[-1]] == ["brain"]


def _broadcast_file(monkeypatch):
    from hooks.context import broadcast

    saved = []
    monkeypatch.setattr(broadcast, "_read_broadcasts", lambda: [])
    monkeypatch.setattr(broadcast, "_save_broadcasts", saved.append)
    return saved


REFUSAL = "masters.sw is a masters channel: master seats post with agentihooks swarm sw masters-channel say"


def test_every_broadcast_publish_refuses_a_masters_channel(monkeypatch, capsys):
    import argparse

    from hooks.context.broadcast import create_broadcast
    from scripts import install

    saved = _broadcast_file(monkeypatch)

    with pytest.raises(ValueError) as refused:
        create_broadcast("secret", channel="masters.sw")
    assert str(refused.value) == REFUSAL
    args = argparse.Namespace(
        action="publish", channel_name="masters.sw", chan_message=["secret"], ttl=None, severity="info"
    )
    with pytest.raises(ValueError) as refused:
        install._cmd_channel(args)
    assert str(refused.value) == REFUSAL
    assert capsys.readouterr().out == ""
    assert saved == []
    assert create_broadcast("hello", channel="ops-masters.sw")
    assert [m["channel"] for m in saved[-1]] == ["ops-masters.sw"]


@pytest.mark.feature("masters-channel")
def test_swarm_masters_channel_command_lets_masters_talk_and_refuses_the_engineer(monkeypatch, capsys):
    import fakeredis

    from scripts.gates import Who
    from scripts.swarm import cli
    from scripts.swarm.store import RedisStore, SwarmConfig

    store = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", 1, 1))
    masters.MasterSeats(store.redis).set_count(SLUG, 2)
    for seat, name in ((LEAD, "sw-master-1"), (SECOND, "sw-master-2"), (ENG, "sw-eng-1")):
        store.seats.occupy(seat, name, 1)
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(cli.time, "time", lambda: 42.5)

    def act(name, *argv):
        monkeypatch.setattr(Who, "from_env", classmethod(lambda cls, environ=None: cls(name=name)))
        code = cli.main([SLUG, "masters-channel", *argv])
        return code, capsys.readouterr()

    code, said = act("sw-master-1", "say", "split the phases")
    assert code == 0
    assert json.loads(said.out) == {
        "number": 1,
        "seat": LEAD,
        "by": "sw-master-1",
        "text": "split the phases",
        "at": 42.5,
    }
    with pytest.raises(SystemExit) as bare:
        act("sw-master-1")
    assert bare.value.code == 2
    assert "the following arguments are required: action" in capsys.readouterr().err
    code, read = act("sw-master-2", "read")
    assert (code, [p["text"] for p in json.loads(read.out)]) == (0, ["split the phases"])
    assert json.loads(act("sw-master-2", "read")[1].out) == []
    assert [p["by"] for p in json.loads(act("sw-master-2", "read", "--all")[1].out)] == ["sw-master-1"]

    for argv in (("say", "me too"), ("read", "--all")):
        code, refused = act("sw-eng-1", *argv)
        assert code != 0
        assert refused.out == ""
        assert refused.err.splitlines()[-1] == (
            f"swarm: only master seats of {SLUG} read and write its masters channel; sw-eng-1 holds {ENG}"
        )
