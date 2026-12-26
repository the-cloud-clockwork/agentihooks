"""Live smoke test of the claude ai slots: real sessions on a stored login, in a throwaway home.

It starts real Claude Code sessions through `agentihooks claude --route claude-ai` and is no part of the pytest suite.
HOME, AGENTIHOOKS_HOME and the working folder are throwaway folders under ~/scratchpad, since Claude Code loads no
instruction file below /tmp. A stored login is reached through a link to its folder, never copied. Exit 0 is green, 1
is red, 2 means it could not run.
"""

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

MODEL = "haiku"
SESSION_S = 75
RUN_S = 280
NOTIFY_ENV = "AGENTIHOOKS_SLOT_SMOKE_NOTIFY"
LOGIN_KEYS = ("CLAUDE_CONFIG_DIR", "CLAUDE_SECURESTORAGE_CONFIG_DIR")
WATCHED = (
    "scripts/routing",
    "scripts/claude_config.py",
    "scripts/claude_slot_smoke.py",
    "scripts/init_agent.py",
    "scripts/master_claude_login.py",
    "scripts/quick/launch.py",
)
ASK = (
    "Your instructions, your rules and your skill list each hold one line of the form 'Marker NAME is the word X', "
    "for the names ALPHA, BETA and GAMMA. Reply with the three words X, each of which starts with w, and call no tool."
)
HIDDEN = re.compile(r"account=\S+|(?<![\w.+-])[\w.+-]++@[\w-]+\.[\w.+-]+(?:@[\w.+-]+)*(?:=\S+)?")
ENGINEER = """
import os, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
from scripts import init_agent
from scripts.quick import launch
from scripts.scheduler import service

service.ensure_running = lambda environ: False
init_agent._launch_command = lambda launcher, directory, title, environ: ("native", ["bash", str(launcher)])
started = []
seat = launch.environ(
    dict(os.environ), Path(sys.argv[1]), SimpleNamespace(quick_id="smoke"), SimpleNamespace(seat="eng-1")
)
code = init_agent.main(
    ["--host", "native", "--agent", "claude", "--name", "smoke_engineer", "--dir", sys.argv[1], "--route-timeout", "0",
     "--prompt", sys.argv[2], "--", *sys.argv[3:]],
    seat,
    start=lambda command, environ: started.append(subprocess.Popen(command, env=environ, stdin=subprocess.DEVNULL)),
)
raise SystemExit(code or started[0].wait())
"""
ACCOUNTS = """
import json, os, sys
from pathlib import Path
from scripts import master_claude_login as login
from scripts.routing import claude_ai

def person(home):
    found = json.loads((Path(home) / ".claude.json").read_text()).get("oauthAccount") or {}
    return found.get("accountUuid") or found.get("emailAddress")

names, kept = [], True
for number in map(int, sys.argv[1:]):
    environ = {**os.environ, "AGENTIHOOKS_AGENT_NAME": f"smoke_slot{number}"}
    try:
        child, _, _ = claude_ai.prepare(environ, Path.cwd(), number)
    except login.LoginRefused:
        continue
    names.append(person(child["CLAUDE_CONFIG_DIR"]))
    kept = kept and names[-1] is not None and names[-1] == person(login.home(number))
    if len(names) == 2:
        break
print(json.dumps({"slots": len(names), "kept": kept, "different": len(names) == 2 and names[0] != names[1]}))
"""
MASTER = """
import contextlib, os, subprocess, sys
from scripts import master_claude_login as login

with contextlib.ExitStack() as held:
    for number in map(int, sys.argv[1].split(",")):
        held.enter_context(login.holding("master@smoke-held", os.getpid(), alone=False, number=number))
    raise SystemExit(subprocess.run(sys.argv[2:], check=False).returncode)
"""
MASTER_NAME = "master 1 · smoke"


@dataclass(frozen=True)
class Step:
    label: str
    passed: bool
    detail: str
    seconds: float


