"""The live run of a cut master start: how it judges each stage and what it reads of the store. No session, herdr, hive
daemon or store server runs here."""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import hand_start_smoke as cut
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
STARTED, LOCK_ENDS, BEAT, TICK = 1_000, 300.0, 15, 25
BARE: dict[str, Any] = {
    "name": "master@5ea700-0001",
    "seat": f"master@{cut.SLUG}",
    **dict.fromkeys(cut.RECORDED, ""),
    "state": "starting",
    "started_at": STARTED,
    "launched_at": 0,
}
WHOLE = {
    **BARE,
    "state": "working",
    "harness": "claude",
    "model": "sonnet",
    "effort": "medium",
    "hive": cut.HIVE,
    "pane_id": "w1:p2",
    "execution_id": "exe-1",
    "launched_at": STARTED,
}
SLAVE = {**WHOLE, "name": "slave@5ea700-0001", "seat": f"slave@{cut.SLUG}", "state": "launching"}


class Scene(cut.Swarm):
    """A swarm on a clock of its own: the lock ends, the next hive round completes the record and the tick after it
    seats the slave; ``wrong`` names what goes wrong."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, wrong: str = "") -> None:
        self.now, self.wrong = 0.0, wrong
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now, sleep=self._sleep)
        monkeypatch.setattr(cut, "time", clock)
        monkeypatch.setattr(smoke, "time", clock)
        late = {"one round late": 2, "never": 10**6}
        self.whole_at = (LOCK_ENDS // BEAT + 1 + late.get(wrong.partition(": ")[2], 0)) * BEAT
        self.slave_at = (self.whole_at // TICK + 2) * TICK
        if wrong == "the launch wins":
            self.whole_at = 0
        if wrong == "the lock is ignored":
            self.whole_at = 100
        if wrong == "no slave comes":
            self.slave_at = 10**9

    def _sleep(self, seconds: float) -> None:
        self.now += seconds

    def cut(self) -> None:
        self.now += 20

    def ticks(self) -> int:
        return int(self.now // TICK)

    def seen(self) -> dict[str, Any]:
        self.now += 1
        whole, seated = self.now >= self.whole_at, self.now >= self.slave_at
        masters = [dict(WHOLE if whole else BARE)]
        if whole and self.wrong == "another launch writes it":
            masters[0]["launched_at"] = STARTED + 5
        if whole and self.wrong == "no effort is written":
            masters[0]["effort"] = ""
        if seated and self.wrong == "a second master comes":
            masters.append({**WHOLE, "name": "master@5ea700-0002"})
        if seated and self.wrong == "the hive is lost":
            masters[0]["hive"] = ""
        slaves = [dict(SLAVE)] if seated else []
        if slaves and self.wrong == "the slave has no pane":
            slaves[0]["pane_id"] = ""
        page = {cut.HIVE: len(masters) + len(slaves)}
        if seated and self.wrong == "the page names another hive":
            page = {cut.HIVE: 1, "worker-9": 1}
        return {
            "locked": self.now < LOCK_ENDS,
            "round": 0 if self.wrong == "the hive hangs: never" else int(self.now // BEAT),
            "page": page,
            "master": masters,
            "slave": slaves,
        }


def _run(monkeypatch: pytest.MonkeyPatch, wrong: str = "") -> cut.Play:
    return cut.Play(Scene(monkeypatch, wrong), lambda text: None)


@pytest.mark.feature("hand-started-master-smoke")
def test_the_live_run_passes_every_stage_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(monkeypatch)
    run.run()
    assert list(run.times) == [
        "start cut",
        "lock of the cut launch ended",
        "record whole",
        "slave seated",
        "still whole two rounds later",
    ]
    assert run.times["still whole two rounds later"] - run.times["slave seated"] >= TICK
    assert run.stage == ""


@pytest.mark.parametrize(
    ("wrong", "stage"),
    [
        ("the launch wins", "start cut"),
        ("the lock is ignored", "lock of the cut launch ended"),
        ("the record comes: one round late", "record whole"),
        ("the record comes: never", "record whole"),
        ("the hive hangs: never", "record whole"),
        ("no effort is written", "record whole"),
        ("another launch writes it", "record whole"),
        ("no slave comes", "slave seated"),
        ("the slave has no pane", "still whole two rounds later"),
        ("a second master comes", "still whole two rounds later"),
        ("the hive is lost", "still whole two rounds later"),
        ("the page names another hive", "still whole two rounds later"),
    ],
)
@pytest.mark.feature("hand-started-master-smoke")
def test_the_live_run_is_red_at_the_stage_that_does_not_come(
    monkeypatch: pytest.MonkeyPatch, wrong: str, stage: str
) -> None:
    run = _run(monkeypatch, wrong)
    with pytest.raises(smoke.Red):
        run.run()
    assert run.stage == stage


@pytest.mark.feature("hand-started-master-smoke")
def test_a_look_reads_the_lock_the_round_the_records_and_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import time

    from scripts.hive import registry, reports
    from scripts.swarm import master_lock
    from tests.store_double import StoreDouble, StoreServer

    monkeypatch.setenv("SWARM_HIVE_ID", cut.HIVE)
    store: Any = RedisStore(StoreDouble(StoreServer()))
    store.create(SwarmConfig(cut.SLUG, "/repo", max_eng=0, max_ci=0))
    registry.beat(store.redis, cut.HIVE, {"heartbeat_at": int(time.time() * 1000)}, None)
    name = store.next_name(cut.SLUG, "master")
    store.put_agent(cut.SLUG, AgentRecord(name, "master", "master", started_at=STARTED, state="starting"))
    store.redis.set(reports.key(cut.HIVE), json.dumps({"observed_at": 7}))
    with master_lock.held(store, cut.SLUG, "master up"):
        held = cut.look(store, cut.SLUG)
    free = cut.look(store, cut.SLUG)
    assert (held["locked"], free["locked"], free["round"]) == (True, False, 7)
    assert [(one["name"], one["state"], one["harness"]) for one in free["master"]] == [(name, "starting", "")]
    assert free["slave"] == [] and free["page"] == {cut.HIVE: 1}


@pytest.mark.feature("hand-started-master-smoke")
def test_the_throwaway_computer_gets_no_mail_brain_or_secret_store_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[dict[str, str]] = []

    def computer(kind: str, base: dict[str, str]) -> Any:
        given.append(base)
        raise smoke.Red(f"stop here {leaked}")

    monkeypatch.setattr(smoke, "computer", computer)
    leaked, said = "ghp_" + "a1B2" * 9, list[str]()
    withheld = (
        "SMTP_SERVER",
        "SENDER_EMAIL",
        "BRAIN_URL",
        "OPENBAO_TOKEN",
        "REDIS_URL",
        "AH_CC_TOKEN_a",
        "AWS_PROFILE",
    )
    base = {"PATH": "/bin", "AH_CX_TOKEN_a": "quota", **dict.fromkeys(withheld, "live")}
    record = cut.play(base, said.append)
    assert given == [{"PATH": "/bin", "AH_CX_TOKEN_a": "quota"}]
    assert (record["passed"], record["stage"], record["why"][:9]) == (False, "throwaway computer", "stop here")
    assert leaked not in record["why"] + "".join(said)


@pytest.mark.feature("hand-started-master-smoke")
def test_the_store_program_gets_no_secret_store_setting_or_quota_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[dict[str, str]] = []

    def serve(rig: smoke.Rig, name: str, *_command: str, environ: dict[str, str] | None = None) -> None:
        given.append({"started": name, **(rig.environ if environ is None else environ)})
        raise smoke.Red("stop here")

    monkeypatch.setattr(smoke.Rig, "serve", serve)
    for name in ("OPENBAO_URL", "OPENBAO_TOKEN", "AH_CC_TOKEN_a", "AH_CX_TOKEN_a"):
        monkeypatch.setenv(name, "live")
    with pytest.raises(smoke.Red, match="stop here"):
        cut.Live(smoke.Rig(tmp_path, smoke._environ(tmp_path, {"PATH": "/bin"}))).ground()
    (seen,) = given
    assert seen["started"] == "store"
    assert not [name for name in seen if name.startswith(("OPENBAO", "AH_C"))]
    assert (seen["HOME"], seen["PATH"]) == (os.environ["HOME"], os.environ["PATH"])


@pytest.mark.feature("hand-started-master-smoke")
def test_the_cut_ends_only_the_command_and_only_once_its_session_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal

    killed: list[tuple[int, int]] = []
    started: list[str] = []
    ended: list[int | None] = [None]
    rig: Any = SimpleNamespace(folder=tmp_path, environ={"HOME": "/h"}, started=[])

    def serve(name: str, *args: str, **_kwargs: Any) -> None:
        started.append(" ".join((name, *args[1:])) if name == "master-up" else name)
        pid = 41 if name == "master-up" else 40
        rig.started.append(SimpleNamespace(pid=pid, poll=lambda: ended[0], wait=lambda: None))

    rig.serve = serve
    serve("hive")
    monkeypatch.setattr(cut.os, "kill", lambda pid, sent: killed.append((pid, sent)))
    live = cut.Live(rig)
    answers = iter([False, True])
    monkeypatch.setattr(live, "_session", lambda: next(answers))
    live.cut()
    assert killed == [(41, signal.SIGKILL)]
    assert started == ["hive", f"master-up swarm {cut.SLUG} master up --new", "tick"]
    ended[0] = 0
    with pytest.raises(smoke.Red, match="ended before its session"):
        live.cut()
    assert len(killed) == 1


@pytest.mark.feature("hand-started-master-smoke")
def test_the_codex_home_holds_the_hooks_a_seat_is_checked_for(tmp_path: Path) -> None:
    from scripts.swarm import live_binding

    home = tmp_path / ".codex"
    cut.Live.hooks(home)
    assert not live_binding.hooks(home, "codex")
    (home / "config.toml").write_text("[features]\nhooks = true\n")
    assert live_binding.hooks(home, "codex")


@pytest.mark.parametrize(
    ("argv", "home", "name", "found"),
    [
        (("codex", "--no-daemon", "the first prompt"), "/h", "master@5ea700-0001", True),
        (("codex", "exec", "hello"), "/h", "master@5ea700-0001", False),
        (("codex", "login", "status"), "/h", "master@5ea700-0001", False),
        (("codex", "--no-daemon"), "/live", "master@323133-0001", False),
        (("codex", "--no-daemon"), "/h", "slave@5ea700-0001", False),
        (("python", "-m", "scripts.init_agent", "--agent", "codex"), "/h", "master@5ea700-0001", False),
    ],
)
@pytest.mark.feature("hand-started-master-smoke")
def test_only_a_master_session_of_this_computer_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...], home: str, name: str, found: bool
) -> None:
    from hooks import proc
    from scripts import terminate_agent

    rig: Any = SimpleNamespace(folder=tmp_path, environ={"HOME": "/h"}, started=[])
    monkeypatch.setattr(proc, "processes", lambda: {7: proc.Process(7, 1, 7, 7, 1, "S", argv[0], argv)})
    monkeypatch.setattr(terminate_agent, "agent_environ", lambda pid, keys: (home, name))
    assert cut.Live(rig)._session() is found
