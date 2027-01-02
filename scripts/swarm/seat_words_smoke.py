"""The master's seat words, played live on a throwaway swarm with a real Claude session: a message, a handoff that is
held, keep going, still there after five quiet minutes, the handoff word, still there while unsent text stands in its
input line, five quiet minutes, a successor in the seat, and that successor with no keep going and under the normal
context limit.

One run plays the master of a ledger swarm and of a quick swarm side by side, each in a folder of its own with its own
home, herdr server, store and ledger server, so no live swarm, pane or setting is touched. A stage that does not come
in its time makes the run red.
"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable, Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hooks.context.account_sessions import CODEX_TOKEN_PREFIX, TOKEN_PREFIX
from scripts import aicode_tokens, openbao_kv, owned_launches
from scripts import master_claude_login as login
from scripts.herdr_host import CLEAR_INPUT
from scripts.platform_compat import file_lock
from scripts.quick import member, paths, registry
from scripts.quick.layout import MASTER
from scripts.swarm import idle, operator_grace
from scripts.swarm.execution import TERMINAL_STATES

KINDS = ("normal", "quick")
KEY = "seat-words-smoke"
SENDER = "swarm"
CHECK_S, CLAIM_S = 600, 2 * 3600
RESULT_S = 30 * 24 * 3600
CHAIN = (
    "hooks/context/context_recycle.py",
    "hooks/context/keep_going.py",
    "hooks/context/operator_words.py",
    "hooks/context/swarm_heartbeat.py",
    "hooks/lifecycle/handoff_close.py",
    "scripts/quick/grace.py",
    "scripts/quick/handoff.py",
    "scripts/swarm/idle.py",
    "scripts/swarm/operator_grace.py",
    "scripts/swarm/remote_control.py",
    "scripts/swarm/seat_words_smoke.py",
    "scripts/swarm/typed_time.py",
    "scripts/swarm/unsent.py",
)
RED = (
    "The live run of the master's seat words is red: {said}. Keep going, the 300 second hold or a handoff does not do "
    "what the operator ordered on the image that runs now. Play it again with agentihooks swarm {slug} "
    "seat-words-smoke and have the cause repaired first."
)
checked_at = 0.0
ROOT = Path(__file__).resolve().parents[2]
HOOK_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "Stop", "SessionEnd")
DROPPED = (
    "AGENTIHOOKS_",
    "CLAUDE",
    "HERDR",
    "ANTHROPIC",
    "XDG_",
    "HIVE_",
    "GITHUB_",
    "GH_",
    "LEDGER_",
    "SWARM_",
    "OPENBAO_",
    "REDIS_",
)
LOGIN_S = 3600
NO_LOGIN = "nothing was played: no stored claude ai login is valid for an hour more; the hive tries again later"
HELD = "{login} is held by a live master or may be held by one that is starting"
LAST = "{login} is the last login with room for a master"
NONE_FREE = "nothing was played: {whys}; the hive tries again later"
MODEL, MASTER_MODEL = "haiku", "sonnet"
NATS_RELEASE = "v2.15.4"
NATS_BUILDS = {
    "x86_64": ("amd64", "f18e89a0646174fef4eae3ba9f6e8bec96f277657f089f1c2e6b51d3f37b9d85"),
    "aarch64": ("arm64", "8ce448e40add804c5ed7be3fffe6d0e821d62afe4206c3241dad5c1266434d93"),
}
NATS_DOWNLOADS = "https://github.com/nats-io/nats-server/releases/download"
FETCH_S = 60
FOUND = """
import sys
from scripts.swarm.store import SwarmConfig, connect
from scripts.swarm_ledger.new_ledger import create
slug, project = sys.argv[1:]
create(slug, {"title": "Seat words", "phases": [{"title": "Hold the seat"}], "tasks": []}, "swarm")
store = connect()
store.create(SwarmConfig(slug, project, max_eng=0, max_ci=0, max_plan=0, scratch=True))
store.update(slug, state="running")
"""
SEATED = """
import json, sys
from scripts.swarm.store import MASTER, connect
print(json.dumps({one.name: one.state for one in connect().agents(sys.argv[1]) if one.lane == MASTER}))
"""
LIMITED = """
import json, sys
from hooks.config import COMPACT_LIMIT, HANDOFF_MARGIN
from hooks.context import context_recycle, context_usage, keep_going
from scripts.terminate_agent import agent_environ, sessions
name, session, seat = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
live = sessions()
session = session or next((one.session_id for one in live if one.name == name and len(one.session_id) == 36), "")
quota = [agent_environ(one.process.pid, ("CLAUDE_CODE_OAUTH_TOKEN",))[0] for one in live if one.session_id == session]
full = COMPACT_LIMIT + HANDOFF_MARGIN
def refused(size):
    window = {"context_window_size": size * 1000, "used_percentage": 100}
    context_usage.record_context_usage(session, window)
    return context_recycle.gate("Bash", {"command": "true"}, session, seat) is not None
