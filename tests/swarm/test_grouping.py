from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import change_class, grouping
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.tick import _claimable, tick
from scripts.tick.step import Write
from scripts.tick.steps import tasks as task_steps
from tests.swarm.test_tick import FakeLedger, FakeRuntime


@pytest.fixture(autouse=True)
def delivery_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda *_args, **_kwargs: True)


def task(
    task_id: str, territory: tuple[str, ...] | list[str] = ("scripts/swarm/tick.py",), **fields: Any
) -> dict[str, Any]:
    return {
        "id": task_id,
        "title": f"title {task_id}",
        "description": f"spec {task_id}",
        "state": "open",
        "claimed_by": "",
        "lane": "eng",
        "kind": "code",
        "profile": "engineer",
        "difficulty": "S",
        "phase": "p1",
        "territory": list(territory),
        **fields,
    }


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    saved = RedisStore(StoreDouble())
    saved.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    return saved


@pytest.mark.feature("swarm-groups-only-released")
def test_a_grouped_member_leaves_the_claim_queue(store: RedisStore) -> None:
    rows = {t["id"]: t for t in [task("a", group_members=["b"]), task("b", merged_into="a")]}
    assert [t["id"] for t in _claimable("sw", store, rows, {"phases": [], "tasks": list(rows.values())}, "eng")] == [
        "a"
    ]


def test_the_claim_queue_judges_readiness_on_the_swarm_snapshot(monkeypatch, store):
    from scripts.swarm import readiness

    seen = []
    monkeypatch.setattr(readiness, "claimable", lambda t, lane, view: seen.append((t["id"], lane, view.slug)) or True)
    rows = {"a": task("a")}
    assert [t["id"] for t in _claimable("sw", store, rows, {"phases": [], "tasks": list(rows.values())}, "eng")] == [
        "a"
    ]
    assert seen == [("a", "eng", "sw")]


@pytest.mark.feature("swarm-groups-only-released")
def test_the_tick_groups_no_open_tasks_that_change_the_same_files(store: RedisStore) -> None:
    ledger = ReleaseLedger([task("a"), task("b")])
    actions = tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert [action for action in actions if "group" in action] == []
    assert all("merged_into" not in row and "group_members" not in row for row in ledger.state("sw")["tasks"])


def test_the_lead_prompt_lists_every_member_spec():
    from scripts.swarm import prompt

    lead = {
        "id": "a",
        "title": "Lead",
        "group": [
            {"id": "b", "title": "title b", "description": "spec b"},
            {"id": "c", "title": "title c", "description": ""},
        ],
    }
    lines = prompt.build("sw", "/repo", "eng", "engineer@a1b2c3-0003", lead).splitlines()
    start = lines.index(prompt.GROUP_LINE)
    assert lines[start + 1 : start + 3] == ["Task b: title b. spec b", "Task c: title c."]
    assert "one landing" in prompt.GROUP_LINE and "done closes them all" in prompt.GROUP_LINE


def test_a_prompt_without_a_group_says_nothing_about_members():
    from scripts.swarm import prompt

    text = prompt.build("sw", "/repo", "eng", "engineer@a1b2c3-0003", {"id": "a", "title": "Lead", "group": []})
    assert prompt.GROUP_LINE not in text


class ReleaseLedger(FakeLedger):
    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        super().__init__(tasks)
        self.ungrouped: list[str] = []
        self.view: dict[str, dict[str, Any]] = {}

    def ungroup_tasks(self, slug: str, lead: str, if_match: dict[str, list[str]] | None = None) -> None:
        assert slug == "sw"
        self.ungrouped.append(lead)
        if lead in self.view:
            for member in self.view[lead].pop("group_members"):
                if self.view.get(member, {}).get("merged_into") == lead:
                    del self.view[member]["merged_into"]


ENGINEER = "engineer@abcdef-0001"


def grouped(lead_fields: dict[str, Any]) -> dict[str, Any]:
    lead = task("a", group_members=["b", "c"], **lead_fields)
    return {"tasks": [lead, task("b", merged_into="a"), task("c", merged_into="a")], "phases": []}


def release(
    store: RedisStore, found: dict[str, Any], claim: str | None = None, handoff: str | None = None
) -> tuple[ReleaseLedger, list[str]]:
    if claim:
        store.claim("sw", "a", claim, 60_000)
    if handoff:
        store.put_handoff("sw", "a", handoff)
    ledger = ReleaseLedger(found["tasks"])
    return ledger, released(store, ledger, found)


