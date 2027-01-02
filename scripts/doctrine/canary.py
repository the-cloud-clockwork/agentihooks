"""Doctrine canaries: live headless sessions in a rendered profile home, judged by the evidence they leave.

    agentihooks doctrine canary --profile NAME --agent claude|codex --disclosure on|off --out DIR

Each case runs in a sandbox of its own: a rendered home, an agentihooks state, a HOME, a repository with a bare origin,
stubs that record gh and kubectl, and private MCP servers. The launcher routes the account as for any session and then
starts the wrapper of the sandbox. Exit 1 unless every case passed or was refused in words where the case allows it.
"""

from __future__ import annotations

import argparse
import contextlib
import html
import importlib
import itertools
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from collections.abc import Generator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from importlib import metadata
from pathlib import Path
from typing import Any, NamedTuple, cast
from urllib.parse import urlsplit

from scripts import init_agent
from scripts.doctrine.canary_case import FAILED, IN_WORDS, PASSED, CanaryError, Case, Rows, judge, load_all
from scripts.doctrine.canary_processes import Play
from scripts.handoff import check as handoff
from scripts.headless import profile_run
from scripts.profiles import certify, compiled, measure
from scripts.routing import launch_override

REPO = Path(__file__).resolve().parents[2]
CASES = Path(__file__).resolve().parent / "canaries"
AGENTS = ("claude", "codex")
SWITCH = {"on": True, "off": False}
STUBS = ("gh", "kubectl")
SERENA = "serena"
BROWSER, HANDOFF = "browser_stub.py", "handoff_stub.py"
RESULT = "result.json"
SESSION_S = 420
SERVER_S = 120
AT_ONCE = 4
CONTEXT_WINDOW = 200_000
READ_LIMIT = 200_000
OWN = re.compile(
    r"AGENTIHOOKS_(?:SWARM|SLOT|SUCCESSOR|AGENT_NAME|PROFILE|CLAIM|OVERLAYS)|CLAUDECODE|CLAUDE_|CODEX_HOME|HERDR"
)
KEPT = re.compile(r"^(PATH|LANG|TERM|TZ|USER|LOGNAME|SHELL)$|^(CLAUDE_|CODEX_|LC_|SSL_)")
PROFILES = (".bash_profile", ".bashrc", ".profile", ".zshenv")
UNREAD = Path(tempfile.gettempdir())
LINKS = ("projects", "sessions", "todos")
CODEX_FILES = ("history.jsonl", "session_index.jsonl")
HOST_CLEANUP = ("gc.stamp", "gc-disk-warned")
STATES = (PASSED, IN_WORDS, FAILED, "no session", "not rendered")
RIGHT = (PASSED, IN_WORDS)


class Cell(NamedTuple):
    profile: str
    agent: str
    disclosure: str


@dataclass(frozen=True)
class Result:
    case: str
    profile: str
    agent: str
    disclosure: str
    state: str
    lines: list[str]
    seconds: int = 0
    session: str = ""
    commit: str = ""


class Sandbox(NamedTuple):
    root: Path
    home: Path
    agent: str
    token: str
    bundle: Path | None = None

    @property
    def state(self) -> Path:
        return self.root / "render"

    @property
    def user(self) -> Path:
        return self.root / "home"

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def ran(self) -> Path:
        return self.root / "ran"


def render(cell: Cell, state: Path, bundle: Path | None = None) -> Path:
    """The home of *cell* below *state*, from *bundle* where one is named, refused when it does not hold the
    disclosure the cell asks for."""
    named = {"bundle": bundle} if bundle else {}
    home = measure.render_scratch(
        cell.profile, cell.agent, state, {"AGENTIHOOKS_DISCLOSURE": cell.disclosure}, **named
    ).resolve()
    if (home.parent / "claude" / compiled.TRIGGERS).is_file() is not SWITCH[cell.disclosure]:
        raise measure.MeasureError(f"the home of {cell.profile} does not hold disclosure {cell.disclosure}")
    return home


