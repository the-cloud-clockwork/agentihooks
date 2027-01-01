import argparse
import json
import os
import socket
import subprocess
import sys
from typing import Any, cast

from hooks.proc import Process
from hooks.proc import processes as process_table
from hooks.secrets import redact
from scripts import herdr_host, herdr_panes
from scripts.codex_session import attach, supervisor
from scripts.codex_session.binding import EXITED, FAILED, BindingStore
from scripts.swarm import live_binding, naming
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, connect


def call(argv: list[str], environ: dict[str, str]) -> dict[str, Any]:
    done = subprocess.run(
        [herdr_host.binary() or "herdr", *argv], capture_output=True, text=True, timeout=8, env=environ
    )
    if done.returncode:
        raise RuntimeError("herdr process inspection did not answer")
    reply = json.loads(done.stdout)
    if "error" in reply:
        raise RuntimeError("herdr process inspection was refused")
    return cast(dict[str, Any], reply.get("result", {}))


def attached_alive(info: dict[str, Any], table: dict[int, Process]) -> bool | None:
    foreground = cast(list[dict[str, Any]], info.get("foreground_processes") or [])
    if any(str(process.get("name", "")).rsplit("/", 1)[-1] in {"claude", "codex", "copilot"} for process in foreground):
        return True
    if not foreground or not all(
        str(process.get("name", "")).rsplit("/", 1)[-1] in {"bash", "zsh", "sh", "fish", "dash"}
        for process in foreground
    ):
        return None
    shell_pid = info.get("shell_pid")
    shell = table.get(shell_pid) if isinstance(shell_pid, int) else None
    if shell is None:
        return None
    return any(
        process.state != "Z" and process.sid == shell.sid and process.comm in {"claude", "codex", "copilot"}
        for process in table.values()
    )


def inspected(pane_id: str, environ: dict[str, str]) -> dict[str, Any] | None:
    value = call(["pane", "process-info", "--pane", pane_id], environ).get("process_info")
    if not isinstance(value, dict):
        return None
    info = cast(dict[str, Any], value)
    return info if isinstance(info.get("foreground_processes"), list) else None


def left_agents(store: RedisStore, slug: str) -> list[dict[str, Any]]:
    """The agents that left this swarm, the newest last."""
    rows = [json.loads(raw) for raw in store.redis.lrange(store.key(slug, "history"), 0, -1)]
    return [row for row in rows if row.get("execution_id")]


def screen_ended(name: str, info: dict[str, Any], table: dict[int, Process]) -> bool:
    """Whether the pane holds only this agent's own viewer or an idle shell, never a program someone else started."""
    for process in cast(list[dict[str, Any]], info["foreground_processes"]):
        argv = cast(list[str], process.get("argv") or [])
        if "scripts.codex_session" in argv and "attach" in argv and name in argv:
            return True
    return attached_alive(info, table) is False


def launch_owners(slug: str, panes: dict[str, str], launched: list[herdr_panes.PaneRecord]) -> dict[str, str]:
    """The agent this machine launched in each of these panes, by pane, where the pane still holds that terminal."""
    return {
        row.pane_id: naming.plain(row.owner_session)
        for row in launched
        if row.kind == "init-agent"
        and row.owner_swarm == slug
        and row.terminal_id
        and panes.get(row.pane_id) == row.terminal_id
    }


def departed(
    store: RedisStore,
    slug: str,
    panes: dict[str, str],
    launched: list[herdr_panes.PaneRecord],
    table: dict[int, Process],
    environ: dict[str, str],
) -> list[dict[str, Any]]:
    """The rows of these unclaimed panes, terminal by pane, whose agent left the swarm."""
    bindings = BindingStore(store)
    viewed = bindings.viewer_executions(slug, panes)
    named = launch_owners(slug, panes, launched)
    if not viewed and not named:
        return []
    agents = store.agents(slug)
    current = {agent.execution_id for agent in agents} | {naming.plain(agent.name) for agent in agents}
    left = {key: row for row in left_agents(store, slug) for key in (row["execution_id"], naming.plain(row["name"]))}
    rows: list[dict[str, Any]] = []
    for pane in {**viewed, **named}:
        agent = left.get(viewed.get(pane, "")) or left.get(named.get(pane, ""))
        if agent is None or not current.isdisjoint({agent["execution_id"], naming.plain(agent["name"])}):
            continue
        record = bindings.get(slug, agent["execution_id"])
        if record is not None and record.state not in {EXITED, FAILED}:
            continue
        info = inspected(pane, environ)
        if info is None or not screen_ended(agent["name"], info, table):
            continue
        rows.append(
            {
                "slug": slug,
                "agent": agent["name"],
                "execution": agent["execution_id"],
                "pane": pane,
                "terminal": panes[pane],
                "present": True,
                "owned": True,
                "agent_alive": False,
                "viewer_alive": False,
                "reason": f"agent left the swarm: {agent.get('reason') or 'no reason recorded'}",
            }
        )
    return rows


