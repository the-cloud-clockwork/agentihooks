import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, memory_replay


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    manifest = {
        "commit": "a" * 40,
        "units": ["source.py::one", "source.py::two"],
        "tests": {
            "tests/test_a.py::test_one": {
                "units": [0, 1],
                "escapes": [],
                "files": ["source.py"],
                "outside": ["outside.txt"],
            },
            "tests/test_a.py::test_two": {
                "units": [1],
                "escapes": [],
                "files": ["source.py"],
                "reasons": [["escape", "detail"]],
            },
            "tests/test_b.py::test_three": {"units": [0], "escapes": [], "files": []},
        },
        "lines": {"tests/test_a.py::test_one": {"source.py": [1, 2]}},
    }
    path = tmp_path / "manifest.zip"
    with zipfile.ZipFile(path, "w") as packed:
        packed.writestr("packed.json", json.dumps(dep_manifest.pack(manifest)))
    return path


@pytest.mark.parametrize("join", [False, True])
@pytest.mark.feature("lab-scheduler-archive-memory-replay")
def test_replay_preserves_every_batch_record_and_reports_its_retained_size(archive: Path, join: bool) -> None:
    with zipfile.ZipFile(archive) as packed:
        manifest = dep_manifest.unpack(json.loads(packed.read("packed.json")))
    durations = {test: 1.0 for test in manifest["tests"]}
    cut = expand_tests.batches(manifest, durations, expand_tests.BATCH_SECONDS)
    if join:
        cut = expand_tests.joined(cut, durations, expand_tests.BATCH_SECONDS)
    payloads = memory_replay.batch_payloads(manifest, cut)
    restored = {test: record for payload in payloads for test, record in json.loads(payload)["tests"].items()}
    assert restored == manifest["tests"]
    assert len(payloads) == (1 if join else 2)


@pytest.mark.feature("lab-scheduler-archive-memory-replay")
def test_replay_reports_each_stage_before_the_next_allocation(
    archive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = memory_replay.replay(archive)
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line["stage"] for line in reports] == ["archive", "parsed", "unpacked", "batches", "payloads", "encoded"]
    assert result == reports[-1]
    assert result["tests"] == result["members"] == 3
    assert result["source_units"] == 2
    assert result["unit_mentions"] == 4
    assert result["batches"] == 2
    assert result["packed_bytes"] > 0
    assert result["payload_bytes"] > 0
    assert result["max_payload_bytes"] <= result["payload_bytes"]
    assert all(line["max_rss_bytes"] > 0 and line["elapsed_s"] >= 0 for line in reports)
    assert [line["max_rss_bytes"] for line in reports] == sorted(line["max_rss_bytes"] for line in reports)
    with zipfile.ZipFile(archive) as packed:
        manifest = dep_manifest.unpack(json.loads(packed.read("packed.json")))
    payloads = memory_replay.batch_payloads(manifest, expand_tests.batches(manifest, {}, expand_tests.BATCH_SECONDS))
    assert result["payload_bytes"] == sum(len(payload.encode()) for payload in payloads)
    assert result["payload_sha256"] == hashlib.sha256("".join(payloads).encode()).hexdigest()


@pytest.mark.feature("lab-scheduler-archive-memory-replay")
def test_cli_replays_the_supplied_archive(archive: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert memory_replay.main([str(archive), "--join"]) == 0
    reports: list[dict[str, Any]] = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert reports[-1]["batches"] == 2
    assert reports[-1]["members"] == 3
