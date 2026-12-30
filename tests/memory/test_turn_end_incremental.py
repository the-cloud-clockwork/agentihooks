from __future__ import annotations

import io
import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.feature("turn-end-incremental-transcripts")
JOBS = ("brain_writer", "notify_on_error", "auto_save")
STAMP = "2026-12-30T00:00:00Z"
MARKER = "Error: bad\n<!-- @lesson -->Keep it<!-- @/lesson -->"


def _entry(role: str, text: str) -> dict[str, Any]:
    return {"type": role, "timestamp": STAMP, "message": {"content": [{"type": "text", "text": text}]}}


def _append(path: Path, *entries: dict[str, Any]) -> int:
    data = "".join(json.dumps(entry) + "\n" for entry in entries).encode()
    with path.open("ab") as handle:
        handle.write(data)
    return len(data)


def _run_job(job: str, path: Path, home: Path) -> dict[str, Any]:
    from hooks import config

    with ExitStack() as stack:
        stack.enter_context(patch.object(config, "AGENTIHOOKS_HOME", home))
        if job == "brain_writer":
            from hooks.context import brain_writer_hook as writer

            stack.enter_context(patch.object(config, "BRAIN_WRITER_ENABLED", True))
            stack.enter_context(patch.object(config, "BRAIN_WRITER_OUTBOX", home / "outbox"))
            stack.enter_context(patch.object(writer, "_drain_outbox", return_value=0))
            publish = stack.enter_context(patch.object(writer, "_publish_to_http", return_value=(1, [])))
            stack.enter_context(patch("hooks.context.project_sessions.marker_scope", return_value=None))
            writer.write_markers("session", str(path))
            return {"markers": publish.call_args.args[0] if publish.called else []}
        if job == "auto_save":
            from hooks.memory.auto_save import auto_save_session

            store = stack.enter_context(patch("hooks.memory.store.MemoryStore"))
            auto_save_session("session", str(path))
            return store.return_value.save.call_args.kwargs if store.return_value.save.called else {}
        from hooks.hook_manager import notify_on_error

        stack.enter_context(
            patch("hooks.integrations.mailer.scan_for_config_files", return_value=({"test": True}, None))
        )
        send = stack.enter_context(
            patch(
                "hooks.integrations.mailer.send_error_notification",
                return_value=SimpleNamespace(success=True, recipients_count=0),
            )
        )
        notify_on_error(str(path))
        return dict(send.call_args.kwargs) if send.called else {}