def recorded(
    store: RedisStore,
    panes: dict[str, dict[str, Any]],
    launched: list[herdr_panes.PaneRecord],
    table: dict[int, Process],
    environ: dict[str, str],
) -> list[dict[str, Any]]:
    """The rows of the panes an agent or transport record of any swarm claims."""
    bindings = BindingStore(store)
    rows: list[dict[str, Any]] = []
    for slug in store.slugs():
        agents = {agent.execution_id: agent for agent in store.agents(slug)}
        for record in bindings.viewer_records(slug, {pane: row.get("terminal_id", "") for pane, row in panes.items()}):
            agents.setdefault(
                record.execution_id,
                AgentRecord(
                    record.agent_name,
                    "",
                    record.task_id,
                    execution_id=record.execution_id,
                    transport=APP_SERVER_TRANSPORT,
                ),
            )
        for agent in agents.values():
            if not agent.execution_id:
                continue
            owned = {
                row.pane_id: row.terminal_id
                for row in launched
                if row.kind == "init-agent"
                and row.owner_swarm == slug
                and naming.plain(row.owner_session) == naming.plain(agent.name)
                and row.pane_id == agent.pane_id
            }
            if live_binding.managed(agent):
                record = bindings.get(slug, agent.execution_id)
                if (
                    record is None
                    or record.host_id != socket.gethostname()
                    or not record.server_pid
                    or not record.server_start_identity
                ):
                    continue
                owned.update(bindings.viewers(slug, agent.execution_id))
                alive = supervisor.owns(record, supervisor.start_time)
            else:
                record, alive = None, None
            for pane_id, terminal in owned.items():
                current = panes.get(pane_id)
                if not terminal or current is None or current.get("terminal_id") != terminal:
                    continue
                info = inspected(pane_id, environ)
                if info is None:
                    continue
                processes = cast(list[dict[str, Any]], info["foreground_processes"])
                viewer = any(
                    str(process.get("name", "")).rsplit("/", 1)[-1] in {"codex", "claude", "copilot", "codex-resume"}
                    for process in processes
                )
                if record is None:
                    alive = attached_alive(info, table)
                    if alive is None:
                        continue
                    viewer = alive
                rows.append(
                    {
                        "slug": slug,
                        "agent": agent.name,
                        "execution": agent.execution_id,
                        "pane": pane_id,
                        "terminal": terminal,
                        "present": True,
                        "owned": True,
                        "agent_alive": alive,
                        "viewer_alive": viewer,
                    }
                )
    return rows


def observe(environ: dict[str, str], store: RedisStore | None = None) -> list[dict[str, Any]]:
    store = store or connect()
    panes = {row["pane_id"]: row for row in call(["pane", "list"], environ).get("panes", [])}
    launched = herdr_panes.load(environ)
    table = process_table()
    rows = recorded(store, panes, launched, table, environ)
    for slug in store.slugs():
        claimed = {row["pane"] for row in rows}
        unclaimed = {pane: row.get("terminal_id", "") for pane, row in panes.items() if pane not in claimed}
        rows.extend(departed(store, slug, unclaimed, launched, table, environ))
    known = {row["pane"] for row in rows}
    rows.extend(
        {
            "pane": pane,
            "terminal": row.get("terminal_id", ""),
            "present": True,
            "owned": False,
            "agent_alive": None,
            "viewer_alive": None,
        }
        for pane, row in panes.items()
        if pane not in known
    )
    return rows


def screen(pane: str, environ: dict[str, str]) -> str:
    done = subprocess.run(
        [
            herdr_host.binary() or "herdr",
            "pane",
            "read",
            pane,
            "--source",
            "recent-unwrapped",
            "--lines",
            "40",
            "--format",
            "text",
        ],
        capture_output=True,
        text=True,
        timeout=8,
        env=environ,
    )
    if done.returncode:
        raise RuntimeError("owned pane screen could not be captured")
    return redact(done.stdout, mode="strict")[-8000:]


def snapshot(environ: dict[str, str]) -> list[dict[str, Any]]:
    rows = observe(environ)
    for row in rows:
        if row["agent_alive"] is False or row["viewer_alive"] is False:
            row["last_lines"] = screen(row["pane"], environ)
    return rows


def act(expected: dict[str, Any], action: str, environ: dict[str, str]) -> None:
    current = next(
        (
            row
            for row in observe(environ)
            if all(row.get(key) == expected.get(key) for key in ("slug", "execution", "pane", "terminal"))
        ),
        None,
    )
    if current is None:
        raise RuntimeError("pane ownership changed before action")
    if action == "reopen" and current["agent_alive"] is True and current["viewer_alive"] is False:
        if attach.local_terminal(connect(), current["slug"], current["execution"], environ) is None:
            raise RuntimeError("the execution has no supported detached viewer")
    elif action == "close" and current["agent_alive"] is False:
        call(["pane", "close", current["pane"]], environ)
    else:
        raise RuntimeError("the observed processes changed before action")


def session_environ(environ: dict[str, str], session: str | None) -> dict[str, str]:
    if session is None:
        return environ
    done = subprocess.run(
        [herdr_host.binary() or "herdr", "--session", session, "status", "server"],
        capture_output=True,
        text=True,
        timeout=8,
        env=environ,
    )
    path = next((line.partition(":")[2].strip() for line in done.stdout.splitlines() if line.startswith("socket:")), "")
    if done.returncode or not path:
        raise RuntimeError("the saved herdr session could not be resolved")
    return {**environ, "HERDR_SOCKET_PATH": path}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("probe", "reopen", "close"))
    parser.add_argument("--session")
    args = parser.parse_args(argv)
    try:
        environ = session_environ(dict(os.environ), args.session)
        if args.command == "probe":
            print(json.dumps(snapshot(environ)))
        else:
            act(json.load(sys.stdin), args.command, environ)
        return 0
    except Exception as error:
        print(f"pane probe refused: {type(error).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
