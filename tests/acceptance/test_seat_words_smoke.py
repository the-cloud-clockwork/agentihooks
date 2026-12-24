"""The live run of the master's seat words: how it judges each stage, whom it tells, when a hive starts it and what the
fresh session check reads. No session, herdr or store server runs here."""

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.quick import paths, registry
from scripts.quick.layout import MASTER
from scripts.swarm import fresh_proof, idle
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


class Scene(smoke.Master):
    """A master on a clock of its own whose hooks and swarm behave as told; ``wrong`` names what goes wrong."""

    handoff = "hand off"

    def __init__(self, monkeypatch: pytest.MonkeyPatch, wrong: str = "") -> None:
        self.now, self.wrong = 1_000.0, wrong
        self.moments: dict[str, str] = {}
        self.ends_at = float("inf")
        self.rig: Any = SimpleNamespace(types=self._types, screen=lambda: smoke.ANSWER)
        clock = SimpleNamespace(time=lambda: self.now, monotonic=lambda: self.now, sleep=self._sleep)
        monkeypatch.setattr(smoke, "time", clock)
        monkeypatch.setattr(smoke, "alive", lambda pid: self.now < self.ends_at)

    def _sleep(self, seconds: float) -> None:
        self.now += seconds

    def _keep(self, moment: str, word: str = "") -> None:
        self.moments[moment] = f"{int(self.now * 1000)}{word}"

    def _types(self, words: str) -> float:
        self._keep("typed")
        if words == smoke.GOING:
            self._keep("word", f" {idle.KEEP}")
            if self.wrong == "keep going is ignored":
                self.ends_at = self.now + 305
        elif words == smoke.HANDOFF:
            self._keep("word", f" {idle.HANDOFF}")
            self.ends_at = self.now + {"it leaves early": 100, "it never leaves": 1e9}.get(self.wrong, 310)
        elif self.handoff in words and self.wrong != "no handoff":
            self._keep("handed")
        self._keep("answered")
        return self.now

    def seat(self) -> None:
        self.now += 30

    def kept(self, moment: str) -> str:
        return self.moments.get(moment, "")

    def successor(self) -> str:
        return "next" if self.now > self.ends_at + 20 and self.wrong != "nobody follows" else ""

    def listed(self) -> bool:
        return self.wrong != "keep going leaves it finished" or idle.KEEP not in self.kept("word")

    def seated(self) -> tuple[str, str, dict[str, str]]:
        return "master", "sid", {}

    def limit(self) -> dict[str, Any]:
        if self.successor():
            planted: dict[str, dict[str, Any]] = {
                "it inherits keep going": {"going": True},
                "it inherits the lifted limit": {"at": False},
                "it starts under a lower limit": {"below": True},
                "its session is never known": {"session": ""},
            }
            return {"session": "new", "going": False, "below": False, "at": True, **planted.get(self.wrong, {})}
        lifted = self.wrong != "keep going lifts nothing"
        return {"session": "old", "going": lifted, "below": False, "at": not lifted}


def _run(monkeypatch: pytest.MonkeyPatch, wrong: str = "") -> smoke.Play:
    run = smoke.Play(Scene(monkeypatch, wrong), lambda text: None)
    monkeypatch.setattr(run, "process", lambda: 7)
    return run


@pytest.mark.feature("master-seat-words-smoke")
def test_the_live_run_passes_every_stage_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _run(monkeypatch)
    run.run()
    assert list(run.times) == [
        "first master seated",
        "message answered",
        "handoff held",
        "keep going kept",
        "still there after five quiet minutes",
        "handoff word kept",
        "left after five quiet minutes",
        "successor seated",
        "successor under the normal context limit",
    ]
    assert run.times["still there after five quiet minutes"] - run.times["keep going kept"] >= 300
    assert run.times["left after five quiet minutes"] - run.times["handoff word kept"] >= 300


@pytest.mark.parametrize(
    ("wrong", "stage"),
    [
        ("no handoff", "handoff held"),
        ("keep going is ignored", "still there after five quiet minutes"),
        ("it leaves early", "left after five quiet minutes"),
        ("it never leaves", "left after five quiet minutes"),
        ("nobody follows", "successor seated"),
        ("keep going lifts nothing", "keep going kept"),
        ("keep going leaves it finished", "keep going kept"),
        ("it inherits keep going", "successor under the normal context limit"),
        ("it inherits the lifted limit", "successor under the normal context limit"),
        ("it starts under a lower limit", "successor under the normal context limit"),
        ("its session is never known", "successor under the normal context limit"),
    ],
)
@pytest.mark.feature("master-seat-words-smoke")
def test_the_live_run_is_red_at_the_stage_that_does_not_come(
    monkeypatch: pytest.MonkeyPatch, wrong: str, stage: str
) -> None:
    run = _run(monkeypatch, wrong)
    with pytest.raises(smoke.Red):
        run.run()
    assert run.stage == stage


