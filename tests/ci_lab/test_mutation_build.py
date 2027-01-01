import json
import math
import re
import subprocess
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import expand_mutation, expand_tests, mutation_build, pass_times, scheduler, sources
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import FetchPending
from scripts.ci_lab.objects import LocalObjects
from scripts.ci_lab.units import Priority, Unit
from scripts.ci_lab.webhooks import GATE, HeadEvent
from scripts.ci_mutation import stats_cache
from tests.ci_lab import test_scheduler as fixtures
from tests.ci_lab.test_manifest_cache import _expander, _stored
from tests.ci_lab.test_manifest_cache import parses as parses
from tests.ci_lab.test_scheduler import ACTOR, BASE, HEAD_A, HEAD_B, REPO, Run, pull_plan, unfetched, unit
from tests.ci_lab.test_scheduler import lab as lab
from tests.ci_lab.test_scheduler import staticless as staticless

STALL_S = 20.0


def _asked(head: str = HEAD_A, tier: Priority = Priority.PULL_REQUEST, merge: str = "") -> GradeRequest:
    return GradeRequest(REPO, head, BASE, tier, ACTOR, False, graded_commit=merge)


def _begin(builds: mutation_build.Builds, request: GradeRequest, build: Callable[[], mutation_build.Gates]) -> None:
    with pytest.raises(mutation_build.Preparing):
        builds.prepare(request, lambda _stats: build())


def _folder(path: Path) -> Path:
    path.mkdir()
    return path


def _settled(builds: mutation_build.Builds) -> None:
    builds.pool.submit(lambda: None).result()


