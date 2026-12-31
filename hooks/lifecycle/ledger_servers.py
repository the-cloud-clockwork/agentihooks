import json
import os
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from hooks.proc import Process, _process
from scripts.swarm_ledger.ledger_link import address
from scripts.swarm_ledger.server_lifetime import shared


def server_process(row: Process) -> bool:
    return "--serve" in row.argv and (
        any(Path(arg).name == "ledger_server.py" for arg in row.argv[:2])
        or row.argv[1:3] == ("-m", "scripts.swarm_ledger.ledger_server")
    )


def details(row: Process, proc: Path) -> dict:
    root = proc / str(row.pid)
    keys = {b"LEDGER_DIR", b"LEDGER_PORT", b"LEDGER_RUN_PID", b"LEDGER_RUN_START"}
    environ = {}
    for item in (root / "environ").read_bytes().split(b"\0"):
        key, _, value = item.partition(b"=")
        if key in keys:
            environ[key.decode()] = value.decode()
    cwd = os.readlink(root / "cwd")
    selected = Path(environ.get("LEDGER_DIR", str(Path.home() / "development-ledger"))).expanduser()
    folder = selected if selected.is_absolute() else Path(cwd) / selected
    environ["LEDGER_DIR"] = str(folder)
    identity = None
    if "LEDGER_RUN_START" in environ:
        identity = [int(environ["LEDGER_RUN_PID"]), int(environ["LEDGER_RUN_START"])]
    elif (folder / ".server.owner.json").exists():
        saved = json.loads((folder / ".server.owner.json").read_text())
        identity = [saved["pid"], saved["start"]]
    uptime = float((proc / "uptime").read_text().split()[0])
    return {
        "pid": row.pid,
        "port": address(environ)[1],
        "folder": str(folder),
        "cwd": cwd,
        "age": max(0, uptime - row.start_time / os.sysconf("SC_CLK_TCK")),
        "owner": identity,
    }


def orphan(row: Process, info: dict, table: dict[int, Process]) -> str:
    if shared(Path(info["folder"]), info["port"]):
        return ""
    if not Path(info["cwd"]).exists() or not Path(info["folder"]).exists():
        return "working folder is gone"
    if identity := info["owner"]:
        parent = table.get(identity[0])
        if parent is None or parent.start_time != identity[1] or parent.state == "Z":
            return "starting run ended"
    elif row.ppid == 1:
        return "starting run ended without an owner record"
    return ""


def terminate(row: Process, proc: Path) -> None:
    try:
        handle = os.pidfd_open(row.pid)
    except ProcessLookupError:
        return
    try:
        if (current := _process(row.pid, proc)) is None:
            return
        if current.start_time != row.start_time:
            raise ProcessLookupError("server identity changed")
        with suppress(ProcessLookupError):
            signal.pidfd_send_signal(handle, signal.SIGTERM)
            deadline = time.monotonic() + 1
            while current := _process(row.pid, proc):
                if current.start_time != row.start_time or current.state == "Z":
                    return
                if time.monotonic() >= deadline:
                    signal.pidfd_send_signal(handle, signal.SIGKILL)
                    return
                time.sleep(0.02)
    finally:
        os.close(handle)


def sweep_servers(
    table: dict[int, Process], home: Path, scope: str = "", act: bool = False, proc: Path = Path("/proc")
) -> list[dict]:
    records = []
    for row in table.values():
        if not server_process(row):
            continue
        try:
            info = details(row, proc)
            if scope and not any(Path(info[key]).is_relative_to(scope) for key in ("folder", "cwd")):
                continue
            if not (reason := orphan(row, info, table)):
                continue
            info.update(reason=reason, action="would stop")
            if act:
                terminate(row, proc)
                info["action"] = "stopped"
                with (home / "gc-ledger-servers.jsonl").open("a") as log:
                    log.write(json.dumps(info) + "\n")
            records.append(info)
        except (OSError, ValueError, KeyError) as exc:
            records.append({"pid": row.pid, "action": "error", "error": str(exc)})
    return records


def retire_hosted(
    home: Path,
    environ: Mapping[str, str] = os.environ,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[str]:
    from scripts.swarm_ledger import hosted_probe

    if not hosted_probe.address(environ):
        return []
    stack = Path(environ.get("AGENTIHOOKS_HOME") or home / ".agentihooks") / "swarm-stack"
    if (stack / "compose.yaml").is_file():
        from scripts.swarm.stack_init import BUNDLED

        overlays = stack / "deploy" / "compose"
        overlays.mkdir(parents=True, exist_ok=True)
        for name in ("adopt.yaml", "tailnet.yaml", "start-tailnet.sh"):
            shutil.copyfile(BUNDLED / "deploy" / "compose" / name, overlays / name)
    from scripts.swarm.stack_init import project as stack_project

    project = stack_project(stack)
    services = {"swarm", "api", "front", "swarm-tailnet", "controller", "nats", "redis", "redis-tailnet"}
    removed: list[str] = []
    try:
        result = run(
            [
                "docker",
                "ps",
                "--all",
                "--filter",
                f"label=com.docker.compose.project={project}",
                "--format",
                '{{.Label "com.docker.compose.service"}} {{.ID}}',
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        )
        rows = [parts for row in result.stdout.splitlines() if len(parts := row.split()) == 2]
        if any(parts[0] in {"hive", "nats-tailnet"} for parts in rows):
            services.discard("nats")
        containers = [parts[1] for parts in rows if parts[0] in services]
        if containers:
            run(
                ["docker", "container", "rm", "--force", *containers],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            removed.append(f"Retired {len(containers)} local ledger containers; volumes preserved.")
    except FileNotFoundError:
        removed.append("Docker is unavailable; no local ledger containers were removed.")
    stopgap = home / ".agentihooks" / "ledger-local.env"
    if stopgap.exists():
        stopgap.unlink()
        removed.append("Removed obsolete local ledger settings.")
    return removed


def reconcile_install(rendered: Mapping[str, Any]) -> None:
    environ = {**rendered.get("_agentihooks", {}).get("env", {}), **rendered.get("env", {}), **os.environ}
    for message in retire_hosted(Path.home(), environ):
        print(message)