def released(store: RedisStore, ledger: ReleaseLedger, found: dict[str, Any]) -> list[str]:
    """Apply the grouping release writes through the groups applier, the ledger releasing each group in ``found``."""
    ledger.view = {t["id"]: t for t in found["tasks"]}
    apply = task_steps.group_writer("sw", ledger, ledger.view.get)
    actions = []
    for item in task_steps.release_writes(SimpleNamespace(grouping=grouping), "sw", store, found):
        if isinstance(item, Write):
            apply(item)
        else:
            actions.append(item)
    return actions


@pytest.mark.feature("swarm-groups-only-released")
@pytest.mark.parametrize(
    "lead, claim, why",
    [
        ({"state": "blocked", "claimed_by": ENGINEER}, None, "is blocked and its agent let it go"),
        ({"state": "blocked", "claimed_by": ""}, None, "is blocked and its agent let it go"),
        ({"state": "blocked", "claimed_by": ENGINEER}, "engineer@abcdef-0009", "is blocked and its agent let it go"),
        ({"state": "open"}, None, "has no agent"),
        ({"state": "done", "pr_url": ""}, None, "closed without its pull request"),
        ({"state": "done"}, None, "closed without its pull request"),
        ({"out_of_scope": True}, None, "closed without its pull request"),
    ],
)
def test_a_lead_no_agent_delivers_releases_its_members(
    store: RedisStore, lead: dict[str, Any], claim: str | None, why: str
) -> None:
    found = grouped(lead)
    ledger, actions = release(store, found, claim)
    assert ledger.ungrouped == ["a"]
    assert actions == [f"released tasks b, c from task a: its lead {why}"]
    rows = {t["id"]: t for t in found["tasks"]}
    assert "group_members" not in rows["a"]
    assert "merged_into" not in rows["b"] and "merged_into" not in rows["c"]


@pytest.mark.feature("swarm-groups-only-released")
@pytest.mark.parametrize(
    "lead, claim, handoff",
    [
        ({"state": "blocked", "claimed_by": ENGINEER}, ENGINEER, None),
        ({"state": "open"}, None, "handoff for the next engineer"),
        ({"state": "claimed", "claimed_by": ENGINEER}, None, None),
        ({"state": "pr", "claimed_by": ENGINEER}, None, None),
        ({"state": "done", "pr_url": "https://github.com/o/r/pull/1"}, None, None),
    ],
)
def test_a_working_lead_keeps_its_members(
    store: RedisStore, lead: dict[str, Any], claim: str | None, handoff: str | None
) -> None:
    found = grouped(lead)
    ledger, actions = release(store, found, claim, handoff)
    assert (ledger.ungrouped, actions) == ([], [])
    rows = {t["id"]: t for t in found["tasks"]}
    assert rows["a"]["group_members"] == ["b", "c"] and rows["b"]["merged_into"] == "a"


def test_a_working_lead_does_not_stop_the_release_of_a_later_one(store: RedisStore) -> None:
    found = grouped({"state": "claimed", "claimed_by": ENGINEER})
    found["tasks"] += [task("d", state="done", group_members=["e"]), task("e", merged_into="d")]
    ledger, actions = release(store, found)
    assert ledger.ungrouped == ["d"]
    assert actions == ["released tasks e from task d: its lead closed without its pull request"]


def test_a_member_missing_from_the_ledger_is_skipped(store: RedisStore) -> None:
    found = grouped({"state": "done"})
    found["tasks"][0]["group_members"].append("z")
    _, actions = release(store, found)
    assert actions == ["released tasks b, c from task a: its lead closed without its pull request"]


def test_only_members_that_still_point_at_the_lead_are_released(store: RedisStore) -> None:
    found = grouped({"state": "done"})
    found["tasks"][2]["merged_into"] = "z"
    _, actions = release(store, found)
    assert actions == ["released tasks b from task a: its lead closed without its pull request"]
    assert found["tasks"][2]["merged_into"] == "z"


@pytest.mark.feature("swarm-groups-only-released")
def test_released_members_are_claimable_on_their_own(store: RedisStore) -> None:
    found = grouped({"state": "blocked", "claimed_by": ENGINEER})
    rows = {t["id"]: t for t in found["tasks"]}
    assert _claimable("sw", store, rows, found, "eng") == []
    release(store, found)
    assert [t["id"] for t in _claimable("sw", store, rows, found, "eng")] == ["b", "c"]


@pytest.mark.feature("swarm-groups-only-released")
def test_the_tick_releases_members_of_a_stopped_lead(store: RedisStore) -> None:
    ledger = ReleaseLedger(grouped({"state": "blocked", "claimed_by": ENGINEER})["tasks"])
    actions = tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert ledger.ungrouped == ["a"]
    assert "released tasks b, c from task a: its lead is blocked and its agent let it go" in actions