@pytest.fixture
def untimed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a slow preparation from printing its seconds, so exact output never depends on the machine."""
    monkeypatch.setattr(pass_times, "SLOW_S", math.inf)


@pytest.mark.wall_clock
@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.usefixtures("staticless")
def test_a_waiting_gate_is_graded_while_the_mutation_units_of_an_agent_branch_are_prepared(
    lab: Callable[..., Run], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    expected = port.expander(_folder(tmp_path / "expected")).expand(suite.request(Priority.PULL_REQUEST))
    reached, released = threading.Event(), threading.Event()
    named = expand_mutation.mutant_units

    def slow(*args: object, **kwargs: object) -> tuple[Unit, ...]:
        reached.set()
        released.wait(2 * STALL_S)
        return named(*args, **kwargs)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(expand_mutation, "mutant_units", slow)
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})})
    expander, planned = port.expander(tmp_path), run.lab.expander.expand
    run.engine.builds = expander.builds = mutation_build.Builds(beside=True)

    def expand(request: GradeRequest) -> scheduler.Plan:
        return expander.expand(request) if request.head == suite.head else planned(request)

    monkeypatch.setattr(run.lab.expander, "expand", expand)
    event = HeadEvent("pull_request", suite.remote, suite.head, suite.base, ACTOR, "pushed")
    run.lab.inbox.pending.append(scheduler.Head(event, "agent"))
    passes: list[list[str]] = []

    def ticks() -> None:
        passes.append(run.tick(1000))
        reached.wait(STALL_S)
        run.push(HEAD_A, lane=f"gate/{HEAD_A}", event=GATE)
        passes.append(run.tick(2000))

    ticking = threading.Thread(target=ticks, daemon=True)
    ticking.start()
    ticking.join(STALL_S)
    stalled = ticking.is_alive()
    released.set()
    ticking.join()
    assert not stalled
    assert [grade.head for grade in run.grades()] == [HEAD_A]
    held = f"holding {suite.head}: the mutation units of {suite.head} are still prepared, "
    [line] = [action for action in passes[1] if action.startswith(held)]
    assert re.fullmatch(r"\d+\.\d s of this pass", line.removeprefix(held))
    _settled(run.engine.builds)
    run.tick(3000)
    wanted = {(item.kind, item.key) for units in expected.gates.values() for item in units}
    assert {kind for kind, _ in wanted} == {"stats", "mutant"}
    assert {(slot.kind, slot.key) for slot in run.grade(suite.head).units.values()} == wanted
    assert run.lab.client.hgetall(scheduler.WAITING) == {}
    assert run.engine.builds.builds == {}


@pytest.mark.feature("lab-mutation-build-off-pass")
def test_a_waiting_gate_is_looked_at_before_the_older_heads_of_its_class(lab: Callable[..., Run]) -> None:
    heads = [f"{number:040x}" for number in range(1, 11)]
    run = lab({head: pull_plan({"lint": (unit(number),)}) for number, head in enumerate(heads)}, quiet_ms=500)
    for number, head in enumerate(heads[:9]):
        run.push(head, lane=f"lane-{number}", event="pull_request")
    run.tick(1000)
    run.push(heads[9], lane=f"gate/{heads[9]}", event=GATE)
    run.tick(1100)
    run.tick(1700)
    assert [request.head for request in run.lab.expander.seen][:2] == [heads[9], heads[0]]


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.usefixtures("staticless")
def test_the_units_prepared_beside_the_pass_are_the_units_prepared_in_place(tmp_path: Path) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    port = fixtures.Port(fixtures.SUITE_MANIFEST)
    request = suite.request(Priority.PULL_REQUEST)
    expected = port.expander(tmp_path).expand(request)
    beside = port.expander(_folder(tmp_path / "beside"))
    builds = beside.builds = mutation_build.Builds(beside=True)
    with pytest.raises(mutation_build.Preparing):
        beside.expand(request)
    _settled(builds)
    assert expected.gates["mutation-stats"]
    assert expected.gates["mutation"]
    assert beside.expand(request) == expected


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.usefixtures("staticless")
def test_a_head_whose_units_are_not_prepared_yet_is_held_before_its_static_gates_are_planned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    beside = fixtures.Port(fixtures.SUITE_MANIFEST).expander(tmp_path)
    builds = beside.builds = mutation_build.Builds(beside=True)
    planned: list[object] = []
    discover = scheduler.discover

    def counted(*args: object) -> object:
        planned.append(args)
        return discover(*args)  # pyright: ignore[reportArgumentType]

    monkeypatch.setattr(scheduler, "discover", counted)
    request = suite.request(Priority.PULL_REQUEST)
    with pytest.raises(mutation_build.Preparing):
        beside.expand(request)
    assert planned == []
    _settled(builds)
    assert beside.expand(request).gates["mutation"]
    assert len(planned) == 1


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("fetched", [False, True])
def test_the_scheduler_prepares_an_agent_branch_without_parsing_its_manifest_in_its_own_process(
    tmp_path: Path, parses: Counter[str], fetched: bool
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    request = suite.request(Priority.PULL_REQUEST)
    objects = _stored(tmp_path, suite)
    note = {"tests": [fixtures.SECOND_TEST], "outside": ["pyproject.toml"]}
    scheduler.note_outside(objects, suite.remote, suite.base, note["tests"], note["outside"])
    expected = _expander(_folder(tmp_path / "in-place"), scheduler.StoredManifests(objects, unfetched)).expand(request)
    assert expected.gates["mutation-stats"]
    assert expected.gates["mutation"]
    source = scheduler.StoredManifests(objects, unfetched)
    if fetched:
        file = fixtures.packed_file(fixtures.SUITE_MANIFEST, suite.base)
        source = scheduler.StoredManifests(
            LocalObjects(tmp_path / "empty"),
            lambda _slug, commits: (commits[0], file),
            search=lambda _slug, commits: (commits[0], file),
        )
        expected = _expander(_folder(tmp_path / "fetched"), scheduler.StoredManifests(source.objects, source.fetch))
        expected = expected.expand(request)
    beside = _expander(_folder(tmp_path / "beside"), source)
    builds = beside.builds = mutation_build.Builds(beside=True)
    parses.clear()
    with pytest.raises(mutation_build.Preparing):
        beside.expand(request)
    _settled(builds)
    assert beside.expand(request) == expected
    assert [item.manifest for item in beside.expand(request).gates["mutation"]] == [
        item.manifest for item in expected.gates["mutation"]
    ]
    assert +parses == Counter()


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.usefixtures("staticless")
def test_an_agent_branch_whose_manifest_search_runs_past_its_limit_is_graded_without_mutation_units(
    tmp_path: Path,
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    request = suite.request(Priority.PULL_REQUEST)

    def pending(slug: str, commits: Sequence[str]) -> tuple[str, bytes] | None:
        raise FetchPending(f"{slug} {commits}")

    source = scheduler.StoredManifests(LocalObjects(tmp_path / "empty"), unfetched, search=pending)
    beside = _expander(_folder(tmp_path / "beside"), source)
    builds = beside.builds = mutation_build.Builds(beside=True)
    with pytest.raises(mutation_build.Preparing):
        beside.expand(request)
    _settled(builds)
    assert not beside.expand(request).gates.get("mutation")


def _searched(tmp_path: Path) -> tuple[scheduler.MirrorExpander, list[str]]:
    """Return the service's expander over an empty store and the slugs its manifest search was asked for."""
    searches: list[str] = []

    def search(slug: str, _commits: Sequence[str]) -> tuple[str, bytes] | None:
        searches.append(slug)
        return None

    source = scheduler.StoredManifests(LocalObjects(tmp_path / "empty"), unfetched, search=search)
    expander = _expander(_folder(tmp_path / "beside"), source)
    expander.builds = mutation_build.Builds(beside=True)
    return expander, searches


