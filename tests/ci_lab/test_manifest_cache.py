"""Tests for the lab scheduler's kept dependency manifests: one parse per revision, outside notes merged per call."""

import copy
import json
import threading
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.ci_lab import expand_tests, manifest_measure, manifests, scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.lists_ahead import settled
from scripts.ci_lab.manifests import Fetcher
from scripts.ci_lab.objects import LocalObjects, manifest_folder
from scripts.ci_lab.units import Priority
from scripts.dep_manifest import _git
from tests.ci_lab.test_manifests import COMMIT, WAIT_S, archive, artifact, finished, github
from tests.ci_lab.test_scheduler import (
    DELIVERY,
    FIRST_TEST,
    OTHER_TEST,
    REPO,
    SLUG,
    SUITE_MANIFEST,
    Port,
    Suite,
    _suite,
    packed_file,
    unfetched,
)
from tests.ci_lab.test_scheduler import staticless as _staticless

staticless = _staticless
TIERS = (Priority.QUEUE, Priority.PROMOTION)
GONE = "tests/test_gone.py"


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Count the JSON parses and unpacks of packed manifests, leaving every other JSON document out."""
    counts: Counter[str] = Counter()
    loads, unpack = json.loads, scheduler.UNPACK

    def loaded(*args: Any, **kwargs: Any) -> Any:
        found = loads(*args, **kwargs)
        counts["parsed"] += isinstance(found, dict) and "spans" in found
        return found

    def unpacked(packed: dict[str, Any]) -> dict[str, Any]:
        counts["unpacked"] += 1
        return unpack(packed)

    monkeypatch.setattr(json, "loads", loaded)
    monkeypatch.setattr(scheduler, "UNPACK", unpacked)
    return counts


def _expander(tmp_path: Path, read: scheduler.Manifests) -> scheduler.MirrorExpander:
    node = tmp_path / "node"
    _git(tmp_path, "init", "-q", "--bare", str(node))
    toolchain = Toolchain("3.12", {}, "", "", "image", {})
    return scheduler.MirrorExpander(node, tmp_path / "stores", toolchain, read, Port().verdicts)


def _stored(tmp_path: Path, suite: Suite) -> LocalObjects:
    objects = LocalObjects(tmp_path / "objects")
    folder = manifest_folder(str(suite.repo).removeprefix("/"))
    objects.write_once(f"{folder}{suite.base}.json", packed_file(SUITE_MANIFEST, suite.base))
    return objects


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
@pytest.mark.usefixtures("staticless")
def test_repeated_queue_and_promotion_expansions_of_one_base_build_the_units_of_a_freshly_read_manifest(
    tmp_path: Path,
) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    fresh = _expander(tmp_path, Port({**SUITE_MANIFEST, "commit": suite.base}).manifests)
    expected = {tier: fresh.expand(suite.request(tier)) for tier in TIERS}
    assert all(expected[tier].gates["unit"] for tier in TIERS)
    expander = _expander(tmp_path, scheduler.StoredManifests(_stored(tmp_path, suite), unfetched))
    for tier in TIERS * 2:
        assert expander.expand(suite.request(tier)) == expected[tier]


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
@pytest.mark.usefixtures("staticless")
def test_a_stored_revision_is_parsed_once_across_queue_and_promotion_expansions(
    tmp_path: Path, parses: Counter[str]
) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    expander = _expander(tmp_path, scheduler.StoredManifests(_stored(tmp_path, suite), unfetched))
    for tier in TIERS * 2:
        expander.expand(suite.request(tier))
    assert parses == {"parsed": 1, "unpacked": 1}


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
def test_a_fetched_revision_is_parsed_once_by_its_fetch_and_every_later_read(
    tmp_path: Path, parses: Counter[str]
) -> None:
    packed = packed_file(SUITE_MANIFEST, COMMIT)
    fake = github([1], {1: [artifact(2)]}, {2: archive({"packed.json": packed})})
    objects = LocalObjects(tmp_path / "objects")
    stored = scheduler.StoredManifests(objects, Fetcher(lambda repo: fake).nearest)
    for _ in range(3):
        assert stored(REPO, [COMMIT]) == {**SUITE_MANIFEST, "commit": COMMIT}
    assert parses == {"parsed": 1, "unpacked": 1}
    assert objects.read(f"{manifest_folder(SLUG)}{COMMIT}.json") == packed


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
def test_a_fetched_manifest_hands_its_parse_over_once_and_is_parsed_again_for_a_second_taker(
    parses: Counter[str],
) -> None:
    fake = github([1], {1: [artifact(2)]}, {2: archive({"packed.json": packed_file(SUITE_MANIFEST, COMMIT)})})
    found = manifests.nearest(fake, [COMMIT])
    assert found is not None
    packed = found[1]
    first = manifests.parsed(packed)
    assert parses["parsed"] == 1
    kept = copy.deepcopy(first)
    scheduler.UNPACK(first)
    assert manifests.parsed(packed) == kept
    assert parses["parsed"] == 2


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
@pytest.mark.usefixtures("staticless")
def test_a_note_written_between_expansions_reaches_the_next_one_and_never_the_kept_manifest(tmp_path: Path) -> None:
    suite = _suite(tmp_path, DELIVERY["lab"])
    objects = _stored(tmp_path, suite)
    stored = scheduler.StoredManifests(objects, unfetched)
    expander = _expander(tmp_path, stored)
    base = {**SUITE_MANIFEST, "commit": suite.base}
    for tier in TIERS:
        expander.expand(suite.request(tier))
    assert stored(suite.remote, [suite.base]) == base
    scheduler.note_outside(objects, suite.remote, suite.base, [FIRST_TEST, GONE], ["docs/p.md"])
    first = {**SUITE_MANIFEST["tests"][FIRST_TEST], "outside": ["docs/p.md"]}
    noted = {
        **base,
        "tests": {**SUITE_MANIFEST["tests"], FIRST_TEST: first},
        expand_tests.UNLISTED: {GONE: ["docs/p.md"]},
    }
    for tier in TIERS:
        expander.expand(suite.request(tier))
        assert stored(suite.remote, [suite.base]) == noted
    assert list(stored.bases.found.values()) == [{suite.base: base}]


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
def test_stored_manifests_keep_the_two_last_used_revisions_of_each_repository(
    tmp_path: Path, parses: Counter[str]
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    for commit in ("a", "b", "c"):
        objects.write_once(f"{manifest_folder(SLUG)}{commit}.json", packed_file(SUITE_MANIFEST, commit))
    objects.write_once(f"{manifest_folder('other/repo')}a.json", packed_file(SUITE_MANIFEST, "a"))
    stored = scheduler.StoredManifests(objects, unfetched)
    for repo, commit in ((REPO, "a"), ("other/repo", "a"), (REPO, "b"), (REPO, "a"), (REPO, "c"), (REPO, "a")):
        assert stored(repo, [commit]) == {**SUITE_MANIFEST, "commit": commit}
    assert {slug: list(kept) for slug, kept in stored.bases.found.items()} == {SLUG: ["c", "a"], "other/repo": ["a"]}
    assert parses["parsed"] == 4
    assert stored(REPO, ["b"]) == {**SUITE_MANIFEST, "commit": "b"}
    assert parses["parsed"] == 5


@pytest.mark.wall_clock
@pytest.mark.feature("lab-lists-beside-pass")
def test_two_readers_of_one_revision_at_once_parse_it_once_and_a_failed_read_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    objects.write_once(f"{manifest_folder(SLUG)}a.json", packed_file(SUITE_MANIFEST, "a"))
    stored = scheduler.StoredManifests(objects, unfetched)
    unpack, reading, release = scheduler.UNPACK, threading.Event(), threading.Event()
    calls: list[int] = []

    def unpacked(packed: dict[str, Any]) -> dict[str, Any]:
        calls.append(len(calls))
        reading.set()
        release.wait(WAIT_S)
        if len(calls) == 1:
            raise OSError("the store went away")
        return unpack(packed)

    monkeypatch.setattr(scheduler, "UNPACK", unpacked)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(stored, REPO, ["a"])
        assert reading.wait(WAIT_S)
        second = pool.submit(stored, REPO, ["a"])
        assert wait([second], 0.2).not_done == {second}
        assert calls == [0]
        release.set()
        for reader in (first, second):
            with pytest.raises(OSError, match="^the store went away$"):
                reader.result(WAIT_S)
        again = [pool.submit(stored, REPO, ["a"]) for _ in range(2)]
        assert [reader.result(WAIT_S) for reader in again] == [{**SUITE_MANIFEST, "commit": "a"}] * 2
    assert calls == [0, 1]


@pytest.mark.feature("lab-lists-beside-pass")
def test_a_note_is_read_from_the_store_once_and_a_new_one_reaches_the_next_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    objects.write_once(f"{manifest_folder(SLUG)}a.json", packed_file(SUITE_MANIFEST, "a"))
    stored = scheduler.StoredManifests(objects, unfetched)
    read, names = LocalObjects.read, Counter[str]()

    def counted(store: LocalObjects, path: str) -> bytes:
        names[path] += 1
        return read(store, path)

    monkeypatch.setattr(LocalObjects, "read", counted)
    outside: list[str] = []
    for path in ("docs/p.md", "docs/q.md"):
        scheduler.note_outside(objects, REPO, "a", [FIRST_TEST], [path])
        outside.append(path)
        for _ in range(2):
            found = stored(REPO, ["a"])
            assert found is not None
            assert found["tests"][FIRST_TEST]["outside"] == outside
    assert len(names) == 3
    assert set(names.values()) == {1}


@pytest.mark.feature("lab-lists-beside-pass")
def test_a_read_ahead_goes_on_once_its_search_ends_and_leaves_the_call_after_it_nothing_to_parse(
    tmp_path: Path, parses: Counter[str]
) -> None:
    release = threading.Event()

    def search(slug: str, commits: Sequence[str]) -> tuple[str, bytes]:
        release.wait(WAIT_S)
        return "near", packed_file(SUITE_MANIFEST, "near")

    objects = LocalObjects(tmp_path / "objects")
    stored = scheduler.StoredManifests(objects, manifests.Background(search))
    with ThreadPoolExecutor(1) as pool:
        reading = pool.submit(settled, partial(stored, REPO, ["head", "near"]))
        release.set()
        reading.result(WAIT_S)
    assert parses["unpacked"] == 1
    assert objects.exists(f"{manifest_folder(SLUG)}near.json")
    assert stored(REPO, ["head", "near"]) == {**SUITE_MANIFEST, "commit": "near"}
    assert parses["unpacked"] == 1


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
def test_a_full_repository_drops_its_oldest_revision_before_it_reads_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    objects = LocalObjects(tmp_path / "objects")
    for commit in ("a", "b", "c"):
        objects.write_once(f"{manifest_folder(SLUG)}{commit}.json", packed_file(SUITE_MANIFEST, commit))
    stored = scheduler.StoredManifests(objects, unfetched)
    held: list[list[str]] = []
    unpack = scheduler.UNPACK

    def unpacked(packed: dict[str, Any]) -> dict[str, Any]:
        held.append(list(stored.bases.found[SLUG]))
        return unpack(packed)

    monkeypatch.setattr(scheduler, "UNPACK", unpacked)
    for commit in ("a", "b", "c"):
        stored(REPO, [commit])
    assert held == [[], ["a"], ["b"]]


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
def test_a_kept_manifest_holds_each_repeated_number_path_and_reason_once(tmp_path: Path) -> None:
    reasons = [["importlib", "scripts/alpha.py", False], ["open", "docs/c.md", True]]
    record = {"units": [1000], "files": ["docs/c.md"], "escapes": True, "reasons": reasons}
    other = {**record, "files": ["docs/c.md", "docs/p.md"], "reasons": reasons[:1]}
    manifest = {**SUITE_MANIFEST, "tests": {FIRST_TEST: record, OTHER_TEST: other}}
    objects = LocalObjects(tmp_path / "objects")
    objects.write_once(f"{manifest_folder(SLUG)}a.json", packed_file(manifest, "a"))
    found = scheduler.StoredManifests(objects, unfetched)(REPO, ["a"])
    assert found is not None
    assert found == {**manifest, "commit": "a"}
    first, second = found["tests"][FIRST_TEST], found["tests"][OTHER_TEST]
    assert first["units"][0] is second["units"][0]
    assert first["files"][0] is second["files"][0]
    assert first["reasons"][0] is second["reasons"][0]


@pytest.mark.feature("lab-manifest-memory-let-go")
@pytest.mark.parametrize("fetched", [True, False], ids=["fetched", "stored"])
def test_a_kept_manifest_leaves_out_the_lines_each_test_ran(tmp_path: Path, fetched: bool) -> None:
    lines = {FIRST_TEST: {"scripts/alpha.py": [1, 2]}, OTHER_TEST: {"scripts/alpha.py": [2]}}
    packed = packed_file({**SUITE_MANIFEST, "lines": lines}, COMMIT)
    objects = LocalObjects(tmp_path / "objects")
    fake = github([1], {1: [artifact(2)]}, {2: archive({"packed.json": packed})})
    if not fetched:
        objects.write_once(f"{manifest_folder(SLUG)}{COMMIT}.json", packed)
    stored = scheduler.StoredManifests(objects, Fetcher(lambda repo: fake).nearest)
    assert stored(REPO, [COMMIT]) == {**SUITE_MANIFEST, "commit": COMMIT}
    assert objects.read(f"{manifest_folder(SLUG)}{COMMIT}.json") == packed


@pytest.mark.feature("lab-manifest-memory-let-go")
def test_a_finished_search_lets_its_file_go_once_the_file_is_stored_and_not_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packed = packed_file(SUITE_MANIFEST, "near")
    asked: list[list[str]] = []
    release = threading.Event()

    def search(slug: str, commits: Sequence[str]) -> tuple[str, bytes]:
        asked.append(list(commits))
        release.wait(WAIT_S)
        return "near", packed

    background = manifests.Background(search)
    objects = LocalObjects(tmp_path / "objects")
    stored = scheduler.StoredManifests(objects, background)
    with pytest.raises(manifests.FetchPending):
        stored(REPO, ["head", "near"])
    release.set()
    finished(background.fetches)
    with monkeypatch.context() as refused:
        refused.setattr(LocalObjects, "write_once", Mock(side_effect=OSError("the store refused the write")))
        with pytest.raises(OSError, match="^the store refused the write$"):
            stored(REPO, ["head", "near"])
    assert background(SLUG, ["head"]) == ("near", packed)
    for _ in range(2):
        assert stored(REPO, ["head", "near"]) == {**SUITE_MANIFEST, "commit": "near"}
        assert background(SLUG, ["head"]) == ("near", b"")
    assert asked == [["head", "near"]]
    assert objects.read(f"{manifest_folder(SLUG)}near.json") == packed


@pytest.mark.feature("lab-manifest-parse-once-per-revision")
def test_the_measurement_prints_the_resident_and_traced_memory_of_its_expansions(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packed = tmp_path / "packed.json"
    packed.write_bytes(packed_file(SUITE_MANIFEST, COMMIT))
    assert manifest_measure.main([str(packed), "--commit", COMMIT, "--expansions", "3"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["expansions"] == 3
    assert found["max_rss"] > found["traced_peak"] >= found["traced_kept"] > 0
    with pytest.raises(ValueError, match="^no manifest stored for other$"):
        manifest_measure.expand(LocalObjects(tmp_path / "empty"), "other", 1)


@pytest.mark.feature("lab-scheduler-note-memory-diagnostic")
def test_note_memory_counts_use_existing_reads_and_evict_with_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_lab import manifest_cache, memory_trace

    objects = LocalObjects(tmp_path / "objects")
    cache = manifest_cache.Notes()
    base = {"commit": "a", "tests": {"test": {"units": [], "files": [], "escapes": False}}}
    body = json.dumps({"tests": ["test", "unlisted.py"], "outside": ["p", "q"]}).encode()
    objects.write_once("notes/a/one.json", body)
    original, reads = LocalObjects.read, []

    def counted(store: LocalObjects, path: str) -> bytes:
        reads.append(path)
        return original(store, path)

    monkeypatch.setattr(LocalObjects, "read", counted)
    trace = memory_trace.Trace(lambda: None)
    monkeypatch.setattr(memory_trace, "TRACE", trace)
    with trace.watching("pass") as work:
        for _ in range(2):
            found = cache(objects, base, "notes/a/")
            assert found["tests"]["test"]["outside"] == ["p", "q"]
            assert work.notes == memory_trace.NoteStats("a", 1, len(body), 2, 2)
    assert reads == ["notes/a/one.json"]
    assert "outside" not in base["tests"]["test"]
    for index in range(manifest_cache.FOLDERS + 1):
        folder = f"notes/{index}/"
        objects.write_once(folder + "one.json", body)
        cache(objects, base, folder)
    assert cache.sizes.keys() == cache.read.keys()
    assert len(cache.sizes) == manifest_cache.FOLDERS


@pytest.mark.feature("lab-scheduler-note-memory-diagnostic")
def test_a_new_manifest_clears_previous_note_metadata_even_when_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_lab import manifest_cache, memory_trace

    trace = memory_trace.Trace(lambda: None)
    monkeypatch.setattr(memory_trace, "TRACE", trace)
    bases = manifest_cache.Bases()
    with trace.watching("pass") as work:
        for _ in range(2):
            trace.note(memory_trace.NoteStats("old", 9, 999, 99, 99))
            assert bases("repo", "new", lambda: {"commit": "new"}) == {"commit": "new"}
            assert work.notes == memory_trace.NoteStats("new", 0, 0, 0, 0)


def _original_notes(base: dict[str, Any], found: list[dict[str, list[str]]]) -> dict[str, Any]:
    records = dict(base["tests"])
    unlisted: dict[str, list[str]] = {}
    for note in found:
        for test in note["tests"]:
            if test in records:
                outside = sorted({*records[test].get("outside", ()), *note["outside"]})
                records[test] = {**records[test], "outside": outside}
            elif "::" not in test:
                unlisted[test] = sorted({*unlisted.get(test, ()), *note["outside"]})
    return {**base, "tests": records, **({expand_tests.UNLISTED: unlisted} if unlisted else {})}


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_folded_notes_preserve_original_merge_and_share_equal_outside_lists() -> None:
    from scripts.ci_lab import manifest_cache

    base = {"tests": {"a": {"outside": ["old"]}, "b": {"outside": ["old"]}, "c": {}}}
    found = [
        {"tests": ["a", "b", "gone.py", "missing::case"], "outside": ["q", "p", "p"]},
        {"tests": ["c", "a", "b", "gone.py"], "outside": ["p", "q"]},
        {"tests": ["a", "b", "c"], "outside": ["r"]},
    ]
    compact = manifest_cache.folded(iter(found))
    assert len(compact) == 2
    expected = _original_notes(base, found)
    assert manifest_cache.merged(base, compact) == expected
    actual = manifest_cache.merged(base, iter(found))
    assert actual == expected
    assert actual["tests"]["a"]["outside"] is actual["tests"]["b"]["outside"]
    assert base["tests"]["a"]["outside"] == ["old"]
    assert manifest_cache.folded(iter([])) == []


@pytest.mark.feature("lab-scheduler-retention-replay")
def test_cached_note_fold_keeps_raw_stats_and_rebuilds_after_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_lab import manifest_cache, memory_trace

    objects = LocalObjects(tmp_path / "objects")
    base = {"commit": "a", "tests": {"a": {}, "b": {}}}
    cache = manifest_cache.Notes()
    trace = memory_trace.Trace(lambda: None)
    monkeypatch.setattr(memory_trace, "TRACE", trace)
    found = [{"tests": ["a", "b"], "outside": ["p", "q"]}, {"tests": ["a"], "outside": ["q", "p"]}]
    bodies = [json.dumps(note).encode() for note in found]
    for index, body in enumerate(bodies):
        objects.write_once(f"notes/{index}.json", body)
    with trace.watching("pass") as work:
        assert cache(objects, base, "notes/") == _original_notes(base, found)
        assert work.notes == memory_trace.NoteStats("a", 2, sum(map(len, bodies)), 2, 2)
    assert isinstance(cache.read["notes/"], set)
    monkeypatch.setattr(LocalObjects, "keys", lambda self, prefix: ["notes/1.json"])
    assert cache(objects, base, "notes/") == _original_notes(base, found[1:])


@pytest.mark.feature("lab-scheduler-retention-replay")
@pytest.mark.usefixtures("staticless")
def test_folded_notes_preserve_every_expanded_unit_and_payload(tmp_path: Path) -> None:
    from scripts.ci_lab import manifest_cache

    suite = _suite(tmp_path, DELIVERY["lab"])
    base = {**SUITE_MANIFEST, "commit": suite.base}
    found = [
        {"tests": [FIRST_TEST, GONE], "outside": ["docs/q.md", "docs/p.md"]},
        {"tests": [FIRST_TEST], "outside": ["docs/p.md", "docs/q.md"]},
    ]
    original = _original_notes(base, found)
    compact = manifest_cache.merged(base, manifest_cache.folded(iter(found)))
    before = _expander(tmp_path, Port(original).manifests)
    after = _expander(tmp_path, Port(compact).manifests)
    for tier in TIERS:
        assert after.expand(suite.request(tier)) == before.expand(suite.request(tier))
