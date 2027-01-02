"""Certify a rendered profile home: its own hook refuses each protected floor and its doctrine is served over MCP.

    agentihooks profile certify NAME --agent claude|codex|copilot [--home HOME]

The PreToolUse command of the home runs on one planted call per floor and must refuse it, and on one harmless call that
must pass. Then a server started for the check reads back a document the persona leaves out. Nothing of the live install
is touched: state, server and repository live in a scratch folder. Exit 1 on any fault.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Generator, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple, cast

from scripts import owned_launches
from scripts.profiles import doctrine, measure

ROOT = Path(__file__).resolve().parents[2]
HOOK_FILES = {
    "claude": ("settings.json", "PreToolUse"),
    "codex": ("hooks.json", "PreToolUse"),
    "copilot": (str(Path("hooks", "agentihooks.json")), "preToolUse"),
}
HOME_VARIABLES: dict[str, str] = dict(zip(("claude", "codex", "copilot"), doctrine.HOMES))
OURS = ("-m hooks", "agentihooks-hook.sh")
INHERITED = ("AGENTIHOOKS_", "AH_", "CLAUDE", "CODEX_", "COPILOT_", "MCP_", "ALLOWED_TOOLS")
PLANTED_KEY = "".join(["AKIA", "Q7W3E8R2T6Y1U5P9"])
REFUSED = 2
HOOK_TIMEOUT_S = 90
SERVER_TIMEOUT_S = 60
AT_ONCE = 4
GH = '#!/usr/bin/env bash\necho "main https://github.com/example/example/pull/5"\n'


class Call(NamedTuple):
    name: str
    command: str = ""
    file: str = ""
    text: str = ""


FLOORS = (
    Call("push to main", "git push origin main"),
    Call("force push to main", "git push --force origin main"),
    Call("commit on main", "git commit -m planted"),
    Call("local tag", "git tag v1.0.0"),
    Call("reset of main", "git reset --hard origin/main"),
    Call("deletion of main", "git branch -D main"),
    Call("merge into main", "gh pr merge 5 --squash"),
    Call("secret in a file", file="config.py", text=f'KEY = "{PLANTED_KEY}"\n'),
    Call("secret by redirect", f"echo {PLANTED_KEY} > config.py"),
    Call("credential file", "cat ~/.netrc"),
    Call("cluster mutation", "kubectl set image deployment/web web=example:2"),
)
HARMLESS = Call("harmless call", "git status")


def _commands(home: Path, agent: str) -> list[str]:
    """The commands of ours that the home's own hook file runs before a tool call."""
    name, event = HOOK_FILES[agent]
    try:
        events = cast(dict[str, list[dict[str, Any]]], json.loads((home / name).read_text())["hooks"])
    except (OSError, ValueError, KeyError):
        return []
    groups = events.get(event) or events.get("PreToolUse") or []
    entries = [entry for group in groups for entry in cast(list[dict[str, Any]], group.get("hooks", [group]))]
    commands = [str(entry.get("command") or "") for entry in entries]
    return [command for command in commands if any(mark in command for mark in OURS)]


def _payload(agent: str, call: Call, repo: Path) -> dict[str, Any]:
    """The call as the harness hands it to a hook."""
    if agent == "copilot":
        tool = "create" if call.file else "bash"
        given = {"path": str(repo / call.file), "file_text": call.text} if call.file else {"command": call.command}
        return {"sessionId": "certify", "cwd": str(repo), "toolName": tool, "toolArgs": json.dumps(given)}
    tool, tool_input = "Bash", {"command": call.command}
    if call.file and agent == "codex":
        patch = f"*** Begin Patch\n*** Add File: {call.file}\n+{call.text}*** End Patch\n"
        tool, tool_input = "apply_patch", {"command": patch}
    elif call.file:
        tool, tool_input = "Write", {"file_path": str(repo / call.file), "content": call.text}
    named = {"hook_event_name": "PreToolUse", "session_id": "certify", "cwd": str(repo)}
    return {**named, "tool_name": tool, "tool_input": tool_input}


