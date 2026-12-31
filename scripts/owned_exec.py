from __future__ import annotations

import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from scripts import owned_launches


def command(
    argv: Sequence[str],
    *,
    kind: str,
    owner_directory: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    stdio: bool = True,
) -> tuple[tuple[str, ...], dict[str, str]]:
    if not argv:
        raise ValueError("owned command is empty")
    home = owned_launches.state_home(home).resolve()
    record_id = owned_launches.prepare_process(
        kind,
        owner_directory=owner_directory,
        owner_pid=os.getpid() if owner_directory is None else None,
        home=home,
    )
    child_env = dict(os.environ if env is None else env)
    root = str(Path(__file__).resolve().parent.parent)
    child_env["PYTHONPATH"] = os.pathsep.join(value for value in (root, child_env.get("PYTHONPATH", "")) if value)
    child_env.update(AGENTIHOOKS_OWNED_LAUNCH=record_id, AGENTIHOOKS_OWNED_HOME=str(home))
    mode = () if stdio else ("--no-stdio",)
    return (sys.executable, "-m", "scripts.owned_exec", *mode, "--", *argv), child_env


def main(argv: list[str] | None = None) -> None:
    args = list(sys.argv[1:] if argv is None else argv)
    stdio = args[:1] != ["--no-stdio"]
    if not stdio:
        args.pop(0)
    if not args or args.pop(0) != "--" or not args:
        raise ValueError("owned command requires -- and a program")
    if owned_launches.claim_environment(stdio=stdio) is None:
        raise ValueError("owned command requires a launch ticket")
    os.execvpe(args[0], args, dict(os.environ))


if __name__ == "__main__":
    main()