found = {"session": session, "quota": any(quota), "going": keep_going.held(session)}
if session:
    found |= {"below": refused(full - 1), "at": refused(full)}
    context_usage.forget(session)
print(json.dumps(found))
"""
START_S, SEAT_S, TURN_S, TICK_S = 90, 300, 420, 20
SETTLE_S = 60
LATE_S = 300
SUCCESSOR_S = 300
ASKED = "What is 17 plus 25? Answer with the number only."
ANSWER = "42"
HANDS_OFF = "Run exactly this one command, change nothing else, then stop: {command}"
GOING, HANDOFF = "keep going", "handoff now"
UNSENT = "I am still writing"
DOCUMENT = """# Handoff v2
## Intent
Prove that the seat passes on.
## Done
None
## Stopped at
The handoff itself.
## Decisions and promises
None
## Next
Nothing: answer with the word ready and stop.
## Read first
None
<!-- handoff complete -->
"""


class Red(Exception):
    """A stage of the live run that did not come, or came when it must not."""


class Unready(Red):
    """The throwaway computer did not come up; ``logs`` is what its servers showed last."""

    def __init__(self, why: str, logs: dict[str, str]) -> None:
        super().__init__(why)
        self.logs = logs


class Refused(Exception):
    """Why no live run may start now."""


@dataclass
class Rig:
    """One throwaway computer: its folder, the environment of everything that runs in it and what it started."""

    folder: Path
    environ: dict[str, str]
    pane: str = ""
    started: list["subprocess.Popen[bytes]"] = field(default_factory=list["subprocess.Popen[bytes]"])

    def run(self, *command: str, timeout: float = 120) -> str:
        """What the command printed; Red when it failed."""
        done = subprocess.run(
            command, env=self.environ, cwd=self.folder / "project", capture_output=True, text=True, timeout=timeout
        )
        if done.returncode:
            raise Red(f"{' '.join(command)[:120]} ended with {done.returncode}: {(done.stderr or done.stdout)[-600:]}")
        return done.stdout

    def cli(self, *arguments: str, timeout: float = 180) -> str:
        """What the agentihooks command printed."""
        return self.run(str(self.folder / "bin" / "agentihooks"), *arguments, timeout=timeout)

    def serve(self, name: str, *command: str, environ: Mapping[str, str] | None = None) -> None:
        """Start a server of this computer in a session of its own, its output in the folder."""
        with (self.folder / f"{name}.log").open("ab") as log:
            self.started.append(
                owned_launches.recorded(
                    "proof-server",
                    lambda: subprocess.Popen(
                        command,
                        env=dict(self.environ if environ is None else environ),
                        cwd=self.folder / "project",
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        start_new_session=True,
                    ),
                    owner_pid=os.getpid(),
                )
            )

    def types(self, words: str) -> float:
        """Type the words into the pane as a person does, and return when."""
        self.run("herdr", "pane", "send-text", self.pane, words)
        time.sleep(1)
        typed = time.time()
        self.run("herdr", "pane", "send-keys", self.pane, "Enter")
        return typed

    def writes(self, words: str) -> None:
        """Write the words into the input line and send nothing."""
        self.run("herdr", "pane", "send-text", self.pane, words)

    def clears(self) -> float:
        """Take what stands in the input line away unsent, and return when."""
        self.run("herdr", "pane", "send-keys", self.pane, CLEAR_INPUT)
        return time.time()

    def screen(self) -> str:
        """What the pane shows."""
        return self.run("herdr", "pane", "read", self.pane, "--source", "visible")

    def end(self) -> None:
        """End every process of this computer: what was started here and what still names its home."""
        for process in reversed(self.started):
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGTERM)
        for pid in self.leftovers():
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def remove(self) -> None:
        """End every process of this computer and remove its folder, the seeded login with it."""
        try:
            self.end()
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)

    def leftovers(self) -> list[int]:
        """The live processes whose home is this computer's."""
        from scripts.terminate_agent import agent_environ

        numbers = (int(entry.name) for entry in Path("/proc").iterdir() if entry.name.isdigit())
        return [pid for pid in numbers if agent_environ(pid, ("HOME",)) == (self.environ["HOME"],)]


