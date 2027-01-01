from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from scripts import owned_launches

PYTHONPATH_STATE = "AGENTIHOOKS_OWNED_PYTHONPATH"


def command_digest(argv: Sequence[str], stdio: bool) -> str:
    payload = json.dumps([list(argv), stdio], separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()


def command(
    argv: Sequence[str],
    *,
    kind: str,
    owner_directory: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    stdio: bool = True,
    seconds: int | None = None,
) -> tuple[tuple[str, ...], dict[str, str]]:
    """Wrap a program so it claims its launch record first, owned by a folder, a time limit in seconds or this process."""
    if not argv:
        raise ValueError("owned command is empty")
    if owner_directory is not None and seconds is not None:
        raise ValueError("launch ticket needs exactly one owner")
    home = owned_launches.state_home(home).resolve()
    digest = command_digest(argv, stdio)
    if seconds is None:
        record_id = owned_launches.prepare_process(
            kind,
            owner_directory=owner_directory,
            owner_pid=os.getpid() if owner_directory is None else None,
            home=home,
            exec_digest=digest,
        )
    else:
        record_id = owned_launches.prepare_job(kind, seconds, home=home, exec_digest=digest)
    child_env = dict(os.environ if env is None else env)
    child_env[PYTHONPATH_STATE] = json.dumps(child_env.get("PYTHONPATH"))
    root = str(Path(__file__).resolve().parent.parent)
    child_env["PYTHONPATH"] = os.pathsep.join(value for value in (root, child_env.get("PYTHONPATH", "")) if value)
    child_env.update(AGENTIHOOKS_OWNED_LAUNCH=record_id, AGENTIHOOKS_OWNED_HOME=str(home))
    mode = () if stdio else ("--no-stdio",)
    return (sys.executable, "-m", "scripts.owned_exec", *mode, "--", *argv), child_env


def ticket(environment: Mapping[str, str]) -> owned_launches.Ticket:
    """The ticket `command` put into the environment of its child."""
    return owned_launches.Ticket(
        environment.get("AGENTIHOOKS_OWNED_LAUNCH", ""), Path(environment.get("AGENTIHOOKS_OWNED_HOME", ""))
    )


def piped(argv: Sequence[str], *, kind: str, env: Mapping[str, str], cwd: str | None = None) -> subprocess.Popen[str]:
    return start_piped(argv, kind=kind, env=env, cwd=cwd)[0]


def start_piped(
    argv: Sequence[str], *, kind: str, env: Mapping[str, str], cwd: str | None = None
) -> tuple[subprocess.Popen[str], owned_launches.Ticket]:
    if not argv:
        raise ValueError("owned command is empty")
    home = owned_launches.state_home().resolve()
    if os.name == "posix":
        binding = command_digest(argv, False)
        record_id = owned_launches.prepare_process(kind, owner_pid=os.getpid(), home=home, exec_digest=binding)
        launch = owned_launches.Ticket(record_id, home)
        child_env = dict(env)
        child_env.pop("AGENTIHOOKS_OWNED_LAUNCH", None)
        child_env.pop("AGENTIHOOKS_OWNED_HOME", None)
        child_env["AGENTIHOOKS_OWNED_REGISTRY_HOME"] = str(home)
        cmd = ("/bin/sh", "-c", 'IFS= read -r ready && [ "$ready" = ready ] && exec "$@"', "--", *argv)
    else:
        cmd, child_env = command(argv, kind=kind, env=env, stdio=False)
        launch = ticket(child_env)
    process = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=cwd,
        env=child_env,
        start_new_session=True,
        text=True,
        errors="replace",
    )
    if os.name == "posix":
        try:
            owned_launches.claim_process(launch.record_id, process.pid, home=home, exec_digest=binding)
            assert process.stdin is not None
            process.stdin.write("ready\n")
            process.stdin.flush()
        except BaseException:
            process.kill()
            process.communicate()
            launch.finish(process)
            raise
    return process, launch


def target_environment(environ: Mapping[str, str]) -> dict[str, str]:
    target = dict(environ)
    target.pop("AGENTIHOOKS_OWNED_LAUNCH", None)
    target.pop("AGENTIHOOKS_OWNED_HOME", None)
    saved = target.pop(PYTHONPATH_STATE, None)
    if saved is not None:
        original = json.loads(saved)
        if original is None:
            target.pop("PYTHONPATH", None)
        elif isinstance(original, str):
            target["PYTHONPATH"] = original
        else:
            raise ValueError("invalid original target PYTHONPATH")
    return target


@dataclass(frozen=True)
class _ClaimedExecution:
    argv: tuple[str, ...]
    environment: dict[str, str]

    @classmethod
    def claim(cls, argv: Sequence[str], *, stdio: bool) -> _ClaimedExecution:
        args = tuple(argv)
        if owned_launches.claim_environment(stdio=stdio, exec_digest=command_digest(args, stdio)) is None:
            raise ValueError("owned command requires a launch ticket")
        return cls(args, target_environment(os.environ))

    def replace(self) -> None:
        os.execvpe(self.argv[0], list(self.argv), self.environment)


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    stdio = args[:1] != ["--no-stdio"]
    if not stdio:
        args.pop(0)
    if not args or args.pop(0) != "--" or not args:
        raise ValueError("owned command requires -- and a program")
    _ClaimedExecution.claim(args, stdio=stdio).replace()


if __name__ == "__main__":
    main()
