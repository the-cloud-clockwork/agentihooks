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
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    saved = RedisStore(StoreDouble())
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
            task("ready", rank="urgent"),
        ]
    )
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/ready"]
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["waiting"]["why"] == "it waits on task dependency"


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_an_urgent_fix_awaiting_its_fresh_check_names_that_wait_and_raises_no_finding(store: RedisStore) -> None:
    from scripts.swarm.health import urgent_hold

    found = doc(
        [
            task("waiting", rank="urgent", awaiting="fresh", fresh_check="probe"),
            task("ready", rank="urgent"),
        ]
    )
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/ready"]
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["waiting"]["why"] == ("it waits for a session started after its release to show its fix check probe")


@pytest.mark.feature("swarm-fix-fresh-session-proof")
def test_the_urgent_fresh_wait_check_fails_once_the_wait_is_unnamed_or_every_task_is_silent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import urgent_fresh_wait
    from scripts.swarm import claim_hold, fresh_proof

    check = fresh_proof.CHECKS["urgent-fresh-wait-named"]
    assert check is urgent_fresh_wait.named
    assert check()
    for answer in ("", "held"):
        with monkeypatch.context() as broken:
            broken.setattr(claim_hold, "urgent", lambda *args, answer=answer: answer)
            assert not check()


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
    assert rows["ready"]["why"] == "no hive has admission room: unnamed hive missing telemetry"
    assert urgent_hold.findings(store, SLUG) == []


@pytest.mark.feature("swarm-urgent-hold-hive-admission")
def test_the_panic_call_reads_each_full_hive_by_its_name_or_as_unnamed_and_never_by_its_id(store: RedisStore) -> None:
    import time

    from scripts.hive import registry
    from scripts.swarm.health import panic_call, urgent_hold

    now = int(time.time() * 1000)
    named, unnamed = "06db8fa06259f56a", "0e6c139894bc3d24"
    registry.update(store.redis, named, ["name=hive-jr63"])
    registry.update(store.redis, unnamed, ["ephemeral=no"])
    for hive in (named, unnamed):
        registry.beat(store.redis, hive, {"heartbeat_at": now, "beat_at": now})
    urgent_hold.observe(store, SLUG, doc([task("ready", rank="urgent")]), now)
    why = urgent_hold.read(store, SLUG)["tasks"]["ready"]["why"]
    lead, _, hives = why.partition(": ")
    assert lead == "no hive has admission room"
    assert sorted(hives.split(", ")) == ["hive-jr63 missing telemetry", "unnamed hive missing telemetry"]
    assert [signal.evidence for signal in panic_call.signals(store, SLUG, now, {})[0]] == [why]


@pytest.mark.feature("swarm-urgent-hold-hive-admission")
def test_the_hold_names_check_fails_once_the_reason_prints_an_id_or_drops_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks import urgent_hold_names
    from scripts.hive import admission, hive_names
    from scripts.swarm import fresh_proof

    check = fresh_proof.CHECKS["urgent-hold-hive-names"]
    assert check is urgent_hold_names.named
    assert check()
    with monkeypatch.context() as broken:
        broken.setattr(hive_names, "called", lambda client, record: f"hive {record['id']}")
        assert not check()
    with monkeypatch.context() as broken:
        broken.setattr(admission, "category", lambda refusal: "")
        assert not check()


FULL_CPU = {"id": "a", "name": "hive-jr63", "room": 0, "refusal": "cpu: five minute load 7.00 on 8 CPUs, fits 0 more"}
FULL_AGENTS = {
    "id": "b",
    "name": "hive-k7m2",
    "room": 0,
    "refusal": "max agents: 6 of 6 agents on the hive, fits 0 more",
}
SPARE = {"id": "b", "room": 1, "refusal": ""}


@pytest.mark.feature("swarm-urgent-hold-hive-admission")
@pytest.mark.parametrize(
    ("hives", "refused", "why"),
    [
        ([FULL_CPU, FULL_AGENTS], {}, "no hive has admission room: hive-jr63 cpu, hive-k7m2 max agents"),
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
    assert held["ready"]["why"] == "no hive has admission room: hive-jr63 cpu"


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
        ]
    )
    urgent_hold.observe(store, SLUG, found, 0)
    urgent_hold.observe(store, SLUG, found, 11 * MINUTE)
    assert [finding.id for finding in urgent_hold.findings(store, SLUG)] == ["urgent-unclaimable/stackable"]
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["parked"]["why"] == "it waits on task dependency"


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