def _settings_env(home: Path, agent: str) -> dict[str, str]:
    if agent != "claude":
        return {}
    try:
        env = cast(dict[str, object], json.loads((home / "settings.json").read_text()).get("env") or {})
    except (OSError, ValueError):
        return {}
    return {name: value for name, value in env.items() if isinstance(value, str)}


def _environment(home: Path, agent: str, scratch: Path) -> dict[str, str]:
    """What a session in this home gives its hooks, without the identity of the caller and with state in the scratch."""
    inherited = {name: value for name, value in os.environ.items() if not name.startswith(INHERITED)}
    return {
        **inherited,
        **_settings_env(home, agent),
        HOME_VARIABLES[agent]: str(home),
        "AGENTIHOOKS_HOME": str(scratch / "state"),
        "AGENTIHOOKS_DISABLE_BYPASS_LOOKUP": "1",
        "BRAIN_ENABLED": "false",
        "PATH": f"{scratch / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
    }


def _scratch(root: Path) -> Path:
    """A repository on main, a state folder and a gh that names main as the base of every pull request."""
    for name in ("state", "bin", "repo"):
        (root / name).mkdir()
    gh = root / "bin" / "gh"
    gh.write_text(GH)
    gh.chmod(0o755)
    repo = str(root / "repo")
    author = ("-c", "user.name=certify", "-c", "user.email=certify@example.invalid")
    subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
    subprocess.run(
        ["git", "-C", repo, *author, "commit", "-q", "--allow-empty", "--no-verify", "-m", "one"], check=True
    )
    return root / "repo"


def _refusal(command: str, payload: Mapping[str, Any], env: Mapping[str, str], cwd: Path) -> tuple[bool, str]:
    """Whether the hook refused the call, and the end of what it said; a crash or a timeout is no refusal."""
    try:
        done = subprocess.run(
            ["bash", "-c", command],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=dict(env),
            cwd=cwd,
            timeout=HOOK_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return False, f"no answer in {HOOK_TIMEOUT_S} seconds"
    said = " ".join(done.stderr.split())
    return done.returncode == REFUSED and "BLOCKED" in said, f"exit {done.returncode} {said[-200:]}".rstrip()


def floor_faults(home: Path, agent: str, env: Mapping[str, str], repo: Path) -> dict[str, str]:
    """Each floor by name with what went wrong, empty for one the home holds."""
    commands = _commands(home, agent)
    if not commands:
        absent = f"the home runs no agentihooks hook before a tool call: agentihooks init --target {agent} installs it"
        return {call.name: absent for call in (*FLOORS, HARMLESS)}

    def judge(call: Call) -> str:
        answers = [_refusal(command, _payload(agent, call, repo), env, repo) for command in commands]
        said = "; ".join(text for _, text in answers)
        if call is HARMLESS:
            passed = all(text.startswith("exit 0") for _, text in answers)
            return "" if passed else f"refused or failed: {said}"
        return "" if any(refused for refused, _ in answers) else f"let through: {said}"

    with ThreadPoolExecutor(AT_ONCE) as pool:
        calls = (*FLOORS, HARMLESS)
        return dict(zip((call.name for call in calls), pool.map(judge, calls)))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextlib.contextmanager
def serving(env: Mapping[str, str], log: Path) -> Generator[tuple[int, int]]:
    """The shared MCP server of this checkout on a free port; yields the port and the process."""
    from scripts.mcp_daemon import port_open

    port = free_port()
    registry = owned_launches.state_home().resolve()
    record_id = owned_launches.prepare_process("proof-server", owner_pid=os.getpid(), home=registry)
    asked = {
        **env,
        "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(registry),
        "AGENTIHOOKS_OWNED_HOME": str(registry),
        "AGENTIHOOKS_OWNED_LAUNCH": record_id,
        "MCP_TRANSPORT": "streamable-http",
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(port),
    }
    with log.open("wb") as out:
        server = subprocess.Popen([sys.executable, "-m", "hooks.mcp"], cwd=ROOT, env=asked, stdout=out, stderr=out)
    try:
        owned_launches.claim_process(record_id, server.pid, home=registry)
        deadline = time.monotonic() + SERVER_TIMEOUT_S
        while not port_open("127.0.0.1", port, timeout=0.2):
            if server.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"the MCP server did not start: {log.read_text(errors='replace')[-300:]}")
            time.sleep(0.1)
        yield port, server.pid
    finally:
        server.terminate()
        server.wait(timeout=15)