def _edited(tmp_path: Path, tier: Priority, edits: dict[str, str]) -> tuple[GradeRequest, scheduler.Plan]:
    """Return the request of a branch with the edits on the suite's base and the plan of a head without mutation."""
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "agent", suite.base)
    commit = fixtures._commit(suite.repo, edits)
    return suite.request(tier, commit), scheduler.frame(tier, fixtures._tree(suite, commit), suite.base, {})


@pytest.mark.feature("lab-nothing-to-mutate-at-once")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", [Priority.HOTFIX, Priority.PULL_REQUEST])
@pytest.mark.parametrize(
    "edits",
    [
        {"docs/c.md": "e\n"},
        {"tests/test_alpha.py": "def test_first():\n    assert True\n"},
        {"tests/conftest.py": "LIMIT = 1\n"},
    ],
    ids=["docs", "test module", "conftest"],
)
def test_a_head_that_changes_no_code_is_graded_on_its_first_look_without_a_manifest_search(
    tmp_path: Path, tier: Priority, edits: dict[str, str]
) -> None:
    request, bare = _edited(tmp_path, tier, edits)
    expander, searches = _searched(tmp_path)
    assert expander.expand(request) == bare
    assert (searches, expander.builds.builds) == ([], {})


@pytest.mark.feature("lab-nothing-to-mutate-at-once")
@pytest.mark.usefixtures("staticless", "untimed")
def test_a_head_that_changes_no_function_mutants_come_from_ends_its_build_before_the_manifest_search(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    request, bare = _edited(tmp_path, Priority.PULL_REQUEST, {"scripts/alpha.py": f"{fixtures.ALPHA}\n\nLIMIT = 1\n"})
    expander, searches = _searched(tmp_path)
    with pytest.raises(mutation_build.Preparing):
        expander.expand(request)
    _settled(expander.builds)
    assert expander.expand(request) == bare
    assert searches == []
    assert capsys.readouterr().out == ""


@pytest.mark.feature("lab-nothing-to-mutate-at-once")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize(
    "edits",
    [
        {"scripts/alpha.py": fixtures.ALPHA.replace("return 2", "return 7")},
        {"scripts/alpha.py": "def first(:\n"},
        {
            ".github/workflows/helper.yml": "run: python -m tests.support.helper\n",
            "tests/support/helper.py": fixtures.ALPHA,
        },
    ],
    ids=["changed function", "unparsable file", "CI helper under tests"],
)
def test_a_head_the_mutation_may_read_still_searches_its_manifest(tmp_path: Path, edits: dict[str, str]) -> None:
    request, _ = _edited(tmp_path, Priority.PULL_REQUEST, edits)
    expander, searches = _searched(tmp_path)
    with pytest.raises(mutation_build.Preparing):
        expander.expand(request)
    _settled(expander.builds)
    assert len(searches) == 1


@pytest.mark.feature("lab-nothing-to-mutate-at-once")
def test_a_head_whose_changed_files_git_cannot_name_counts_as_one_the_mutation_may_read(tmp_path: Path) -> None:
    assert mutation_build.may_mutate(tmp_path / "absent", BASE, HEAD_A)


@pytest.mark.feature("lab-nothing-to-mutate-at-once")
@pytest.mark.parametrize("answer", [None, True, False], ids=["", "every head searches", "no head searches"])
def test_the_registered_check_fails_once_every_head_or_no_head_searches_its_manifest(
    monkeypatch: pytest.MonkeyPatch, answer: bool | None
) -> None:
    from scripts.feature_checks import lab_nothing_to_mutate
    from scripts.swarm import fresh_proof

    if answer is not None:
        monkeypatch.setattr(mutation_build, "may_mutate", lambda *_: answer)
    assert fresh_proof.CHECKS["lab-nothing-to-mutate-at-once"] is lab_nothing_to_mutate.at_once
    assert lab_nothing_to_mutate.at_once() is (answer is None)


@pytest.mark.feature("lab-mutation-build-off-pass")
def test_a_child_that_cannot_read_the_checkout_raises_the_error_that_leaves_a_head_without_mutation_units(
    tmp_path: Path,
) -> None:
    with pytest.raises(subprocess.CalledProcessError) as failed:
        mutation_build.apart(tmp_path / "absent", ["tests/test_a.py"], [])
    assert isinstance(failed.value, scheduler.MUTATION_BUILD_ERRORS)


LOADING = "import importlib\nimport sys\n\nimportlib.import_module(sys.argv[0])\n\n\ndef test_first():\n    pass\n"
STILL, MOVED, EDITED = "STILL = 1\n", "MOVED = 1\n", "MOVED = 2\n"


def _walking_heads(tmp_path: Path) -> tuple[fixtures.Suite, list[GradeRequest]]:
    """Return the suite and the requests of two heads whose changed test may load any module, so naming its stats
    record walks them all; the second head changes one module the walk reads."""
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "agent", suite.base)
    files = {
        "scripts/alpha.py": fixtures.ALPHA.replace("return 1", "return 7"),
        "tests/test_alpha.py": LOADING,
        "scripts/still.py": STILL,
        "scripts/moved.py": MOVED,
    }
    commits = [fixtures._commit(suite.repo, files), fixtures._commit(suite.repo, {"scripts/moved.py": EDITED})]
    return suite, [suite.request(Priority.PULL_REQUEST, commit) for commit in commits]


