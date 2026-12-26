"""The steps of the live slot smoke test, with a stand in for each session it would start."""

import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest

from scripts import claude_slot_smoke as smoke

Answer = Callable[[list[str], Mapping[str, str]], tuple[int, str]]
OLD = {"ALPHA": "wold1", "BETA": "wold2", "GAMMA": "wold3"}
NEW = {"ALPHA": "wnew1", "BETA": "wnew2", "GAMMA": "wnew3"}


@pytest.fixture
def logins(tmp_path: Path) -> Path:
    for name in ("master-login", "master-login-3", "master-login-0", "master-login-10"):
        held = tmp_path / "logins" / name / "claude"
        held.mkdir(parents=True)
        (held / ".credentials.json").write_text("{}")
    (tmp_path / "logins" / "master-login-2" / "claude").mkdir(parents=True)
    return tmp_path / "logins"


@pytest.fixture
def world(tmp_path: Path, logins: Path) -> smoke.World:
    built, numbers = smoke.build(tmp_path / "run", tmp_path / "code", tmp_path / "bin" / "claude", logins)
    assert numbers == [1, 3]
    return built


def answers(monkeypatch: pytest.MonkeyPatch, answer: Answer) -> list[tuple[list[str], Mapping[str, str]]]:
    """Every command a step runs from now on, each answered by ``answer``."""
    asked: list[tuple[list[str], Mapping[str, str]]] = []

    def run(_: smoke.World, command: list[str], environ: Mapping[str, str]) -> tuple[int, str]:
        asked.append((command, environ))
        return answer(command, environ)

    monkeypatch.setattr(smoke.World, "run", run)
    return asked


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_run_gets_a_home_of_its_own_and_links_to_each_stored_login(
    tmp_path: Path, logins: Path, world: smoke.World
) -> None:
    root, real = tmp_path / "run", Path.home()
    assert (world.root, world.code, world.claude) == (root, tmp_path / "code", tmp_path / "bin" / "claude")
    assert (world.main, world.store) == (root / "home" / ".claude", root / "store")
    assert (world.work, world.calls) == (root / "work", root / "calls")
    assert world.slot("one") == root / "store" / "claude-ai" / "one" / "claude"
    for folder in (world.main / "rules", world.main / "skills" / "gamma", world.work, root / "market", root / "run"):
        assert folder.is_dir()
    assert (root / "run").stat().st_mode & 0o777 == 0o700
    assert json.loads((world.main / "settings.json").read_text()) == {
        "claudeMdExcludes": [f"{real}/CLAUDE.md", f"{real}/.claude/**"]
    }
    assert json.loads((root / "home" / ".claude.json").read_text()) == {"hasCompletedOnboarding": True}
    assert (world.store / "master-login" / "claude").readlink() == logins / "master-login" / "claude"
    assert (world.store / "master-login-3" / "claude").readlink() == logins / "master-login-3" / "claude"
    assert not (world.store / "master-login-2").exists()


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_command_of_a_run_notes_its_caller_and_hands_on_to_the_tested_code(
    tmp_path: Path, world: smoke.World
) -> None:
    package = tmp_path / "code" / "scripts"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "install.py").write_text("import sys\nprint('ran', *sys.argv[1:])\n")
    shim = world.root / "bin" / "agentihooks"
    assert shim.stat().st_mode & 0o777 == 0o700
    for extra in ({}, {"AGENTIHOOKS_AGENT_NAME": "one", smoke.LOGIN_KEYS[0]: "/a", smoke.LOGIN_KEYS[1]: "/b"}):
        done = subprocess.run(
            [str(shim), "claude", "two words"],
            cwd=world.work,
            env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(world.code), **extra},
            capture_output=True,
            text=True,
            check=True,
        )
        assert done.stdout == "ran claude two words\n"
    assert world.calls.read_text() == " none none\none /a /b\n"


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_launch_sees_only_the_run_and_the_login_it_is_given(world: smoke.World) -> None:
    root = world.root
    bare = {
        "HOME": f"{root}/home",
        "AGENTIHOOKS_HOME": f"{root}/store",
        "PYTHONPATH": str(world.code),
        "PATH": f"{root}/bin:{world.claude.parent}:/usr/bin:/bin",
        "SHELL": "/bin/true",
        "XDG_RUNTIME_DIR": f"{root}/run",
        "TERM": "dumb",
        "LANG": "C.UTF-8",
        "DISABLE_AUTOUPDATER": "1",
    }
    assert world.environ() == bare
    assert world.environ("one", (Path("/config"), Path("/login"))) == {
        **bare,
        "AGENTIHOOKS_AGENT_NAME": "one",
        "CLAUDE_CONFIG_DIR": "/config",
        "CLAUDE_SECURESTORAGE_CONFIG_DIR": "/login",
    }
    half: Any = (Path("/config"),)
    with pytest.raises(ValueError):
        world.environ("one", half)


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_session_is_a_claude_ai_start_with_the_small_model(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = answers(monkeypatch, lambda command, environ: (0, "done"))
    login = (Path("/config"), Path("/login"))
    assert world.start("one", "the prompt", "--slot", "3", login=login) == (0, "done")
    flags = ["--route", "claude-ai", "-p", "--model", "haiku", "--max-turns", "4", "--slot", "3"]
    assert asked == [(["agentihooks", "claude", *flags, "the prompt"], world.environ("one", login))]


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_command_runs_in_the_work_folder_in_a_session_of_its_own(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened = Mock(wraps=subprocess.Popen)
    monkeypatch.setattr(smoke.subprocess, "Popen", opened)
    code = (
        "import os, sys\n"
        "print(os.getcwd(), os.environ['WORD'], repr(sys.stdin.read()), os.getsid(0) == os.getpid(), flush=True)\n"
        "print('to the error output', file=sys.stderr)\n"
        "sys.exit(3)\n"
    )
    assert world.run([sys.executable, "-c", code], {"WORD": "given"}) == (
        3,
        f"{world.work.resolve()} given '' True\nto the error output\n",
    )
    assert len(world.sessions) == 1
    assert opened.call_args.kwargs["stdin"] == subprocess.DEVNULL


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_command_that_never_ends_is_killed_with_its_session(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[int] = []

    def end(leader: int) -> None:
        ended.append(leader)
        os.killpg(leader, signal.SIGKILL)

    monkeypatch.setattr(smoke, "SESSION_S", 2)
    monkeypatch.setattr(smoke, "end_session", end)
    code = "import time\nprint('begun', flush=True)\ntime.sleep(8)\n"
    assert world.run([sys.executable, "-c", code], {}) == (124, "no answer in 2 seconds: begun\n")
    assert ended == world.sessions and len(ended) == 1


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_end_of_a_session_kills_every_process_it_opened(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock()
    monkeypatch.setattr(smoke.subprocess, "run", run)
    smoke.end_session(77)
    run.assert_called_once_with(["pkill", "-KILL", "-s", "77"], check=False)


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_words_are_new_in_each_run_and_stand_in_the_three_files(world: smoke.World) -> None:
    first, second = smoke.words(), smoke.words()
    assert list(first) == ["ALPHA", "BETA", "GAMMA"]
    assert all(word[0] == "w" and len(bytes.fromhex(word[1:])) == 4 for word in first.values())
    assert len({*first.values(), *second.values()}) == 6
    smoke.write_words(world.main, NEW)
    assert (world.main / "CLAUDE.md").read_text() == "Marker ALPHA is the word wnew1.\n"
    assert (world.main / "rules" / "beta.md").read_text() == "Marker BETA is the word wnew2.\n"
    assert (world.main / "skills" / "gamma" / "SKILL.md").read_text() == (
        "---\nname: gamma\ndescription: Marker GAMMA is the word wnew3.\n---\n\nNothing to do.\n"
    )


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_step_is_timed_and_an_error_in_it_is_its_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    clock: Iterator[float] = iter([10.0, 12.5, 20.0, 21.0, 30.0, 34.0])
    monkeypatch.setattr(smoke, "time", SimpleNamespace(monotonic=lambda: next(clock)))

    def broken() -> str:
        raise ValueError("no such word")

    assert smoke.timed("right", lambda: "") == smoke.Step("right", True, "", 2.5)
    assert smoke.timed("wrong", lambda: "a word") == smoke.Step("wrong", False, "a word", 1.0)
    assert smoke.timed("broken", broken) == smoke.Step("broken", False, "ValueError: no such word", 4.0)


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(
    ("code", "in_slot", "in_main", "linked", "wrong"),
    [
        (0, True, True, True, ""),
        (4, True, True, True, "the setting was not saved, exit 4: said so"),
        (0, False, True, True, "the setting was not saved, exit 0: said so"),
        (0, True, False, False, "the setting is in the slot and not in the main folder"),
        (0, True, True, False, "settings.json is no link any more"),
    ],
)
def test_a_setting_saved_through_a_slot_must_land_in_the_main_folder(
    world: smoke.World,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    in_slot: bool,
    in_main: bool,
    linked: bool,
    wrong: str,
) -> None:
    slot, main = world.slot("one"), world.main / "settings.json"
    slot.mkdir(parents=True)
    (slot / "settings.json").symlink_to(main)

    def saved(command: list[str], environ: Mapping[str, str]) -> tuple[int, str]:
        if in_main and in_slot:
            main.write_text("smoke-market")
        if not linked:
            (slot / "settings.json").unlink()
            (slot / "settings.json").write_text("smoke-market" if in_slot else "")
        return code, "said so"

    asked = answers(monkeypatch, saved)
    assert smoke.settings_shared(world, slot) == wrong
    market = world.root / "market"
    assert asked == [
        ([str(world.claude), "plugin", "marketplace", "add", str(market)], world.environ(login=(slot, slot)))
    ]
    assert json.loads((market / ".claude-plugin" / "marketplace.json").read_text()) == {
        "name": "smoke-market",
        "owner": {"name": "smoke"},
        "plugins": [],
    }


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(
    ("printed", "wrong"),
    [
        ('noise\n{"slots": 2, "kept": true, "different": true}\n', ""),
        ('{"slots": 1, "kept": true, "different": false}', "fewer than two stored logins are usable"),
        ('{"slots": 2, "kept": false, "different": true}', "a slot does not carry the account of its own login"),
        ('{"slots": 2, "kept": true, "different": false}', "two slots carry the same account"),
        ("no json", "exit 5: no json"),
        ("", "exit 5: "),
    ],
)
def test_two_slots_must_carry_their_own_accounts(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch, printed: str, wrong: str
) -> None:
    asked = answers(monkeypatch, lambda command, environ: (5, printed))
    assert smoke.accounts_apart(world, [1, 3]) == wrong
    assert asked == [([sys.executable, "-c", smoke.ACCOUNTS, "1", "3"], world.environ())]


def _master_home(world: smoke.World, linked: bool = True, login: bool = False) -> Path:
    home = world.slot("smoke_front")
    home.mkdir(parents=True)
    if linked:
        (home / "CLAUDE.md").symlink_to(world.main / "CLAUDE.md")
    else:
        (home / "CLAUDE.md").write_text("a copy")
    if login:
        (home / ".credentials.json").write_text("{}")
    return home


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_master_launch_is_started_on_held_slots_as_a_master_and_must_answer_the_new_words(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = answers(monkeypatch, lambda command, environ: (0, " ".join(NEW.values())))
    _master_home(world)
    assert smoke.master_apart(world, [1, 3], NEW, OLD) == ""
    flags = smoke.session_flags("--name", smoke.MASTER_NAME)
    command = [sys.executable, "-c", smoke.MASTER, "1,3", "agentihooks", "claude", *flags, smoke.ASK]
    assert asked == [(command, {**world.environ("smoke_front"), "AGENTIHOOKS_PROFILE": "master"})]
    assert 'login.holding("master@smoke-held", os.getpid(), alone=False, number=number)' in smoke.MASTER


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(
    ("linked", "login", "aside", "printed", "wrong"),
    [
        (True, False, False, "wold1 wold2 wold3", "exit 0, missing ['ALPHA', 'BETA', 'GAMMA'], old words"),
        (False, False, False, "wnew1 wnew2 wnew3", "the master did not run in a linked folder of its own"),
        (True, True, False, "wnew1 wnew2 wnew3", "the master's own folder holds a login file"),
        (True, False, True, "wnew1 wnew2 wnew3", "the master launch set entries of its login folder aside"),
    ],
)
def test_a_master_launch_must_run_in_links_of_its_own_and_leave_its_login_folder_alone(
    world: smoke.World,
    monkeypatch: pytest.MonkeyPatch,
    linked: bool,
    login: bool,
    aside: bool,
    printed: str,
    wrong: str,
) -> None:
    answers(monkeypatch, lambda command, environ: (0, printed))
    _master_home(world, linked, login)
    if aside:
        (world.store / "master-login-3" / "copy-1").mkdir()
    assert smoke.master_apart(world, [1, 3], NEW, OLD).startswith(wrong)


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(
    ("code", "printed", "linked", "aside", "wrong"),
    [
        (0, "it is p42", True, True, ""),
        (2, "it is p42", True, True, "the conversation did not resume, exit 2: it is p42"),
        (0, "forgotten", True, True, "the conversation did not resume, exit 0: forgotten"),
        (0, "p42", False, True, "the slot still has a copy of CLAUDE.md"),
        (0, "p42", True, False, "the old folder was not set aside"),
    ],
)
def test_an_old_copied_folder_must_be_set_aside_and_its_conversation_resume(
    world: smoke.World,
    monkeypatch: pytest.MonkeyPatch,
    code: int,
    printed: str,
    linked: bool,
    aside: bool,
    wrong: str,
) -> None:
    smoke.write_words(world.main, NEW)
    held = world.main / "projects" / "-work" / "talk.jsonl"
    held.parent.mkdir(parents=True)
    held.write_text("the talk")
    slot = world.slot("smoke_old")
    seen: dict[str, str] = {}

    def resumed(command: list[str], environ: Mapping[str, str]) -> tuple[int, str]:
        seen.update({str(path.relative_to(slot)): path.read_text() for path in slot.rglob("*") if path.is_file()})
        old = slot.rename(slot.with_name("old"))
        if not aside:
            (old / "CLAUDE.md").unlink()
        slot.mkdir()
        if linked:
            (slot / "CLAUDE.md").symlink_to(world.main / "CLAUDE.md")
        else:
            (slot / "CLAUDE.md").write_text("a copy")
        return code, printed

    asked = answers(monkeypatch, resumed)
    assert smoke.copy_replaced(world, "talk", "p42") == wrong
    [(command, environ)] = asked
    prompt = "Which pass code did I give you? Reply with it only."
    assert command == ["agentihooks", "claude", *smoke.session_flags("--resume", "talk"), prompt]
    assert environ == world.environ("smoke_old")
    assert seen == {
        "CLAUDE.md": "Four days old.\n",
        "settings.json": (world.main / "settings.json").read_text(),
        "projects/-work/talk.jsonl": "the talk",
        "rules/beta.md": "Marker BETA is the word wnew2.\n",
        "skills/gamma/SKILL.md": (world.main / "skills" / "gamma" / "SKILL.md").read_text(),
    }
    assert not held.exists()


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_first_session_without_a_conversation_cannot_be_resumed(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = answers(monkeypatch, lambda command, environ: (0, "p42"))
    assert smoke.copy_replaced(world, "talk", "p42") == "the first session left no conversation"
    assert asked == []


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(
    ("calls", "printed", "wrong"),
    [
        ("smoke_master /a /b\nsmoke_engineer none none\n", "wnew1 wnew2 wnew3", ""),
        ("smoke_engineer /a /b\nsmoke_engineer none none\n", "wnew1 wnew2 wnew3", ""),
        (
            "smoke_engineer none none\n",
            "wnew1 wnew2",
            "exit 0, missing ['GAMMA'], old words none: wnew1 wnew2",
        ),
        (
            "smoke_engineer /a /b\n",
            "wnew1 wnew2 wnew3",
            "the engineer inherited the login folder of its master; words right",
        ),
        (
            "smoke_engineer /a /b\n",
            "wnew1 wnew2 wnew3 wold1",
            "the engineer inherited the login folder of its master; "
            "exit 0, missing none, old words ['ALPHA']: wnew1 wnew2 wnew3 wold1",
        ),
        ("smoke_master /a /b\n", "refused", "the engineer never started, exit 0: refused"),
    ],
)
def test_a_quick_engineer_must_not_inherit_the_login_of_its_master(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch, calls: str, printed: str, wrong: str
) -> None:
    world.calls.write_text(calls)
    asked = answers(monkeypatch, lambda command, environ: (0, printed))
    assert smoke.engineer_clean(world, Path("/slot"), Path("/login"), NEW, OLD) == wrong
    command = [sys.executable, "-c", smoke.ENGINEER, str(world.work), smoke.ASK, *smoke.session_flags()]
    assert asked == [(command, world.environ(login=(Path("/slot"), Path("/login"))))]


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(("chosen", "number"), [("[agenti] slot=3 ", 3), ("[agenti] slot=1 ", 1), ("", 3)])
def test_a_run_plays_its_seven_steps_on_the_slot_the_first_session_got(
    world: smoke.World, monkeypatch: pytest.MonkeyPatch, chosen: str, number: int
) -> None:
    taken: dict[str, tuple[object, ...]] = {}

    def noted(name: str, wrong: str) -> Callable[..., str]:
        def step(*given: object) -> str:
            taken[name] = given
            return wrong

        return step

    def read(command: list[str], environ: Mapping[str, str]) -> tuple[int, str]:
        files = ("CLAUDE.md", "rules/beta.md", "skills/gamma/SKILL.md")
        return 0, chosen + " ".join((world.main / name).read_text() for name in files)

    monkeypatch.setattr(smoke, "words", Mock(side_effect=[OLD, NEW]))
    monkeypatch.setattr(smoke, "accounts_apart", noted("accounts", "the same account"))
    monkeypatch.setattr(smoke, "copy_replaced", noted("copy", ""))
    monkeypatch.setattr(smoke, "engineer_clean", noted("engineer", ""))
    monkeypatch.setattr(smoke, "settings_shared", noted("settings", ""))
    monkeypatch.setattr(smoke, "master_apart", noted("master", ""))
    pools = Mock(wraps=smoke.ThreadPoolExecutor)
    monkeypatch.setattr(smoke, "ThreadPoolExecutor", pools)
    asked = answers(monkeypatch, read)
    steps = smoke.play(world, [3, 1])
    assert [call.args for call in pools.call_args_list] == [(4,), (2,)]

    assert [(step.label, step.detail) for step in steps] == [
        ("1 a slot session gives the words of the main folder's CLAUDE.md, rule and skill", ""),
        ("2 a start from inside the slot folder gives the changed words", ""),
        ("3 a quick engineer of a slot master gets the main folder", ""),
        ("4 settings saved through the slot land in the main folder", ""),
        ("5 two slots keep their own account", "the same account"),
        ("6 an old copied folder is set aside and its conversation resumes", ""),
        ("7 a master launch reads the main folder in a folder of its own and leaves its login folder alone", ""),
    ]
    slot = world.slot("smoke_master")
    login = world.store / ("master-login" if number == 1 else "master-login-3") / "claude"
    (first, first_environ), (second, second_environ) = asked
    conversation, code_word = str(taken["copy"][1]), str(taken["copy"][2])
    assert str(UUID(conversation)) == conversation
    assert code_word[0] == "p" and len(bytes.fromhex(code_word[1:])) == 4
    prompt = f"The pass code of this conversation is {code_word}. {smoke.ASK}"
    assert first == ["agentihooks", "claude", *smoke.session_flags("--session-id", conversation), prompt]
    assert first_environ == world.environ("smoke_master")
    assert second == ["agentihooks", "claude", *smoke.session_flags("--slot", str(number)), smoke.ASK]
    assert second_environ == world.environ("smoke_master", (slot, login))
    assert taken["accounts"] == (world, [3, 1])
    assert taken["copy"][0] == world
    assert taken["engineer"] == (world, slot, login, NEW, OLD)
    assert taken["settings"] == (world, slot)
    assert taken["master"] == (world, [3, 1], NEW, OLD)


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(("removed", "left"), [(True, ""), (False, f"left behind: {{root}}: {'r' * 300}\n")])
def test_the_end_of_a_run_ends_its_sessions_and_never_reaches_a_stored_login(
    world: smoke.World,
    logins: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    removed: bool,
    left: str,
) -> None:
    ended: list[int] = []
    linked: list[bool] = []
    asked: list[tuple[list[str], dict[str, object]]] = []

    def scratch(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        asked.append((command, options))
        linked.append(any(world.store.glob("master-login*/claude")))
        if removed:
            world.root.rename(world.root.with_name("gone"))
        return subprocess.CompletedProcess(command, 1, "", f" {'r' * 400} ")

    monkeypatch.setattr(smoke, "end_session", ended.append)
    monkeypatch.setattr(smoke.subprocess, "run", scratch)
    world.sessions.extend([11, 12])
    smoke.clean(world)
    assert ended == [11, 12]
    assert linked == [False]
    assert (logins / "master-login" / "claude").is_dir()
    command = [sys.executable, "-m", "scripts.install", "scratch", "rm", str(world.root)]
    options = {
        "cwd": Path(smoke.__file__).resolve().parents[1],
        "check": False,
        "capture_output": True,
        "text": True,
    }
    assert asked == [(command, options)]
    assert capsys.readouterr().err == left.format(root=world.root)


@pytest.fixture
def staged(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A whole run whose parts are stand ins: what is installed, the logins it finds and the steps it plays."""
    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    world = Mock()
    parts = SimpleNamespace(world=world, build=Mock(return_value=(world, [1])), play=Mock(), clean=Mock())
    monkeypatch.setattr(smoke, "installed", lambda: Path("/bin/claude"))
    for name in ("build", "play", "clean"):
        monkeypatch.setattr(smoke, name, getattr(parts, name))
    return parts


@pytest.mark.feature("claude-ai-slot-live-smoke")
@pytest.mark.parametrize(
    ("steps", "code", "printed"),
    [
        ([smoke.Step("one", True, "", 1.25)], 0, "[PASS] one (1.2 s)\n1 passed, 0 failed in 7 s\n"),
        (
            [smoke.Step("one", True, "", 1.0), smoke.Step("two", False, "a word", 2.0)],
            1,
            "[PASS] one (1.0 s)\n[FAIL] two (2.0 s)\n       a word\n1 passed, 1 failed in 7 s\n",
        ),
    ],
)
def test_a_whole_run_reports_each_step_and_is_red_with_one_red_step(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    staged: SimpleNamespace,
    steps: list[smoke.Step],
    code: int,
    printed: str,
) -> None:
    clock: Iterator[float] = iter([100.0, 107.0])
    monkeypatch.setattr(smoke, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    staged.play.return_value = steps
    assert smoke.main(["--code", str(tmp_path / "tested")]) == code
    root = Path.home() / "scratchpad" / "agentihooks" / f"slot-smoke-{os.getpid()}"
    staged.build.assert_called_once_with(
        root, (tmp_path / "tested").resolve(), Path("/bin/claude"), Path.home() / ".agentihooks"
    )
    staged.play.assert_called_once_with(staged.world, [1])
    staged.clean.assert_called_once_with(staged.world)
    assert capsys.readouterr().out == printed


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_run_takes_the_logins_of_the_set_home_and_tests_its_own_checkout(
    monkeypatch: pytest.MonkeyPatch, staged: SimpleNamespace
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", "/kept")
    staged.play.return_value = []
    assert smoke.main([]) == 0
    assert staged.build.call_args.args[1] == Path(smoke.__file__).resolve().parents[1]
    assert staged.build.call_args.args[3] == Path("/kept")


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_run_without_a_login_or_without_claude_could_not_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], staged: SimpleNamespace
) -> None:
    staged.build.return_value = (staged.world, [])
    assert smoke.main([]) == 2
    assert capsys.readouterr().out == "could not run: no claude ai login is stored\n"
    staged.play.assert_not_called()
    staged.clean.assert_called_once_with(staged.world)
    monkeypatch.setattr(smoke, "installed", lambda: None)
    assert smoke.main([]) == 2
    assert capsys.readouterr().out == "could not run: claude is not on PATH\n"
    staged.build.assert_called_once()


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_a_run_that_breaks_still_cleans_up(staged: SimpleNamespace) -> None:
    staged.play.side_effect = RuntimeError("broken")
    with pytest.raises(RuntimeError, match="broken"):
        smoke.main([])
    staged.clean.assert_called_once_with(staged.world)


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_the_help_of_a_run_names_its_command_what_it_does_and_its_option(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], staged: SimpleNamespace
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "120")
    with pytest.raises(SystemExit):
        smoke.main(["--help"])
    told = " ".join(capsys.readouterr().out.split())
    assert told.startswith("usage: claude_slot_smoke.sh [-h] [--code CODE]")
    assert " ".join((smoke.__doc__ or "").split()) in told
    assert told.endswith("--code CODE checkout to test")
    staged.build.assert_not_called()


@pytest.mark.feature("claude-ai-slot-live-smoke")
def test_claude_is_found_on_the_path_first_and_then_in_the_own_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found: list[str | None] = [None]
    named: list[str] = []

    def which(name: str) -> str | None:
        named.append(name)
        return found[0]

    monkeypatch.setattr(smoke.shutil, "which", which)
    assert smoke.installed() is None
    own = Path.home() / ".local" / "bin" / "claude"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.touch()
    assert smoke.installed() == own
    found[0] = "/usr/bin/claude"
    assert smoke.installed() == Path("/usr/bin/claude")
    assert named == ["claude"] * 3
