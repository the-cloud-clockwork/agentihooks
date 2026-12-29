import hashlib
import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, memory_replay
from scripts.ci_lab.objects import LocalObjects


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


@pytest.mark.feature("lab-scheduler-archive-memory-replay")
@pytest.mark.parametrize("plant_tests", [0, 2])
def test_full_replay_uses_the_archives_source_without_losing_test_records(
    archive: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], plant_tests: int
) -> None:
    store = tmp_path / "source"
    store.mkdir()
    subprocess.run(["git", "init", "-b", "fixture", str(store)], check=True, capture_output=True)
    files = {
        "source.py": "def one():\n    return 1\n\ndef two():\n    return 2\n",
        "tests/test_a.py": "def test_one():\n    pass\n\ndef test_two():\n    pass\n",
        "tests/test_b.py": "def test_three():\n    pass\n",
        "outside.txt": "fixture\n",
    }
    for name, content in files.items():
        path = store / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(["git", "-C", str(store), "add", "."], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(store),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-m",
            "fixture",
        ],
        check=True,
        capture_output=True,
    )
    commit = subprocess.check_output(["git", "-C", str(store), "rev-parse", "HEAD"], text=True).strip()
    with zipfile.ZipFile(archive) as packed:
        document = json.loads(packed.read("packed.json"))
    document["commit"] = commit
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr("packed.json", json.dumps(document))
    result = memory_replay.replay(archive, store=store, commit=commit, plant=(plant_tests, 2))
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert result["source_commit"] == commit
    assert result["members"] == result["tests"] == 3
    assert result["batches"] == 2
    expected = memory_replay.planted(dep_manifest.unpack(document), plant_tests, sorted(files)[:2])
    assert result["planted_tests"] == plant_tests
    assert result["payload_bytes"] == sum(
        len(payload.encode())
        for payload in memory_replay.batch_payloads(
            expected,
            [("tests/test_a.py::test_one", "tests/test_a.py::test_two"), ("tests/test_b.py::test_three",)],
        )
    )
    assert "test batches" in result["steps"]
    assert "test digests" in result["steps"]
    assert all(report["rss_bytes"] > 0 for report in reports)