class _CountedFile:
    def __init__(self, handle: Any, counts: list[int]) -> None:
        self.handle = handle
        self.counts = counts

    def __getattr__(self, name: str) -> Any:
        return getattr(self.handle, name)

    def __enter__(self) -> _CountedFile:
        self.handle.__enter__()
        return self

    def __exit__(self, *args: Any) -> Any:
        return self.handle.__exit__(*args)

    def read(self, *args: Any) -> Any:
        data = self.handle.read(*args)
        self.counts.append(len(data))
        return data

    def readline(self, *args: Any) -> Any:
        data = self.handle.readline(*args)
        self.counts.append(len(data))
        return data

    def __iter__(self) -> Iterator[Any]:
        return self

    def __next__(self) -> Any:
        data = self.readline()
        if not data:
            raise StopIteration
        return data


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_existing_outputs(tmp_path: Path) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("user", "Task\nmore"), _entry("assistant", MARKER), _entry("assistant", "Finished"))
    assert _run_job("brain_writer", path, tmp_path / "brain") == {
        "markers": [{"type": "lesson", "attrs": {}, "content": "Keep it", "at": STAMP, "scope": None}]
    }
    saved = _run_job("auto_save", path, tmp_path / "auto")
    assert saved == {
        "content": "[Task] Task\nmore\n\n[Result] Finished\n\n[Stats] 3 turns | session: session",
        "tags": ["auto", "session-summary"],
        "summary": "Task",
        "session_id": "session",
        "source": "auto",
    }
    mailed = _run_job("notify_on_error", path, tmp_path / "mail")
    assert mailed["patterns"] == "error:"
    assert f"## Error Details\n\n{MARKER}\n\n---" in mailed["content"]


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.feature("turn-end-incremental-transcripts")
def test_append_reads_only_new_lines_with_cumulative_output(job: str, tmp_path: Path) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("user", "Task"), _entry("assistant", MARKER))
    with path.open("ab") as handle:
        line = (json.dumps(_entry("assistant", "x" * 8192)) + "\n").encode()
        for _ in range(128):
            handle.write(line)
    home = tmp_path / "state"
    _run_job(job, path, home)
    appended = _append(path, _entry("assistant", "Finished"))
    counts: list[int] = []
    original = io.open

    def counted(file: Any, *args: Any, **kwargs: Any) -> Any:
        handle = original(file, *args, **kwargs)
        return _CountedFile(handle, counts) if file == path or file == str(path) else handle

    import builtins

    with patch.object(io, "open", counted), patch.object(builtins, "open", counted):
        actual = _run_job(job, path, home)
    assert sum(counts) <= appended * 3 + 8192
    assert actual == _run_job(job, path, tmp_path / "fresh")


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("replacement", [False, True])
@pytest.mark.feature("turn-end-incremental-transcripts")
def test_replaced_or_truncated_conversation_resets(job: str, replacement: bool, tmp_path: Path) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("user", "Task"), _entry("assistant", MARKER))
    home = tmp_path / "state"
    _run_job(job, path, home)
    target = tmp_path / "new.jsonl" if replacement else path
    target.write_bytes(b"")
    _append(target, _entry("user", "New"), _entry("assistant", "New result"))
    if replacement:
        target.replace(path)
    assert _run_job(job, path, home) == _run_job(job, path, tmp_path / "fresh")


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_markers_cross_records_and_decoder_survives_append(tmp_path: Path) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("assistant", "<!-- @lesson -->First"))
    assert _run_job("brain_writer", path, tmp_path / "state") == {"markers": []}
    _append(path, _entry("assistant", "Second<!-- @/lesson -->"))
    assert _run_job("brain_writer", path, tmp_path / "state") == _run_job("brain_writer", path, tmp_path / "fresh")


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_codex_completion_split_between_reads(tmp_path: Path) -> None:
    path = tmp_path / "rollout.jsonl"
    _append(
        path,
        {
            "type": "response_item",
            "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Task"}]},
        },
        {
            "type": "response_item",
            "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Answer"}]},
        },
    )
    _run_job("auto_save", path, tmp_path / "state")
    _append(path, {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "Answer"}})
    assert _run_job("auto_save", path, tmp_path / "state") == _run_job("auto_save", path, tmp_path / "fresh")


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.feature("turn-end-incremental-transcripts")
def test_incomplete_line_is_consumed_after_append(job: str, tmp_path: Path) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("user", "Task"))
    data = json.dumps(_entry("assistant", MARKER)).encode()
    with path.open("ab") as handle:
        handle.write(data[:30])
    _run_job(job, path, tmp_path / "state")
    with path.open("ab") as handle:
        handle.write(data[30:] + b"\n")
    assert _run_job(job, path, tmp_path / "state") == _run_job(job, path, tmp_path / "fresh")


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_checkpoint_retains_only_complete_appended_records(tmp_path: Path) -> None:
    from hooks import config
    from hooks.memory.transcript_checkpoint import conversation_checkpoint

    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("user", "Task"))
    with patch.object(config, "AGENTIHOOKS_HOME", tmp_path / "state"):
        with conversation_checkpoint(path, "probe") as checkpoint:
            assert [record["kind"] for record in checkpoint.records() if "kind" in record] == ["user_text"]
            checkpoint.state["seen"] = 1
        with path.open("ab") as handle:
            handle.write(b'{"type":')
        with conversation_checkpoint(path, "probe") as checkpoint:
            assert list(checkpoint.records()) == []
            assert checkpoint.state["seen"] == 1
        with path.open("ab") as handle:
            handle.write(b'"assistant","message":"Answer"}\n')
        with conversation_checkpoint(path, "probe") as checkpoint:
            assert [record["text"] for record in checkpoint.records() if "text" in record] == ["Answer"]


@pytest.mark.feature("turn-end-incremental-transcripts")
@pytest.mark.parametrize("initial", [b"", b'{"type": "response_item"'])
def test_empty_provider_start_is_detected_after_append(initial: bytes, tmp_path: Path) -> None:
    path = tmp_path / "rollout.jsonl"
    path.write_bytes(initial)
    _run_job("auto_save", path, tmp_path / "state")
    data = {
        "type": "response_item",
        "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Task"}]},
    }
    encoded = json.dumps(data).encode()
    with path.open("ab") as handle:
        handle.write(encoded[len(initial) :] + b"\n")
    _append(path, {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "Answer"}})
    assert _run_job("auto_save", path, tmp_path / "state") == _run_job("auto_save", path, tmp_path / "fresh")