@dataclass(frozen=True)
class World:
    """The throwaway folders of one run and the checkout whose code it tests."""

    root: Path
    code: Path
    claude: Path
    sessions: list[int] = field(default_factory=list[int])

    @property
    def main(self) -> Path:
        return self.root / "home" / ".claude"

    @property
    def store(self) -> Path:
        return self.root / "store"

    @property
    def work(self) -> Path:
        return self.root / "work"

    @property
    def calls(self) -> Path:
        return self.root / "calls"

    def slot(self, name: str) -> Path:
        return self.store / "claude-ai" / name / "claude"

    def environ(self, name: str = "", login: tuple[Path, Path] | None = None) -> dict[str, str]:
        """The environment of a launch: ``name`` is its agent name, ``login`` the config and login folder it starts in."""
        found = {
            "HOME": str(self.root / "home"),
            "AGENTIHOOKS_HOME": str(self.store),
            "PYTHONPATH": str(self.code),
            "PATH": os.pathsep.join([str(self.root / "bin"), str(self.claude.parent), "/usr/bin", "/bin"]),
            "SHELL": "/bin/true",
            "XDG_RUNTIME_DIR": str(self.root / "run"),
            "TERM": "dumb",
            "LANG": "C.UTF-8",
            "DISABLE_AUTOUPDATER": "1",
        }
        if name:
            found["AGENTIHOOKS_AGENT_NAME"] = name
        if login:
            found.update(zip(LOGIN_KEYS, [str(folder) for folder in login], strict=True))
        return found

    def run(self, command: list[str], environ: Mapping[str, str]) -> tuple[int, str]:
        with subprocess.Popen(
            command,
            cwd=self.work,
            env=dict(environ),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        ) as process:
            self.sessions.append(process.pid)
            try:
                printed = process.communicate(timeout=SESSION_S)[0]
            except subprocess.TimeoutExpired:
                end_session(process.pid)
                return 124, f"no answer in {SESSION_S} seconds: {process.communicate()[0]}"
        return process.returncode, printed

    def start(self, name: str, prompt: str, *flags: str, login: tuple[Path, Path] | None = None) -> tuple[int, str]:
        return self.run(["agentihooks", "claude", *session_flags(*flags), prompt], self.environ(name, login))


def session_flags(*flags: str) -> list[str]:
    return ["--route", "claude-ai", "-p", "--model", MODEL, "--max-turns", "4", *flags]


def end_session(leader: int) -> None:
    """Kill every process of the session ``leader`` opened, the job groups of its shells included."""
    subprocess.run(["pkill", "-KILL", "-s", str(leader)], check=False)


def words() -> dict[str, str]:
    return {name: f"w{secrets.token_hex(4)}" for name in ("ALPHA", "BETA", "GAMMA")}


def write_words(main: Path, marked: Mapping[str, str]) -> None:
    (main / "CLAUDE.md").write_text(f"Marker ALPHA is the word {marked['ALPHA']}.\n")
    (main / "rules" / "beta.md").write_text(f"Marker BETA is the word {marked['BETA']}.\n")
    (main / "skills" / "gamma" / "SKILL.md").write_text(
        f"---\nname: gamma\ndescription: Marker GAMMA is the word {marked['GAMMA']}.\n---\n\nNothing to do.\n"
    )


def document(path: Path) -> dict[str, object]:
    try:
        found: dict[str, object] | list[object] = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def told(printed: str) -> str:
    lines = [line for line in printed.splitlines() if line.strip() and not line.startswith("[agenti]")]
    return HIDDEN.sub("…", " ".join(lines))[:300]


def build(root: Path, code: Path, claude: Path, logins: Path) -> tuple[World, list[int]]:
    world = World(root, code, claude)
    for folder in (world.main / "rules", world.main / "skills" / "gamma", world.work, root / "bin", root / "market"):
        folder.mkdir(parents=True)
    (root / "run").mkdir(mode=0o700)
    real = Path.home()
    settings = {"claudeMdExcludes": [f"{real}/CLAUDE.md", f"{real}/.claude/**"]}
    (world.main / "settings.json").write_text(json.dumps(settings))
    (root / "home" / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True}))
    shim = root / "bin" / "agentihooks"
    shim.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s %s %s\\n" "${AGENTIHOOKS_AGENT_NAME:-}" "${CLAUDE_CONFIG_DIR:-none}" '
        f'"${{CLAUDE_SECURESTORAGE_CONFIG_DIR:-none}}" >> "{world.calls}"\n'
        f'exec "{sys.executable}" -m scripts.install "$@"\n'
    )
    shim.chmod(0o700)
    numbers: list[int] = []
    for number in range(1, 10):
        name = "master-login" if number == 1 else f"master-login-{number}"
        if (logins / name / "claude" / ".credentials.json").is_file():
            (world.store / name).mkdir(parents=True)
            (world.store / name / "claude").symlink_to(logins / name / "claude")
            numbers.append(number)
    return world, numbers


def timed(label: str, step: Callable[[], str]) -> Step:
    """``step`` returns what is wrong, or nothing."""
    began = time.monotonic()
    try:
        wrong = step()
    except (OSError, ValueError) as exc:
        wrong = f"{type(exc).__name__}: {exc}"
    return Step(label, not wrong, wrong, time.monotonic() - began)


def answered(result: tuple[int, str], new: Mapping[str, str], old: Mapping[str, str]) -> str:
    code, printed = result
    missing = [name for name, word in new.items() if word not in printed]
    stale = [name for name, word in old.items() if word in printed]
    if not code and not missing and not stale:
        return ""
    return f"exit {code}, missing {missing or 'none'}, old words {stale or 'none'}: {told(printed)}"