def _building(
    tmp_path: Path, suite: fixtures.Suite, name: str, builds: mutation_build.Builds
) -> scheduler.MirrorExpander:
    """Return an expander of its own folder with those builds."""
    folder = _folder(tmp_path / name)
    expander = _expander(folder, scheduler.StoredManifests(_stored(folder, suite), unfetched))
    expander.builds = builds
    return expander


@pytest.mark.feature("lab-scheduler-kept-module-walk")
@pytest.mark.usefixtures("staticless")
@pytest.mark.parametrize("tier", [Priority.PULL_REQUEST, Priority.PROMOTION])
def test_a_second_build_in_place_walks_no_module_again_and_reads_a_changed_one_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: Priority
) -> None:
    suite, asked = _walking_heads(tmp_path)
    heads = [replace(request, tier=tier) for request in asked]
    expected = [
        _building(tmp_path, suite, f"plain-{head.head}", mutation_build.Builds()).expand(head) for head in heads
    ]
    assert expected[0].gates["mutation-stats"] != expected[1].gates["mutation-stats"]
    texts: list[str] = []
    parse = stats_cache.parsed_source

    def noted(text: str, package: tuple[str, ...]) -> object:
        texts.append(text)
        return parse(text, package)

    monkeypatch.setattr(stats_cache, "parsed_source", noted)
    expander = _building(tmp_path, suite, "kept", mutation_build.Builds(walks=tmp_path / "walks"))
    read: list[set[str]] = []
    for head, plan in zip([*heads[:1], *heads], [*expected[:1], *expected], strict=True):
        texts.clear()
        assert expander.expand(head) == plan
        read.append({STILL, MOVED, EDITED}.intersection(texts))
    assert read == [{STILL, MOVED}, set(), {EDITED}]


