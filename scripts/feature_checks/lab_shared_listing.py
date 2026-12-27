"""Live check that the installed CI lab lists the refs of a repository once for every head one release step starts and
again in the next step, asked of its scheduler over a git repository in a folder of its own."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.feature_checks import lab_start_branches

HEADS = 3


def once() -> bool:
    """Whether each of two release steps that start `HEADS` carried heads asks the repository for its refs once."""
    from scripts.ci_lab import pass_times, scheduler
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    client = proof._lab_client(proof._LabRecords())
    with TemporaryDirectory() as folder:
        repo, live = cast(Any, lab_start_branches)._repository(Path(folder))
        expander = scheduler.MirrorExpander(Path(folder), Path(folder), *cast(Any, (None, None, None)))
        engine = scheduler.Scheduler(client, *cast(Any, (None, SimpleNamespace(expander=expander), None)))
        request = scheduler.GradeRequest(repo, live, live, scheduler.Priority.PULL_REQUEST, "check", False)
        due = [(f"lane-{number}", "{}", {"lane": f"lane-{number}"}, request) for number in range(HEADS)]

        def start(*_: object) -> str:
            return str(expander.reachable(repo, live))

        with (
            patch.object(engine, "_waiting", return_value=([], due, [])),
            patch.object(engine, "_start", start),
            pass_times.counted() as steps,
        ):
            answers = [cast(Any, engine)._release(at) for at in (1000, 2000)]
    return answers == [["True"] * HEADS] * 2 and len(steps.get("listing", ())) == len(answers)