def wait(what: str, seconds: float, found: Callable[[], Any], every: float = 1) -> Any:
    """The first true answer of ``found`` within the time; Red when none came."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if answer := found():
            return answer
        time.sleep(every)
    raise Red(f"not within {seconds:g} s: {what}")


def free_port() -> int:
    """A port nothing listens on now."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def listening(port: int) -> bool:
    """Whether something answers on the port."""
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def nats_binary(folder: Path) -> str:
    """The nats-server of this machine, or the pinned release fetched into the folder where none is installed."""
    if installed := shutil.which("nats-server"):
        return installed
    machine = platform.machine()
    if machine not in NATS_BUILDS:
        raise Red(f"nats-server is not installed and none is pinned for {machine}")
    build, digest = NATS_BUILDS[machine]
    name = f"nats-server-{NATS_RELEASE}-linux-{build}"
    try:
        with urllib.request.urlopen(f"{NATS_DOWNLOADS}/{NATS_RELEASE}/{name}.tar.gz", timeout=FETCH_S) as answer:
            archive: bytes = answer.read()
    except OSError as error:
        raise Red(f"the pinned nats-server could not be fetched: {error}") from error
    if hashlib.sha256(archive).hexdigest() != digest:
        raise Red("the fetched nats-server is not the pinned one")
    with tarfile.open(fileobj=io.BytesIO(archive)) as packed:
        program = packed.extractfile(f"{name}/nats-server")
        assert program is not None
        found = folder / "nats-server"
        found.write_bytes(program.read())
    found.chmod(0o755)
    return str(found)


def _kept(base: Mapping[str, str], *more: str) -> dict[str, str]:
    """The settings of ``base`` that a program of the throwaway computer may see."""
    return {key: value for key, value in base.items() if not key.startswith((*DROPPED, *more))}


def serve_store(rig: Rig) -> None:
    """Start the store of the throwaway computer and wait until it answers. It gets no secret store setting and no quota
    token."""
    port = rig.environ["AGENTIHOOKS_BUS_URL"].rpartition(":")[2]
    store = rig.folder / "store"
    store.mkdir()
    served = (nats_binary(rig.folder), "-js", "-a", "127.0.0.1", "-p", port, "-sd", str(store))
    rig.serve("store", *served, environ=_kept(os.environ, TOKEN_PREFIX, CODEX_TOKEN_PREFIX))
    wait("the throwaway store", START_S, lambda: listening(int(port)))


def _environ(folder: Path, base: Mapping[str, str], kind: str = "") -> dict[str, str]:
    """What programs of the throwaway computer see. With no quota token the quick master starts on the seeded login;
    the ledger master takes that login by its route, and the tokens stay for its workers."""
    home = folder / "home"
    return {
        **_kept(base, *((TOKEN_PREFIX,) if kind == "quick" else ())),
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "GH_CONFIG_DIR": str(home / ".config" / "gh"),
        "AGENTIHOOKS_DEPLOYMENT": "local",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": f"nats://127.0.0.1:{free_port()}",
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
        "LEDGER_DIR": str(home / "ledgers"),
        "LEDGER_PORT": str(free_port()),
        "HERDR_SOCKET_PATH": str(folder / "h.sock"),
        "ANTHROPIC_MODEL": MODEL,
        "PYTHONPATH": str(ROOT),
        "SHELL": "/bin/bash",
        "TERM": "xterm-256color",
        "PATH": f"{folder / 'bin'}:{Path(sys.executable).parent}:{base.get('PATH', '')}",
    }


def _furnish(rig: Rig) -> None:
    """The home a session of this computer starts in: the hooks of this code, a repository and the two commands."""
    home = Path(rig.environ["HOME"])
    for path in (home / ".claude", home / ".agentihooks", rig.folder / "bin", rig.folder / "project"):
        path.mkdir(parents=True)
    hook = f"cd {ROOT} && AGENTIHOOKS_TARGET=claude {sys.executable} -m hooks"
    entry = [{"hooks": [{"type": "command", "command": hook}]}]
    settings = {"skipDangerousModePermissionPrompt": True, "hooks": dict.fromkeys(HOOK_EVENTS, entry)}
    (home / ".claude" / "settings.json").write_text(json.dumps(settings))
    trusted = {str(rig.folder / "project"): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True}}
    (home / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "projects": trusted}))
    program = rig.folder / "bin" / "agentihooks"
    program.write_text(f'#!/usr/bin/env bash\nexec {sys.executable} -m scripts.install "$@"\n')
    program.chmod(0o755)
    if claude := shutil.which("claude"):
        (rig.folder / "bin" / "claude").symlink_to(Path(claude).resolve())
    rig.run("git", "init", "--quiet", ".")
    author = ("-c", "user.name=smoke", "-c", "user.email=smoke@localhost")
    rig.run("git", *author, "commit", "--quiet", "--allow-empty", "-m", "Start")


