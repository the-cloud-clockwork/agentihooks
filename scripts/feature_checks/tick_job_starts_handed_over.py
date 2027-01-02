"""A tick step that starts the note index job ends before the process of the job started, and the start still happens."""

import tempfile
from collections.abc import Callable
from threading import Event
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.instruction_register import note_index_job
from scripts.swarm import naming
from scripts.tick import pool
from scripts.tick.adapters.host import local_host
from scripts.tick.deadline import Deadline

SLOW_S = 10.0


def holds() -> bool:
    slug = naming.proof_slug(  # pyright: ignore[reportUnknownMemberType]
        {"AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "123456", 1), "AGENTIHOOKS_SWARM_TASK": "jobstart"}
    )
    ended = Event()
    started: list[bool] = []

    def popen(argv: list[str], **kwargs: object) -> None:
        started.append(ended.wait(SLOW_S))

    def unrecorded(start: Callable[[], object]) -> object:
        return start()

    with (
        tempfile.TemporaryDirectory() as home,
        patch.object(note_index_job, "subprocess", SimpleNamespace(Popen=popen, DEVNULL=-3)),
        patch.object(note_index_job.owned_launches, "job", unrecorded),
        pool.running(),
    ):
        host = local_host(cast(Any, None), slug, {"AGENTIHOOKS_HOME": home})
        host.run({"job": "note index"}, deadline=Deadline.after(5))
        ended.set()
    return started == [True]


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
