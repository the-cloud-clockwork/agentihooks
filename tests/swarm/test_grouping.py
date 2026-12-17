import random
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, NoReturn

import pytest

from hooks import config
from hooks.classifier import ClassifierUnavailable, runner
from scripts.inbox.seats import seat_address
from scripts.inbox.store import InboxStore
from scripts.swarm import change_class, delivery_batching, grouping
from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm.store import MASTER, RedisStore, SwarmConfig
from scripts.swarm.tick import _claimable, _overlaps, tick
from scripts.swarm_ledger import ledger_groups, ledger_rank
from scripts.tick.step import Write
from scripts.tick.steps import tasks as task_steps
from tests.swarm.test_tick import FakeLedger, FakeRuntime

PAGE = "scripts/swarm_ledger/static/js/render.js"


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


def doc(*tasks):
    return {"overview": "o", "tasks": list(tasks)}


def ids(groups):
    return [[t["id"] for t in group] for group in groups]


class GroupLedger(FakeLedger):
    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        super().__init__(tasks)
        self.groups: list[tuple[str, list[str]]] = []
        self.priorities: list[tuple[str, str]] = []
        self.guards: list[dict[str, Any]] = []

    def group_tasks(self, slug: Any, lead: Any, members: Any, **guards: Any) -> None:
        assert slug == "sw"
        self.groups.append((lead, list(members)))
        self.guards.append(guards)

    def priority(self, slug, item, text):
        assert slug == "sw"
        self.priorities.append((item, text))


@pytest.fixture(autouse=True)
def delivery_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 20)
    monkeypatch.setattr(config, "DELIVERY_MIN_FILES", 10)


@pytest.fixture
def store():
    import fakeredis

    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    saved.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    return saved


@pytest.fixture
def asked(monkeypatch):
    calls = []

    def answer(*probabilities):
        def run(*args: Any, **kw: Any) -> NoReturn:
            calls.append((args, kw, probabilities))
            raise ClassifierUnavailable("grouping asked the classifier")

        monkeypatch.setattr(runner, "run", run)
        return calls

    return answer


def master_items(store):
    return InboxStore(store.redis).inbox(seat_address("sw", MASTER))


def test_limits():
    assert (grouping.PER_TICK, grouping.MIN_CONFIDENCE, grouping.APPLIES) == (3, 0.6, ("delegate", "full"))


def test_filter_groups_overlapping_small_tasks_and_leaves_the_rest():
    found = grouping.candidates(
        doc(
            task("a"),
            task("b", territory=["scripts/swarm"]),
            task("c", territory=["hooks/classifier"]),
            task("d", territory=["hooks/classifier/core.py"]),
            task("e", territory=["docs"]),
        )
    )
    assert ids(found) == [["a", "b"], ["c", "d"]]


def test_separate_page_files_do_not_establish_a_sibling_relation() -> None:
    other_page = "scripts/swarm_ledger/static/css/tasks.css"
    found = grouping.candidates(doc(task("a", territory=[PAGE]), task("b", territory=[other_page])))
    assert ids(found) == []
    assert list(grouping.candidates(doc(task("a", territory=[PAGE]), task("b", territory=[other_page, "hooks"])))) == []


@pytest.mark.parametrize(
    "other",
    [
        task("b", lane="ci", kind="ci"),
        task("b", profile="frontend"),
        task("b", depends_on=["a"]),
        task("b", merged_into="z"),
        task("b", group_members=["z"]),
        task("b", out_of_scope=True),
        task("b", kind="ops"),
        task("b", difficulty=None),
        task("b", territory=[]),
    ],
)
def test_filter_never_pairs_tasks_that_differ_depend_or_are_taken(other: dict[str, Any]) -> None:
    assert list(grouping.candidates(doc(task("a"), other))) == []


@pytest.mark.parametrize(
    "other",
    [
        task("b", state="claimed", claimed_by="engineer@abcdef-0001"),
        task("b", claimed_by="engineer@abcdef-0001"),
        task("b", difficulty="L"),
        task("b", difficulty="M"),
    ],
)
def test_filter_pairs_in_flight_and_larger_related_work(other: dict[str, Any]) -> None:
    [found] = list(grouping.candidates(doc(task("a"), other)))
    assert {row["id"] for row in found} == {"a", "b"}


