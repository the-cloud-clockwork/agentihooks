from __future__ import annotations

import argparse
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, cast

from scripts import owned_exec
from scripts.hive import machine, names
from scripts.hive.auth import HiveError
from scripts.scheduler.process_interval import Interval
from scripts.storage.errors import StoreError
from scripts.swarm.store import SwarmError, connect
from scripts.swarm_v2.herdr.hive_agents import collect
from scripts.swarm_v2.herdr.hive_view import Projection

INTERVAL_S = 5
TIMEOUT_S = 10


def ssh(target: str, identity_file: str = "", known_hosts_file: str = "", *, tty: bool = False) -> list[str]:
    if not machine.terminal_target(target):
        raise HiveError("a pod needs an explicit SSH terminal target")
    command = [
        "ssh",
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "ConnectTimeout=5",
        "-o",
        "ServerAliveInterval=5",
        "-o",
        "ServerAliveCountMax=2",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ClearAllForwardings=yes",
    ]
    if identity_file:
        command.extend(["-i", identity_file, "-o", "IdentitiesOnly=yes"])
    if known_hosts_file:
        command.extend(["-o", f"UserKnownHostsFile={known_hosts_file}"])
    return [*command, *(["-tt"] if tty else ["-T"]), target]


def response(done: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if done.returncode:
        raise HiveError("Herdr command did not answer")
    reply = json.loads(machine.last_line(done.stdout))
    if "error" in reply or not isinstance(reply.get("result"), dict):
        raise HiveError("Herdr returned no usable result")
    return reply["result"]


class Runtime:
    def __init__(self, session: str, environ: dict[str, str]) -> None:
        self.session = session
        self.environ = {key: value for key, value in environ.items() if not key.startswith("HERDR_")}
        self.server: subprocess.Popen[bytes] | None = None

    def cli(self, args: list[str]) -> dict[str, Any]:
        return response(
            subprocess.run(
                ["herdr", "--session", self.session, *args],
                env=self.environ,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        )

    def ensure(self) -> None:
        done = subprocess.run(
            ["herdr", "--session", self.session, "status", "server", "--json"],
            env=self.environ,
            capture_output=True,
            text=True,
            timeout=TIMEOUT_S,
            check=False,
        )
        status = cast(dict[str, Any], json.loads(done.stdout) if done.returncode == 0 else {})
        if status.get("running"):
            if status.get("compatible") is False:
                raise HiveError("the dedicated Herdr server is incompatible")
            return
        if self.server is not None and self.server.poll() is None:
            return
        kept = {
            key: value
            for key, value in self.environ.items()
            if key in {"HOME", "PATH", "LANG", "TERM", "SHELL"} or key.startswith("XDG_")
        }
        kept["SHELL"] = "/bin/bash"
        argv, child_env = owned_exec.command(
            ["herdr", "--session", self.session, "server"], kind="herdr-session", env=kept, stdio=False
        )
        self.server = subprocess.Popen(
            list(argv),
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def panes(self, target: str) -> list[dict[str, Any]]:
        command = ssh(
            target,
            self.environ.get("HIVE_HERDR_IDENTITY_FILE", ""),
            self.environ.get("HIVE_HERDR_KNOWN_HOSTS_FILE", ""),
        )
        result = response(
            subprocess.run(
                [*command, "herdr --session default pane list"],
                env=self.environ,
                capture_output=True,
                text=True,
                timeout=TIMEOUT_S,
                check=False,
            )
        )
        return result["panes"]

    def close(self) -> None:
        if self.server is not None and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=TIMEOUT_S)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait()


def target_map(text: str) -> dict[str, str]:
    decoded = json.loads(text)
    if not isinstance(decoded, dict):
        raise HiveError("HIVE_HERDR_TARGETS must be a mapping")
    entries = cast(dict[object, object], decoded)
    if any(not isinstance(key, str) or not machine.terminal_target(value) for key, value in entries.items()):
        raise HiveError("HIVE_HERDR_TARGETS must map members or ordinals to explicit SSH targets")
    return {str(key): machine.terminal_target(value) for key, value in entries.items()}


def view(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    parser.add_argument("--terminal", required=True)
    parser.add_argument("--identity-file", default="")
    parser.add_argument("--known-hosts-file", default="")
    args = parser.parse_args(argv)
    command = ssh(args.target, args.identity_file, args.known_hosts_file, tty=True)
    remote = shlex.join(["herdr", "--session", "default", "terminal", "attach", args.terminal])
    stopped = threading.Event()
    child: subprocess.Popen[bytes] | None = None

    def attach() -> None:
        nonlocal child
        try:
            if child is None or child.poll() is not None:
                child = subprocess.Popen([*command, remote])
        except OSError:
            stopped.set()
            raise

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, lambda _signal, _frame: stopped.set())
    interval = Interval(attach, every=INTERVAL_S, at_once=True)
    interval.start()
    try:
        stopped.wait()
    finally:
        try:
            interval.close()
        finally:
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["view"]:
        return view(argv[1:])
    parser = argparse.ArgumentParser()
    parser.add_argument("--hive", required=True)
    parser.add_argument("--session", default="default")
    args = parser.parse_args(argv)
    if not names.valid(args.hive):
        parser.error("--hive must be the canonical hive code")
    if args.session == "default" and os.environ.get("HIVE_HERDR_HOME") != str(Path.home()):
        parser.error("default session requires HIVE_HERDR_HOME to identify the dedicated HOME")
    try:
        targets = target_map(os.environ.get("HIVE_HERDR_TARGETS", "{}"))
    except (HiveError, ValueError) as failed:
        parser.error(str(failed))
    stopped = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda _signal, _frame: stopped.set())
    runtime = Runtime(args.session, dict(os.environ))
    projection = Projection(args.hive, runtime.cli)

    def reconcile() -> None:
        try:
            runtime.ensure()
            active, held = collect(connect(), args.hive, runtime.panes, targets, int(time.time() * 1000))
            projection.sync(active, held)
        except (HiveError, SwarmError, StoreError, OSError, ValueError, subprocess.SubprocessError) as failed:
            print(f"hive Herdr pass unavailable: {type(failed).__name__}", file=sys.stderr, flush=True)
        except BaseException:
            stopped.set()
            raise

    interval = Interval(reconcile, every=INTERVAL_S, at_once=True)
    interval.start()
    try:
        stopped.wait()
    finally:
        try:
            interval.close()
        finally:
            runtime.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