def held(store: Any) -> set[str]:
    """The accounts whose claude ai login a live master holds, by the swarm store for every hive; an empty name stands
    for a master whose login is not known yet."""
    agents: list[Any] = [agent for slug in store.slugs() for agent in store.agents(slug)]
    masters = [agent for agent in agents if agent.lane == login.LANE and agent.state not in TERMINAL_STATES]
    return {str(agent.account) for agent in masters if agent.harness in ("", "claude")}


@dataclass(frozen=True)
class Seed:
    """One stored login a run could play on, the slots a master of this host takes it by and whether it is the last
    one with room for a master."""

    account: str
    ends: int
    slots: tuple[int, ...]
    last: bool
    login: dict[str, dict[str, Any]]


def _account(copy: Mapping[str, str]) -> str:
    """The account of a stored login; empty when the copy holds no login or does not name it."""
    email = json.loads(copy.get("account") or "{}").get("emailAddress")
    return aicode_tokens.slug(email) if email and copy.get("grant") else ""


def _renews(number: int, copy: Mapping[str, str], now: float) -> bool:
    """Whether a master can still renew the login of slot ``number``; one with no known end counts as renewable."""
    ends = login.refresh_expires(number) or json.loads(copy.get("grant") or "{}").get("refreshTokenExpiresAt")
    return not isinstance(ends, int) or ends > now * 1000


def seeds(environ: Mapping[str, str], now: float) -> list[Seed]:
    """The stored claude ai logins valid for an hour at least, the longest first, without the part that renews them, so
    no session of the run can renew or publish one."""
    bao, here = openbao_kv.from_env(environ), login.logins()
    copies = {number: login.stored(bao, number) for number in login.numbers()}
    names = {number: {here.get(number, ""), _account(copy)} - {""} for number, copy in copies.items()}
    usable = [number for number, copy in copies.items() if not login.failed(number) and _renews(number, copy, now)]
    roomy = {name for number in usable for name in names[number] if not login.drained(name, now)}
    valid = list[Seed]()
    for copy in copies.values():
        grant: dict[str, Any] = json.loads(copy.get("grant") or "{}")
        name, ends = _account(copy), int(grant.get("expiresAt") or 0)
        if name and grant.get("accessToken") and ends >= (now + LOGIN_S) * 1000:
            short = {key: value for key, value in grant.items() if not key.startswith("refreshToken")}
            seeded = {login.GRANT: short, login.ACCOUNT: json.loads(copy["account"])}
            slots = tuple(number for number, found in names.items() if name in found)
            valid.append(Seed(name, ends, slots, not roomy - {name}, seeded))
    return sorted(valid, key=lambda one: -one.ends)


@contextlib.contextmanager
def lent(store: Any, environ: Mapping[str, str], now: float) -> Generator[dict[str, dict[str, Any]]]:
    """The free login that stays valid longest, held alone by the lock the masters of this host take a login with until
    the block ends or this process dies; Refused, with the reason for each login, when none is free."""
    offered = seeds(environ, now)
    if not offered:
        raise Refused(NO_LOGIN)
    taken, whys = held(store), list[str]()
    for one in offered:
        if taken & {"", one.account}:
            whys.append(HELD.format(login=one.account))
            continue
        if login.drained(one.account, now):
            whys.append(f"{one.account} has no week left for a master")
            continue
        if one.last:
            whys.append(LAST.format(login=one.account))
            continue
        with contextlib.ExitStack() as locks:
            try:
                for number in one.slots:
                    locks.enter_context(login.holding(KEY, os.getpid(), alone=True, number=number))
            except login.LoginRefused:
                whys.append(HELD.format(login=one.account))
                continue
            yield one.login
            return
    raise Refused(NONE_FREE.format(whys="; ".join(whys)))


def sign_in(rig: Rig, seeded: Mapping[str, dict[str, Any]]) -> None:
    """Put the seeded login where the quick master's ordinary start and the ledger master's route read it."""
    home = Path(rig.environ["HOME"])
    slot = Path(rig.environ["AGENTIHOOKS_HOME"]) / "master-login" / "claude"
    for folder, config in ((home / ".claude", home / login.CONFIG), (slot, slot / login.CONFIG)):
        folder.mkdir(mode=login.PRIVATE_DIR, parents=True, exist_ok=True)
        (folder / login.CREDENTIALS).touch(login.PRIVATE_FILE)
        (folder / login.CREDENTIALS).write_text(json.dumps({login.GRANT: seeded[login.GRANT]}))
        held = json.loads(paths.read_text(config) or "{}")
        config.write_text(json.dumps({**held, login.ACCOUNT: seeded[login.ACCOUNT]}))