def test_filter_never_pairs_a_task_that_reaches_the_lead_through_a_done_task() -> None:
    found = grouping.candidates(doc(task("a"), task("b", depends_on=["x"]), task("x", state="done", depends_on=["a"])))
    assert list(found) == []


def test_phase_and_profile_alone_do_not_establish_siblings() -> None:
    found = grouping.candidates(doc(task("a", territory=[], phase="p1"), task("b", territory=[], phase="p1")))
    assert ids(found) == []


@pytest.mark.parametrize(
    "first, second",
    [
        (task("a", territory=[], phase="p1"), task("b", territory=[], phase="p2")),
        (task("a", territory=[]), task("b", territory=[])),
        (task("a", territory=[], phase="p1"), task("b", territory=[], phase="p1", profile="frontend")),
        (task("a", phase="p1"), task("b", territory=[], phase="p1")),
        (task("a", territory=[], phase="p1"), task("b", phase="p1")),
        (task("a", phase="p1"), task("b", territory=["docs"], phase="p1")),
    ],
)
def test_filter_never_pairs_tasks_without_a_territory_outside_a_shared_phase_and_profile(
    first: dict[str, Any], second: dict[str, Any]
) -> None:
    assert list(grouping.candidates(doc(first, second))) == []


def test_missing_relation_scope_keeps_tasks_separate() -> None:
    found = grouping.candidates(doc(*(task(f"x{n}", territory=[], phase="p1") for n in range(7))))
    assert ids(found) == []


def test_filter_caps_each_component_transaction_at_five_tasks() -> None:
    found = grouping.candidates(doc(*(task(f"t{n}") for n in range(7))))
    assert ids(found) == [["t0", "t1", "t2", "t3", "t4"]]


@pytest.mark.feature("delivery-claim-time-folding")
def test_an_unestimated_repeat_fold_is_proposed_only_within_five_tasks() -> None:
    members = [task(f"m{n}", merged_into="lead") for n in range(3)]
    lead = task("lead", group_members=[row["id"] for row in members])
    assert ids(grouping.candidates(doc(lead, *members, task("x"), task("y")))) == [["lead", "x"]]
    lead["group_members"].append("m3")
    full = doc(lead, *members, task("m3", merged_into="lead"), task("x"))
    assert list(grouping.candidates(full)) == []
    for row in full["tasks"]:
        row["intended_files"] = [f"scripts/{row['id']}.py"]
    assert ids(grouping.candidates(full)) == [["lead", "x"]]


def test_related_medium_and_small_work_share_one_delivery() -> None:
    found = grouping.candidates(doc(task("a", difficulty="M"), task("b"), task("c")))
    assert ids(found) == [["a", "b", "c"]]


def test_the_highest_ranked_task_leads():
    found = grouping.candidates(doc(task("a", rank="low"), task("b"), task("c", rank="urgent")))
    assert ids(found) == [["c", "b", "a"]]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_component_with_an_ownerless_member_is_not_grouped() -> None:
    assert list(grouping.candidates(doc(task("a"), task("b"), task("m", merged_into="a")))) == []


@pytest.mark.feature("delivery-claim-time-folding")
@pytest.mark.parametrize("flight", [{"claimed_by": "engineer@abcdef-0001"}, {"branch": "engineer-abcdef-0001"}])
def test_in_flight_work_leads_over_a_higher_ranked_open_task(flight: dict[str, Any]) -> None:
    assert ids(grouping.candidates(doc(task("a", rank="urgent"), task("b", **flight)))) == [["b", "a"]]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_component_across_repositories_is_skipped_and_the_next_one_groups() -> None:
    repo = {"repository_ids": ["github.com/acme/app"]}
    found = grouping.candidates(
        doc(
            task("a", group_members=["m"]),
            task("m", merged_into="a", **repo),
            task("b", **repo),
            task("p", territory=["hooks/classifier"]),
            task("q", territory=["hooks/classifier"]),
        )
    )
    assert ids(found) == [["p", "q"]]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_component_at_exactly_one_hundred_intended_files_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 100)
    first = [f"scripts/first_{n}.py" for n in range(50)]
    second = [f"scripts/second_{n}.py" for n in range(50)]
    found = grouping.candidates(doc(task("a", intended_files=first), task("b", intended_files=second)))
    assert ids(found) == [["a", "b"]]
    past = doc(task("a", intended_files=first), task("b", intended_files=[*second, "scripts/second_extra.py"]))
    assert list(grouping.candidates(past)) == []


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_component_trimmed_to_one_delivery_is_skipped_and_the_next_one_groups() -> None:
    members = [task(f"m{n}", merged_into="lead") for n in range(4)]
    lead = task("lead", group_members=[row["id"] for row in members])
    others = [task("p", territory=["hooks/classifier"]), task("q", territory=["hooks/classifier"])]
    assert ids(grouping.candidates(doc(lead, *members, task("x"), *others))) == [["p", "q"]]


