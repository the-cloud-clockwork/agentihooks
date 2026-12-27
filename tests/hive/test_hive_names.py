"""The name a person reads for a hive: the registered one, else its member label, else unnamed hive, never its id."""

from typing import Any

import pytest

from scripts.events import state
from scripts.events.bus import StateRefused
from scripts.hive import auth, hive_names, hive_state, registry
from scripts.storage.errors import NotPermitted

pytestmark = pytest.mark.unit

CODED = "06db8fa06259f56a"
PLAIN = "0e6c139894bc3d24"


@pytest.fixture
def client() -> Any:
    from tests.store_double import StoreDouble

    held: Any = StoreDouble()
    registry.update(held, CODED, ["name=hive-jr63"])
    registry.update(held, PLAIN, ["ephemeral=no"])
    return held


@pytest.mark.feature("hive-names-on-page")
def test_every_registered_hive_reads_by_its_name_and_one_named_by_its_id_as_unnamed(client: Any) -> None:
    assert registry.show(client, PLAIN) is not None
    assert hive_names.by_id(client) == {CODED: "hive-jr63", PLAIN: "unnamed hive"}


@pytest.mark.feature("hive-names-on-page")
def test_a_hive_with_no_name_of_its_own_reads_by_its_member_label_unless_that_is_the_id_too(client: Any) -> None:
    client.hset(f"{auth.PREFIX}:member:{PLAIN}", mapping={"name": "anton pod"})
    assert hive_names.by_id(client)[PLAIN] == "anton pod"
    client.hset(f"{auth.PREFIX}:member:{PLAIN}", mapping={"name": PLAIN})
    assert hive_names.by_id(client)[PLAIN] == "unnamed hive"


@pytest.mark.feature("hive-names-on-page")
@pytest.mark.parametrize("refusal", [NotPermitted, StateRefused])
def test_a_login_that_may_not_read_member_labels_still_reads_every_other_name(
    client: Any, monkeypatch: pytest.MonkeyPatch, refusal: type[Exception]
) -> None:
    def refused(client: Any, member_id: str) -> None:
        raise refusal(member_id)

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "hive-credentials")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.setattr(auth, "member", refused)
    assert hive_names.by_id(client) == {CODED: "hive-jr63", PLAIN: "unnamed hive"}


@pytest.mark.feature("hive-names-on-page")
@pytest.mark.parametrize("refusal", [NotPermitted, StateRefused])
def test_a_login_that_may_not_read_the_hives_gets_no_name_and_no_error(
    client: Any, monkeypatch: pytest.MonkeyPatch, refusal: type[Exception]
) -> None:
    def refused(*asked: Any) -> None:
        raise refusal("hives")

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "hive-credentials")
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    with monkeypatch.context() as patched:
        patched.setattr(registry, "show", refused)
        assert hive_names.by_id(client) == {CODED: "unnamed hive", PLAIN: "unnamed hive"}
    monkeypatch.setattr(hive_state, "index", refused)
    assert hive_names.by_id(client) == {}


@pytest.mark.feature("hive-names-on-page")
def test_a_hive_whose_record_cannot_be_read_is_unnamed_and_hides_no_other(client: Any) -> None:
    client.hset(registry.key("torn"), mapping={"excluded": "not json"})
    hive_state.indexed(client, "torn", True)
    assert hive_names.by_id(client) == {CODED: "hive-jr63", PLAIN: "unnamed hive", "torn": "unnamed hive"}


@pytest.mark.feature("hive-names-on-page")
@pytest.mark.parametrize(
    ("text", "shown"),
    [
        (f"hive {CODED} is not live", "hive-jr63 is not live"),
        (f"the master already runs on hive {CODED}", "the master already runs on hive-jr63"),
        (f"no hive has room: {CODED} cpu; root ram", "no hive has room: hive-jr63 cpu; swarm-master ram"),
        (f"cpu on {CODED} (2 tasks), cpu on root (1 task)", "cpu on hive-jr63 (2 tasks), cpu on swarm-master (1 task)"),
        ("hive root is not in the master hive list: root", "swarm-master is not in the master hive list: swarm-master"),
        (f"room across root, {CODED}", "room across swarm-master, hive-jr63"),
        ("the root checkout is on root.local", "the root checkout is on root.local"),
        (f"{CODED}0 is another id", f"{CODED}0 is another id"),
        ("probe timed out", "probe timed out"),
    ],
)
def test_a_message_names_each_hive_and_keeps_every_other_word(text: str, shown: str) -> None:
    assert hive_names.worded(text, {CODED: "hive-jr63", "root": "swarm-master"}) == shown


@pytest.mark.feature("hive-names-on-page")
def test_a_message_with_no_hive_registered_is_unchanged() -> None:
    assert hive_names.worded("hive root is not live", {}) == "hive root is not live"