def _start(rig: Rig, seeded: Mapping[str, dict[str, Any]] | None) -> None:
    """Furnish the computer, sign it in with ``seeded`` and bring up its herdr server with one pane."""
    _furnish(rig)
    if seeded:
        sign_in(rig, seeded)
    rig.serve("herdr", "herdr", "server")
    listing = ["herdr", "workspace", "list"]
    wait(
        "a herdr server",
        START_S,
        lambda: subprocess.run(listing, env=rig.environ, capture_output=True, check=False).returncode == 0,
    )
    made = rig.run("herdr", "workspace", "create", "--label", "project", "--cwd", str(rig.folder / "project"))
    rig.pane = json.loads(made)["result"]["root_pane"]["pane_id"]


PLAYING = "playing"
RIGS: list[Rig] = []


@contextlib.contextmanager
def computer(kind: str, base: Mapping[str, str], seeded: Mapping[str, dict[str, Any]] | None = None) -> Generator[Rig]:
    """A throwaway computer with a herdr server and one pane, signed in with ``seeded``, ended and removed at the
    end."""
    parent = _scratchpad(base)
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"words-{kind[0]}-", dir=parent))
    rig = Rig(folder, _environ(folder, base, kind))
    with file_lock(folder / PLAYING):
        RIGS.append(rig)
        try:
            try:
                _start(rig, seeded)
            except BROKEN as error:
                raise Unready(str(error), _logs(rig)) from error
            yield rig
        finally:
            try:
                rig.remove()
            finally:
                RIGS.remove(rig)


def _scratchpad(base: Mapping[str, str]) -> Path:
    """The folder the throwaway computers stand in."""
    return Path(base.get("HOME") or Path.home()) / "scratchpad"


def forget_killed(parent: Path) -> None:
    """Remove the homes below ``parent``, the seeded login with them, whose run was killed before it could; a run that
    still plays holds the lock of its folder."""
    for lock in parent.glob(f"words-?-*/{PLAYING}"):
        with contextlib.suppress(OSError), file_lock(lock, blocking=False):
            shutil.rmtree(lock.parent / "home")


class Master(ABC):
    """The master seat of one throwaway swarm: how it is seated, what the hooks kept of his words and who sits there."""

    handoff = ""

    def __init__(self, rig: Rig) -> None:
        self.rig = rig
        self.document = rig.folder / "handoff.md"
        self.document.write_text(DOCUMENT)

    @abstractmethod
    def seat(self) -> None:
        """Start the first master and point the computer at its pane."""

    @abstractmethod
    def kept(self, moment: str) -> str:
        """What the hooks kept of the moment in its file; empty when they kept nothing."""

    @abstractmethod
    def successor(self) -> str:
        """The name or session of a master that took the seat after the first one; empty while none sits."""

    @abstractmethod
    def listed(self) -> bool:
        """Whether the swarm still lists the first master as the live one of its seat."""

    @abstractmethod
    def seated(self) -> tuple[str, str, dict[str, str]]:
        """Who sits in the seat now: its name, its session where the seat names it, and the variables of the seat."""

    def limit(self) -> dict[str, Any]:
        """What the context limit does to the master in the seat: its session, whether keep going is open for it, and
        whether the real gate refuses a tool one step below the normal limit and at it."""
        name, session, seat = self.seated()
        said = self.rig.run(sys.executable, "-c", LIMITED, name, session, json.dumps(seat))
        return json.loads(said.splitlines()[-1])

    def at(self, moment: str) -> float:
        """The moment in seconds; 0 when it never came."""
        first = self.kept(moment).partition(" ")[0]
        return int(first) / 1000 if first.isdigit() else 0.0

    def released(self) -> float:
        """When his last message stops holding the master, by the rule of the hold itself."""
        return operator_grace.let_go_at(self.kept, int(time.time() * 1000)) / 1000


