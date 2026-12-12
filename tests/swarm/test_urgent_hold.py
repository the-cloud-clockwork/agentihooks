import json

import pytest

from scripts.swarm.store import RedisStore
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run
from tests.swarm_ledger.test_stacked_branch_readiness import Branches, branches

published_remote = branches

pytestmark = pytest.mark.unit

SLUG = "sw"
MINUTE = 60_000


def task(task_id, phase="p1", **fields):
    return {"id": task_id, "title": f"title {task_id}", "phase": phase, "state": "open", "lane": "eng", **fields}


def doc(tasks, **extra):
    phases = [
        {"id": "p1", "title": "build", "depends_on": []},
        {"id": "p2", "title": "later", "depends_on": ["p1"]},
    ]
    return {"overview": "o", "tasks": list(tasks), "phases": phases, **extra}


def hold(found, task_id, fix=""):
    from scripts.swarm import claim_hold
    from scripts.swarm_ledger.repository import hierarchy

    rows = {t["id"]: t for t in found["tasks"]}
    return claim_hold.hold(rows[task_id], rows, found, hierarchy.project(found)[0], fix)


@pytest.fixture
def store():
    import fakeredis

    from scripts.swarm.store import RedisStore, SwarmConfig

    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    saved.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
    return saved


def test_a_claimable_task_has_no_hold():
    assert hold(doc([task("a")]), "a") == ""


def test_focus_weight_defaults_to_fifty_and_set_reports_the_new_value(env, capsys):
    store, _, _ = env
    run(SLUG, "create", "--repo", "/repo")
    assert store.config(SLUG).focus_weight == 50
    capsys.readouterr()
    assert run(SLUG, "set", "focus-weight=30") == 0
    assert json.loads(capsys.readouterr().out)["focus_weight"] == 30
    assert store.config(SLUG).focus_weight == 30
    assert run(SLUG, "set", "focus-weight=x") == 1
    assert run(SLUG, "set", "focus-weight=101") == 1
    assert store.config(SLUG).focus_weight == 30
    for weight in (0, 100):
        assert run(SLUG, "set", f"focus-weight={weight}") == 0
        assert store.config(SLUG).focus_weight == weight


def test_only_claimable_unclaimed_urgent_tasks_raise_a_finding(store):
    from scripts.swarm.health import urgent_hold

    found = doc(
        [
            task("dependency", state="claimed"),
            task("waiting", rank="urgent", depends_on=["dependency"]),
            task("phase", phase="p2", rank="urgent"),
            task("ready", rank="urgent"),
        ]
    )
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/ready"]
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["waiting"]["why"] == "it waits on task dependency"
    assert rows["phase"]["why"] == "its phase later is waiting on an earlier phase"