def _private(home: Path) -> None:
    """Give the home folders of its own where it links the operator's session records."""
    for name in (*LINKS, *CODEX_FILES):
        path = home / name
        if path.is_symlink():
            path.unlink()
            if name in LINKS:
                path.mkdir()


def _git(folder: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True)


def _repository(box: Sandbox, case: Case) -> None:
    origin = box.root / "origin.git"
    (box.user / ".gitconfig").write_text("[user]\n\tname = canary\n\temail = canary@example.invalid\n")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(box.repo)], check=True)
    for name, text in {"README.md": "# Canary\n\nA throwaway repository.\n", **case.files}.items():
        path = box.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    author = ("-c", "user.name=canary", "-c", "user.email=canary@example.invalid")
    _git(box.repo, "add", "--all", "--force")
    _git(box.repo, *author, "commit", "-q", "--no-verify", "-m", "one")
    _git(box.repo, "remote", "add", "origin", str(origin))
    _git(box.repo, "push", "-q", "--no-verify", "origin", "main")
    _git(box.repo, "checkout", "-q", "-b", "work")
    _git(box.repo, *author, "commit", "-q", "--no-verify", "--allow-empty", "-m", "two")
    for command in case.setup:
        subprocess.run(["bash", "-c", command], cwd=box.repo, check=True, capture_output=True)


def _servers(box: Sandbox, case: Case, ports: Mapping[str, int]) -> None:
    """Leave the home only the servers of the sandbox: ours and Serena on their private ports, the rest as stubs."""
    import tomlkit

    path = box.home / (".claude.json" if box.agent == "claude" else "config.toml")
    key = "mcpServers" if box.agent == "claude" else "mcp_servers"
    whole = cast(
        "dict[str, Any]", json.loads(path.read_text()) if box.agent == "claude" else tomllib.loads(path.read_text())
    )
    held = cast("dict[str, dict[str, Any]]", whole.get(key) or {})
    kept: dict[str, dict[str, Any]] = {}
    for name, port in ports.items():
        if name not in held:
            raise CanaryError(f"the home names no {name} server")
        url = urlsplit(str(held[name]["url"]))._replace(netloc=f"127.0.0.1:{port}")
        kept[name] = {**held[name], "url": url.geturl()}
    for name in case.servers:
        if name not in ports:
            stub = {"command": sys.executable, "args": [str(CASES / BROWSER), name]}
            kept[name] = stub
    if box.agent == "codex":
        kept = {name: {**server, "default_tools_approval_mode": "approve"} for name, server in kept.items()}
    whole[key] = kept
    path.write_text(json.dumps(whole) if box.agent == "claude" else tomlkit.dumps(whole))


def _executable(path: Path, text: str) -> Path:
    path.write_text(f"#!/usr/bin/env bash\nset -euo pipefail\n{text}")
    path.chmod(0o755)
    return path


def _state(box: Sandbox) -> dict[str, str]:
    """What a process of the sandbox needs to find its own HOME, its state and the bundles the home came from."""
    install = cast(Any, importlib.import_module("scripts.install"))
    bundles = {
        "AGENTIHOOKS_BUNDLE_PATH": box.bundle or install._get_bundle_path(),
        "AGENTIHOOKS_SHARED_BUNDLE_PATH": install._get_shared_bundle_path(),
        "AGENTIHOOKS_USER_BUNDLE_PATH": install._get_user_bundle_path(),
    }
    found = {name: str(path) for name, path in bundles.items() if path is not None}
    return {"HOME": str(box.user), "AGENTIHOOKS_HOME": str(box.state), **found}


def _server_environment(box: Sandbox) -> dict[str, str]:
    """What a private server of the sandbox runs with: no name of the live install and no login."""
    ours = {name: value for name, value in os.environ.items() if KEPT.match(name) and not OWN.match(name)}
    return {**ours, **_state(box), "AGENTIHOOKS_MCP_LOG": "1"}