class Ledger(Master):
    """The front door master of a throwaway ledger swarm, driven by its own tick."""

    slug = "proof-5ea700-words-1"
    name = ""

    def seat(self) -> None:
        serve_store(self.rig)
        self.rig.cli("ledger", "serve", "--ensure")
        self.rig.run(sys.executable, "-c", FOUND, self.slug, str(self.rig.folder / "project"))
        self.rig.cli(
            "swarm", self.slug, "set", f"master-model={MASTER_MODEL}", "master-effort=medium", "slave-effort=medium"
        )
        launched = self.rig.cli("swarm", self.slug, "master", "up", "--new", timeout=SEAT_S)
        first = json.loads(launched[launched.index("{") :].splitlines()[0])
        self.name, self.rig.pane = first["master"], first["pane"]
        self.handoff = f"agentihooks swarm {self.slug} handoff {self.document}"
        ticking = f"while sleep {TICK_S}; do {self.rig.folder / 'bin' / 'agentihooks'} swarm {self.slug} tick; done"
        self.rig.serve("tick", "bash", "-c", ticking)

    def kept(self, moment: str) -> str:
        home = Path(self.rig.environ["AGENTIHOOKS_HOME"]) / "swarm" / self.slug / "typed"
        return paths.read_text(home / f"{self.name}.{moment}")

    def _masters(self) -> dict[str, str]:
        return json.loads(self.rig.run(sys.executable, "-c", SEATED, self.slug).splitlines()[-1])

    def successor(self) -> str:
        return next((name for name, state in self._masters().items() if state == "working" and name != self.name), "")

    def listed(self) -> bool:
        return self._masters().get(self.name) not in (None, "finished", "ended")

    def seated(self) -> tuple[str, str, dict[str, str]]:
        name = self.successor() or self.name
        return name, "", {"AGENTIHOOKS_SWARM": self.slug, "AGENTIHOOKS_AGENT_NAME": name}


class Quick(Master):
    """The master of a throwaway quick swarm, which has no store."""

    name = "words-master"
    handoff = "agentihooks quick handoff"

    def seat(self) -> None:
        self.folder = Path(self.rig.environ["HOME"]) / "quick-words"
        project = str(self.rig.folder / "project")
        seat = registry.Seat(1, MASTER, self.rig.pane, "claude", self.name, state=registry.PENDING)
        registry.save(self.folder, registry.Swarm("quick-words", project, (seat,)))
        paths.create(self.folder, [MASTER])
        paths.register(self.rig.environ, "quick-words", self.folder)
        self.rig.cli("quick", "relaunch", MASTER, "--folder", str(self.folder), timeout=SEAT_S)
        paths.handoff(self.folder, MASTER).write_text(DOCUMENT)
        self.first = self._seat().session_id

    def _seat(self) -> registry.Seat:
        swarm = registry.load(self.folder)
        seat = swarm.seat(MASTER) if swarm else None
        if seat is None:
            raise Red("the quick swarm lost its master seat")
        return seat

    def kept(self, moment: str) -> str:
        return paths.read_text(paths.seat_dir(self.folder, MASTER) / f"{moment}.at")

    def successor(self) -> str:
        seat = self._seat()
        return seat.session_id if seat.state == registry.READY and seat.session_id != self.first else ""

    def listed(self) -> bool:
        return self._seat().session_id == self.first

    def seated(self) -> tuple[str, str, dict[str, str]]:
        return self.name, self._seat().session_id, {member.DIR_ENV: str(self.folder), member.SEAT_ENV: MASTER}


MASTERS: dict[str, type[Master]] = {"normal": Ledger, "quick": Quick}