@pytest.mark.feature("lab-scheduler-kept-module-walk")
@pytest.mark.usefixtures("staticless")
def test_a_second_build_beside_the_pass_reads_the_walk_the_first_child_kept(tmp_path: Path) -> None:
    suite, heads = _walking_heads(tmp_path)
    walks = tmp_path / "walks"
    expander = _building(tmp_path, suite, "beside", mutation_build.Builds(beside=True, walks=walks))
    kept: list[dict[str, int]] = []
    for number, head in enumerate([heads[0], heads[0], heads[1]]):
        with pytest.raises(mutation_build.Preparing):
            expander.expand(head)
        _settled(expander.builds)
        plain = _building(tmp_path, suite, f"plain-{number}", mutation_build.Builds())
        assert expander.expand(head) == plain.expand(head)
        expander.builds.drop(head)
        kept.append({path.name: path.stat().st_mtime_ns for path in walks.iterdir()})
    assert sorted(Path(name).suffix for name in kept[0]) == [".facts", ".facts", ".walk"]
    assert kept[1] == kept[0]
    assert len(kept[2]) == 4


@pytest.mark.feature("lab-source-hashes-kept")
def test_the_child_of_a_preparation_reads_only_the_sources_that_differ_from_the_kept_ones(tmp_path: Path) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "agent", suite.base)
    texts = [fixtures.ALPHA.replace("return 1", f"return {number}") for number in (7, 8)]
    commits = [fixtures._commit(suite.repo, {"scripts/alpha.py": text}) for text in texts]
    manifests = scheduler.StoredManifests(_stored(tmp_path, suite), unfetched)
    held = manifests.packed(suite.remote, [suite.base])
    manifest = manifests(suite.remote, [suite.base])
    assert held is not None and manifest is not None
    walks = tmp_path / "walks"
    kept: list[set[str]] = []
    for commit in (commits[0], commits[0], commits[1]):
        fixtures._git(suite.repo, "checkout", "-q", commit)
        contents = fixtures._contents(suite, commit)
        files = {path: fixtures._blob(suite.repo, commit, path) for path in contents}
        with sources.kept_in(walks):
            prepared = mutation_build.units_apart(
                suite.repo, suite.repo, files, held, suite.base, commit, mutation_build.in_place
            )
        plain = mutation_build.units(suite.repo, manifest, contents, suite.base, commit, mutation_build.in_place)
        assert prepared == plain
        kept.append({line.partition(" ")[0] for line in (walks / sources.SOURCES).read_text().splitlines()})
    assert kept[0]
    assert kept[1] == kept[0]
    assert len(kept[2] - kept[1]) == 1


@pytest.mark.feature("lab-mutation-keys-only-the-tests-it-names")
def test_the_mutant_units_key_only_the_tests_that_ran_a_changed_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "agent", suite.base)
    head = fixtures._commit(suite.repo, {"scripts/alpha.py": fixtures.ALPHA.replace("return 1", "return 7")})
    other = {"tests/test_other.py::test_run": {"units": [2], "files": [], "escapes": True}}
    manifest: dict[str, Any] = {
        **fixtures.SUITE_MANIFEST,
        "units": [*fixtures.SUITE_MANIFEST["units"], "scripts/alpha.pyx::run"],
        "tests": {**fixtures.SUITE_MANIFEST["tests"], **other},
    }
    contents = fixtures._contents(suite, head)
    every = expand_tests.fingerprints(manifest, contents)
    keyed: list[dict[str, str]] = []
    real = expand_tests.fingerprints

    def keying(asked: dict[str, Any], tree: dict[str, bytes]) -> dict[str, str]:
        keyed.append(real(asked, tree))
        return keyed[-1]

    monkeypatch.setattr(expand_tests, "fingerprints", keying)
    found = mutation_build.mutants(suite.repo, manifest, contents, suite.base, head)
    assert keyed == [{test: every[test] for test in fixtures.SUITE_MANIFEST["tests"]}]
    monkeypatch.setattr(expand_tests, "fingerprints", lambda *_: every)
    assert found[1]
    assert mutation_build.mutants(suite.repo, manifest, contents, suite.base, head) == found


