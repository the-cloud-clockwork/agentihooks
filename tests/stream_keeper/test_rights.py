import ast
import asyncio
from pathlib import Path

import nats
import pytest
from nats.js import JetStreamContext

from scripts.stream_keeper import mend, rights, service
from tests.events.nats_server import running

KEEPER = Path(service.__file__).resolve().parent
LIBRARY = {
    "stream_info": ["$JS.API.STREAM.INFO.{}"],
    "get_msg": ["$JS.API.STREAM.MSG.GET.{}"],
    "subscribe": ["$JS.API.CONSUMER.CREATE.{}", "$JS.FC.{}.*.*"],
    "consumer_info": ["$JS.API.CONSUMER.INFO.{}.*"],
}


def asked() -> dict[str, str]:
    found = dict[str, str]()
    for path in sorted(KEEPER.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "ask":
                subject, place = node.args[1], f"{path.name}:{node.lineno}"
                first = subject.values[0] if isinstance(subject, ast.JoinedStr) else subject
                text = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else ""
                found[place] = text.removeprefix("STREAM.").removesuffix(".") if text.startswith("STREAM.") else ""
    return found


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_an_acting_keeper_publishes_six_asks_and_its_reader_s_three_for_each_stream_and_on_its_subjects() -> None:
    kept = {"KV_swarm-records": ["$KV.swarm-records.>"], "EVENTS": ["events.>", "stops.>"]}

    assert rights.publishes(kept) == [
        "$JS.API.STREAM.INFO.EVENTS",
        "$JS.API.STREAM.MSG.GET.EVENTS",
        "$JS.API.STREAM.PEER.REMOVE.EVENTS",
        "$JS.API.STREAM.UPDATE.EVENTS",
        "$JS.API.STREAM.LEADER.STEPDOWN.EVENTS",
        "$JS.API.STREAM.PURGE.EVENTS",
        "$JS.API.CONSUMER.CREATE.EVENTS",
        "$JS.API.CONSUMER.INFO.EVENTS.*",
        "$JS.FC.EVENTS.*.*",
        "$JS.API.STREAM.INFO.KV_swarm-records",
        "$JS.API.STREAM.MSG.GET.KV_swarm-records",
        "$JS.API.STREAM.PEER.REMOVE.KV_swarm-records",
        "$JS.API.STREAM.UPDATE.KV_swarm-records",
        "$JS.API.STREAM.LEADER.STEPDOWN.KV_swarm-records",
        "$JS.API.STREAM.PURGE.KV_swarm-records",
        "$JS.API.CONSUMER.CREATE.KV_swarm-records",
        "$JS.API.CONSUMER.INFO.KV_swarm-records.*",
        "$JS.FC.KV_swarm-records.*.*",
        "$KV.swarm-records.>",
        "events.>",
        "stops.>",
        "$SYS.REQ.USER.INFO",
    ]
    assert rights.OWN == "$SYS.REQ.USER.INFO"


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_every_ask_of_the_keeper_s_own_code_is_one_its_rights_name_and_none_is_named_that_it_never_asks() -> None:
    found = asked()

    assert not sorted(place for place, ask in found.items() if ask not in rights.ASKS)
    assert set(found.values()) == set(rights.ASKS)
    api = {path.name: path.read_text().count("$JS.API") for path in sorted(KEEPER.glob("*.py"))}
    assert {name: count for name, count in api.items() if count and name != "rights.py"} == {"mend.py": 1}


def called() -> set[str]:
    library = {name for name in dir(JetStreamContext) if not name.startswith("_")}
    return {
        node.func.attr
        for path in sorted(KEEPER.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in library
    }


@pytest.mark.feature("keeper-acts-with-the-rights-it-names")
def test_every_call_of_the_keeper_into_the_jetstream_library_publishes_only_what_its_rights_name() -> None:
    named = rights.publishes({"EVENTS": []})

    assert called() == set(LIBRARY)
    assert not [form for forms in LIBRARY.values() for form in forms if form.format("EVENTS") not in named]


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
@pytest.mark.parametrize(
    ("right", "subject", "covered"),
    [
        ("$JS.API.STREAM.PURGE.KV_kept", "$JS.API.STREAM.PURGE.KV_kept", True),
        ("$JS.API.STREAM.PURGE.KV_kept", "$JS.API.STREAM.PURGE.KV_other", False),
        ("$JS.API.STREAM.PURGE.*", "$JS.API.STREAM.PURGE.KV_kept", True),
        ("$JS.API.STREAM.PURGE.*", "$JS.API.STREAM.PURGE", False),
        ("$JS.API.CONSUMER.INFO.KV_kept.*", "$JS.API.CONSUMER.INFO.KV_kept.*", True),
        ("$JS.API.CONSUMER.INFO.KV_kept.one", "$JS.API.CONSUMER.INFO.KV_kept.*", False),
        ("$KV.kept.>", "$KV.kept.>", True),
        ("$KV.kept.>", "$KV.kept", False),
        ("$KV.kept.*", "$KV.kept.>", False),
        ("$KV.>", "$KV.kept.>", True),
        (">", "$JS.FC.KV_kept.*.*", True),
        ("$JS.FC.KV_kept.*", "$JS.FC.KV_kept.*.*", False),
    ],
)
def test_a_right_covers_a_subject_by_the_same_words_a_star_for_one_word_or_a_tail(
    right: str, subject: str, covered: bool
) -> None:
    assert rights.covers(right, subject) is covered


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_what_a_login_lacks_for_a_repair_is_named_by_stream_and_subject() -> None:
    kept = {"KV_kept": ["$KV.kept.>"], "KV_other": ["$KV.other.>"]}
    whole = rights.publishes(kept)
    purge, store = "$JS.API.STREAM.PURGE.KV_other", "$KV.kept.>"

    assert rights.lacking(whole, kept) == {}
    assert rights.lacking([">"], kept) == {}
    assert rights.lacking([one for one in whole if one not in (purge, store)], kept) == {
        "KV_kept": [store],
        "KV_other": [purge],
    }
    assert rights.lacking([one for one in whole if one != rights.OWN], kept) == {}
    assert len(rights.lacking([], kept)["KV_kept"]) == 10


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
@pytest.mark.parametrize(
    ("right", "subject", "met"),
    [
        ("$JS.API.STREAM.PURGE.>", "$JS.API.STREAM.PURGE.KV_kept", True),
        ("$JS.API.STREAM.PURGE.KV_other", "$JS.API.STREAM.PURGE.KV_kept", False),
        ("$KV.kept._gate", "$KV.kept.>", True),
        ("$KV.kept", "$KV.kept.>", False),
        ("$KV.kept.>", "$KV.kept", False),
        ("$JS.API.CONSUMER.INFO.*.one", "$JS.API.CONSUMER.INFO.KV_kept.*", True),
        ("$JS.FC.KV_kept.*", "$JS.FC.KV_kept.*.*", False),
        ("$JS.FC.KV_kept.*.*.*", "$JS.FC.KV_kept.*.*", False),
        (">", "$KV.kept.>", True),
        ("$KV.>", "$JS.FC.KV_kept.*.*", False),
    ],
)
def test_a_denied_right_meets_a_subject_when_one_subject_is_named_by_both(right: str, subject: str, met: bool) -> None:
    assert rights.meets(right, subject) is met


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_login_lacks_a_subject_of_a_repair_that_a_denied_right_meets_though_it_is_allowed() -> None:
    kept = {"KV_kept": ["$KV.kept.>"], "KV_other": ["$KV.other.>"]}
    whole = rights.publishes(kept)

    assert rights.lacking(whole, kept, ["$JS.API.STREAM.PURGE.>"]) == {
        "KV_kept": ["$JS.API.STREAM.PURGE.KV_kept"],
        "KV_other": ["$JS.API.STREAM.PURGE.KV_other"],
    }
    assert rights.lacking([">"], kept, ["$KV.kept._gate"]) == {"KV_kept": ["$KV.kept.>"]}
    assert rights.lacking(whole, kept, ["$JS.API.STREAM.DELETE.>", rights.OWN]) == {}


def told(tmp_path: Path, allowed: list[str] | None, denied: list[str] | None = None) -> tuple[list[str], list[str]]:
    publish = ({"allow": allowed} if allowed is not None else {}) | ({"deny": denied} if denied else {})
    may = {"publish": publish, "subscribe": {"allow": ["_INBOX.>"]}} if publish else None
    user = {"user": "keeper", "password": "kept"} | ({"permissions": may} if may else {})

    async def asked(url: str) -> tuple[list[str], list[str]]:
        client = await nats.connect(url, user="keeper", password="kept", allow_reconnect=False)
        try:
            return await mend.own(client)
        finally:
            await client.close()

    with running(tmp_path / "store", authorization={"users": [user]}) as url:
        return asyncio.run(asked(url))


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_server_of_the_live_version_tells_a_login_its_own_rights_and_the_keeper_names_what_it_lacks(
    tmp_path: Path,
) -> None:
    kept = {"KV_kept": ["$KV.kept.>"]}
    purge = "$JS.API.STREAM.PURGE.KV_kept"
    short = [one for one in rights.publishes(kept) if one != purge]

    allowed, denied = told(tmp_path / "short", short)

    assert (sorted(allowed), denied) == (sorted(short), [])
    assert rights.lacking(allowed, kept, denied) == {"KV_kept": [purge]}
    assert told(tmp_path / "whole", None) == ([">"], [])


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_server_of_the_live_version_tells_a_login_the_subjects_it_is_denied_and_the_keeper_counts_them_lacking(
    tmp_path: Path,
) -> None:
    kept = {"KV_kept": ["$KV.kept.>"]}
    whole = rights.publishes(kept)

    allowed, denied = told(tmp_path / "denied", whole, ["$JS.API.STREAM.PURGE.>"])

    assert (sorted(allowed), denied) == (sorted(whole), ["$JS.API.STREAM.PURGE.>"])
    assert rights.lacking(allowed, kept, denied) == {"KV_kept": ["$JS.API.STREAM.PURGE.KV_kept"]}
    assert told(tmp_path / "only", None, ["$KV.kept._gate"]) == ([">"], ["$KV.kept._gate"])


@pytest.mark.feature("keeper-reads-its-own-rights-before-a-repair")
def test_a_login_that_may_not_ask_for_its_own_rights_is_refused_after_a_short_wait(tmp_path: Path) -> None:
    kept = {"KV_kept": ["$KV.kept.>"]}

    with pytest.raises(mend.Refused) as refused:
        told(tmp_path / "mute", [one for one in rights.publishes(kept) if one != rights.OWN])

    assert str(refused.value).startswith(rights.OWN)
    assert mend.OWN_S <= 2