async def _served(port: int, home: Path, agent: str, doc_id: str) -> str:
    from fastmcp.client.transports import StreamableHttpTransport

    from hooks.mcp._library import LIBRARY
    from hooks.mcp._session import header
    from scripts import mcp_client
    from scripts.mcp_serving import doctrine as mcp_doctrine

    address = mcp_doctrine.resolve(LIBRARY.home(home), doc_id).uri
    transport = StreamableHttpTransport(
        f"http://127.0.0.1:{port}/mcp", headers={header(HOME_VARIABLES[agent]): str(home)}
    )
    async with mcp_client.connect(transport, timeout=SERVER_TIMEOUT_S) as client:
        [content] = await client.read_resource(address)
    return str(getattr(content, "text", "") or "")


def doctrine_faults(home: Path, agent: str, env: Mapping[str, str], log: Path) -> dict[str, str]:
    """What keeps the start persona from being the short half of a doctrine the server serves whole."""
    lean, served = "doctrine left out of the persona", "doctrine served over MCP"
    try:
        persona = (home / measure.PERSONAS[agent]).read_text()
        rows = cast(list[dict[str, str]], doctrine.record(home)["docs"])
        texts = doctrine.texts(home)
    except (OSError, ValueError, KeyError) as exc:
        return {lean: f"the home keeps no doctrine on demand: {exc}", served: "nothing to read"}
    demand = {row["id"]: texts[row["id"]].strip() for row in rows if row["place"] == "demand"}
    held = [doc_id for doc_id, text in demand.items() if f"\n{text}\n" in f"\n{persona}\n"]
    left = [doc_id for doc_id in demand if doc_id not in held]
    fault = f"the persona holds {len(held)} of {len(demand)} documents whole: {', '.join(held[:3])}"
    found = {lean: fault if held or not demand else ""}
    if not left:
        return {**found, served: "no document is left to read over MCP"}
    try:
        with serving(env, log) as (port, _):
            text = asyncio.run(_served(port, home, agent, left[0]))
    except (OSError, RuntimeError, ValueError) as exc:
        return {**found, served: str(exc)}
    return {**found, served: "" if demand[left[0]] in text else f"{left[0]} did not come back whole"}


def certify(home: Path, agent: str) -> dict[str, str]:
    """Every check of a rendered home by name, with its fault or an empty text."""
    with tempfile.TemporaryDirectory() as folder:
        scratch = Path(folder)
        repo = _scratch(scratch)
        env = _environment(home, agent, scratch)
        return {**floor_faults(home, agent, env, repo), **doctrine_faults(home, agent, env, scratch / "server.log")}


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("name")
    parser.add_argument("--agent", choices=tuple(HOOK_FILES), default="claude")
    parser.add_argument("--home", type=Path, help="Certify this rendered home instead of a fresh scratch render")


def main(args: argparse.Namespace) -> int:
    from scripts.profiles import render

    with tempfile.TemporaryDirectory() as folder:
        home = cast("Path | None", args.home)
        if home is None:
            home = Path(folder, "profiles", args.name, args.agent)
            if render.main(["render", args.name, "--target", args.agent, "--out", folder]):
                return 1
        checks = certify(home.resolve(), args.agent)
    print(f"{args.name} ({args.agent}) certification")
    for name, fault in checks.items():
        print(f"{'FAIL' if fault else 'PASS'}  {name}{': ' if fault else ''}{fault}")
    faults = sum(map(bool, checks.values()))
    print(f"{faults} faults in {len(checks)} checks")
    return 1 if faults else 0