@pytest.mark.parametrize(
    ("window", "going", "refused"), [("", False, True), ("old", False, True), ("new", True, False)]
)
@pytest.mark.feature("master-seat-words-smoke")
def test_the_probe_reads_the_limit_of_the_session_in_the_seat_from_the_real_gate(
    tmp_path: Path, window: str, going: bool, refused: bool
) -> None:
    home, project = tmp_path / "home", tmp_path / "project"
    kept = home / ".agentihooks" / "keep_going"
    for folder in (kept, project):
        folder.mkdir(parents=True)
    if window:
        (kept / f"{window}.on").touch()
    environ = {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "PYTHONPATH": str(smoke.ROOT),
        "PATH": os.environ["PATH"],
    }
    master = smoke.Quick(smoke.Rig(tmp_path, environ, pane="w1:p1"))
    master.folder, master.first = home / "quick-words", "old"
    seat = registry.Seat(1, MASTER, "w1:p1", "claude", master.name, session_id="new", state=registry.READY)
    registry.save(master.folder, registry.Swarm("quick-words", str(project), (seat,)))
    paths.create(master.folder, [MASTER])
    assert master.limit() == {"session": "new", "going": going, "below": False, "at": refused}
    assert not list((home / ".agentihooks" / "context_usage").glob("new.json"))


@pytest.fixture
def store() -> Any:
    from tests.store_double import StoreDouble, StoreServer

    found: Any = RedisStore(StoreDouble(StoreServer()))
    found.create(SwarmConfig("sw", "/repo", max_eng=0, max_ci=0))
    found.update("sw", state="running")
    return found


def _record(**fields: Any) -> dict[str, Any]:
    runs = [{"kind": kind, "passed": True, "stage": ""} for kind in smoke.KINDS]
    return {"code": smoke.digest(), "at": 1, "passed": True, "runs": runs, **fields}


@pytest.mark.feature("master-seat-words-smoke")
def test_a_red_run_is_told_to_the_front_door_and_a_green_one_is_not(store: Any) -> None:
    from scripts.inbox.store import InboxStore

    smoke.report(store, "sw", _record())
    assert not InboxStore(store.redis).pending_items("master@sw")
    red = {"kind": "quick", "passed": False, "stage": "handoff held", "why": "not within 60 s"}
    smoke.report(store, "sw", _record(passed=False, runs=[red]))
    (item,) = InboxStore(store.redis).inbox("master@sw")
    assert "quick master, handoff held: not within 60 s" in item.text


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({}, True),
        ({"passed": False}, False),
        ({"code": "another code"}, False),
        ({"runs": [{"kind": "quick", "passed": True}]}, False),
        (None, False),
    ],
)
@pytest.mark.feature("master-seat-words-smoke")
def test_the_fresh_check_passes_only_on_a_green_run_of_both_kinds_on_this_code(
    store: Any, monkeypatch: pytest.MonkeyPatch, change: dict[str, Any] | None, expected: bool
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda environ=None: store)
    if change is not None:
        store.redis.set(store.key("sw", smoke.KEY), json.dumps(_record(**change)))
    assert fresh_proof.CHECKS["master-seat-words"]() is expected


@pytest.mark.parametrize(("red_at", "expected"), [(1, True), (3, False)])
@pytest.mark.feature("master-seat-words-smoke")
def test_the_fresh_check_reads_the_newest_run_of_this_code_in_any_swarm(
    store: Any, monkeypatch: pytest.MonkeyPatch, red_at: int, expected: bool
) -> None:
    monkeypatch.setattr("scripts.swarm.store.connect", lambda environ=None: store)
    store.create(SwarmConfig("other", "/repo", max_eng=0, max_ci=0))
    store.redis.set(store.key("sw", smoke.KEY), json.dumps(_record(at=2)))
    store.redis.set(store.key("other", smoke.KEY), json.dumps(_record(at=red_at, passed=False)))
    assert fresh_proof.CHECKS["master-seat-words"]() is expected


@pytest.mark.feature("master-seat-words-smoke")
def test_a_red_run_keeps_no_secret_its_screen_or_logs_showed(tmp_path: Path) -> None:
    secret = "ghp_" + "a1B2" * 9
    (tmp_path / "ledger.log").write_text(f"started\nusing {secret}\n")
    rig: Any = SimpleNamespace(folder=tmp_path, screen=lambda: f"ready\n{secret}")
    scene = smoke._scene(rig)
    assert "started" in scene["logs"]["ledger.log"] and "ready" in scene["screen"]
    assert secret not in json.dumps(scene)


@pytest.mark.feature("master-seat-words-smoke")
def test_a_hive_starts_one_run_per_image_and_none_in_a_checkout(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[list[str]] = []
    images = iter(["", "one", "one", "two"])
    monkeypatch.setattr(smoke.subprocess, "Popen", lambda argv, **_: started.append(argv))
    monkeypatch.setattr(smoke.shutil, "which", lambda program: f"/bin/{program}")
    monkeypatch.setattr(smoke, "checked_at", 0.0)
    monkeypatch.setattr(smoke, "image", lambda: next(images))
    answers = [smoke.after_update(store.redis, at) for at in (1_000.0, 1_100.0, 2_000.0, 3_000.0, 4_000.0)]
    assert answers == [False, False, True, False, True]
    assert [argv[-3:] for argv in started] == [["swarm", "sw", "seat-words-smoke"]] * 2


@pytest.mark.feature("master-seat-words-smoke")
def test_an_image_is_named_by_its_installed_files_and_a_checkout_has_none(tmp_path: Path) -> None:
    installed = tmp_path / "agentihooks-1.dist-info" / "RECORD"
    installed.parent.mkdir()
    installed.write_text("one")
    first = smoke.image(tmp_path)
    installed.write_text("two")
    assert first and smoke.image(tmp_path) not in ("", first)
    (tmp_path / ".git").mkdir()
    assert smoke.image(tmp_path) == ""
