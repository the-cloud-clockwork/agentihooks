"""Every hive is named hive- and four random characters, given once, kept for life and shared by no other hive."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import auth, cli, invite, machine, names, registry

pytestmark = pytest.mark.unit

PUBLIC = "redis://hive.example:6380/2"
SHAPE = re.compile(r"hive-[a-z2-9]{4}")


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def herdr(*labels: str) -> Any:
    saved = [{"id": label, "label": label, "target": f"ssh://worker@{label}"} for label in labels]

    def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, json.dumps(saved), "")

    return run


def shown(redis: Any, hive_id: str) -> dict[str, Any]:
    record = registry.show(redis, hive_id)
    assert record is not None
    return record


@pytest.mark.feature("hive-code-names")
def test_a_fresh_name_is_random_and_always_follows_the_rule() -> None:
    made = [names.fresh(()) for _ in range(500)]
    assert len(set(made)) > 450
    for name in made:
        code = name.removeprefix("hive-")
        assert SHAPE.fullmatch(name) and names.valid(name)
        assert re.search(r"[a-z]", code) and re.search(r"[2-9]", code)
        assert not set(code) & set("01oli")


@pytest.mark.feature("hive-code-names")
def test_a_held_name_is_never_handed_out(monkeypatch: pytest.MonkeyPatch) -> None:
    drawn = iter("jr63" + "abcd" + "2345" + "kt42")
    monkeypatch.setattr(names.secrets, "choice", lambda letters: next(drawn))
    assert names.fresh({"hive-jr63"}) == "hive-kt42"


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize(
    "name",
    [
        "swarm-hive-001",
        "hive-001",
        "hive-2345",
        "hive-abcd",
        "hive-jr6",
        "hive-jr634",
        "hive-JR63",
        "hive-jr60",
        "hive-jl63",
        "hive-ji63",
        "hive-jo63",
        "hive-jr61",
        "hive-jr63\n",
        " hive-jr63",
        "jr63",
        "swarm-master",
        "",
    ],
)
def test_a_name_outside_the_rule_is_refused_with_the_reason(name: str) -> None:
    assert not names.valid(name)
    with pytest.raises(auth.HiveError) as refused:
        names.check(name)
    assert str(refused.value) == (
        f"{name!r} is not a hive name: a hive is named hive- and four random characters, lower case letters and digits "
        "with at least one of each and never 0, o, 1, l or i, such as hive-jr63"
    )


@pytest.mark.feature("hive-code-names")
def test_a_name_inside_the_rule_is_accepted() -> None:
    assert names.check("hive-jr63") == "hive-jr63"


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize(
    ("name", "counted"),
    [
        ("swarm-hive-003", True),
        ("swarm-hive-1792604647", True),
        ("swarm-master", True),
        ("swarm-master-2", True),
        ("swarm-hive-003-2", True),
        ("swarm-hive-001-b", True),
        ("hive-jr63", False),
        ("devbox", False),
        ("swarm-hive-tools", False),
        ("my-swarm-hive-003", False),
    ],
)
def test_the_old_names_are_told_apart(name: str, counted: bool) -> None:
    assert bool(names.COUNTED.fullmatch(name)) is counted


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize("given", ["swarm-hive-009", "Laptop"])
def test_every_way_to_give_a_name_refuses_one_outside_the_rule(redis: Any, given: str) -> None:
    registry.update(redis, "root", ["max-agents=1"])
    redis.hset(registry.key("root"), "ui", "yes")
    delivery = machine.Delivery("https://hive.example", PUBLIC)
    unread: Any = None
    for give in (
        lambda: registry.update(redis, "box", [f"name={given}"]),
        lambda: invite.invite(redis, unread, invite.Request(given, "k8s/x"), PUBLIC),
        lambda: machine.add(redis, "box", "ssh://worker@x", given, delivery, herdr()),
    ):
        registry.update(redis, "box", ["ui=yes"])
        with pytest.raises(auth.HiveError, match="is not a hive name: a hive is named hive- and four random"):
            give()
    assert auth.members(redis) == {}


@pytest.mark.feature("hive-code-names")
def test_a_given_name_is_kept_for_life(redis: Any) -> None:
    registry.update(redis, "box", ["name=hive-jr63"])
    assert registry.update(redis, "box", ["name=hive-jr63", "max-agents=2"])["name"] == "hive-jr63"
    with pytest.raises(auth.HiveError, match="hive box keeps its name hive-jr63 for life"):
        registry.update(redis, "box", ["name=hive-kt42"])
    registry.beat(redis, "box", {"heartbeat_at": registry.wall_ms()})
    registry.update(redis, "box", ["ui=yes", "draining=yes"])
    registry.update(redis, "box", ["ui=no"])
    assert registry.update(redis, "box", ["name=hive-kt42"], keep=True)["name"] == "hive-jr63"
    assert shown(redis, "box")["name"] == "hive-jr63"


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize("beating", [True, False])
def test_a_name_another_hive_holds_is_refused_live_or_not(redis: Any, beating: bool) -> None:
    registry.update(redis, "old", ["name=hive-jr63"])
    if beating:
        registry.beat(redis, "old", {"heartbeat_at": registry.wall_ms()})
    with pytest.raises(auth.HiveError, match="hive-jr63 is already the name of hive old"):
        registry.update(redis, "new", ["name=hive-jr63"])


@pytest.mark.feature("hive-code-names")
def test_a_created_hive_never_registers_a_name_another_member_or_a_removed_hive_holds(redis: Any) -> None:
    other = auth.mint(redis, "hive-jr63", PUBLIC)["id"]
    machine.removal(redis, "hive-kt42", "hive removed")
    for name, holder in (("hive-jr63", f"hive {other}"), ("hive-kt42", "a removed hive")):
        with pytest.raises(auth.HiveError, match=f"{name} is already the name of {holder}"):
            registry.register(redis, "new", name, [])


@pytest.mark.feature("hive-code-names")
def test_an_unnamed_hive_that_beats_is_named_once_and_a_member_takes_its_members_code(redis: Any) -> None:
    member = auth.mint(redis, "hive-jr63", PUBLIC)["id"]
    old = auth.mint(redis, "swarm-hive-003", PUBLIC)["id"]
    for hive_id in ("root", member, old):
        registry.beat(redis, hive_id, {"heartbeat_at": 5})
        registry.name_once(redis, hive_id)
    first = shown(redis, "root")["name"]
    registry.name_once(redis, "root")
    assert names.valid(first) and shown(redis, "root")["name"] == first
    assert shown(redis, member)["name"] == "hive-jr63"
    assert shown(redis, old)["name"] == old
    assert registry.update(redis, old, ["ui=yes"])["name"] == old


@pytest.mark.feature("hive-code-names")
def test_a_new_headed_hive_gets_its_own_code_and_headed_is_read_from_its_record(redis: Any) -> None:
    first = registry.update(redis, "root", ["ui=yes"])
    second = registry.update(redis, "vm", ["ui=yes"])
    assert names.valid(first["name"]) and names.valid(second["name"])
    assert first["name"] != second["name"]
    assert [hive["id"] for hive in registry.hives(redis) if hive["ui"] == "yes"] == ["root", "vm"]
    assert registry.update(redis, "root", ["max-agents=3"])["name"] == first["name"]
    assert registry.update(redis, "root", ["ui=no"])["name"] == first["name"]


@pytest.mark.feature("hive-code-names")
def test_an_old_name_reads_and_stays_until_the_one_command_changes_it(redis: Any) -> None:
    for hive_id in ("root", "vm"):
        registry.beat(redis, hive_id, {"name": "swarm-master", "heartbeat_at": registry.wall_ms()})
        registry.update(redis, hive_id, ["ui=yes"])
        registry.beat(redis, hive_id, {"heartbeat_at": registry.wall_ms()})
        registry.name_once(redis, hive_id)
        assert shown(redis, hive_id)["name"] == "swarm-master"
    registry.beat(redis, "pod", {"name": "swarm-hive-003"})
    with pytest.raises(auth.HiveError, match="keeps its name swarm-hive-003 for life.*agentihooks hive code-names"):
        registry.update(redis, "pod", ["name=hive-jr63"])


@pytest.mark.feature("hive-code-names")
def test_a_member_takes_the_name_its_credential_file_carries(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setenv(auth.NAME_ENV, "hive-jr63")
    assert registry.beat(redis, "member", {"heartbeat_at": 5})["name"] == "hive-jr63"
    assert registry.beat(redis, "other", {"heartbeat_at": 5})["name"] == "other"
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "worker")
    monkeypatch.setenv(auth.NAME_ENV, "hive-kt42")
    started = registry.update(redis, "worker", ["ui=no", "made-as=swarm-hive-003"], keep=True)
    assert (started["name"], started["made_as"]) == ("hive-kt42", "swarm-hive-003")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "old")
    monkeypatch.setenv(auth.NAME_ENV, "swarm-hive-005")
    assert registry.beat(redis, "old", {"heartbeat_at": 5})["name"] == "old"


@pytest.mark.feature("hive-code-names")
def test_the_credential_file_and_every_refresh_carry_the_name(redis: Any) -> None:
    grant = auth.mint(redis, "hive-jr63", PUBLIC)
    assert f"\n{auth.NAME_ENV}=hive-jr63\n" in auth.env_text("https://hive.example", grant)
    assert auth.refresh(redis, grant["ledger_credential"], PUBLIC)["name"] == "hive-jr63"


@pytest.mark.feature("hive-code-names")
def test_a_removed_hive_leaves_its_name_taken(redis: Any) -> None:
    machine.removal(redis, "hive-jr63", "hive removed")
    assert "hive-jr63" in machine.held_names(redis, herdr())


@pytest.mark.feature("hive-code-names")
def test_invite_without_a_label_makes_the_code_itself(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    requests: list[invite.Request] = []
    monkeypatch.setenv("OPENBAO_URL", "https://bao.test")
    monkeypatch.setenv("OPENBAO_TOKEN", "token")
    monkeypatch.delenv("AGENTIHOOKS_NATS_SIGNER", raising=False)
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(invite, "invite", lambda client, bao, request, url: requests.append(request) or "invited")
    monkeypatch.setattr(machine.subprocess, "run", herdr())
    assert cli.main(["invite"]) == 0
    assert capsys.readouterr().out == "invited\n"
    [request] = requests
    assert names.valid(request.label)
    assert request.path == f"k8s/agentihooks-hive-{request.label}"


NAME_ORDER = (
    "# Important operator order. Do not change. Every hive carries a random four\n"
    "# character code like jr63, on the page, in herdr and everywhere else, every\n"
    "# time. Never a number or a count."
)
COUNT_ORDER = (
    "# Important operator order. Do not change. A hive always shows the total of\n"
    "# its agents. An agent counts as running from the moment it is triggered and\n"
    "# its new Claude or Codex session starts, even while it still reads its\n"
    "# instructions. Never any mathematics on this page."
)
COUNT_ORDER_JS = COUNT_ORDER.replace("# ", "// ")


@pytest.mark.feature("hive-code-names")
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("scripts/hive/names.py", NAME_ORDER),
        ("scripts/hive/registry.py", NAME_ORDER),
        ("scripts/swarm_ledger/api/monitor.py", NAME_ORDER),
        ("scripts/swarm_ledger/api/monitor.py", COUNT_ORDER),
        ("scripts/swarm_ledger/static/home/monitor.js", COUNT_ORDER_JS),
    ],
)
def test_the_operator_order_comment_is_kept_verbatim(path: str, text: str) -> None:
    root = Path(__file__).resolve().parents[2]
    assert text in (root / path).read_text()