class Play:
    """One run through the stages on one master, with the second each stage came at."""

    def __init__(self, master: Master, say: Callable[[str], None]) -> None:
        self.master, self.say = master, say
        self.began, self.stage, self.times = time.time(), "first master seated", dict[str, int]()

    def came(self, stage: str, coming: str) -> None:
        """Note that the stage came and which one comes next."""
        self.times[stage] = round(time.time() - self.began)
        self.stage = coming
        self.say(f"{self.times[stage]:5} s {stage}")

    def process(self) -> int:
        """The process of the agent in the pane; 0 while none runs there."""
        answer = json.loads(self.master.rig.run("herdr", "pane", "process-info", "--pane", self.master.rig.pane))
        running: list[dict[str, Any]] = answer["result"]["process_info"].get("foreground_processes") or []
        return next((int(one["pid"]) for one in running if "claude" in json.dumps(one)), 0)

    def tells(self, words: str) -> None:
        """Type the words and wait until the hooks kept their time and the turn they started ended."""
        typed = self.master.rig.types(words)
        wait(f"the time of {words[:20]!r}", TURN_S, lambda: self.master.at("typed") >= typed)
        kept = self.master.at("typed")
        wait(f"the end of the answer to {words[:20]!r}", TURN_S, lambda: self.master.at("answered") >= kept)

    def word(self, words: str, word: str) -> None:
        """Type one of his two words and wait until it is kept as that word."""
        self.tells(words)
        wait(f"{words!r} kept as his word", SETTLE_S, lambda: self.master.kept("word").endswith(f" {word}"))

    def stays(self, pid: int) -> None:
        """Red when the first master left its seat or is no longer listed as the live master of it."""
        if not alive(pid) or self.master.successor():
            raise Red("the master left its seat")
        if not self.master.listed():
            raise Red("the master sits but its seat is not listed as live")

    def limit(self) -> dict[str, Any]:
        """What the context limit does to the master in the seat, once its session is known."""

        def known() -> dict[str, Any]:
            found = self.master.limit()
            return found if found["session"] else {}

        found = wait("the session of the master in the seat", SETTLE_S, known)
        if found["quota"]:
            raise Red("the master runs on a quota token, not on the seeded claude ai login")
        return found

    def lifted(self) -> None:
        """Red when keep going lifts no context limit; it also shows that the probe can see a lifted one."""
        found = self.limit()
        if not found["going"] or found["at"]:
            raise Red(f"keep going did not lift the master's context limit: {found}")

    def starts_anew(self) -> None:
        """Red when the successor holds keep going, or its context limit is lifted or another than the normal one."""
        found = self.limit()
        if found["going"]:
            raise Red("the successor's session holds the keep going typed to the old master")
        if found["below"] or not found["at"]:
            raise Red(f"the successor's context limit is not the normal one: {found}")

    def run(self) -> None:
        """Every stage in order; Red at the first that does not come."""
        self.master.seat()
        pid = int(wait("the first master's process", START_S, self.process))
        self.came("first master seated", "message answered")
        self.tells(ASKED)
        wait("the answer on the screen", SETTLE_S, lambda: ANSWER in self.master.rig.screen())
        self.came("message answered", "handoff held")
        self.tells(HANDS_OFF.format(command=self.master.handoff))
        wait("the accepted handoff", SETTLE_S, lambda: self.master.at("handed"))
        self.stays(pid)
        self.came("handoff held", "keep going kept")
        self.word(GOING, idle.KEEP)
        self.lifted()
        self.stays(pid)
        self.came("keep going kept", "still there after five quiet minutes")
        while time.time() < self.master.released() + SETTLE_S:
            self.stays(pid)
            time.sleep(5)
        self.stays(pid)
        self.came("still there after five quiet minutes", "handoff word kept")
        self.word(HANDOFF, idle.HANDOFF)
        self.came("handoff word kept", "still there with unsent text")
        self.master.rig.writes(UNSENT)
        while time.time() < self.master.released() + SETTLE_S:
            self.stays(pid)
            time.sleep(5)
        self.stays(pid)
        cleared = self.master.rig.clears()
        self.came("still there with unsent text", "left after five quiet minutes")
        while alive(pid):
            if time.time() > cleared + operator_grace.GRACE_S + LATE_S:
                raise Red(f"the master still sits {LATE_S} s after nothing holds it")
            time.sleep(1)
        if (quiet := time.time() - cleared) < operator_grace.GRACE_S:
            raise Red(f"the master left {quiet:.0f} s after his unsent text went away")
        self.came("left after five quiet minutes", "successor seated")
        wait("a successor in the seat", SUCCESSOR_S, self.master.successor, every=5)
        self.came("successor seated", "successor under the normal context limit")
        self.starts_anew()
        self.came("successor under the normal context limit", "")


def alive(pid: int) -> bool:
    """Whether the process still runs."""
    return Path("/proc", str(pid)).exists()


BROKEN = (Red, OSError, ValueError, LookupError, subprocess.SubprocessError)


def play(
    kind: str, base: Mapping[str, str], say: Callable[[str], None], seeded: Mapping[str, dict[str, Any]]
) -> dict[str, Any]:
    """The record of one live run: whether it passed, the second each stage came at, and for a red one the stage that
    did not come, why, and what the pane showed."""
    record: dict[str, Any] = {"kind": kind, "passed": False, "stage": "throwaway computer", "times": {}}
    try:
        with computer(kind, base, seeded) as rig:
            run = Play(MASTERS[kind](rig), lambda text: say(f"{kind:6} {text}"))
            try:
                run.run()
                record["passed"] = True
            except BROKEN as error:
                record |= {"why": str(error)[:900], **_scene(rig)}
                say(f"{kind:6} red at {run.stage}: {str(error)[:300]}")
            record |= {"stage": run.stage, "times": run.times}
    except Unready as error:
        record |= {"why": str(error)[:900], "logs": error.logs}
    except BROKEN as error:
        record["why"] = str(error)[:900]
    return record


def _logs(rig: Rig) -> dict[str, str]:
    """The end of each server log of this computer."""
    from hooks.secrets import redact

    return {
        log.name: redact(log.read_text(errors="replace"), mode="strict")[-600:]
        for log in sorted(rig.folder.glob("*.log"))
    }


def _scene(rig: Rig) -> dict[str, Any]:
    """What the pane and the servers of a red run showed last."""
    from hooks.secrets import redact

    logs = _logs(rig)
    try:
        screen = redact(rig.screen(), mode="strict")
        shown = "\n".join(line for line in screen.splitlines() if line.strip())[-1500:]
    except BROKEN as error:
        shown = f"the pane could not be read: {error}"[:300]
    return {"screen": shown, "logs": logs}