@pytest.mark.feature("lab-scheduler-archive-memory-replay")
def test_archive_source_metadata_prints_only_its_commit(archive: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert memory_replay.main([str(archive), "--source-commit"]) == 0
    assert capsys.readouterr().out == f"{'a' * 40}\n"


@pytest.mark.feature("lab-scheduler-note-memory-diagnostic")
def test_planted_note_preserves_all_records_and_adds_only_the_named_paths(archive: Path) -> None:
    with zipfile.ZipFile(archive) as packed:
        base = dep_manifest.unpack(json.loads(packed.read("packed.json")))
    found = memory_replay.planted(base, 2, ["p", "q"])
    assert set(found["tests"]) == set(base["tests"])
    names = list(base["tests"])
    for test in names[:2]:
        expected = sorted({*base["tests"][test].get("outside", ()), "p", "q"})
        assert found["tests"][test] == {**base["tests"][test], "outside": expected}
    assert found["tests"][names[2]] == base["tests"][names[2]]
    assert base["tests"][names[0]]["outside"] == ["outside.txt"]


@pytest.mark.feature("lab-scheduler-note-memory-diagnostic")
def test_replay_budget_is_red_only_after_it_reports_the_complete_workload(
    archive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert memory_replay.main([str(archive), "--limit-mib", "1"]) == 1
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert reports[-1]["members"] == reports[-1]["tests"] == 3
    assert reports[-1]["payload_bytes"] > 0


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_retention_replay_counts_every_queued_unit_beside_two_independent_cached_manifests(
    archive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = memory_replay.retention(archive, backfill=26984, promotion=655)
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["stage"] for row in reports] == ["cache 1", "cache 2", "queue", "queue released", "cache released"]
    assert result["backfill_units"] == 26984
    assert result["promotion_units"] == 655
    assert result["queued_units"] == result["demand_jobs"] == 27639
    assert result["cached_revisions"] == 2
    assert result["cached_tests"] == 6
    assert result["shared_revision_records"] is False
    assert result["queue_source"] == "synthetic slots at reported cardinalities"
    assert all(row["rss_bytes"] > 0 for row in reports)
    assert all(row["traced_bytes"] >= 0 for row in reports)


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_retention_cli_reports_complete_work_before_its_memory_budget_fails(
    archive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        memory_replay.main(
            [str(archive), "--retention", "--backfill", "26984", "--promotion", "655", "--limit-mib", "1"]
        )
        == 1
    )
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1]["queued_units"] == 27639
    assert rows[-1]["stage"] == "cache released"


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_retention_replay_labels_planted_notes_and_releases_both_concurrent_merge_results(
    archive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result = memory_replay.retention(archive, backfill=3, promotion=2, plant=(2, 4))
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["stage"] for row in rows] == [
        "cache 1",
        "cache 2",
        "queue",
        "note merge 1",
        "note merge 2",
        "notes released",
        "queue released",
        "cache released",
    ]
    assert result["planted_tests"] == 2
    assert result["planted_paths"] == 4
    assert result["merged_records"] == 6
    assert result["merged_outside_mentions"] >= 16


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_retention_replay_measures_the_real_mutant_child_beside_every_parent_record(
    archive: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "source"
    store.mkdir()
    subprocess.run(["git", "init", "-b", "fixture", str(store)], check=True, capture_output=True)
    (store / "source.py").write_text("def one():\n    return 1\n")
    subprocess.run(["git", "-C", str(store), "add", "."], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(store),
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.test",
            "commit",
            "-m",
            "fixture",
        ],
        check=True,
        capture_output=True,
    )
    commit = subprocess.check_output(["git", "-C", str(store), "rev-parse", "HEAD"], text=True).strip()
    result = memory_replay.retention(archive, backfill=3, promotion=2, plant=(2, 4), child=(store, commit))
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert "child overlap" in [row["stage"] for row in reports]
    assert result["queued_units"] == result["demand_jobs"] == 5
    assert result["child_max_rss_bytes"] > 0
    assert result["tree_peak_bytes"] >= result["peak_parent_bytes"] > 0
    assert result["child_comparison"] == "same source commit; no changed functions"


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_many_note_replay_reads_each_independent_object_in_cached_and_packed_paths(
    archive: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: dict[str, int] = {}
    original = LocalObjects.read

    def counted(self: LocalObjects, path: str) -> bytes:
        reads[path] = reads.get(path, 0) + 1
        return original(self, path)

    monkeypatch.setattr(LocalObjects, "read", counted)
    result = memory_replay.retention(archive, backfill=3, promotion=2, plant=(2, 4), plant_notes=5)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert result["note_objects"] == result["raw_note_count"] == 5
    assert result["raw_note_bytes"] > 0
    assert result["max_note_tests"] == 2
    assert result["max_note_outside"] == 4
    assert result["merged_records"] == 6
    assert len(result["merged_sha256"]) == 64
    assert "notes cached" in [row["stage"] for row in rows]
    assert "notes packed" in [row["stage"] for row in rows]
    note_reads = {name: count for name, count in reads.items() if "/outside/" in name}
    assert len(note_reads) == 5
    assert set(note_reads.values()) == {2}


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_many_note_cli_reports_the_complete_raw_cardinality(archive: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        memory_replay.main(
            [
                str(archive),
                "--retention",
                "--plant-notes",
                "5",
                "--plant-tests",
                "2",
                "--plant-paths",
                "4",
                "--backfill",
                "3",
                "--promotion",
                "2",
            ]
        )
        == 0
    )
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert rows[-1]["raw_note_count"] == 5
    assert rows[-1]["queued_units"] == 5
    assert rows[-1]["stage"] == "cache released"