@pytest.mark.feature("coverage-ratchet-helper-mutation-verdict")
def test_an_unmeasured_ci_helper_traces_its_importers_and_keys_their_dependencies(tmp_path: Path) -> None:
    suite = fixtures._suite(tmp_path, fixtures.DELIVERY["lab"])
    fixtures._git(suite.repo, "switch", "-q", "-c", "agent", suite.base)
    base = fixtures._commit(
        suite.repo,
        {
            ".github/workflows/test.yml": "jobs:\n  report:\n    steps:\n      - run: python -m tests.coverage_ratchet\n",
            "tests/coverage_ratchet.py": "def report():\n    return 1\n",
            "tests/test_alpha.py": "from tests.coverage_ratchet import report\nfrom tests.support import EXPECTED\n\ndef test_first():\n    assert report() == EXPECTED\n\ndef test_other():\n    pass\n",
            "tests/support.py": "EXPECTED = 1\n",
        },
    )
    head = fixtures._commit(suite.repo, {"tests/coverage_ratchet.py": "def report():\n    return 2\n"})
    contents = fixtures._contents(suite, head)
    files, units = mutation_build.mutants(suite.repo, fixtures.SUITE_MANIFEST, contents, base, head)
    assert files == ["tests/test_alpha.py"]
    assert units and all("coverage_ratchet.x_report" in unit.members[0] for unit in units)
    edited = {**contents, "tests/test_alpha.py": contents["tests/test_alpha.py"] + b"\nVALUE = 3\n"}
    assert mutation_build.mutants(suite.repo, fixtures.SUITE_MANIFEST, edited, base, head)[1] != units
    imported = {**contents, "tests/support.py": b"EXPECTED = 2\n"}
    assert mutation_build.mutants(suite.repo, fixtures.SUITE_MANIFEST, imported, base, head)[1] != units