def test_a_focus_elsewhere_holds_a_normal_task_and_an_urgent_one_only_while_it_has_open_work():
    focus = [{"verb": "focus", "target": "lane:ci", "by": "operator"}]
    work = task("c", lane="ci")
    assert hold(doc([task("a"), work], freezes=focus), "a") == "a focus elsewhere holds it"
    assert hold(doc([task("a", rank="urgent"), work], freezes=focus), "a") == "a focus elsewhere holds it"
    assert hold(doc([task("a", rank="urgent"), {**work, "state": "done"}], freezes=focus), "a") == ""


def test_a_task_with_an_open_dependency_names_it():
    found = doc([task("a"), task("b", depends_on=["a"]), task("c", state="done"), task("d", depends_on=["c"])])
    assert hold(found, "b") == "it waits on task a"
    assert hold(found, "d") == ""


def test_the_tick_ready_check_agrees_with_the_hold():
    from scripts.swarm import readiness
    from scripts.swarm_ledger.repository import hierarchy

    found = doc([task("a"), task("b", depends_on=["a"]), task("c", state="claimed"), task("d", out_of_scope=True)])
    rows = {t["id"]: t for t in found["tasks"]}
    graph = hierarchy.project(found)[0]
    assert [t for t in rows if readiness.ready(rows[t], rows, found, graph, "")] == ["a"]


def test_an_urgent_claimable_task_unclaimed_ten_minutes_raises_a_finding(store):
    from scripts.swarm.health import urgent_hold

    found = doc([task("a", rank="urgent"), task("b", rank="urgent", depends_on=["a"])])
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


def test_only_the_open_dependencies_are_named():
    found = doc([task("a", state="done"), task("b"), task("c", depends_on=["a", "b"])])
    assert hold(found, "c") == "it waits on task b"


def test_a_dependency_missing_from_the_ledger_is_named_as_open():
    assert hold(doc([task("c", depends_on=["gone"])]), "c") == "it waits on task gone"


def test_an_urgent_wait_resets_the_unclaimed_clock(store):
    from scripts.swarm.health import urgent_hold

    ready = doc([task("a", rank="urgent")])
    held = doc([task("dependency"), task("a", rank="urgent", depends_on=["dependency"])])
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
    found["phases"][1]["out_of_scope"] = True
    assert hold(found, "a") == "its phase p2 is out of scope"


def test_a_task_waiting_on_several_tasks_names_each_once_parked_first():
    found = doc([task("a"), task("b"), task("c", depends_on=["a", "b"], parked_on=["b"])])
    assert hold(found, "c") == "it waits on tasks b, a"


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
    ledger.rows["t1"].update(depends_on=["t2"], rank="urgent", title="fix quota")
    return store, ledger, rt


def test_the_tick_records_an_urgent_task_its_phase_holds(env):
    from scripts.swarm import cli
    from scripts.swarm.health import urgent_hold
    from tests.swarm.test_delivery import FakeHerdr

    store, ledger, rt = held_tick_env(env)
    cli.run_tick(store, "sw", ledger, rt, FakeHerdr({}))
    held = urgent_hold.read(store, "sw")["tasks"]
    assert {task_id: row["why"] for task_id, row in held.items()} == {"t1": "it waits on task t2"}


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
        freezes=[{"verb": "focus", "target": "lane:ci", "by": "operator"}],
    )
    found["phases"] = [
        {"id": "p1", "title": "build", "depends_on": []},
        {"id": loop.FIX_PHASE, "title": "fix", "depends_on": []},
    ]
    urgent_hold.observe(store, SLUG, found, 0)
    rows = urgent_hold.read(store, SLUG)["tasks"]
    assert rows["fix"]["why"] is False
    assert rows["plain"]["why"] == "a focus elsewhere holds it"
