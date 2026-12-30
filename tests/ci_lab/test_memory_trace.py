import json
import threading
from pathlib import Path
from types import SimpleNamespace
from urllib.request import urlopen

import pytest

from scripts.ci_lab import lease_api, memory_trace, pass_times, service
from tests.joined_server import joined

MIB = 1024**2


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_steps_keep_separate_parent_child_and_shared_tree_peaks_even_on_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = [0.0]
    held = [memory_trace.Reading(700 * MIB, 0, 700 * MIB)]
    trace = memory_trace.Trace(lambda: held[0], lambda: now[0])
    with trace.watching("pass") as work:
        with pytest.raises(ValueError), trace.part("expand"):
            now[0] = 1.0
            held[0] = memory_trace.Reading(1100 * MIB, 1400 * MIB, 2200 * MIB)
            trace.sample()
            raise ValueError("expansion failed")
        now[0] = 2.0
        held[0] = memory_trace.Reading(800 * MIB, 0, 800 * MIB)
    line = trace.line(work)
    assert "parent 1100 MiB" in line
    assert "children 1400 MiB" in line
    assert "tree 2200 MiB" in line
    assert "expand" in line
    warning = capsys.readouterr().err
    assert "pass" in warning and "expand" in warning
    assert "2048 MiB" in warning
    trace.sample()
    assert capsys.readouterr().err == ""


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_a_threshold_warning_names_concurrent_work_before_either_work_finishes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = [0.0]
    held = [memory_trace.Reading(800 * MIB, 0, 800 * MIB)]
    trace = memory_trace.Trace(lambda: held[0], lambda: now[0])
    ready, finish = threading.Event(), threading.Event()

    def prepare() -> None:
        with trace.watching("preparation of waiting head"), trace.part("mutants child"):
            ready.set()
            assert finish.wait(20)

    thread = threading.Thread(target=prepare)
    with trace.watching("pass"), trace.part("advance"):
        thread.start()
        try:
            assert ready.wait(20)
            now[0] = 1.0
            held[0] = memory_trace.Reading(1200 * MIB, 1100 * MIB, 2200 * MIB)
            trace.sample()
            line = capsys.readouterr().err
            assert "pass" in line and "advance" in line
            assert "preparation of waiting head" in line and "mutants child" in line
            now[0] = 2.0
            trace.sample()
            assert capsys.readouterr().err == ""
        finally:
            finish.set()
            thread.join(20)
    assert not thread.is_alive()


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_existing_activity_samples_at_most_ten_times_a_second_and_never_while_idle() -> None:
    now, reads = [0.0], []

    def read() -> memory_trace.Reading:
        reads.append(now[0])
        return memory_trace.Reading(MIB, 0, MIB)

    trace = memory_trace.Trace(read, lambda: now[0])
    trace.sample()
    assert reads == []
    with trace.watching("pass"):
        for _ in range(1000):
            with trace.part("advance"):
                trace.sample()
        assert reads == [0.0]
        now[0] = 0.11
        trace.sample()
        assert reads == [0.0, 0.11]
    now[0] = 1.0
    trace.sample()
    assert reads == [0.0, 0.11]


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_a_read_follows_children_of_every_thread_and_counts_shared_pages_once(tmp_path: Path) -> None:
    for pid, rss, pss, children in ((7, 1000, 600, "8 10"), (8, 900, 500, "9"), (9, 400, 200, "")):
        folder = tmp_path / str(pid)
        task = folder / "task" / str(pid + 100)
        task.mkdir(parents=True)
        (task / "children").write_text(children)
        (folder / "smaps_rollup").write_text(f"Rss: {rss} kB\nPss: {pss} kB\n")
    assert memory_trace.read(7, tmp_path) == memory_trace.Reading(1000 * 1024, 1300 * 1024, 1300 * 1024)
    assert memory_trace.read(10, tmp_path) is None


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_existing_pass_lines_include_step_memory_without_changing_their_seconds(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = [0.0]
    trace = memory_trace.Trace(lambda: memory_trace.Reading(900 * MIB, 300 * MIB, 1100 * MIB), lambda: now[0])
    monkeypatch.setattr(memory_trace, "TRACE", trace)
    monkeypatch.setattr(pass_times, "clock", lambda: now[0])
    with pass_times.reported("preparation of waiting head", memory=True):
        with pass_times.part("manifest read"):
            now[0] = 12.0
    line = capsys.readouterr().out
    assert line.startswith("preparation of waiting head took 12.0 s: manifest read 12.0 s in 1")
    assert "sampled peak" in line and "parent 900 MiB" in line and "children 300 MiB" in line


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_waiting_answer_serialization_is_attributed_and_leaves_every_unit_in_the_reply(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    now = [0.0]
    held = [memory_trace.Reading(800 * MIB, 0, 800 * MIB)]
    trace = memory_trace.Trace(lambda: held[0], lambda: now[0])
    monkeypatch.setattr(memory_trace, "TRACE", trace)

    def encode(value: object) -> str:
        now[0] += 1.0
        held[0] = memory_trace.Reading(2200 * MIB, 0, 2200 * MIB)
        return json.dumps(value)

    def reply(method: str, target: str, raw: bytes, authorization: str | None) -> lease_api.Reply:
        return 200, {"units": ["first", "second", "third"]}

    monkeypatch.setattr(lease_api, "json", SimpleNamespace(dumps=encode))
    routes = service.Routes(reply, lambda: None, lambda _sha: ())
    server = joined(service.serve("127.0.0.1", 0, routes))
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/lease?hidden=value", timeout=20) as response:
            assert json.loads(response.read()) == {"units": ["first", "second", "third"]}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(20)
    line = capsys.readouterr().err
    assert "encode answer" in line and "parent 2200 MiB" in line
    assert "hidden=value" not in line


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_a_new_step_never_inherits_a_high_reading_taken_before_it_started() -> None:
    now = [0.0]
    held = [memory_trace.Reading(2200 * MIB, 0, 2200 * MIB)]
    trace = memory_trace.Trace(lambda: held[0], lambda: now[0])
    with trace.watching("pass") as work:
        held[0] = memory_trace.Reading(500 * MIB, 0, 500 * MIB)
        now[0] = 0.01
        with trace.part("next step"):
            trace.sample()
        now[0] = 0.11
        trace.sample()
    line = trace.line(work)
    assert "next step: not sampled" in line
    assert "next step: parent 2200 MiB" not in line


@pytest.mark.feature("lab-scheduler-memory-attribution")
def test_missing_memory_readings_do_not_change_work_or_log_a_false_threshold() -> None:
    trace = memory_trace.Trace(lambda: None)
    with trace.watching("pass") as work, trace.part("advance"):
        trace.sample()
    assert trace.line(work) == ""


@pytest.mark.feature("lab-scheduler-note-memory-diagnostic")
def test_threshold_warning_has_code_stacks_and_note_counts_but_no_frame_locals(
    capsys: pytest.CaptureFixture[str],
) -> None:
    local_value = "do not render this frame local"
    now = [0.0]
    held = [memory_trace.Reading(100 * MIB, 0, 100 * MIB)]
    trace = memory_trace.Trace(lambda: held[0], lambda: now[0])
    with trace.watching("pass"):
        trace.note(memory_trace.NoteStats("a" * 40, 2, 1234, 17, 91))
        with trace.part("test batches"):
            now[0] = 1.0
            held[0] = memory_trace.Reading(2200 * MIB, 0, 2200 * MIB)
            trace.sample()
            line = capsys.readouterr().err
            assert "Python stacks:" in line
            assert "test_threshold_warning_has_code_stacks" in line
            assert "notes: manifest=" + "a" * 40 in line
            assert "count=2 bytes=1234 max_outside=17 max_tests=91" in line
            assert local_value not in line
            now[0] = 2.0
            trace.sample()
            assert capsys.readouterr().err == ""


@pytest.mark.feature("lab-scheduler-note-memory-diagnostic")
def test_note_metadata_follows_nested_work_and_never_a_later_work() -> None:
    trace = memory_trace.Trace(lambda: None)
    summary = memory_trace.NoteStats("a", 1, 123, 4, 5)
    with trace.watching("pass") as root:
        with trace.part("manifest"):
            trace.note(summary)
        with trace.watching("test batches") as child:
            assert child.notes == root.notes == summary
        trace.note(memory_trace.NoteStats("b", 0, 0, 0, 0))
        assert root.notes is not None
        assert root.notes.manifest == "b"
    with trace.watching("later") as later:
        assert later.notes is None


@pytest.mark.feature("lab-memory-readings-hold-no-step")
def test_no_step_waits_for_a_memory_reading_of_another_thread() -> None:
    reading, finish, passed = threading.Event(), threading.Event(), threading.Event()
    reads: list[str] = []

    def read() -> memory_trace.Reading:
        reads.append(threading.current_thread().name)
        reading.set()
        assert finish.wait(20)
        return memory_trace.Reading(900 * MIB, 0, 900 * MIB)

    trace = memory_trace.Trace(read)

    def lease() -> None:
        with trace.watching("lease") as work, trace.part("order"):
            trace.note(memory_trace.NoteStats("a", 1, 2, 3, 4))
        assert trace.line(work) == ""
        passed.set()

    slow = threading.Thread(target=trace.sample, name="slow")
    beside = threading.Thread(target=lease, name="beside")
    now_active = memory_trace.Work("pass")
    trace.active[id(now_active)] = now_active
    slow.start()
    try:
        assert reading.wait(20)
        beside.start()
        assert passed.wait(15), "a step waited for the memory reading of another thread"
        assert reads == ["slow"]
    finally:
        finish.set()
        slow.join(20)
        if beside.ident is not None:
            beside.join(20)
    assert now_active.peak == memory_trace.Reading(900 * MIB, 0, 900 * MIB)


@pytest.mark.feature("lab-memory-readings-hold-no-step")
def test_a_long_memory_reading_is_followed_by_a_pause_ten_times_as_long() -> None:
    now, reads = [0.0], []

    def read() -> memory_trace.Reading:
        reads.append(now[0])
        now[0] += 0.5
        return memory_trace.Reading(MIB, 0, MIB)

    trace = memory_trace.Trace(read, lambda: now[0])
    with trace.watching("pass"):
        assert reads == [0.0]
        now[0] = 5.4
        trace.sample()
        assert reads == [0.0]
        now[0] = 5.6
        trace.sample()
        assert reads == [0.0, 5.6]


@pytest.mark.feature("lab-memory-readings-hold-no-step")
def test_a_reading_counts_for_no_step_that_started_or_ended_while_it_was_taken() -> None:
    trace = memory_trace.Trace()
    before, after = memory_trace.Work("before"), memory_trace.Work("after")
    stays = memory_trace.Work("stays")

    def read() -> memory_trace.Reading:
        del trace.active[id(before)]
        trace.active[id(after)] = after
        return memory_trace.Reading(MIB, 0, MIB)

    trace.reader = read
    trace.active.update({id(before): before, id(stays): stays})
    trace.sample()
    assert (before.peak, after.peak) == (None, None)
    assert stays.peak == memory_trace.Reading(MIB, 0, MIB)


@pytest.mark.feature("lab-memory-readings-hold-no-step")
def test_a_failed_memory_reading_leaves_the_next_one_free() -> None:
    now, failing = [0.0], [True]

    def read() -> memory_trace.Reading:
        if failing[0]:
            raise ValueError("no reading")
        return memory_trace.Reading(MIB, 0, MIB)

    trace = memory_trace.Trace(read, lambda: now[0])
    work = memory_trace.Work("pass")
    trace.active[id(work)] = work
    with pytest.raises(ValueError):
        trace.sample()
    failing[0], now[0] = False, 0.05
    trace.sample()
    assert work.peak is None
    now[0] = 1.0
    trace.sample()
    assert work.peak == memory_trace.Reading(MIB, 0, MIB)
