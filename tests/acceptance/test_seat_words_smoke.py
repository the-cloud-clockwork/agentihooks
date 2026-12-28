"""The live run of the master's seat words: how it judges each stage, whom it tells, when a hive starts it and what the
fresh session check reads. No session, herdr or store server runs here."""

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import master_claude_login as login
from scripts import openbao_kv
from scripts.quick import paths, registry
from scripts.quick.layout import MASTER
from scripts.swarm import fresh_proof, idle, readable_swarms
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.store import PREFIX, AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
LEAVES_AFTER_S = {"it leaves early": 100, "it leaves one reading early": 275, "it never leaves": 1e9}


class Scene(smoke.Master):
    """A master on a clock of its own whose hooks and swarm behave as told; ``wrong`` names what goes wrong."""

    handoff = "hand off"

    def __init__(self, monkeypatch: pytest.MonkeyPatch, wrong: str = "") -> None:
        self.now, self.wrong = 1_000.0, wrong
        self.moments: dict[str, str] = {}
        self.ends_at = float("inf")
        self.rig: Any = SimpleNamespace(
            types=self._types, writes=self._writes, clears=self._clears, screen=lambda: smoke.ANSWER
        )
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
            self.ends_at = self.now + 310
        elif self.handoff in words and self.wrong != "no handoff":
            self._keep("handed")
        self._keep("answered")
        return self.now

    def _writes(self, words: str) -> None:
        if self.wrong != "unsent text holds nothing":
            self.ends_at = float("inf")

    def _clears(self) -> float:
        self.ends_at = self.now + LEAVES_AFTER_S.get(self.wrong, 310)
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
                "the successor runs on a quota token": {"quota": True},
            }
            clean = {"session": "new", "quota": False, "going": False, "below": False, "at": True}
            return {**clean, **planted.get(self.wrong, {})}
        lifted = self.wrong != "keep going lifts nothing"
        quota = self.wrong == "it runs on a quota token"
        return {"session": "old", "quota": quota, "going": lifted, "below": False, "at": not lifted}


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
        "still there with unsent text",
        "left after five quiet minutes",
        "successor seated",
        "successor under the normal context limit",
    ]
    assert run.times["still there after five quiet minutes"] - run.times["keep going kept"] >= 300
    assert run.times["still there with unsent text"] - run.times["handoff word kept"] >= 300
    assert run.times["left after five quiet minutes"] - run.times["still there with unsent text"] >= 300


@pytest.mark.feature("master-hold-counts-from-its-answer")
def test_the_live_run_waits_as_long_as_the_hold_lasts(monkeypatch: pytest.MonkeyPatch) -> None:
    scene = Scene(monkeypatch, "")
    scene._keep("typed")
    typed = scene.now
    scene.now += 40
    scene._keep("answered")
    assert scene.released() == pytest.approx(typed + 340, abs=0.01)
    scene.moments["phone"] = scene.moments["typed"]
    assert scene.released() == pytest.approx(typed + 940, abs=0.01)
    scene.moments["word"] = f"{scene.moments['typed']} {idle.HANDOFF}"
    assert scene.released() == pytest.approx(typed + 300, abs=0.01)