@pytest.mark.feature("lab-preparation-parts-line")
@pytest.mark.usefixtures("staticless")
def test_a_slow_preparation_names_the_seconds_of_every_part_and_of_its_children(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(pass_times, "SLOW_S", 0.0)
    monkeypatch.setattr(pass_times, "NAMED_S", 0.0)
    suite, heads = _walking_heads(tmp_path)
    expander = _building(tmp_path, suite, "beside", mutation_build.Builds(beside=True, walks=tmp_path / "walks"))
    with pytest.raises(mutation_build.Preparing):
        expander.expand(heads[0])
    _settled(expander.builds)
    [line] = capsys.readouterr().out.splitlines()
    title, _, parts = line.partition("; ")[0].partition(": ")
    assert re.fullmatch(rf"preparation of {heads[0].head} took \d+\.\d s", title)
    named = [re.fullmatch(r"(.+) \d+\.\d s in \d+", part) for part in parts.split(", ")]
    assert None not in named
    assert {found[1] for found in named if found} == {
        "checkout",
        "changed child",
        "manifest search",
        "manifest read",
        "mutants child",
        "manifest parse",
        "file contents",
        "fingerprints",
        "source hashes",
        "loaded code",
        "test imports",
        "test digests",
        "covering",
        "unlisted tests",
        "mutant units",
        "stats child",
        "stats inputs",
        "closures",
        "stats keys",
        "every module",
        "tree hashes",
        "kept walk",
        "module facts",
        "walk saved",
        "checkout removed",
    }


@pytest.mark.feature("lab-preparation-parts-line")
def test_a_preparation_that_fails_still_names_its_seconds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seconds = iter([0.0, 10.0, 50.0, 60.0])
    monkeypatch.setattr(pass_times, "clock", lambda: next(seconds))
    memory = pass_times.memory_trace
    monkeypatch.setattr(memory, "TRACE", memory.Trace(lambda: memory.Reading(1024**2, 0, 1024**2)))
    builds = mutation_build.Builds(beside=True)

    def broken() -> mutation_build.Gates:
        with pass_times.part("checkout"):
            raise RuntimeError("no checkout")

    _begin(builds, _asked(), broken)
    _settled(builds)
    line = f"preparation of {HEAD_A} took 60.0 s: checkout 40.0 s in 1; 20.0 s in no step"
    output = capsys.readouterr().out
    assert output.startswith(line + "; sampled peak:")
    assert "parent 1 MiB, children 0 MiB, tree 1 MiB" in output


@pytest.mark.feature("lab-scheduler-kept-module-walk")
def test_the_service_keeps_the_walks_of_its_builds_in_its_mirror_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scheduler.MirrorExpander, "trusted", lambda self, repo: frozenset({repo}))
    monkeypatch.setattr(scheduler.MirrorExpander, "retries", lambda self, repo: fixtures.Policy())
    monkeypatch.setattr(scheduler, "worker_pods", lambda found: fixtures.FakeKube())
    environ = {
        scheduler.contract.GIT_MIRROR: str(tmp_path / "node"),
        scheduler.MIRROR_STORE: str(tmp_path / "stores"),
        scheduler.REPOSITORY: "repository",
    }
    objects = LocalObjects(tmp_path / "objects")
    built = scheduler.build(environ, fixtures.fake_redis(), objects, fixtures.Consumer([]))
    assert built.builds.walks == tmp_path / "stores" / "walks"


@pytest.mark.feature("lab-mutation-build-off-pass")
def test_a_head_asked_on_every_pass_is_prepared_once_and_keeps_the_merge_its_build_began_with() -> None:
    builds, built = mutation_build.Builds(beside=True), list[str]()
    gates: mutation_build.Gates = {"mutation": [unit(1, "mutant")]}
    released = threading.Event()

    def build() -> mutation_build.Gates:
        built.append(HEAD_A)
        released.wait(STALL_S)
        return gates

    assert builds.wait(_asked()) is None
    assert builds.found(_asked()) is None
    _begin(builds, _asked(merge="1" * 40), build)
    for _ in range(3):
        with pytest.raises(mutation_build.Preparing) as held:
            builds.wait(_asked())
        assert mutation_build.placeless(held.value)
    assert builds.found(_asked()) is None
    released.set()
    _settled(builds)
    moved = replace(_asked(), asked_ms=7)
    assert builds.wait(moved) == (replace(moved, graded_commit="1" * 40), False)
    assert builds.found(_asked(merge="2" * 40)) == gates
    assert built == [HEAD_A]
    builds.drop(_asked())
    assert builds.wait(_asked()) is None


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.parametrize(("number", "merge", "fallback"), [(0, "", False), (7, "", True), (7, "1" * 40, False)])
def test_a_build_begun_after_the_lab_gave_up_on_a_merge_is_read_as_the_bare_head(
    number: int, merge: str, fallback: bool
) -> None:
    builds, request = mutation_build.Builds(beside=True), replace(_asked(), pull_number=number)
    _begin(builds, replace(request, graded_commit=merge), dict)
    _settled(builds)
    assert builds.wait(request) == (replace(request, graded_commit=merge), fallback)


