import os
from pathlib import Path
from typing import Any

import pytest


@pytest.mark.feature("note-write-bounded-index")
def test_filling_is_a_detached_job_and_overlapping_starts_do_not_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.instruction_register import note_index_job

    held: list[int] = []
    launches: list[dict[str, Any]] = []

    def spawn(argv: list[str], **kwargs: Any) -> Any:
        held.append(os.dup(kwargs["pass_fds"][0]))
        launches.append({"argv": argv, **kwargs})
        return object()

    monkeypatch.setattr(note_index_job.subprocess, "Popen", spawn)
    monkeypatch.setattr(note_index_job.owned_launches, "job", lambda launch: launch())
    environ = {**os.environ, "AGENTIHOOKS_HOME": str(tmp_path)}
    try:
        assert note_index_job.start("probe", environ)
        assert not note_index_job.start("probe", environ)
        assert len(launches) == 1
        assert launches[0]["start_new_session"] is True
        assert launches[0]["argv"][-1] == "probe"
    finally:
        for descriptor in held:
            os.close(descriptor)
    assert note_index_job.start("probe", environ)
    os.close(held[-1])


@pytest.mark.feature("note-write-bounded-index")
def test_the_host_port_starts_the_same_filling_job(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.instruction_register import note_index_job
    from scripts.swarm.store import RedisStore
    from scripts.tick.adapters.host import local_host
    from scripts.tick.deadline import Deadline
    from tests.store_double import StoreDouble

    calls: list[str] = []
    monkeypatch.setattr(note_index_job, "start", lambda slug, environ: calls.append(slug))
    host = local_host(RedisStore(StoreDouble()), "probe", {})
    host.run({"job": "note index"}, deadline=Deadline.after(10))
    assert calls == ["probe"]
