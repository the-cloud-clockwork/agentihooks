from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NoReturn, cast
from unittest.mock import patch

from scripts import init_agent
from scripts.swarm import naming, runtime
from scripts.swarm.store import SwarmConfig


def holds() -> bool:
    class Captured(Exception):
        pass

    observed: list[tuple[float, float, float]] = []

    def run(argv: list[str], *, timeout: float, **kwargs: Any) -> NoReturn:
        args = cast(Any, init_agent)._parser().parse_args(argv[2:])
        inner = cast(Any, init_agent)._launch_seconds(args)
        observed.append((timeout, args.route_timeout, inner))
        raise Captured

    with (
        TemporaryDirectory(prefix="master-start-deadline-") as directory,
        patch.object(runtime, "_ledger_token", return_value={}),
        patch.object(runtime, "proof_ledger", return_value={}),
    ):
        home = Path(directory)
        config = SwarmConfig(slug="probe", repo=str(home), max_eng=0, max_ci=0, code="a1b2c3")
        launcher = cast(Any, runtime.HerdrRuntime(home=home, run=run))
        for lane, agent in (("master", "claude"), ("slave", "claude"), ("master", "codex")):
            name = naming.build(lane, config.code, 1)
            argv = launcher._argv(config, name, agent, "opening", lane, "master")
            if agent == "claude":
                argv += ["--", "--route", "claude-ai"]
            try:
                launcher._launch(config, lane, lane, name, argv)
            except Captured:
                pass
    return observed == [(300, 90, 270), (300, 90, 270), (300, 30, 270)]