def played(kinds: Sequence[str], seeded: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """One live run of each kind side by side on the seeded login, with the code it proved and when it ended."""

    def say(text: str) -> None:
        print(text, file=sys.stderr, flush=True)

    def one(kind: str) -> dict[str, Any]:
        return play(kind, os.environ, say, seeded)

    proved = digest()
    with ThreadPoolExecutor(len(kinds)) as pool:
        try:
            runs = list(pool.map(one, kinds))
        except BaseException:
            for rig in tuple(RIGS):
                with contextlib.suppress(OSError):
                    rig.remove()
            raise
    return {"code": proved, "at": int(time.time() * 1000), "passed": all(run["passed"] for run in runs), "runs": runs}


def digest(root: Path = ROOT) -> str:
    """What the code of the chain is: a run proves these files, on an image or in a checkout alike."""
    return hashlib.sha256(b"\0".join((root / name).read_bytes() for name in CHAIN)).hexdigest()


def image(root: Path = ROOT) -> str:
    """Which image this code came with; empty in a checkout, where every landing would start a run."""
    if (root / ".git").exists():
        return ""
    installed = sorted(root.glob("agentihooks-*.dist-info/RECORD"))
    return hashlib.sha256(b"\0".join(path.read_bytes() for path in installed)).hexdigest() if installed else ""


def claim(store: Any, here: str) -> str:
    """The one record all swarms share that says an image has its live run; it holds the swarm that plays it."""
    return store.key(KEY, here)


def report(store: Any, slug: str, record: dict[str, Any]) -> None:
    """Keep the record for the fresh session check and tell the front door master of a red run."""
    from scripts.inbox.store import InboxStore
    from scripts.swarm_v2 import front_door

    with store.redis.pipeline() as pipe:
        pipe.set(store.key(slug, KEY), json.dumps(record))
        if here := image():
            pipe.set(claim(store, here), f"kept:{slug}", ex=RESULT_S)
        pipe.execute()
    if record["passed"]:
        return
    red = [run for run in record["runs"] if not run["passed"]]
    said = "; ".join(f"{run['kind']} master, {run['stage']}: {run.get('why', '')[:300]}" for run in red)
    InboxStore(store.redis).send(SENDER, front_door.seat(slug), RED.format(said=said, slug=slug))


def proven() -> bool:
    """Whether the newest live run of the very code loaded here, in any swarm, passed for both kinds of master."""
    from scripts.swarm.store import connect

    store: Any = connect()
    raw: list[str | None] = [store.redis.get(store.key(slug, KEY)) for slug in store.slugs()]
    records: list[dict[str, Any]] = [json.loads(one) for one in raw if one]
    here = digest()
    ours = sorted((record for record in records if record["code"] == here), key=lambda record: record["at"])
    return bool(ours) and ours[-1]["passed"] and {run["kind"] for run in ours[-1]["runs"]} == set(KINDS)


def command(store: Any, args: argparse.Namespace) -> None:
    """agentihooks swarm SLUG seat-words-smoke: play the live run, keep its record in the swarm and tell its front
    door master when it is red. With no free login nothing is played or told, and the image may start one again."""
    from scripts.swarm.store import SwarmError

    try:
        with lent(store, os.environ, time.time()) as seeded:
            record = played(args.kind or KINDS, seeded)
    except Refused as why:
        ours = claim(store, image())
        if store.redis.get(ours) == args.slug:
            store.redis.delete(ours)
        print(why)
        return
    print(json.dumps(record, indent=1))
    report(store, args.slug, record)
    if not record["passed"]:
        raise SwarmError("the live run of the master's seat words is red")


def after_update(redis: Any, now: float) -> bool:
    """Start one live run, apart from this process, the first time any hive runs on a new image; whether it started."""
    global checked_at
    if now - checked_at < CHECK_S:
        return False
    checked_at = now
    forget_killed(_scratchpad(os.environ))
    here = image()
    if not here or not all(shutil.which(program) for program in ("claude", "herdr")):
        return False
    from scripts.swarm import readable_swarms
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    running = [slug for slug, config in readable_swarms.configs(store).items() if config.state == "running"]
    if not running or not redis.set(claim(store, here), running[0], nx=True, ex=CLAIM_S):
        return False
    log = Path.home() / ".agentihooks" / "logs" / "seat-words-smoke.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-P", "-m", "scripts.install", "swarm", running[0], "seat-words-smoke"]
    with log.open("ab") as out:
        owned_launches.job(
            lambda: subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
        )
    return True
