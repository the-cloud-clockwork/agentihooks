import fcntl
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.swarm import checkpoints

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(checkpoints, "SWARM_HOME", tmp_path)
    return tmp_path


@pytest.mark.feature("checkpoints-directory-skips-tick-import")
def test_directory_does_not_load_the_swarm_runtime_or_tick() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from scripts.swarm.checkpoints import directory\n"
            "directory('demo')\n"
            "assert 'scripts.swarm.runtime' not in sys.modules\n"
            "assert 'scripts.swarm.tick' not in sys.modules\n",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.feature("master-interaction-checkpoints")
def test_session_associations_are_canonical_stable_and_separate(home: Path) -> None:
    path = checkpoints.pending_path("sw", "one")
    assert path.parent == home / "sw" / "master" / "checkpoints" / ".pending"
    assert path.suffix == ".json"
    assert path == checkpoints.pending_path("sw", "one")
    assert path != checkpoints.pending_path("sw", "two")
    assert path != checkpoints.pending_path("other", "one")
    assert checkpoints.pending("sw", "one") is None
    checkpoints.forget("sw", "one")


@pytest.mark.feature("master-interaction-checkpoints")
def test_lock_holds_the_canonical_session_lock_and_releases_it(home: Path) -> None:
    lock = checkpoints.pending_path("sw", "one").with_suffix(".lock")
    for _ in range(2):
        with checkpoints.locked("sw", "one"):
            with lock.open("a") as other:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with lock.open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)


@pytest.mark.feature("master-interaction-checkpoints")
def test_begin_preserves_dated_unicode_words_and_the_transcript_byte_offset(home: Path) -> None:
    transcript = home / "transcript.jsonl"
    transcript.write_bytes("older é answer\n".encode())
    words = "qué cambió?\nsecond line"
    checkpoints.begin("sw", "one", words, str(transcript))
    turn = checkpoints.pending("sw", "one")
    assert turn is not None
    assert turn.transcript == str(transcript)
    assert turn.offset == len(transcript.read_bytes())
    record = home / "sw" / "master" / "checkpoints" / turn.record
    text = record.read_bytes().decode()
    stamp = text.splitlines()[0].removeprefix("# Checkpoint ")
    assert datetime.fromisoformat(stamp).tzinfo == UTC
    assert re.fullmatch(re.escape(stamp.replace(":", "")) + r"-[a-f0-9]{32}\.md", record.name)
    assert text == f"# Checkpoint {stamp}\n\n## Operator\n{words}\n"
    checkpoints.begin("sw", "one", words)
    newer = checkpoints.pending("sw", "one")
    assert newer is not None and newer.record != turn.record
    assert newer.transcript == "" and newer.offset == 0
    assert record.read_bytes().decode() == text


@pytest.mark.feature("master-interaction-checkpoints")
def test_missing_transcript_begins_at_zero_and_forget_keeps_the_record(home: Path) -> None:
    transcript = str(home / "missing.jsonl")
    checkpoints.begin("sw", "one", "operator", transcript)
    turn = checkpoints.pending("sw", "one")
    assert turn is not None and turn.transcript == transcript and turn.offset == 0
    checkpoints.forget("sw", "one")
    checkpoints.forget("sw", "one")
    assert checkpoints.pending("sw", "one") is None
    assert (checkpoints.directory("sw") / turn.record).is_file()


@pytest.mark.feature("master-interaction-checkpoints")
def test_finish_appends_only_to_its_pending_session_and_is_idempotent(home: Path) -> None:
    checkpoints.begin("sw", "one", "first operator")
    first = checkpoints.pending("sw", "one")
    assert first is not None
    path = checkpoints.directory("sw") / first.record
    before = path.read_bytes()
    checkpoints.begin("sw", "two", "second operator")
    second = checkpoints.pending("sw", "two")
    assert second is not None
    untouched = (checkpoints.directory("sw") / second.record).read_bytes()
    checkpoints.finish("sw", "one", "respuesta\nsecond line")
    assert path.read_bytes() == before + "\n## Master\nrespuesta\nsecond line\n".encode()
    assert checkpoints.pending("sw", "one") is None
    assert checkpoints.pending("sw", "two") == second
    assert (checkpoints.directory("sw") / second.record).read_bytes() == untouched
    checkpoints.finish("sw", "one", "replay")
    assert b"replay" not in path.read_bytes()
    checkpoints.finish("sw", "missing", "no record")


@pytest.mark.feature("master-interaction-checkpoints")
def test_latest_defaults_to_three_complete_records_and_respects_an_explicit_limit(home: Path) -> None:
    root = checkpoints.directory("sw")
    root.mkdir(parents=True)
    for index in range(4):
        (root / f"2026-12-1{index}.md").write_bytes(f"operator {index}\nmaster é {index}".encode())
    assert checkpoints.latest("sw") == "\n\n".join(f"operator {i}\nmaster é {i}" for i in (3, 2, 1))
    assert checkpoints.latest("sw", 1) == "operator 3\nmaster é 3"
    assert checkpoints.latest("other") == ""