AREAS = (
    "scripts",
    "scripts/swarm",
    "./scripts/swarm/",
    "scripts/swarm/tick.py",
    "scripts/swarm/grouping.py",
    "scripts/swarmy",
    "hooks",
    "hooks/classifier",
    "hooks/classifier/core.py",
    "docs",
    " docs/guide.md ",
    "/rooted",
    "/rooted/file.py",
    "",
    PAGE,
    f"./{PAGE}",
    "scripts/swarm_ledger/static/css/tasks.css",
    "scripts/swarm_ledger/static",
)


def synthetic(seed: int, count: int = 240) -> dict[str, Any]:
    rng = random.Random(seed)
    tasks: list[dict[str, Any]] = []
    for n in range(count):
        earlier = [t["id"] for t in tasks]
        tasks.append(
            task(
                f"t{n}",
                territory=rng.sample(AREAS, rng.choice((0, 0, 1, 1, 2, 3))),
                phase=rng.choice((None, "p1", "p2", "p3")),
                difficulty=rng.choice(("S", "S", "S", "M", "M", "L", None)),
                lane=rng.choice(("eng", "eng", "ci")),
                kind=rng.choice(("code", "code", "ci")),
                profile=rng.choice(("engineer", "engineer", "frontend")),
                rank=rng.choice((None, "low", "normal", "high", "urgent")),
                state=rng.choice(("open",) * 8 + ("done", "claimed")),
                depends_on=rng.sample(earlier, min(len(earlier), rng.choice((0, 0, 0, 1, 2)))),
            )
        )
    tasks.extend(
        task(f"proof-{n}-{member}", territory=["reference/shared"], phase=f"proof-{n}")
        for n in range(6)
        for member in range(2)
    )
    return doc(*tasks)


def reference_candidates(ledger: dict[str, Any]) -> list[list[dict[str, Any]]]:
    known = {t["id"]: t for t in ledger["tasks"]}
    pool = sorted(
        (t for t in known.values() if t["state"] != "done" and not t.get("out_of_scope")), key=ledger_rank.order
    )
    order = {row["id"]: index for index, row in enumerate(pool)}
    families: list[set[str]] = []
    for row in pool:
        joined = [family for family in families if any(reference_near(row, known[member]) for member in family)]
        family = {row["id"]}
        for related in joined:
            family.update(related)
            families.remove(related)
        families.append(family)
    groups: list[list[dict[str, Any]]] = []
    for family in sorted(families, key=lambda members: min(order[member] for member in members)):
        if len(family) < 2:
            continue
        group = sorted((known[member] for member in family), key=lambda row: (ledger_rank.order(row), row["id"]))[
            : ledger_groups.MAX_TASKS
        ]
        compatible = [
            {**row, "state": "open", "claimed_by": "", "group_members": [], "merged_into": ""} for row in group
        ]
        if not ledger_groups.refusal(compatible, known, ledger_groups.FOLD_CEILING):
            groups.append(group)
    return groups


def reference_near(lead: dict[str, Any], other: dict[str, Any]) -> bool:
    mine, theirs = lead.get("territory") or [], other.get("territory") or []
    return bool(lead.get("phase")) and lead.get("phase") == other.get("phase") and _overlaps(mine, theirs)