@pytest.mark.feature("lab-mutation-build-off-pass")
def test_the_most_urgent_class_is_prepared_first_and_a_head_nobody_asks_for_is_never_begun() -> None:
    now = [0.0]
    builds, built = mutation_build.Builds(beside=True, clock=lambda: now[0], kept_s=10.0), list[str]()
    running, released = threading.Event(), threading.Event()

    def first() -> mutation_build.Gates:
        running.set()
        released.wait(STALL_S)
        return {}

    def named(head: str) -> Callable[[], mutation_build.Gates]:
        return lambda: built.append(head) or {}

    _begin(builds, _asked("0" * 40), first)
    assert running.wait(STALL_S)
    _begin(builds, _asked("3" * 40), named("superseded"))
    now[0] = 9.0
    _begin(builds, _asked(HEAD_A), named("agent"))
    _begin(builds, _asked(HEAD_B, Priority.HOTFIX), named("hotfix"))
    now[0] = 10.0
    with pytest.raises(mutation_build.Preparing):
        builds.wait(_asked(HEAD_A))
    released.set()
    _settled(builds)
    assert built == ["hotfix", "agent"]


@pytest.mark.feature("lab-mutation-build-off-pass")
def test_an_error_of_a_build_reaches_the_start_that_reads_it() -> None:
    builds = mutation_build.Builds(beside=True)

    def broken() -> mutation_build.Gates:
        raise RuntimeError("no checkout")

    _begin(builds, _asked(), broken)
    _settled(builds)
    with pytest.raises(RuntimeError, match="no checkout"):
        builds.found(_asked())


@pytest.mark.feature("lab-mutation-build-off-pass")
def test_a_build_that_ends_the_process_still_counts_toward_the_refusal_of_its_head(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: pull_plan({"lint": (unit(1),)})})
    begun = [True, False, False, True]

    def expand(request: GradeRequest) -> scheduler.Plan:
        raise mutation_build.Preparing(request.head, begun.pop(0))

    monkeypatch.setattr(run.lab.expander, "expand", expand)
    run.push(HEAD_A, event="pull_request")
    starts: list[int] = []
    for at in range(1000, 5000, 1000):
        run.tick(at)
        [held] = run.lab.client.hvals(scheduler.WAITING)
        starts.append(json.loads(held)["starts"])
    assert starts == [1, 1, 1, 2]


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.parametrize(("begun", "graded"), [(False, True), (True, False)])
def test_heads_whose_units_are_already_being_prepared_take_no_place_among_the_heads_a_pass_looks_at(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, begun: bool, graded: bool
) -> None:
    heads = [f"{number:040x}" for number in range(1, scheduler.LOOKED_AT_PER_PASS + 2)]
    run = lab({head: pull_plan({"lint": (unit(1),)}) for head in heads})
    planned = run.lab.expander.expand

    def expand(request: GradeRequest) -> scheduler.Plan:
        if request.head != heads[-1]:
            raise mutation_build.Preparing(request.head, begun)
        return planned(request)

    monkeypatch.setattr(run.lab.expander, "expand", expand)
    for number, head in enumerate(heads):
        run.push(head, lane=f"lane-{number:02}", event="pull_request")
    run.tick(1000)
    assert [grade.head for grade in run.grades()] == ([heads[-1]] if graded else [])


@pytest.mark.feature("lab-mutation-build-off-pass")
@pytest.mark.parametrize("fault", ["", "in place", "oldest first"])
def test_the_registered_check_fails_once_a_gate_waits_behind_the_preparation_of_an_agent_branch(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_mutation_beside
    from scripts.swarm import fresh_proof

    def in_place(
        builds: mutation_build.Builds, request: GradeRequest, build: Callable[[mutation_build.Stats], object]
    ) -> object:
        return build(mutation_build.in_place)

    monkeypatch.setattr(lab_mutation_beside, "WAIT_S", 0.1)
    if fault == "in place":
        monkeypatch.setattr(mutation_build.Builds, "prepare", in_place)
    if fault == "oldest first":
        monkeypatch.setattr(scheduler, "_urgency", lambda entry: json.loads(entry[1])["since"])
    assert lab_mutation_beside.kept() is not bool(fault)
    assert fresh_proof.CHECKS["lab-mutation-beside"] is lab_mutation_beside.kept