@pytest.mark.parametrize(
    ("wrong", "stage"),
    [
        ("no handoff", "handoff held"),
        ("keep going is ignored", "still there after five quiet minutes"),
        ("unsent text holds nothing", "still there with unsent text"),
        ("it leaves early", "left after five quiet minutes"),
        ("it leaves one reading early", "left after five quiet minutes"),
        ("it never leaves", "left after five quiet minutes"),
        ("nobody follows", "successor seated"),
        ("keep going lifts nothing", "keep going kept"),
        ("keep going leaves it finished", "keep going kept"),
        ("it inherits keep going", "successor under the normal context limit"),
        ("it inherits the lifted limit", "successor under the normal context limit"),
        ("it starts under a lower limit", "successor under the normal context limit"),
        ("its session is never known", "successor under the normal context limit"),
        ("it runs on a quota token", "keep going kept"),
        ("the successor runs on a quota token", "successor under the normal context limit"),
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
    assert master.limit() == {"session": "new", "quota": False, "going": going, "below": False, "at": refused}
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


@pytest.fixture
def hive(store: Any, monkeypatch: pytest.MonkeyPatch) -> Callable[[], bool]:
    """One check of a hive that runs on the image "one": whether it started the live run."""
    monkeypatch.setattr(smoke.subprocess, "Popen", lambda *_, **__: None)
    monkeypatch.setattr(smoke.shutil, "which", lambda program: f"/bin/{program}")
    monkeypatch.setattr(smoke, "image", lambda: "one")

    def checks() -> bool:
        monkeypatch.setattr(smoke, "checked_at", 0.0)
        return smoke.after_update(store.redis, 1_000.0)

    return checks


def _running(store: Any, slug: str) -> None:
    store.create(SwarmConfig(slug, "/repo", max_eng=0, max_ci=0))
    store.update(slug, state="running")


@pytest.mark.feature("hive-starts-beside-unreadable-swarm")
def test_a_swarm_without_settings_holds_no_run_of_the_others(
    store: Any, hive: Callable[[], bool], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(readable_swarms, "_LEFT_OUT", set())
    store.redis.sadd(f"{PREFIX}:index", "absent")
    assert hive()
    assert capsys.readouterr().err.count("swarm absent left out") == 1
    assert store.slugs() == ["absent", "sw"]


@pytest.mark.feature("master-seat-words-smoke")
def test_two_swarms_on_one_image_play_it_once(store: Any, hive: Callable[[], bool]) -> None:
    assert hive()
    _running(store, "another")
    assert store.slugs()[0] == "another"
    assert not hive()


@pytest.mark.feature("master-seat-words-smoke")
def test_a_claim_no_run_frees_ends_after_its_time_limit(
    hive: Callable[[], bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    began = time.time()
    answers: list[bool] = []
    for passed in (0, 7_199, 7_201):
        monkeypatch.setattr(time, "time", lambda now=began + passed: now)
        answers.append(hive())
    assert answers == [True, False, True]


@pytest.mark.feature("master-seat-words-smoke")
@pytest.mark.parametrize("passed", [True, False])
def test_a_kept_result_ends_the_image_for_thirty_days_from_persistence(
    store: Any, hive: Callable[[], bool], monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    began = time.time()
    monkeypatch.setattr(time, "time", lambda: began)
    assert hive()
    kept = began + 3_600
    monkeypatch.setattr(time, "time", lambda: kept)
    smoke.report(store, "sw", _record(passed=passed, runs=[{"kind": "quick", "passed": passed, "stage": "finished"}]))
    answers: list[bool] = []
    for elapsed in (7_201, 2_591_999, 2_592_001):
        monkeypatch.setattr(time, "time", lambda now=kept + elapsed: now)
        answers.append(hive())
    assert answers == [False, False, True]


@pytest.mark.feature("master-seat-words-smoke")
def test_a_result_that_is_not_kept_leaves_the_image_free_after_two_hours(
    store: Any, hive: Callable[[], bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    began = time.time()
    monkeypatch.setattr(time, "time", lambda: began)
    assert hive()

    def refused(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("not kept")

    with monkeypatch.context() as failed:
        failed.setattr(store.redis, "set", refused)
        failed.setattr(store.redis, "pipeline", refused)
        with pytest.raises(RuntimeError, match="not kept"):
            smoke.report(store, "sw", _record())
    monkeypatch.setattr(time, "time", lambda: began + 7_201)
    assert hive()


@pytest.mark.feature("master-seat-words-smoke")
def test_a_checkout_result_keeps_no_image_claim(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(smoke, "image", lambda: "")
    smoke.report(store, "sw", _record())
    assert store.redis.get(smoke.claim(store, "")) is None


@pytest.mark.feature("master-seat-words-smoke")
@pytest.mark.parametrize("passed", [True, False])
def test_a_refused_run_of_the_same_swarm_leaves_a_kept_result_claim(
    store: Any, hive: Callable[[], bool], monkeypatch: pytest.MonkeyPatch, passed: bool
) -> None:
    from argparse import Namespace

    assert hive()
    smoke.report(store, "sw", _record(passed=passed, runs=[{"kind": "quick", "passed": passed, "stage": "finished"}]))

    def refused(*args: Any, **kwargs: Any) -> None:
        raise smoke.Refused("no login is free")

    monkeypatch.setattr(smoke, "lent", refused)
    smoke.command(store, Namespace(slug="sw", kind=None))
    assert not hive()


@pytest.mark.feature("master-seat-words-smoke")
def test_a_kept_result_cannot_lose_retention_between_separate_store_writes(
    store: Any, hive: Callable[[], bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    began = time.time()
    monkeypatch.setattr(time, "time", lambda: began)
    assert hive()
    original = store.redis.set

    def interrupted(key: str, *args: Any, **kwargs: Any) -> Any:
        if key == smoke.claim(store, "one"):
            raise RuntimeError("connection lost after result write")
        return original(key, *args, **kwargs)

    with monkeypatch.context() as failed:
        failed.setattr(store.redis, "set", interrupted)
        with contextlib.suppress(RuntimeError):
            smoke.report(store, "sw", _record())
    assert store.redis.get(store.key("sw", smoke.KEY)) is not None
    monkeypatch.setattr(time, "time", lambda: began + 7_201)
    assert not hive()


@pytest.mark.feature("master-seat-words-smoke")
def test_a_refused_run_of_another_swarm_leaves_the_claim(
    store: Any,
    hive: Callable[[], bool],
    kept: dict[str, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from argparse import Namespace

    for name, value in HIVE.items():
        monkeypatch.setenv(name, value)
    assert hive()
    _running(store, "another")
    smoke.command(store, Namespace(slug="another", kind=None))
    assert smoke.NO_LOGIN in capsys.readouterr().out
    assert not hive()


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What a machine with no nats-server of its own asks for; the answer is a small archive pinned for this test."""
    name = f"nats-server-{smoke.NATS_RELEASE}-linux-amd64"
    program = b"the pinned server"
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        entry = tarfile.TarInfo(f"{name}/nats-server")
        entry.size = len(program)
        archive.addfile(entry, io.BytesIO(program))
    asked: list[str] = []

    def answer(url: str, timeout: float) -> io.BytesIO:
        asked.append(url)
        return io.BytesIO(packed.getvalue())

    monkeypatch.setattr(smoke.shutil, "which", lambda program: None)
    monkeypatch.setattr(smoke.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(smoke.urllib.request, "urlopen", answer)
    monkeypatch.setitem(smoke.NATS_BUILDS, "x86_64", ("amd64", hashlib.sha256(packed.getvalue()).hexdigest()))
    return asked


@pytest.mark.feature("master-seat-words-smoke")
def test_a_machine_without_a_nats_server_fetches_the_pinned_one(tmp_path: Path, fetched: list[str]) -> None:
    found = Path(smoke.nats_binary(tmp_path))
    release = smoke.NATS_RELEASE
    assert fetched == [f"{smoke.NATS_DOWNLOADS}/{release}/nats-server-{release}-linux-amd64.tar.gz"]
    assert found == tmp_path / "nats-server" and found.read_bytes() == b"the pinned server"
    assert os.access(found, os.X_OK)


@pytest.mark.feature("master-seat-words-smoke")
def test_a_fetched_server_that_is_not_the_pinned_one_never_runs(
    tmp_path: Path, fetched: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(smoke.NATS_BUILDS, "x86_64", ("amd64", "0" * 64))
    with pytest.raises(smoke.Red, match="not the pinned one"):
        smoke.nats_binary(tmp_path)
    assert not (tmp_path / "nats-server").exists()


@pytest.mark.feature("master-seat-words-smoke")
def test_an_installed_nats_server_is_used_and_nothing_is_fetched(
    tmp_path: Path, fetched: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(smoke.shutil, "which", lambda program: f"/bin/{program}")
    assert smoke.nats_binary(tmp_path) == "/bin/nats-server" and fetched == []


@pytest.mark.feature("master-seat-words-smoke")
def test_the_live_run_and_github_pin_the_same_nats_server() -> None:
    action = Path(__file__).resolve().parents[2] / ".github/actions/nats-server/action.yml"
    pinned = action.read_text(encoding="utf-8")
    assert f"NATS_SERVER_RELEASE: {smoke.NATS_RELEASE}\n" in pinned
    for build, digest in smoke.NATS_BUILDS.values():
        assert f"NATS_SERVER_SHA256_{build.upper()}: {digest}\n" in pinned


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


HOUR_MS = 3_600_000
HIVE = {
    "OPENBAO_URL": "https://store.invalid",
    "OPENBAO_TOKEN": "t",
    "AH_CC_TOKEN_worker": "w",
    "PATH": os.environ["PATH"],
}


def _stored(left_ms: float, name: str = "master", **grant: Any) -> dict[str, str]:
    """A login as the secret store keeps it, valid for ``left_ms`` after the test's own now."""
    held = {"accessToken": name, "refreshToken": "renews", "refreshTokenExpiresAt": 9, "expiresAt": int(left_ms)}
    account = {"emailAddress": f"{name}@example.com"}
    return {"grant": json.dumps({**held, **grant}), "account": json.dumps(account), "epoch": "7", "generation": "5"}


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict[str, str]]:
    """The records of the secret store; every write to it lands here."""
    records: dict[str, dict[str, str]] = {}

    def merge(_bao: Any, path: str, entries: dict[str, str], _stale: Any = ()) -> int:
        records[path] = {**records.get(path, {}), **entries}
        return len(records[path])

    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (dict(records.get(path, {})), 1))
    monkeypatch.setattr(openbao_kv, "merge", merge)
    return records


@pytest.mark.parametrize(("kind", "tokens"), [("normal", ["AH_CC_TOKEN_worker"]), ("quick", [])])
@pytest.mark.feature("master-seat-words-smoke")
def test_the_throwaway_computer_reaches_no_secret_store_and_carries_no_master_login_setting(
    tmp_path: Path, kind: str, tokens: list[str]
) -> None:
    environ = smoke._environ(tmp_path, HIVE, kind)
    assert openbao_kv.from_env(HIVE) is not None
    assert openbao_kv.from_env(environ) is None
    assert not [name for name in environ if name.startswith(("OPENBAO", "AGENTIHOOKS_MASTER"))]
    assert [name for name in environ if name.startswith("AH_CC_TOKEN_")] == tokens


@pytest.mark.feature("master-seat-words-smoke")
def test_the_store_program_of_the_ledger_half_gets_no_secret_store_setting_or_quota_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[tuple[str, dict[str, str]]] = []

    def serve(rig: smoke.Rig, name: str, *_command: str, environ: dict[str, str] | None = None) -> None:
        given.append((name, dict(rig.environ if environ is None else environ)))
        raise smoke.Red("stop here")

    monkeypatch.setattr(smoke.Rig, "serve", serve)
    for name, value in {**HIVE, "AH_CX_TOKEN_worker": "x"}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(smoke.Red, match="stop here"):
        smoke.Ledger(smoke.Rig(tmp_path, smoke._environ(tmp_path, HIVE, "normal"))).seat()
    ((name, seen),) = given
    assert name == "store"
    assert not [name for name in seen if name.startswith(("OPENBAO", "AGENTIHOOKS_MASTER", "AH_C"))]
    assert (seen["HOME"], seen["PATH"]) == (os.environ["HOME"], os.environ["PATH"])


@pytest.mark.feature("master-seat-words-smoke")
def test_the_seeded_login_is_the_longest_valid_one_without_the_part_that_renews_it(
    kept: dict[str, dict[str, str]],
) -> None:
    kept[login.creds(1)] = _stored(2 * HOUR_MS)
    kept[login.creds(2)] = _stored(5 * HOUR_MS, "other")
    assert smoke.seeds(HIVE, 0.0)[0].login == {
        login.GRANT: {"accessToken": "other", "expiresAt": 5 * HOUR_MS},
        login.ACCOUNT: {"emailAddress": "other@example.com"},
    }


@pytest.mark.parametrize("left_ms", [None, HOUR_MS - 1, -1])
@pytest.mark.feature("master-seat-words-smoke")
def test_without_a_login_valid_for_an_hour_nothing_is_played_told_or_kept_and_the_hive_tries_again(
    store: Any,
    kept: dict[str, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    left_ms: int | None,
) -> None:
    from argparse import Namespace

    from scripts.inbox.store import InboxStore

    if left_ms is not None:
        kept[login.creds(1)] = _stored(left_ms)
    for name, value in HIVE.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(smoke, "time", SimpleNamespace(time=lambda: 0.0))
    monkeypatch.setattr(smoke, "image", lambda: "one")
    monkeypatch.setattr(smoke, "played", lambda *_: pytest.fail("a run without a login"))
    claim = smoke.claim(store, "one")
    store.redis.set(claim, "sw")
    smoke.command(store, Namespace(slug="sw", kind=None))
    assert smoke.NO_LOGIN in capsys.readouterr().out
    assert store.redis.get(claim) is None
    assert store.redis.get(store.key("sw", smoke.KEY)) is None
    assert not InboxStore(store.redis).pending_items("master@sw")


def _commanded(
    store: Any, home: Path, monkeypatch: pytest.MonkeyPatch, during: Callable[[], None] = lambda: None
) -> list[str]:
    """The access tokens the command played with, on a hive whose image claimed its run; ``during`` runs in the run."""
    from argparse import Namespace

    tokens: list[str] = []

    def played(_kinds: Any, seeded: dict[str, dict[str, Any]]) -> dict[str, Any]:
        tokens.append(seeded[login.GRANT]["accessToken"])
        during()
        return _record()

    for name, value in HIVE.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", home)
    monkeypatch.setattr(smoke, "time", SimpleNamespace(time=lambda: 0.0))
    monkeypatch.setattr(smoke, "image", lambda: "one")
    monkeypatch.setattr(smoke, "played", played)
    store.redis.set(smoke.claim(store, "one"), "sw")
    smoke.command(store, Namespace(slug="sw", kind=None))
    return tokens


def _claimed(monkeypatch: pytest.MonkeyPatch, number: int) -> int:
    """A master of this host takes login ``number``, in another process: the lock never refuses its own holder's."""
    monkeypatch.setenv(login.SLOT_ENV, str(number))
    return login.claim("master@5ea700-0002", os.getppid())


@pytest.mark.parametrize("fails", [False, True], ids=["a run that ends", "a run that breaks"])
@pytest.mark.feature("master-seat-words-smoke")
def test_no_master_of_this_host_can_take_the_played_login_until_the_run_is_over(
    store: Any, kept: dict[str, dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    kept[login.creds(1)] = _stored(5 * HOUR_MS)
    kept[login.creds(2)] = _stored(2 * HOUR_MS, "other")
    ran: list[str] = []

    def during() -> None:
        with pytest.raises(login.LoginRefused, match=smoke.KEY):
            _claimed(monkeypatch, 1)
        assert _claimed(monkeypatch, 2)
        ran.append("refused")
        if fails:
            raise RuntimeError("the run broke")

    with pytest.raises(RuntimeError, match="the run broke") if fails else contextlib.nullcontext():
        _commanded(store, tmp_path, monkeypatch, during)
    assert ran == ["refused"]
    assert _claimed(monkeypatch, 1)


@pytest.mark.feature("master-seat-words-smoke")
def test_a_killed_run_leaves_its_login_free_for_the_next_master(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    killed = (
        "import os\nfrom scripts import master_claude_login as login\n"
        f"with login.holding({smoke.KEY!r}, os.getpid(), alone=True, number=2):\n    os._exit(9)\n"
    )
    environ = {**os.environ, "AGENTIHOOKS_HOME": str(tmp_path)}
    assert subprocess.run([sys.executable, "-c", killed], cwd=smoke.ROOT, env=environ, check=False).returncode == 9
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", tmp_path)
    assert list(json.loads((login.root(2) / login.OWNER).read_text())["holders"]) == [smoke.KEY]
    assert _claimed(monkeypatch, 2)


@pytest.mark.parametrize(
    "other",
    [None, _stored(-1, "drained"), _stored(-1, "over", refreshTokenExpiresAt=-1)],
    ids=["the only login", "the other one is used up", "the other one can not be renewed"],
)
@pytest.mark.feature("master-seat-words-smoke")
def test_the_last_login_with_room_is_left_to_the_masters(
    store: Any,
    kept: dict[str, dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    other: dict[str, str] | None,
) -> None:
    kept[login.creds(1)] = _stored(5 * HOUR_MS)
    if other:
        kept[login.creds(2)] = other
    monkeypatch.setattr(login, "drained", lambda account, _now: account == "drainedatexample_com")
    assert _commanded(store, tmp_path, monkeypatch) == []
    said = capsys.readouterr().out
    assert "masteratexample_com is the last login with room for a master" in said
    assert store.redis.get(smoke.claim(store, "one")) is None
    assert store.redis.get(store.key("sw", smoke.KEY)) is None


def _master(account: str, harness: str = "claude", state: str = "working") -> AgentRecord:
    name = f"master@5ea700-{harness}-{state}-{account}"
    return AgentRecord(name, "master", "master", harness=harness, account=account, state=state)


@pytest.mark.parametrize(
    "holder",
    [
        None,
        _master("masteratexample_com"),
        _master("", harness="", state="starting"),
        _master("", harness="", state="working"),
        _master("", state="launching"),
    ],
    ids=[
        "a slot of this host",
        "another hive",
        "a starting master",
        "a working master with no harness",
        "no account yet",
    ],
)
@pytest.mark.feature("master-seat-words-smoke")
def test_a_login_a_live_master_holds_is_never_played_and_the_reason_is_named(
    store: Any,
    kept: dict[str, dict[str, str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    holder: AgentRecord | None,
) -> None:
    from scripts.inbox.store import InboxStore

    kept[login.creds(1)] = _stored(5 * HOUR_MS)
    kept[login.creds(2)] = _stored(-1, "other")
    store.create(SwarmConfig("other", "/repo", max_eng=0, max_ci=0))
    if holder:
        store.put_agent("other", holder)
    else:
        slot = tmp_path / "master-login"
        (slot / "claude").mkdir(parents=True)
        (slot / login.OWNER).write_text(json.dumps({"holders": {"master@5ea700-0001": os.getppid()}}))
        account = {login.ACCOUNT: {"emailAddress": "master@example.com"}}
        (slot / "claude" / login.CONFIG).write_text(json.dumps(account))
    assert _commanded(store, tmp_path, monkeypatch) == []
    said = capsys.readouterr().out
    assert "held by a live master" in said and "masteratexample_com" in said
    assert store.redis.get(smoke.claim(store, "one")) is None
    assert store.redis.get(store.key("sw", smoke.KEY)) is None
    assert not InboxStore(store.redis).pending_items("master@sw")


@pytest.mark.feature("master-seat-words-smoke")
def test_a_free_login_is_played_though_a_longer_valid_one_is_held(
    store: Any, kept: dict[str, dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept[login.creds(1)] = _stored(2 * HOUR_MS)
    kept[login.creds(2)] = _stored(5 * HOUR_MS, "other")
    store.put_agent("sw", _master("otheratexample_com"))
    store.put_agent("sw", _master("masteratexample_com", state="finished"))
    store.put_agent("sw", _master("masteratexample_com", harness="codex"))
    assert _commanded(store, tmp_path, monkeypatch) == ["master"]


@pytest.mark.feature("master-seat-words-smoke")
def test_a_master_of_the_run_takes_the_seeded_login_and_the_stored_record_stays_as_it_was(
    kept: dict[str, dict[str, str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept[login.creds(1)] = _stored(5 * HOUR_MS)
    before = json.dumps(kept)
    rig = smoke.Rig(tmp_path, smoke._environ(tmp_path, HIVE, "normal"))
    smoke.sign_in(rig, smoke.seeds(HIVE, 0.0)[0].login)
    monkeypatch.setenv("HOME", rig.environ["HOME"])
    monkeypatch.setattr(login.hooks_config, "AGENTIHOOKS_HOME", Path(rig.environ["AGENTIHOOKS_HOME"]))
    monkeypatch.setattr(login, "MANAGED", tmp_path / "none.json")
    target, found = login.prepare({**rig.environ, "AGENTIHOOKS_AGENT_NAME": "master@a1b2c3-0001"}, tmp_path)
    assert found == "masteratexample_com"
    for folder in (target, Path(rig.environ["HOME"]) / ".claude"):
        grant = json.loads((folder / login.CREDENTIALS).read_text())[login.GRANT]
        assert grant == {"accessToken": "master", "expiresAt": 5 * HOUR_MS}
        assert (folder / login.CREDENTIALS).stat().st_mode & 0o777 == 0o600
    bao: Any = openbao_kv.from_env(HIVE)
    assert login.publish(bao, target, 99) is False
    assert json.dumps(kept) == before


@pytest.mark.feature("master-seat-words-smoke")
def test_the_throwaway_folder_and_its_login_are_gone_even_when_ending_a_program_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_rig: smoke.Rig) -> None:
        raise PermissionError("a program of another user")

    monkeypatch.setattr(smoke, "_furnish", lambda rig: (Path(rig.environ["HOME"]) / ".claude").mkdir(parents=True))
    monkeypatch.setattr(smoke.Rig, "serve", lambda *_: pytest.fail("reached"))
    monkeypatch.setattr(smoke.Rig, "end", refused)
    seeded: dict[str, dict[str, Any]] = {login.GRANT: {"accessToken": "a"}, login.ACCOUNT: {}}
    with (
        pytest.raises((PermissionError, pytest.fail.Exception)),
        smoke.computer("quick", {"HOME": str(tmp_path)}, seeded),
    ):
        pass
    assert not list((tmp_path / "scratchpad").iterdir())