@pytest.mark.feature("dispatcher-group-bounded")
@pytest.mark.parametrize("seed", range(6))
def test_candidates_match_the_full_pairing_on_a_synthetic_ledger(seed: int) -> None:
    ledger = synthetic(seed)
    expected = ids(reference_candidates(ledger))
    assert len(expected) > 5
    assert ids(grouping.candidates(ledger)) == expected


@pytest.mark.feature("dispatcher-group-bounded")
def test_candidates_normalise_each_territory_entry_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import delivery_relations

    seen: list[str] = []
    area = delivery_relations.area
    monkeypatch.setattr(delivery_relations, "area", lambda entry: seen.append(entry) or area(entry))
    tasks = [task(f"t{n}", territory=[f"area{n}/one", f"area{n}/two"]) for n in range(60)]
    assert ids(grouping.candidates(doc(*tasks))) == []
    assert sorted(seen) == sorted(entry for t in tasks for entry in t["territory"])


@pytest.mark.feature("dispatcher-group-bounded")
def test_the_first_group_pairs_only_its_lead_with_its_neighbours(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int] = []
    refusal = ledger_groups.refusal
    monkeypatch.setattr(
        ledger_groups, "refusal", lambda tasks, *rest: sizes.append(len(tasks)) or refusal(tasks, *rest)
    )
    tasks = [
        task(f"{area}{n}", territory=[area]) for area in ("alpha", "beta", "gamma", "delta", "omega") for n in range(2)
    ]
    first = next(iter(grouping.candidates(doc(*tasks))))
    assert ids([first]) == [["alpha0", "alpha1"]]
    assert [size for size in sizes if size > 1] == [2]


class CountedTask(dict[str, Any]):
    reads: list[str] = []

    def __getitem__(self, name: str) -> Any:
        self.reads.append(name)
        return super().__getitem__(name)

    def get(self, name: str, default: Any = None) -> Any:
        self.reads.append(name)
        return super().get(name, default)