def settings_shared(world: World, slot: Path) -> str:
    (world.root / "market" / ".claude-plugin").mkdir()
    listing = {"name": "smoke-market", "owner": {"name": "smoke"}, "plugins": list[str]()}
    (world.root / "market" / ".claude-plugin" / "marketplace.json").write_text(json.dumps(listing))
    code, printed = world.run(
        [str(world.claude), "plugin", "marketplace", "add", str(world.root / "market")],
        world.environ(login=(slot, slot)),
    )
    if code or "smoke-market" not in (slot / "settings.json").read_text():
        return f"the setting was not saved, exit {code}: {told(printed)}"
    if "smoke-market" not in (world.main / "settings.json").read_text():
        return "the setting is in the slot and not in the main folder"
    return "" if (slot / "settings.json").is_symlink() else "settings.json is no link any more"


def accounts_apart(world: World, numbers: list[int]) -> str:
    code, printed = world.run([sys.executable, "-c", ACCOUNTS, *map(str, numbers)], world.environ())
    try:
        found = json.loads(printed.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return f"exit {code}: {told(printed)}"
    if found["slots"] < 2:
        return "fewer than two stored logins are usable"
    if not found["kept"]:
        return "a slot does not carry the account of its own login"
    return "" if found["different"] else "two slots carry the same account"


def copy_replaced(world: World, conversation: str, code_word: str) -> str:
    slot = world.slot("smoke_old")
    (slot / "projects").mkdir(parents=True)
    shutil.copyfile(world.main / "settings.json", slot / "settings.json")
    (slot / "CLAUDE.md").write_text("Four days old.\n")
    for name in ("rules", "skills"):
        shutil.copytree(world.main / name, slot / name)
    held = next(world.main.glob(f"projects/*/{conversation}.jsonl"), None)
    if held is None:
        return "the first session left no conversation"
    (slot / "projects" / held.parent.name).mkdir()
    shutil.move(held, slot / "projects" / held.parent.name / held.name)
    code, printed = world.start(
        "smoke_old", "Which pass code did I give you? Reply with it only.", "--resume", conversation
    )
    if code or code_word not in printed:
        return f"the conversation did not resume, exit {code}: {told(printed)}"
    if not (slot / "CLAUDE.md").is_symlink():
        return "the slot still has a copy of CLAUDE.md"
    aside = [path for path in slot.parent.glob("*/CLAUDE.md") if path.read_text() == "Four days old.\n"]
    return "" if aside else "the old folder was not set aside"


def engineer_clean(world: World, slot: Path, login: Path, new: Mapping[str, str], old: Mapping[str, str]) -> str:
    command = [sys.executable, "-c", ENGINEER, str(world.work), ASK, *session_flags()]
    result = world.run(command, world.environ(login=(slot, login)))
    calls = [line.split() for line in world.calls.read_text().splitlines() if line.startswith("smoke_engineer ")]
    if not calls:
        return f"the engineer never started, exit {result[0]}: {told(result[1])}"
    if calls[-1][1:] != ["none", "none"]:
        return f"the engineer inherited the login folder of its master; {answered(result, new, old) or 'words right'}"
    return answered(result, new, old)


def master_apart(world: World, numbers: list[int], new: Mapping[str, str], old: Mapping[str, str]) -> str:
    """The launch runs while a stand in holds every slot: a stored login is reached through a link to its folder,
    and a master that finds itself alone on a slot would rearrange that folder."""
    command = [sys.executable, "-c", MASTER, ",".join(map(str, numbers)), "agentihooks", "claude"]
    environ = {**world.environ("smoke_front"), "AGENTIHOOKS_PROFILE": "master"}
    wrong = answered(world.run([*command, *session_flags("--name", MASTER_NAME), ASK], environ), new, old)
    home = world.slot("smoke_front")
    if wrong:
        return wrong
    if not (home / "CLAUDE.md").is_symlink():
        return "the master did not run in a linked folder of its own"
    if (home / ".credentials.json").exists():
        return "the master's own folder holds a login file"
    return (
        "the master launch set entries of its login folder aside"
        if list(world.store.glob("master-login*/copy-*"))
        else ""
    )


def play(world: World, numbers: list[int]) -> list[Step]:
    old, new, code_word, conversation = words(), words(), f"p{secrets.token_hex(4)}", str(uuid.uuid4())
    write_words(world.main, old)
    first: list[tuple[int, str]] = []

    def begin() -> str:
        prompt = f"The pass code of this conversation is {code_word}. {ASK}"
        first.append(world.start("smoke_master", prompt, "--session-id", conversation))
        return answered(first[0], old, {})

    steps = [timed("1 a slot session gives the words of the main folder's CLAUDE.md, rule and skill", begin)]
    chosen = re.search(r"slot=(\d+)", first[0][1])
    number = int(chosen.group(1)) if chosen else numbers[0]
    login = world.store / ("master-login" if number == 1 else f"master-login-{number}") / "claude"
    slot = world.slot("smoke_master")
    write_words(world.main, new)

    def replaced() -> str:
        return answered(world.start("smoke_master", ASK, "--slot", str(number), login=(slot, login)), new, old)

    waves: list[list[tuple[str, Callable[[], str]]]] = [
        [
            ("2 a start from inside the slot folder gives the changed words", replaced),
            ("5 two slots keep their own account", lambda: accounts_apart(world, numbers)),
            (
                "6 an old copied folder is set aside and its conversation resumes",
                lambda: copy_replaced(world, conversation, code_word),
            ),
            (
                "7 a master launch reads the main folder in a folder of its own and leaves its login folder alone",
                lambda: master_apart(world, numbers, new, old),
            ),
        ],
        [
            (
                "3 a quick engineer of a slot master gets the main folder",
                lambda: engineer_clean(world, slot, login, new, old),
            ),
            ("4 settings saved through the slot land in the main folder", lambda: settings_shared(world, slot)),
        ],
    ]
    for wave in waves:
        with ThreadPoolExecutor(len(wave)) as pool:
            running = [pool.submit(timed, label, step) for label, step in wave]
            steps += [step.result() for step in running]
    return sorted(steps, key=lambda step: step.label)


def clean(world: World) -> None:
    for leader in world.sessions:
        end_session(leader)
    for link in world.store.glob("master-login*/claude"):
        if link.is_symlink():
            link.unlink()
    code = Path(__file__).resolve().parents[1]
    command = [sys.executable, "-m", "scripts.install", "scratch", "rm", str(world.root)]
    done = subprocess.run(command, cwd=code, check=False, capture_output=True, text=True)
    if world.root.exists():
        print(f"left behind: {world.root}: {(done.stderr or done.stdout).strip()[:300]}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="claude_slot_smoke.sh", description=__doc__)
    parser.add_argument("--code", type=Path, default=Path(__file__).resolve().parents[1], help="checkout to test")
    args = parser.parse_args(argv)
    claude = installed()
    if claude is None:
        print("could not run: claude is not on PATH")
        return 2
    began = time.monotonic()
    logins = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    root = Path.home() / "scratchpad" / "agentihooks" / f"slot-smoke-{os.getpid()}"
    world, numbers = build(root, Path(args.code).resolve(), claude, logins)
    try:
        if not numbers:
            print("could not run: no claude ai login is stored")
            return 2
        steps = play(world, numbers)
    finally:
        clean(world)
    for step in steps:
        print(f"[{'PASS' if step.passed else 'FAIL'}] {step.label} ({step.seconds:.1f} s)")
        if step.detail:
            print(f"       {step.detail}")
    red = sum(not step.passed for step in steps)
    print(f"{len(steps) - red} passed, {red} failed in {time.monotonic() - began:.0f} s")
    return 1 if red else 0


def installed() -> Path | None:
    """The Claude Code command; a scheduler process may not have its folder on PATH."""
    own = Path.home() / ".local" / "bin" / "claude"
    found = shutil.which("claude")
    return Path(found) if found else own if own.exists() else None


def tested(root: Path) -> str:
    """The last commit on the watched files and the installed Claude Code, which name what a run has tested."""
    commit = subprocess.run(
        ["git", "log", "-1", "--format=%H", "--", *WATCHED], cwd=root, capture_output=True, text=True, check=False
    ).stdout.strip()
    claude = installed()
    return f"{commit} {claude.resolve().name if claude else 'no claude'}"


def watch(root: Path, state: Path) -> int | None:
    """Run once for each new commit on the watched files and each new Claude Code; a red run sends one inbox item."""
    from hooks.lifecycle.reinstall import send_notice

    address = os.environ.get(NOTIFY_ENV)
    if not address:
        return None
    now = tested(root)
    if document(state).get("tested") == now:
        return None
    try:
        done = subprocess.run(
            [sys.executable, "-m", "scripts.claude_slot_smoke"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=RUN_S,
            check=False,
        )
        code, printed = done.returncode, done.stdout.strip()
    except subprocess.TimeoutExpired:
        code, printed = 1, f"no result in {RUN_S} seconds"
    state.write_text(json.dumps({"tested": now, "exit": code, "printed": printed}) + "\n")
    if code:
        send_notice(address, f"The live smoke test of the claude ai slots is red on {now}:\n{printed[:3000]}")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