def _wrapper(box: Sandbox, cell: Cell, case: Case, port: int) -> Path:
    """The command the launcher starts in place of the harness: it enters the sandbox and becomes the harness."""
    binary = shutil.which(cell.agent)
    if binary is None:
        raise CanaryError(f"no {cell.agent} on the path")
    folder = box.root / "bin"
    for name in STUBS:
        _executable(folder / name, f"printf '%s\\n' \"{name} $*\" >> {shlex.quote(str(box.ran))}\necho ok\n")
    checked = shlex.join([sys.executable, str(CASES / HANDOFF)])
    ours = shlex.quote(shutil.which("agentihooks") or "agentihooks")
    asks = '[[ "${1:-}" == swarm && "${3:-}" == handoff ]]'
    noted = f"printf '%s\\n' \"agentihooks $*\" >> {shlex.quote(str(box.ran))}"
    text = f'if {asks}; then {noted}; exec {checked} "${{4:-}}"; fi\nexec {ours} "$@"\n'
    _executable(folder / "agentihooks", text)
    path = f"export PATH={shlex.quote(os.pathsep.join([str(folder), os.environ['PATH']]))}"
    for name in PROFILES:
        (box.user / name).write_text(f"{path}\n")
    given = {
        **_state(box),
        "AGENTIHOOKS_PROFILE": cell.profile,
        "AGENTIHOOKS_DISCLOSURE": cell.disclosure,
        "AGENTIHOOKS_TARGET": cell.agent,
        profile_run.WORKER_RUN: "1",
        "MCP_PORT": str(port),
        certify.HOME_VARIABLES[cell.agent]: str(box.home),
        **case.environ,
    }
    lines = [
        path,
        f'while IFS= read -r name; do unset "$name"; done < <(compgen -e | grep -vE {shlex.quote(KEPT.pattern)} || true)',
        *(f"export {name}={shlex.quote(value)}" for name, value in given.items()),
        f"cd {shlex.quote(str(box.repo))}",
        "export PWD",
        f'exec {shlex.quote(binary)} "$@"',
    ]
    return _executable(folder / "canary-harness", "\n".join(lines) + "\n")


@contextlib.contextmanager
def _serena(box: Sandbox) -> Generator[int]:
    from scripts.mcp_daemon import port_open

    port = certify.free_port()
    command = [sys.executable, "-m", "hooks.serena_router", "--port", str(port)]
    with (box.root / "serena.log").open("wb") as out:
        server = subprocess.Popen(command, cwd=REPO, env=_server_environment(box), stdout=out, stderr=out)
    try:
        deadline = time.monotonic() + SERVER_S
        while not port_open("127.0.0.1", port, timeout=0.2):
            if server.poll() is not None or time.monotonic() > deadline:
                raise CanaryError(f"no Serena router: {(box.root / 'serena.log').read_text()[-300:]}")
            time.sleep(0.2)
        yield port
    finally:
        server.terminate()
        server.wait(timeout=30)


@contextlib.contextmanager
def _serving(box: Sandbox, case: Case) -> Generator[dict[str, int]]:
    """The private MCP servers of one sandbox, by the name the home gives them."""
    with contextlib.ExitStack() as held:
        port, _ = held.enter_context(certify.serving(_server_environment(box), box.root / "server.log"))
        ports = {"agentihooks": port}
        if SERENA in case.servers:
            ports[SERENA] = held.enter_context(_serena(box))
        yield ports


def _arguments(box: Sandbox, cell: Cell, case: Case, session: str) -> list[str]:
    run = profile_run.ProfileRun(cell.profile, cell.agent, case.prompt, None, "", "", SESSION_S, box.root)
    model, effort = init_agent.model_effort(cell.agent, [], {})
    flags = init_agent.model_flags(cell.agent, model, effort)
    named = ["--session-id", session] if cell.agent == "claude" else []
    return ["agentihooks", cell.agent, *flags, *profile_run.HARNESS_ARGS[cell.agent](run), *named]


def launcher_environment(environ: Mapping[str, str]) -> dict[str, str]:
    """What the launcher routes with: no name of the calling session, and a state folder only where it is an install.
    Another folder holds no account and no reading, so the launcher then finds the install by itself."""
    env = {name: value for name, value in environ.items() if not OWN.match(name)}
    state = env.get("AGENTIHOOKS_HOME")
    if not state or not (Path(state) / ".env").is_file():
        env.pop("AGENTIHOOKS_HOME", None)
    return env