@pytest.mark.feature("dispatcher-group-bounded")
def test_pairing_reads_each_task_a_bounded_number_of_times_when_nothing_is_near(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(CountedTask, "reads", [])
    tasks = [CountedTask(task(f"t{n}", territory=[f"area{n}"])) for n in range(200)]
    assert ids(grouping.candidates(doc(*tasks))) == []
    assert len(CountedTask.reads) <= 50 * len(tasks)


@pytest.mark.feature("dispatcher-group-bounded")
def test_group_pass_reads_no_group_past_the_third_fresh_one(
    asked: Any, store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked(0.1, 0.1, 0.1)
    tasks = [task(f"{area}{n}", territory=[area]) for area in "pqrst" for n in range(2)]
    store.redis.hset(store.key("sw", grouping.SEEN), "p0,p1", "declined")
    read: list[str] = []
    candidates = grouping.candidates

    def counted(ledger: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
        for group in candidates(ledger):
            read.append(grouping.key(group))
            yield group

    monkeypatch.setattr(grouping, "candidates", counted)
    grouping.group_pass("sw", store.config("sw"), store, GroupLedger([]), doc(*tasks))
    assert read == ["p0,p1", "q0,q1", "r0,r1", "s0,s1"]


@pytest.mark.feature("dispatcher-group-bounded")
def test_group_pass_reads_the_groupings_hash_once_when_every_group_is_seen(
    asked: Any, store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = asked()
    seen = store.key("sw", grouping.SEEN)
    tasks = [task(f"{area}{n}", territory=[area]) for area in "pqrst" for n in range(2)]
    for area in "pqrst":
        store.redis.hset(seen, f"{area}0,{area}1", "declined")
    config = store.config("sw")
    reads: list[tuple[str, str]] = []
    for name in ("hexists", "hget", "hgetall", "hkeys", "hmget"):
        command = getattr(store.redis, name)
        monkeypatch.setattr(
            store.redis,
            name,
            lambda key, *rest, name=name, command=command: reads.append((name, key)) or command(key, *rest),
        )
    assert grouping.group_pass("sw", config, store, GroupLedger([]), doc(*tasks)) == []
    assert reads == [("hkeys", seen)]
    assert calls == []


@pytest.mark.feature("dispatcher-group-bounded")
def test_a_dense_cluster_of_medium_tasks_pairs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    sizes: list[int] = []
    refusal = ledger_groups.refusal
    monkeypatch.setattr(
        ledger_groups, "refusal", lambda tasks, *rest: sizes.append(len(tasks)) or refusal(tasks, *rest)
    )
    medium = [
        task(f"m{n}", territory=["scripts/swarm"], difficulty="M", intended_files=[f"scripts/m{n}.py"])
        for n in range(delivery_batching.max_files() + 1)
    ]
    assert ids(grouping.candidates(doc(*medium, task("s0", territory=["other"]), task("s1", territory=["other"])))) == [
        ["s0", "s1"]
    ]
    assert [size for size in sizes if size > 1] == [2]


def test_deterministic_grouping_does_not_consult_the_classifier(asked: Any, store: Any) -> None:
    calls = asked(0.9)
    config = store.update("sw", autonomy="delegate")
    ledger = GroupLedger([])
    grouping.group_pass("sw", config, store, ledger, doc(task("a"), task("b")))
    assert calls == []
    assert ledger.groups == [("a", ["b"])]


def test_delegate_applies_the_group_and_tells_the_master(asked, store):
    asked(0.9)
    config = store.update("sw", autonomy="delegate")
    ledger = GroupLedger([])
    actions = grouping.group_pass("sw", config, store, ledger, doc(task("a"), task("b"), task("c")))
    assert ledger.groups == [("a", ["b", "c"])] and ledger.priorities == []
    assert actions == ["grouped tasks b, c under a"]
    told = master_items(store)[0]
    assert told.fyi is True and told.text == (
        "For your information: the swarm grouped tasks b, c under task a, whose agent delivers all of them in one "
        "pull request."
    )
    assert store.redis.hget(store.key("sw", grouping.SEEN), "a,b,c") == "applied"


def test_full_autonomy_applies_too(asked, store):
    asked(0.9)
    ledger = GroupLedger([])
    grouping.group_pass("sw", store.update("sw", autonomy="full"), store, ledger, doc(task("a"), task("b")))
    assert ledger.groups == [("a", ["b"])]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_claimed_member_turns_a_delegate_fold_into_a_proposal(store: Any) -> None:
    ledger = GroupLedger([])
    tasks = doc(task("a"), task("b", claimed_by="engineer@abcdef-0001"))
    actions = grouping.group_pass("sw", store.update("sw", autonomy="delegate"), store, ledger, tasks)
    assert ledger.groups == []
    assert actions == ["proposed grouping tasks a under b"]


@pytest.mark.parametrize("autonomy", ["manual", "assist"])
def test_lower_autonomy_raises_a_priority_and_asks_the_master(asked, store, autonomy):
    asked(0.9)
    ledger = GroupLedger([])
    tasks = doc(task("a"), task("b"), task("c"))
    actions = grouping.group_pass("sw", store.update("sw", autonomy=autonomy), store, ledger, tasks)
    assert ledger.groups == [] and ledger.priorities == [
        ("tasks/a", "Group 3 small tasks into one pull request led by this task.")
    ]
    assert actions == ["proposed grouping tasks b, c under a"]
    assert master_items(store)[0].text == (
        "The swarm proposes one pull request for tasks a and b, c, led by a. If the operator agrees, apply it with "
        "agentihooks ledger --slug sw --as <your name> task group a b c."
    )
    assert store.redis.hget(store.key("sw", grouping.SEEN), "a,b,c") == "proposed"


def test_a_set_is_proposed_once(asked: Any, store: Any) -> None:
    calls = asked(0.9)
    config = store.update("sw", autonomy="manual")
    ledger = GroupLedger([])
    for _ in range(2):
        grouping.group_pass("sw", config, store, ledger, doc(task("a"), task("b")))
    assert calls == []
    assert len(ledger.priorities) == 1


@pytest.mark.parametrize("noul", [0.59, None, float("nan"), True])
def test_classifier_results_do_not_veto_mandatory_folding(asked: Any, store: Any, noul: Any) -> None:
    calls = asked(noul)
    ledger = GroupLedger([])
    for _ in range(2):
        grouping.group_pass("sw", store.config("sw"), store, ledger, doc(task("a"), task("b")))
    assert ledger.groups == [("a", ["b"])]
    assert calls == []
    assert store.redis.hget(store.key("sw", grouping.SEEN), "a,b") == "applied"


def test_each_related_component_folds_without_a_classifier_vote(asked: Any, store: Any) -> None:
    calls = asked(0.1, 0.9)
    ledger = GroupLedger([])
    tasks = doc(task("a"), task("b"), task("c", territory=["docs"]), task("d", territory=["docs"]))
    assert grouping.group_pass("sw", store.config("sw"), store, ledger, tasks) == [
        "grouped tasks b under a",
        "grouped tasks d under c",
    ]
    assert calls == []


def test_confidence_at_the_floor_confirms(asked, store):
    asked(0.6)
    ledger = GroupLedger([])
    grouping.group_pass("sw", store.config("sw"), store, ledger, doc(task("a"), task("b")))
    assert ledger.groups == [("a", ["b"])]


def test_classifier_outage_does_not_hold_a_known_delivery(
    monkeypatch: pytest.MonkeyPatch, store: Any, asked: Any
) -> None:
    def down(*args: Any, **kwargs: Any) -> None:
        raise ClassifierUnavailable("down")

    monkeypatch.setattr(runner, "run", down)
    ledger = GroupLedger([])
    assert grouping.group_pass("sw", store.config("sw"), store, ledger, doc(task("a"), task("b"))) == [
        "grouped tasks b under a"
    ]
    calls = asked(0.9)
    grouping.group_pass("sw", store.config("sw"), store, ledger, doc(task("a"), task("b")))
    assert ledger.groups == [("a", ["b"])]
    assert calls == []


def test_at_most_three_components_are_proposed_per_tick(asked: Any, store: Any) -> None:
    calls = asked(0.1, 0.1, 0.1)
    tasks = [task(f"{area}{n}", territory=[area]) for area in "pqrs" for n in range(2)]
    ledger = GroupLedger([])
    config = store.update("sw", autonomy="manual")
    grouping.group_pass("sw", config, store, ledger, doc(*tasks))
    assert len(ledger.priorities) == 3
    assert calls == []


def test_a_refused_group_write_goes_on_to_the_next_set(asked: Any, store: Any) -> None:
    asked(0.9, 0.9)

    class Refusing(GroupLedger):
        def group_tasks(self, slug: Any, lead: Any, members: Any, **guards: Any) -> None:
            if lead == "a":
                raise LedgerRefused("no")
            super().group_tasks(slug, lead, members, **guards)

    ledger = Refusing([])
    tasks = doc(task("a"), task("b"), task("c", territory=["docs"]), task("d", territory=["docs"]))
    actions = grouping.group_pass("sw", store.config("sw"), store, ledger, tasks)
    assert ledger.groups == [("c", ["d"])]
    assert actions[0] == "skipped grouping under task a: the ledger refused its write"
    assert store.redis.hget(store.key("sw", grouping.SEEN), "a,b") == "refused"


def test_a_dropped_proposal_is_recorded_as_refused(asked, store):
    asked(0.9)

    class Dropping(GroupLedger):
        def priority(self, slug, item, text):
            super().priority(slug, item, text)
            return False

    ledger = Dropping([])
    config = store.update("sw", autonomy="assist")
    actions = grouping.group_pass("sw", config, store, ledger, doc(task("a"), task("b")))
    assert actions == ["skipped grouping under task a: the ledger refused its write"]
    assert store.redis.hget(store.key("sw", grouping.SEEN), "a,b") == "refused"
    assert InboxStore(store.redis).inbox(seat_address("sw", MASTER)) == []


def test_nothing_to_group_asks_nothing(asked, store):
    calls = asked()
    assert grouping.group_pass("sw", store.config("sw"), store, GroupLedger([]), doc(task("a"))) == []
    assert calls == []


def test_a_grouped_member_leaves_the_claim_queue(store):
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


def test_the_tick_groups_open_tasks(asked, store):
    asked(0.9)
    ledger = GroupLedger([task("a"), task("b")])
    actions = tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert "grouped tasks b under a" in actions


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
    assert "one pull request" in prompt.GROUP_LINE and "swarm done" in prompt.GROUP_LINE


def test_a_prompt_without_a_group_says_nothing_about_members():
    from scripts.swarm import prompt

    text = prompt.build("sw", "/repo", "eng", "engineer@a1b2c3-0003", {"id": "a", "title": "Lead", "group": []})
    assert prompt.GROUP_LINE not in text


class ReleaseLedger(GroupLedger):
    def __init__(self, tasks):
        super().__init__(tasks)
        self.ungrouped, self.stamps, self.view = [], {}, {}

    def state(self, slug):
        found = super().state(slug)
        found["_meta"]["stamps"] = self.stamps
        return found

    def ungroup_tasks(self, slug: str, lead: str, if_match: dict[str, list[str]] | None = None) -> None:
        assert slug == "sw"
        self.ungrouped.append(lead)
        if lead in self.view:
            for member in self.view[lead].pop("group_members"):
                if self.view.get(member, {}).get("merged_into") == lead:
                    del self.view[member]["merged_into"]


ENGINEER = "engineer@abcdef-0001"
GROUPED_AT, CHANGED_AFTER, CHANGED_BEFORE = 10, 20, 5


def grouped(lead_fields, state_rev=CHANGED_BEFORE):
    lead = task("a", group_members=["b", "c"], **lead_fields)
    members = [task("b", merged_into="a"), task("c", merged_into="a")]
    stamps = {"tasks/a/group_members": {"rev": GROUPED_AT}, "tasks/a/state": {"rev": state_rev}}
    return {"tasks": [lead, *members], "phases": [], "_meta": {"stamps": stamps}}


def release(store, found, claim=None, handoff=None):
    if claim:
        store.claim("sw", "a", claim, 60_000)
    if handoff:
        store.put_handoff("sw", "a", handoff)
    ledger = ReleaseLedger(found["tasks"])
    return ledger, released(store, ledger, found)


def released(store: RedisStore, ledger: ReleaseLedger, found: dict) -> list[str]:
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


@pytest.mark.parametrize(
    "lead, state_rev, claim, handoff, why",
    [
        ({"state": "blocked", "claimed_by": ENGINEER}, CHANGED_AFTER, None, None, "is blocked and its agent let it go"),
        ({"state": "blocked", "claimed_by": ""}, CHANGED_AFTER, None, None, "is blocked and its agent let it go"),
        (
            {"state": "blocked", "claimed_by": ENGINEER},
            CHANGED_AFTER,
            "engineer@abcdef-0009",
            None,
            "is blocked and its agent let it go",
        ),
        ({"state": "open"}, CHANGED_AFTER, None, None, "was reopened"),
        ({"state": "done", "pr_url": ""}, CHANGED_AFTER, None, None, "closed without its pull request"),
        ({"state": "done"}, CHANGED_AFTER, None, None, "closed without its pull request"),
        ({"out_of_scope": True}, CHANGED_BEFORE, None, None, "closed without its pull request"),
    ],
)
def test_a_stopped_lead_releases_its_members(store, lead, state_rev, claim, handoff, why):
    found = grouped(lead, state_rev)
    ledger, actions = release(store, found, claim, handoff)
    assert ledger.ungrouped == ["a"]
    assert actions == [f"released tasks b, c from task a: its lead {why}"]
    rows = {t["id"]: t for t in found["tasks"]}
    assert "group_members" not in rows["a"]
    assert "merged_into" not in rows["b"] and "merged_into" not in rows["c"]


@pytest.mark.parametrize(
    "lead, state_rev, claim, handoff",
    [
        ({"state": "blocked", "claimed_by": ENGINEER}, CHANGED_AFTER, ENGINEER, None),
        ({"state": "open"}, CHANGED_BEFORE, None, None),
        ({"state": "open"}, GROUPED_AT, None, None),
        ({"state": "open"}, CHANGED_AFTER, None, "handoff for the next engineer"),
        ({"state": "claimed", "claimed_by": ENGINEER}, CHANGED_AFTER, None, None),
        ({"state": "pr", "claimed_by": ENGINEER}, CHANGED_AFTER, None, None),
        ({"state": "done", "pr_url": "https://github.com/o/r/pull/1"}, CHANGED_AFTER, None, None),
    ],
)
def test_a_working_lead_keeps_its_members(store, lead, state_rev, claim, handoff):
    found = grouped(lead, state_rev)
    ledger, actions = release(store, found, claim, handoff)
    assert (ledger.ungrouped, actions) == ([], [])
    rows = {t["id"]: t for t in found["tasks"]}
    assert rows["a"]["group_members"] == ["b", "c"] and rows["b"]["merged_into"] == "a"


@pytest.mark.parametrize("meta", [{}, None])
def test_a_lead_without_stamps_is_not_taken_for_reopened(store, meta):
    found = grouped({"state": "open"}, CHANGED_AFTER)
    found.pop("_meta")
    if meta is not None:
        found["_meta"] = meta
    ledger, actions = release(store, found)
    assert (ledger.ungrouped, actions) == ([], [])


def test_a_lead_without_a_state_stamp_is_not_taken_for_reopened(store):
    found = grouped({"state": "open"}, CHANGED_AFTER)
    del found["_meta"]["stamps"]["tasks/a/state"]
    ledger, actions = release(store, found)
    assert (ledger.ungrouped, actions) == ([], [])


def test_a_working_lead_does_not_stop_the_release_of_a_later_one(store):
    found = grouped({"state": "claimed", "claimed_by": ENGINEER}, CHANGED_AFTER)
    found["tasks"] += [task("d", state="done", group_members=["e"]), task("e", merged_into="d")]
    ledger, actions = release(store, found)
    assert ledger.ungrouped == ["d"]
    assert actions == ["released tasks e from task d: its lead closed without its pull request"]


def test_a_member_missing_from_the_ledger_is_skipped(store):
    found = grouped({"state": "done"}, CHANGED_AFTER)
    found["tasks"][0]["group_members"].append("z")
    ledger, actions = release(store, found)
    assert actions == ["released tasks b, c from task a: its lead closed without its pull request"]


def test_a_lead_without_a_grouping_stamp_is_not_taken_for_reopened(store):
    found = grouped({"state": "open"}, CHANGED_AFTER)
    del found["_meta"]["stamps"]["tasks/a/group_members"]
    ledger, actions = release(store, found)
    assert (ledger.ungrouped, actions) == ([], [])


def test_only_members_that_still_point_at_the_lead_are_released(store):
    found = grouped({"state": "done"}, CHANGED_AFTER)
    found["tasks"][2]["merged_into"] = "z"
    ledger, actions = release(store, found)
    assert actions == ["released tasks b from task a: its lead closed without its pull request"]
    assert found["tasks"][2]["merged_into"] == "z"


def test_released_related_members_are_claimable_and_proposed_for_one_delivery(store: Any) -> None:
    found = grouped({"state": "blocked", "claimed_by": ENGINEER}, CHANGED_AFTER)
    rows = {t["id"]: t for t in found["tasks"]}
    assert _claimable("sw", store, rows, found, "eng") == []
    release(store, found)
    assert [t["id"] for t in _claimable("sw", store, rows, found, "eng")] == ["b", "c"]
    assert ids(grouping.candidates(found)) == [["a", "b", "c"]]


def test_the_tick_releases_members_of_a_stopped_lead(store):
    ledger = ReleaseLedger(grouped({"state": "blocked", "claimed_by": ENGINEER}, CHANGED_AFTER)["tasks"])
    ledger.stamps = {"tasks/a/group_members": {"rev": GROUPED_AT}, "tasks/a/state": {"rev": CHANGED_AFTER}}
    actions = tick("sw", store, ledger, FakeRuntime(), now_ms=1_000)
    assert ledger.ungrouped == ["a"]
    assert "released tasks b, c from task a: its lead is blocked and its agent let it go" in actions


def test_grouping_confidence_is_read_from_its_definition(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_CLASSIFIER_TASK_GROUPING_CONFIDENCE", "0.7")
    assert grouping.MIN_CONFIDENCE == 0.7
    with pytest.raises(AttributeError) as missing:
        grouping.ABSENT
    assert missing.value.args == ("ABSENT",)