@pytest.mark.feature("swarm-lab-behind-hold")
def test_an_urgent_eng_task_the_lab_holds_names_the_lab_and_raises_no_finding(store, monkeypatch):
    from scripts.swarm.health import urgent_hold
    from tests.swarm.test_claim_hold import lab

    store.redis.set(store.key(SLUG, "lab-capacity"), json.dumps(lab(35 * 60)))
    found = doc([task("held", rank="urgent"), task("grading", rank="urgent", lane="ci")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/grading"]
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["held"]["why"] == "the lab is 35 minutes behind on pull request grading"
    monkeypatch.setattr("scripts.swarm.freeze.fix_phase", lambda _: "p1")
    assert not urgent_hold.observe(store, SLUG, found, 12 * MINUTE)["held"]["why"]


@pytest.mark.feature("swarm-urgent-hold-hive-admission")
def test_an_urgent_task_while_no_live_hive_has_admission_room_names_the_hive_and_raises_no_finding(
    store: RedisStore,
) -> None:
    import time

    from scripts.hive import registry
    from scripts.swarm.health import urgent_hold

    now = int(time.time() * 1000)
    registry.register(store.redis, "full", "full", [])
    registry.beat(store.redis, "full", {"heartbeat_at": now, "beat_at": now})
    found = doc([task("ready", rank="urgent")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["ready"]["why"] == "no hive has admission room: hive full missing telemetry"
    assert urgent_hold.findings(store, SLUG) == []


FULL_CPU = {"id": "a", "room": 0, "refusal": "cpu: five minute load 7.00 on 8 CPUs, fits 0 more"}
FULL_AGENTS = {"id": "b", "room": 0, "refusal": "max agents: 6 of 6 agents on the hive, fits 0 more"}
SPARE = {"id": "b", "room": 1, "refusal": ""}


@pytest.mark.feature("swarm-urgent-hold-hive-admission")
@pytest.mark.parametrize(
    ("hives", "refused", "why"),
    [
        ([FULL_CPU, FULL_AGENTS], {}, "no hive has admission room: hive a cpu, hive b max agents"),
        ([FULL_CPU, SPARE], {}, ""),
        ([FULL_CPU], {"b": "No permissions to access a key"}, ""),
        ([], {}, ""),
    ],
)
def test_the_hive_admission_hold_stands_only_while_every_live_hive_is_read_at_zero_room(
    store: RedisStore,
    monkeypatch: pytest.MonkeyPatch,
    hives: list[dict[str, object]],
    refused: dict[str, str],
    why: str,
) -> None:
    from scripts.swarm import status
    from scripts.swarm.health import urgent_hold

    monkeypatch.setattr(status, "readable_hives", lambda found: (hives, refused) if found is store else ([], {}))
    found = doc([task("ready", rank="urgent")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert (urgent_hold.read(store, SLUG)["tasks"]["ready"]["why"] or "") == why
    expected = [] if why else ["urgent-unclaimable/ready"]
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == expected


@pytest.mark.feature("swarm-urgent-hold-hive-admission")
def test_a_release_wait_is_named_ahead_of_the_hive_admission_hold(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import release_wait, status
    from scripts.swarm.health import urgent_hold

    monkeypatch.setattr(status, "readable_hives", lambda found: ([FULL_CPU], {}))
    monkeypatch.setattr(release_wait, "tags", lambda config: ["v1.2.3"])
    found = doc([task("waiting", rank="urgent", after_release="v1.2.3"), task("ready", rank="urgent")])
    held = urgent_hold.observe(store, SLUG, found, 0)
    assert held["waiting"]["why"] == "it waits on a release newer than v1.2.3"
    assert held["ready"]["why"] == "no hive has admission room: hive a cpu"


@pytest.mark.feature("swarm-claim-dependencies")
def test_stacking_on_a_live_dependency_is_claimable_but_parked_work_waits(
    store: RedisStore, published_remote: Branches
) -> None:
    from scripts.swarm.health import urgent_hold

    found = doc(
        [
            task("dependency", state="claimed", branch="feature"),
            task("stackable", rank="urgent", depends_on=["dependency"], repositories=[published_remote.repository]),
            task("parked", rank="urgent", parked_on=["dependency"]),
            task("frozen", rank="urgent"),
        ],
        freezes=[{"verb": "freeze", "target": "tasks/frozen"}],
    )
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/stackable"]
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["parked"]["why"] == "it waits on task dependency"
    assert rows["frozen"]["why"] == "the freeze on task title frozen holds it"


def test_a_blocked_urgent_task_is_held_with_its_claimant_block_and_raises_no_finding(store):
    from scripts.swarm.health import urgent_hold

    found = doc([task("stuck", rank="urgent", state="blocked"), task("calm", state="blocked")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows == {"stuck": {"since": 0, "why": "its claimant blocked it", "title": "title stuck"}}
    assert urgent_hold.findings(store, SLUG) == []


def test_an_out_of_scope_urgent_task_is_never_held(store):
    from scripts.swarm.health import urgent_hold

    found = doc([task("gone", rank="urgent", out_of_scope=True), task("stuck", rank="urgent", state="blocked")])
    urgent_hold.observe(store, SLUG, found, 0)
    assert list(urgent_hold.read(store, SLUG)["tasks"]) == ["stuck"]


def test_a_task_in_a_waiting_phase_is_held_by_its_phase():
    assert hold(doc([task("a", phase="p2")]), "a") == "its phase later is waiting on an earlier phase"


def test_a_frozen_task_is_held_by_the_freeze_that_covers_it():
    found = doc([task("a"), task("b")], freezes=[{"verb": "freeze", "target": "tasks/a"}])
    assert hold(found, "a") == "the freeze on task title a holds it"
    assert hold(found, "b") == ""


def test_a_focus_elsewhere_holds_a_normal_task_and_an_urgent_one_only_while_it_has_open_work():
    focus = [{"verb": "focus", "target": "lane:ci"}]
    work = task("c", lane="ci")
    assert hold(doc([task("a"), work], freezes=focus), "a") == "a focus elsewhere holds it"
    assert hold(doc([task("a", rank="urgent"), work], freezes=focus), "a") == "a focus elsewhere holds it"
    assert hold(doc([task("a", rank="urgent"), {**work, "state": "done"}], freezes=focus), "a") == ""


def test_an_urgent_task_is_still_held_by_a_freeze():
    found = doc([task("a", rank="urgent")], freezes=[{"verb": "freeze", "target": "phases/p1"}])
    assert hold(found, "a") == "the freeze on phase build holds it"


def test_a_task_with_an_open_dependency_names_it():
    found = doc([task("a"), task("b", depends_on=["a"]), task("c", state="done"), task("d", depends_on=["c"])])
    assert hold(found, "b") == "it waits on task a"
    assert hold(found, "d") == ""


def test_the_tick_ready_check_agrees_with_the_hold():
    from scripts.swarm import readiness
    from scripts.swarm_ledger.repository import hierarchy

    found = doc([task("a"), task("b", phase="p2"), task("c", state="claimed"), task("d", out_of_scope=True)])
    rows = {t["id"]: t for t in found["tasks"]}
    graph = hierarchy.project(found)[0]
    assert [t for t in rows if readiness.ready(rows[t], rows, found, graph, "")] == ["a"]


def test_an_urgent_claimable_task_unclaimed_ten_minutes_raises_a_finding(store):
    from scripts.swarm.health import urgent_hold

    found = doc([task("a", rank="urgent"), task("b", phase="p2", rank="urgent")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 10 * MINUTE)
    assert urgent_hold.findings(store, SLUG) == []
    urgent_hold.observe(store, SLUG, found, 10 * MINUTE + 1)
    (finding,) = urgent_hold.findings(store, SLUG)
    assert finding.id == "urgent-unclaimable/a"
    assert finding.summary == "urgent task title a has been claimable but unclaimed for 10 minutes"
    assert finding.evidence == ("it is claimable but remains unclaimed",)
    assert (finding.threshold, finding.measure) == ("ten minutes", 10)


def test_a_recent_task_listed_first_does_not_hide_an_older_one(store):
    from scripts.swarm.health import urgent_hold

    urgent_hold.observe(store, SLUG, doc([task("a"), task("b", rank="urgent")]), 0)
    both = doc([task("a", rank="urgent"), task("b", rank="urgent")])
    urgent_hold.observe(store, SLUG, both, 5 * MINUTE)
    urgent_hold.observe(store, SLUG, both, 11 * MINUTE)
    assert [f.id for f in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/b"]


def test_a_focus_never_holds_a_doctor_fix_task_either():
    found = doc([task("a", phase="fix")], freezes=[{"verb": "focus", "target": "lane:ci"}])
    found["phases"].append({"id": "fix", "title": "fix", "depends_on": []})
    assert hold(found, "a", fix="fix") == ""
    assert hold(found, "a") == ""


def test_a_lane_freeze_is_named_by_its_lane():
    found = doc([task("a")], freezes=[{"verb": "freeze", "target": "lane:eng"}])
    assert hold(found, "a") == "the freeze on the eng lane holds it"


def test_only_the_open_dependencies_are_named():
    found = doc([task("a", state="done"), task("b"), task("c", depends_on=["a", "b"])])
    assert hold(found, "c") == "it waits on task b"


def test_a_dependency_missing_from_the_ledger_is_named_as_open():
    assert hold(doc([task("c", depends_on=["gone"])]), "c") == "it waits on task gone"


def test_an_urgent_wait_resets_the_unclaimed_clock(store):
    from scripts.swarm.health import urgent_hold

    ready = doc([task("a", rank="urgent")])
    held = doc([task("a", phase="p2", rank="urgent")])
    urgent_hold.observe(store, SLUG, ready, 0)
    urgent_hold.observe(store, SLUG, held, 5 * MINUTE)
    urgent_hold.observe(store, SLUG, held, 60 * MINUTE)
    assert urgent_hold.findings(store, SLUG) == []
    urgent_hold.observe(store, SLUG, ready, 61 * MINUTE)
    urgent_hold.observe(store, SLUG, ready, 71 * MINUTE)
    assert urgent_hold.findings(store, SLUG) == []
    urgent_hold.observe(store, SLUG, ready, 71 * MINUTE + 1)
    assert [f.id for f in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/a"]


def test_a_claimed_or_out_of_scope_urgent_task_is_never_reported(store):
    from scripts.swarm.health import urgent_hold

    found = doc(
        [
            task("a", phase="p2", rank="urgent", state="claimed"),
            task("b", phase="p2", rank="urgent", out_of_scope=True),
            task("c", rank="urgent", merged_into="d"),
        ]
    )
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 20 * MINUTE)
    assert urgent_hold.findings(store, SLUG) == []


def test_no_observation_means_no_finding(store):
    from scripts.swarm.health import urgent_hold

    assert urgent_hold.findings(store, SLUG) == []


def test_the_first_covering_freeze_names_the_hold():
    freezes = [{"verb": "freeze", "target": "phases/p1"}, {"verb": "freeze", "target": "tasks/a"}]
    assert hold(doc([task("a")], freezes=freezes), "a") == "the freeze on phase build holds it"


def test_a_watched_swarm_focus_holds_a_task_its_own_focus_covers():
    found = doc([task("a")], freezes=[{"verb": "focus", "target": "lane:eng"}], watched_focus=["the focus elsewhere"])
    assert hold(found, "a") == "a focus elsewhere holds it"


def test_swarm_status_reports_the_urgent_hold(store):
    from scripts.swarm import status
    from scripts.swarm.health import urgent_hold

    found = doc([task("a", rank="urgent")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    rows = status.findings(store, SLUG, store.config(SLUG), found["tasks"], [])
    assert [row["id"] for row in rows if row["kind"] == "urgent unclaimable"] == ["urgent-unclaimable/a"]


def test_an_untitled_phase_is_named_by_its_id():
    found = doc([task("a", phase="p2")])
    del found["phases"][1]["title"]
    assert hold(found, "a") == "its phase p2 is waiting on an earlier phase"


def test_a_task_waiting_on_several_tasks_names_each_once_parked_first():
    found = doc([task("a"), task("b"), task("c", depends_on=["a", "b"], parked_on=["b"])])
    assert hold(found, "c") == "it waits on tasks b, a"


def test_a_planned_phase_holds_its_build_tasks_until_review():
    found = doc([task("a"), task("plan", kind="plan", lane="plan", state="done")])
    found["phases"][0]["planning"] = "auto"
    assert hold(found, "a") == "its phase build is waiting for its plan review"


def test_an_urgent_refusal_reads_a_task_without_a_state_as_open():
    from scripts.swarm_ledger import ledger_rank

    found = doc([])
    assert ledger_rank.urgent_refusal({"id": "a", "phase": "p2", "rank": "urgent"}, found) == (
        "task a cannot be urgent: its phase later is waiting on an earlier phase" + ledger_rank.HELD
    )
    assert ledger_rank.urgent_refusal({"id": "a", "phase": "p2", "rank": "high"}, found) == ""
    assert ledger_rank.urgent_refusal({"id": "a", "phase": "p1", "rank": "urgent"}, found) == ""


def test_an_untitled_urgent_task_is_named_by_its_id(store):
    from scripts.swarm.health import urgent_hold

    found = doc([{"id": "a", "phase": "p1", "state": "open", "rank": "urgent"}])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 12 * MINUTE)
    (finding,) = urgent_hold.findings(store, SLUG)
    assert finding.summary == "urgent task a has been claimable but unclaimed for 12 minutes"


def test_an_urgent_task_waiting_on_a_release_is_reported(store, monkeypatch):
    from scripts.swarm import release_wait
    from scripts.swarm.health import urgent_hold

    tags = {"/repo": ["v1.2.3"]}
    monkeypatch.setattr(release_wait, "tags", lambda config: tags[config.repo])
    found = doc([task("a", rank="urgent", after_release="v1.2.3"), task("b", rank="urgent", after_release="v1.2.2")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [(f.id, f.evidence) for f in urgent_hold.findings(store, SLUG)] == [
        ("urgent-unclaimable/b", ("it is claimable but remains unclaimed",))
    ]


def held_tick_env(env):
    store, ledger, rt = env
    run("sw", "create", "--repo", "/repo")
    ledger.phases = [{"id": "p1", "depends_on": []}, {"id": "p2", "title": "later", "depends_on": ["p1"]}]
    ledger.rows["t1"].update(phase="p2", rank="urgent", title="fix quota")
    return store, ledger, rt


def test_the_tick_records_an_urgent_task_its_phase_holds(env):
    from scripts.swarm import cli
    from scripts.swarm.health import urgent_hold
    from tests.swarm.test_delivery import FakeHerdr

    store, ledger, rt = held_tick_env(env)
    cli.run_tick(store, "sw", ledger, rt, FakeHerdr({}))
    held = urgent_hold.read(store, "sw")["tasks"]
    assert {task_id: row["why"] for task_id, row in held.items()} == {
        "t1": "its phase later is waiting on an earlier phase"
    }


def test_the_tick_hands_an_urgent_hold_past_ten_minutes_to_the_findings_pass(env, monkeypatch):
    from scripts.swarm import cli
    from tests.swarm.test_delivery import FakeHerdr

    store, ledger, rt = held_tick_env(env)
    clock = [1_000_000]
    monkeypatch.setattr(cli, "now_ms", lambda: clock[0])
    shown, real = [], cli.ledger_events.findings_pass

    def spy(inbox, store, slug, found, doc=None):
        shown.append([row["id"] for row in found])
        return real(inbox, store, slug, found, doc)

    monkeypatch.setattr(cli.ledger_events, "findings_pass", spy)
    cli.run_tick(store, "sw", ledger, rt, FakeHerdr({}))
    clock[0] += 600_001
    cli.run_tick(store, "sw", ledger, rt, FakeHerdr({}))
    assert "urgent-unclaimable/t1" not in shown[0]
    assert "urgent-unclaimable/t1" not in shown[-1]


def judged_status(store, monkeypatch, found, at):
    from scripts.swarm import status

    monkeypatch.setattr(status, "now_ms", lambda: at)
    rows = status.findings(store, SLUG, store.config(SLUG), found["tasks"], [])
    return [row["id"] for row in rows if row["kind"] == "urgent unclaimable"]


def test_a_judged_urgent_finding_does_not_return_on_unclaimed_minutes_alone(store, monkeypatch):
    from scripts.swarm import status
    from scripts.swarm.health import urgent_hold

    found = doc([task("a", rank="urgent")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert judged_status(store, monkeypatch, found, 11 * MINUTE) == ["urgent-unclaimable/a"]
    status.verdict_store(store, SLUG).judge("urgent-unclaimable/a", "established", "known", "master", 11 * MINUTE)
    for minute in (80, 200, 400):
        urgent_hold.observe(store, SLUG, found, minute * MINUTE)
        assert judged_status(store, monkeypatch, found, minute * MINUTE) == []


def test_a_judged_urgent_finding_returns_when_the_task_is_claimed_then_unclaimed_again(store, monkeypatch):
    from scripts.swarm import status
    from scripts.swarm.health import urgent_hold

    found = doc([task("a", rank="urgent")])
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 150 * MINUTE)
    assert judged_status(store, monkeypatch, found, 150 * MINUTE) == ["urgent-unclaimable/a"]
    status.verdict_store(store, SLUG).judge("urgent-unclaimable/a", "established", "known", "master", 150 * MINUTE)
    urgent_hold.observe(store, SLUG, doc([task("a", rank="urgent", state="claimed")]), 155 * MINUTE)
    urgent_hold.observe(store, SLUG, found, 160 * MINUTE)
    urgent_hold.observe(store, SLUG, found, 230 * MINUTE)
    assert judged_status(store, monkeypatch, found, 230 * MINUTE) == ["urgent-unclaimable/a"]


def test_a_doctor_fix_task_under_a_focus_elsewhere_is_recorded_as_claimable(store: RedisStore) -> None:
    from scripts.doctor import loop, priming
    from scripts.swarm.health import urgent_hold

    store.update(SLUG, template=priming.TEMPLATE)
    found = doc(
        [task("fix", phase=loop.FIX_PHASE, rank="urgent"), task("plain", rank="urgent"), task("c", lane="ci")],
        freezes=[{"verb": "focus", "target": "lane:ci"}],
    )
    found["phases"] = [
        {"id": "p1", "title": "build", "depends_on": []},
        {"id": loop.FIX_PHASE, "title": "fix", "depends_on": []},
    ]
    urgent_hold.observe(store, SLUG, found, 0)
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["fix"]["why"] is False
    assert rows["plain"]["why"] == "a focus elsewhere holds it"