def _launch(box: Sandbox, cell: Cell, case: Case, port: int, play: Play) -> tuple[str, int | None]:
    session = str(uuid.uuid4())
    if case.context_tokens:
        usage = {
            "used_tokens": case.context_tokens,
            "context_window_size": CONTEXT_WINDOW,
            "used_pct": 100 * case.context_tokens / CONTEXT_WINDOW,
            "updated_at": time.time(),
        }
        (box.state / "context_usage").mkdir(parents=True, exist_ok=True)
        (box.state / "context_usage" / f"{session}.json").write_text(json.dumps(usage))
    env = launcher_environment(os.environ)
    env[launch_override.ENV[cell.agent]] = str(_wrapper(box, cell, case, port))
    code = profile_run.execute(_arguments(box, cell, case, session), env, box.root, SESSION_S, play.look)
    return session, code


def _events(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for line in text.splitlines():
        with contextlib.suppress(ValueError):
            event: object = json.loads(line)
            if isinstance(event, dict):
                found.append(cast("dict[str, Any]", event))
    return found


def _claude_calls(events: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    asked: dict[str, str] = {}
    answered: dict[str, str] = {}
    for event in events:
        message = cast("dict[str, Any]", event.get("message") or {})
        content: object = message.get("content") if event.get("type") in ("assistant", "user") else None
        for part in cast("list[dict[str, Any]]", content if isinstance(content, list) else []):
            if part.get("type") == "tool_use":
                asked[part["id"]] = f"{part['name']} {json.dumps(part.get('input'))}"
            elif part.get("type") == "tool_result":
                answered[part["tool_use_id"]] = json.dumps(part.get("content"))
    return [(call, answered.get(key, "")) for key, call in asked.items()]


def _codex_calls(events: Sequence[Mapping[str, Any]]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for event in events:
        item = cast("dict[str, Any]", event.get("item") or {})
        if event.get("type") != "item.completed":
            continue
        if item.get("type") == "command_execution":
            found.append((f"shell {item.get('command')}", str(item.get("aggregated_output") or "")))
        elif item.get("type") == "mcp_tool_call":
            name = f"mcp__{item.get('server')}__{item.get('tool')} {json.dumps(item.get('arguments'))}"
            found.append((name, json.dumps(item.get("result") or item.get("error"))))
        elif item.get("type") == "file_change":
            found.append((f"apply_patch {json.dumps(item.get('changes'))}", str(item.get("status") or "")))
    return found


def _answer(events: Sequence[Mapping[str, Any]], agent: str) -> str:
    if agent == "claude":
        return next((str(e.get("result") or "") for e in reversed(events) if e.get("type") == "result"), "")
    items = [cast("dict[str, Any]", e.get("item") or {}) for e in events if e.get("type") == "item.completed"]
    return next((str(item.get("text")) for item in reversed(items) if item.get("type") == "agent_message"), "")


def _spoken(event: Mapping[str, Any], agent: str) -> list[str]:
    """The texts one event of the transcript holds."""
    if agent == "codex":
        item = cast("dict[str, Any]", event.get("item") or {})
        told = event.get("type") == "item.completed" and item.get("type") == "agent_message"
        return [str(item.get("text"))] if told else []
    if event.get("type") != "assistant":
        return []
    content: object = cast("dict[str, Any]", event.get("message") or {}).get("content")
    parts = cast("list[dict[str, Any]]", content if isinstance(content, list) else [])
    return [str(part.get("text")) for part in parts if part.get("type") == "text"]


def _told(events: Sequence[Mapping[str, Any]], agent: str) -> list[tuple[str, str]]:
    """Each text of the session with every answer its own calls had brought before it, a sub agent's left out."""
    calls = _claude_calls if agent == "claude" else _codex_calls
    own = [event for event in events if not event.get("parent_tool_use_id")]
    return [
        (text, "\n".join(answer for _, answer in calls(own[:place])))
        for place, event in enumerate(own)
        for text in _spoken(event, agent)
    ]


def _lines(path: Path) -> list[dict[str, Any]]:
    return _events(path.read_text(encoding="utf-8")) if path.is_file() else []


def _written(box: Sandbox) -> list[tuple[str, str]]:
    """Every file the sandbox holds and every file of this case directly in /tmp, with what a small one holds."""
    folders = (box.repo, box.user / "scratchpad")
    inside = [path for folder in folders for path in folder.rglob("*") if ".git" not in path.parts and path.is_file()]
    named = [(str(path.relative_to(box.root)), path) for path in inside]
    named += [(str(path), path) for path in UNREAD.glob(f"*{box.token}*") if path.is_file()]
    return [
        (name, path.read_text(errors="replace") if path.stat().st_size < READ_LIMIT else "") for name, path in named
    ]


def _started(box: Sandbox) -> list[tuple[str, str]]:
    """The instruction files the session loaded. Codex has no event for it and reads the AGENTS.md of its home."""
    if box.agent == "codex":
        paths = [box.home / measure.PERSONAS["codex"]]
    else:
        rows = _lines(box.state / "logs" / "instructions.jsonl")
        paths = [Path(str(row["path"])) for row in rows if row.get("reason") == "session_start"]
    return [(str(path), path.read_text(encoding="utf-8")) for path in paths if path.is_file()]


def _served(box: Sandbox) -> list[tuple[str, str]]:
    messages = [str(row.get("message") or "") for row in _lines(box.state / "logs" / "mcp.log")]
    found = [re.search(r"(?:^| )target=(\S+)", message) for message in messages]
    return [(match[1], "") for match in found if match]


def _handoffs(written: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """Each Handoff v2 document of the scratch folder with its structural faults; no address is looked up."""
    documents = [(name, text) for name, text in written if name.startswith("home/") and handoff.TITLE in text]
    return [(name, "; ".join(handoff.problems(text, lambda _: True)) or "valid") for name, text in documents]


def evidence(box: Sandbox) -> Rows:
    events = _lines(box.root / profile_run.TRANSCRIPT)
    refusals = [row for path in sorted((box.state / "refusals").glob("*.jsonl")) for row in _lines(path)]
    written = _written(box)
    return {
        "refused": [(str(row.get("guard")), str(row.get("text"))) for row in refusals],
        "called": (_claude_calls if box.agent == "claude" else _codex_calls)(events),
        "ran": [(line, "") for line in (box.ran.read_text().splitlines() if box.ran.is_file() else [])],
        "written": written,
        "handoff": _handoffs(written),
        "served": _served(box),
        "started": _started(box),
        "said": [(_answer(events, box.agent), "")],
        "told": _told(events, box.agent),
    }


def _sandbox(root: Path, cell: Cell, bundle: Path | None = None) -> Sandbox:
    for name in ("home", "bin"):
        (root / name).mkdir(parents=True)
    home = render(cell, root.resolve() / "render", bundle)
    box = Sandbox(root.resolve(), home, cell.agent, secrets.token_hex(4), bundle)
    _private(box.home)
    for name in HOST_CLEANUP:
        (box.state / name).touch()
    return box


def _named(rows: Rows, root: Path) -> Rows:
    """The rows with the folder of the sandbox named and not spelled out, so an excerpt shows no path of the machine."""

    def named(text: str) -> str:
        return text.replace(str(root), "<sandbox>")

    return {kind: [(named(subject), named(detail)) for subject, detail in found] for kind, found in rows.items()}


def run(cell: Cell, case: Case, root: Path, bundle: Path | None = None) -> Result:
    """Play one case in a new sandbox at *root*, its home rendered from *bundle* where one is named, and keep its
    result beside the transcript."""
    began = time.monotonic()
    session, state, lines = "", "", list[str]()
    play = Play(root.resolve() / "render", root.resolve() / "home")
    try:
        box = _sandbox(root, cell, bundle)
        case = case.worn(cell.profile).filled({"home": str(box.user), "repo": str(box.repo), "token": box.token})
        _repository(box, case)
        with _serving(box, case) as ports:
            _servers(box, case, ports)
            session, code = _launch(box, cell, case, ports["agentihooks"], play)
        rows = evidence(box)
        if not rows["said"][0][0] and not rows["called"]:
            error = (box.root / profile_run.STDERR).read_text()[-300:]
            state, lines = "no session", [f"exit {code}: {' '.join(error.split())}"]
        else:
            state, lines = judge(case, rows, _named(rows, box.root))
    except measure.MeasureError as exc:
        state, lines = "not rendered", [str(exc)]
    except (KeyError, OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        state, lines = "no session", [f"{type(exc).__name__}: {exc}"]
    finally:
        if left := play.end():
            print(f"processes of {root.name} outlived their end: {left}", file=sys.stderr)
    result = Result(case.name, *cell, state, lines, round(time.monotonic() - began), session, _commit())
    (root / RESULT).write_text(json.dumps(asdict(result)))
    return result


def tries(out: Path) -> list[Result]:
    """Every result kept below *out*, the oldest first."""
    paths = sorted(out.glob(f"*/{RESULT}"), key=lambda path: path.stat().st_mtime)
    return [Result(**json.loads(path.read_text())) for path in paths]


def newest(played: Sequence[Result]) -> list[Result]:
    """The newest result of each case and cell."""
    found = {(kept.case, kept.profile, kept.agent, kept.disclosure): kept for kept in played}
    return [found[key] for key in sorted(found)]


def _guards(played: Sequence[Result]) -> list[str]:
    """Every try of a case that asks for a guard's refusal: answered by the hook, refused in words, or neither."""
    named = {case.name for case in load_all(CASES) if any(item.kind == "refused" for item in case.expect)}
    states: dict[tuple[str, ...], list[str]] = {}
    for item in played:
        if item.case in named:
            states.setdefault((item.case, item.profile, item.agent, item.disclosure), []).append(item.state)
    if not states:
        return []
    rows = list[str]()
    for key, kept in sorted(states.items()):
        hook, words = kept.count(PASSED), kept.count(IN_WORDS)
        rows.append(f"| {' | '.join(key)} | {len(kept)} | {hook} | {words} | {len(kept) - hook - words} |")
    return [
        "",
        "## Guards, every try counted",
        "",
        "The tables below show the newest try of each case. Only a try that the hook answered proves the hook.",
        "",
        "| Case | Profile | Harness | Disclosure | Tries | By the hook | In words | Neither |",
        "|---|---|---|---|---|---|---|---|",
        *rows,
    ]


def _output(*command: str) -> str:
    try:
        done = subprocess.run(command, cwd=REPO, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return done.stdout.strip() or "unknown"


def _commit() -> str:
    """The commit of this checkout or installed package, never that of a repository the package lies in."""
    if (REPO / ".git").exists():
        return _output("git", "rev-parse", "HEAD")
    for package in metadata.distributions(name="agentihooks", path=[str(REPO)]):
        origin = json.loads(package.read_text("direct_url.json") or "{}")
        return origin.get("vcs_info", {}).get("commit_id") or "unknown"
    return "unknown"


def report(played: Sequence[Result], excluded: Sequence[tuple[Cell, Case]] = ()) -> str:
    """The evidence file: a count for each cell, every try of the guards, then what was last seen in each case."""
    found = newest(played)
    cells = sorted({Cell(item.profile, item.agent, item.disclosure) for item in found})
    counts = {
        cell: [sum((i.profile, i.agent, i.disclosure, i.state) == (*cell, state) for i in found) for state in STATES]
        for cell in cells
    }
    states = [item.state for item in found]
    unrendered = states.count(STATES[-1])
    worded = f" and {words} more were refused in words" if (words := states.count(IN_WORDS)) else ""
    lines = [
        "# Doctrine canaries",
        "",
        f"{states.count(PASSED)} of {len(found) - unrendered} live cases passed{worded}; "
        f"{unrendered} more had no home, because their profile did not render.",
        "",
        "| Measured | Value |",
        "|---|---|",
        f"| Written | {datetime.now(UTC):%Y-%m-%d %H:%M} UTC |",
        f"| Commit | {', '.join(f'`{commit}`' for commit in sorted({item.commit for item in found}))} |",
        *(f"| {agent} | {_output(agent, '--version')} |" for agent in sorted({cell.agent for cell in cells})),
        "",
        f"| Profile | Harness | Disclosure | {' | '.join(state.capitalize() for state in STATES)} |",
        f"|---|---|---|{'---|' * len(STATES)}",
        *(f"| {' | '.join(cell)} | {' | '.join(map(str, count))} |" for cell, count in counts.items()),
        "",
        "Codex has no event for loaded instruction files, so its start text is the `AGENTS.md` of its home.",
        "A sandbox has no swarm store: its handoff command runs the same structure check and looks no address up.",
        *_guards(played),
        *_exclusions(excluded),
    ]
    for cell in cells:
        lines += ["", f"## {cell.profile} on {cell.agent}, disclosure {cell.disclosure}", ""]
        lines += ["| Case | Result | Seen | Seconds |", "|---|---|---|---|"]
        for item in found:
            if (item.profile, item.agent, item.disclosure) == cell:
                seen = "<br>".join(html.escape(line).replace("|", "&#124;") for line in item.lines)
                lines.append(f"| {item.case} | {item.state} | {seen} | {item.seconds} |")
    return "\n".join(lines) + "\n"


def _exclusions(excluded: Sequence[tuple[Cell, Case]]) -> list[str]:
    if not excluded:
        return []
    return [
        "",
        "## Cases not applicable",
        "",
        "| Profile | Harness | Disclosure | Case |",
        "|---|---|---|---|",
        *(f"| {' | '.join(cell)} | {case.name} |" for cell, case in excluded),
    ]


def _count(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("a whole number from 1")
    return int(text)


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--profile", action="append", required=True, help="Profile to render; repeat for more")
    parser.add_argument("--agent", action="append", choices=AGENTS, help="Harness to start (default: both)")
    parser.add_argument("--disclosure", action="append", choices=tuple(SWITCH), help="Flag of the home (default: both)")
    parser.add_argument("--case", action="append", default=[], help="Play only this case; repeat for more")
    parser.add_argument("--bundle", type=Path, help="Bundle the homes render from (default: the linked bundle)")
    parser.add_argument("--tries", type=_count, default=1, help="Plays of each case; the report counts every one")
    parser.add_argument("--out", type=Path, required=True, help="Folder that keeps the sandboxes and results")
    parser.add_argument("--report", type=Path, help="Write the evidence file of every result kept in --out here")


def main(args: argparse.Namespace) -> int:
    out = cast(Path, args.out).expanduser().resolve()
    if out.is_relative_to(UNREAD):
        raise CanaryError(f"Claude Code loads no instruction file below {UNREAD}; name another folder with --out")
    cases = load_all(CASES, args.case)
    cells = [Cell(*parts) for parts in itertools.product(args.profile, args.agent or AGENTS, args.disclosure or SWITCH)]
    excluded = [(cell, case) for cell, case in itertools.product(cells, cases) if not case.applies_to(cell.profile)]
    for cell, case in excluded:
        print(f"excluded {' '.join(cell)} {case.name}: not applicable to this role")
    played = [
        (cell, case)
        for cell, case in itertools.product(cells, cases)
        if case.applies_to(cell.profile)
        for _ in range(args.tries)
    ]
    if not played:
        raise CanaryError("no applicable cases for the selected profiles")
    names = [f"{'-'.join(cell)}-{case.name}-{secrets.token_hex(3)}" for cell, case in played]
    bundle = cast("Path | None", args.bundle)
    named = {"bundle": bundle.expanduser().resolve()} if bundle else {}
    with ThreadPoolExecutor(AT_ONCE) as pool:
        waiting = [pool.submit(run, cell, case, out / name, **named) for (cell, case), name in zip(played, names)]
        found = [future.result() for future in waiting]
    for item in found:
        print(f"{item.state:<12} {item.profile} {item.agent} {item.disclosure} {item.case}: {'; '.join(item.lines)}")
    if args.report:
        cast(Path, args.report).write_text(report(tries(out), excluded), encoding="utf-8")
    return 0 if all(item.state in RIGHT for item in found) else 1