@pytest.mark.feature("turn-end-incremental-transcripts")
@pytest.mark.parametrize("job", JOBS)
def test_incomplete_array_is_retried_after_completion(job: str, tmp_path: Path) -> None:
    path = tmp_path / "conversation.json"
    path.write_text("[" + json.dumps(_entry("user", "Task")))
    _run_job(job, path, tmp_path / "state")
    with path.open("a") as handle:
        handle.write("," + json.dumps(_entry("assistant", MARKER)) + "]")
    assert _run_job(job, path, tmp_path / "state") == _run_job(job, path, tmp_path / "fresh")


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_scope_write_failure_is_retried_without_append(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config
    from hooks.context import project_sessions as scopes

    path = tmp_path / "conversation.jsonl"
    _append(path, {"cwd": str(tmp_path), "timestamp": STAMP})
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "state")
    with (
        patch.object(scopes, "transitions", return_value=[]),
        patch.object(scopes, "_scope", return_value={}),
        patch.object(scopes, "_observe", side_effect=[None, {}]) as observe,
    ):
        assert scopes.observe_transcript("session", str(path)) == 0
        assert scopes.observe_transcript("session", str(path)) == 1
        assert observe.call_count == 2


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_outer_marker_completion_replaces_provisional_inner(tmp_path: Path) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("assistant", "<!-- @unknown -->" + MARKER))
    assert _run_job("brain_writer", path, tmp_path / "state") == _run_job("brain_writer", path, tmp_path / "fresh")
    _append(path, _entry("assistant", "<!-- @/unknown -->"))
    assert _run_job("brain_writer", path, tmp_path / "state") == {"markers": []}


def _probe(job: str, path: str, home: str) -> None:
    output = _run_job(job, Path(path), Path(home))
    peak = next(
        int(line.split()[1]) * 1024
        for line in Path("/proc/self/status").read_text().splitlines()
        if line.startswith("VmHWM:")
    )
    print(json.dumps({"output": output, "peak": peak}))


@pytest.mark.feature("turn-end-incremental-transcripts")
def test_probe_peak_excludes_parent_memory(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    path = tmp_path / "conversation.jsonl"
    _append(path, _entry("user", "Task"), _entry("assistant", MARKER))
    expected = _run_job("brain_writer", path, tmp_path / "expected")
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, sys\n"
            "pressure = bytearray(300 * 1024 * 1024)\n"
            "for offset in range(0, len(pressure), 4096):\n"
            "    pressure[offset] = 1\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    os.execv(sys.executable, [sys.executable, '-c', sys.argv[1], *sys.argv[2:]])\n"
            "_, status = os.waitpid(pid, 0)\n"
            "sys.exit(os.waitstatus_to_exitcode(status))\n",
            "import sys; from tests.memory.test_turn_end_incremental import _probe; _probe(*sys.argv[1:])",
            "brain_writer",
            str(path),
            str(tmp_path / "child"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    observed = json.loads(process.stdout.splitlines()[-1])
    assert observed["output"] == expected
    request.node.user_properties.append(("peak_bytes", observed["peak"]))
    assert 0 < observed["peak"] < 150_000_000, observed


@pytest.mark.parametrize("job", JOBS)
@pytest.mark.parametrize("unclosed", [False, True])
@pytest.mark.feature("turn-end-incremental-transcripts")
def test_large_conversation_peak_and_output(
    job: str, unclosed: bool, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    path = tmp_path / "conversation.jsonl"
    marker = "<!-- @unknown -->" if unclosed else MARKER
    _append(path, _entry("user", "Task\nmore"), _entry("assistant", marker))
    count = 0
    with path.open("ab") as handle:
        line = (json.dumps(_entry("assistant", "x" * 8192)) + "\n").encode()
        while handle.tell() < 120_000_000:
            handle.write(line)
            count += 1
    _append(path, _entry("assistant", "Finished"))
    small = tmp_path / "small.jsonl"
    _append(small, _entry("user", "Task\nmore"), _entry("assistant", marker), _entry("assistant", "Finished"))
    expected = _run_job(job, small, tmp_path / "expected")
    if job == "auto_save":
        expected["content"] = expected["content"].replace("3 turns", f"{count + 3} turns")
    elif job == "notify_on_error" and expected:
        expected["content"] = expected["content"].replace(str(small), str(path))
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from tests.memory.test_turn_end_incremental import _probe; _probe(*sys.argv[1:])",
            job,
            str(path),
            str(tmp_path / "child"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    observed = json.loads(process.stdout.splitlines()[-1])
    assert observed["output"] == expected
    if job == "brain_writer" and not unclosed:
        assert sum(file.stat().st_size for file in (tmp_path / "child").rglob("*.text")) < 1024
    request.node.user_properties.append(("peak_bytes", observed["peak"]))
    assert observed["peak"] < 150_000_000, observed
