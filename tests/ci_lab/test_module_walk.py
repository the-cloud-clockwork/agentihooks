import subprocess
from collections.abc import Callable
from functools import partial
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import module_walk, run_mutation
from scripts.ci_lab.expand_mutation import resources_of, tracked
from scripts.ci_lab.module_walk import SUFFIX, KeptInputs
from scripts.ci_mutation import stats_cache
from scripts.ci_mutation.scope import module_name
from scripts.ci_mutation.stats_cache import Batches, collect_cached_stats

LOADS = "import importlib\nimport sys\n\nimportlib.import_module(sys.argv[0])\n"
TESTS = ["tests/test_first.py", "tests/test_second.py", "tests/test_twin.py", "tests/test_static.py"]
PARTS = 12
FACTS = "modules.facts"
OTHER = "value = 'other'\n"
FILES = {
    **{f"scripts/part_{index:02d}.py": f"value = {index}\n" for index in range(PARTS)},
    "scripts/scan.py": "from pathlib import Path\n\nNAMES = sorted(Path('data').glob('*.json'))\n",
    "scripts/loader.py": f"{LOADS}NAME = 'data/loaded.json'\n",
    "tests/conftest.py": "value = 1\n",
    "tests/test_first.py": LOADS,
    "tests/test_second.py": f"{LOADS}NAME = 'data/second.json'\n",
    "tests/test_twin.py": f"{LOADS}NAME = 'data/twin.json'\n",
    "tests/test_twin/__init__.py": "value = 1\n",
    "tests/test_static.py": "from scripts.part_00 import value\n",
    "data/loaded.json": "1",
    "data/second.json": "2",
    "data/twin.json": "3",
    "data/unread.txt": "4",
}
SCANNING = {
    "json_glob": "from pathlib import Path\n\nNAMES = sorted(Path('lacking').glob('*.json'))\n",
    "json_rglob": "from pathlib import Path\n\nNAMES = sorted(Path('absent').rglob('*.json'))\n",
    "data_rglob": "from pathlib import Path\n\nNAMES = sorted(Path('data').rglob('*.json'))\n",
    "listdir": "import os\n\nNAMES = os.listdir('lacking')\n",
    "scandir": "import os\n\nNAMES = list(os.scandir('absent'))\n",
    "iter_modules": "import pkgutil\n\nNAMES = list(pkgutil.iter_modules(['lacking']))\n",
    "walk_packages": "import pkgutil\n\nNAMES = list(pkgutil.walk_packages(['absent']))\n",
    "packaged": "import pkgutil\n\nimport tests.test_twin\n\nNAMES = list(pkgutil.iter_modules(tests.test_twin.__path__))\n",
}


def traced(chosen: list[str]) -> list[dict[str, Any]]:
    """Answer a trace of the chosen test files that always takes the same time."""
    nodes = {path: f"{path}::test_it" for path in chosen}
    tests = {"scripts.part_00.x_value": sorted(nodes.values())}
    return [{"status": 0, "tests": tests, "durations": dict.fromkeys(nodes.values(), 0.5), "cpu": 1.0}]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "tree"
    for path, text in FILES.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return root


@pytest.fixture
def parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Return the text of every file parsed since the last clear."""
    texts: list[str] = []
    parse = stats_cache.parsed_source

    def noted(text: str, package: tuple[str, ...]) -> Any:
        texts.append(text)
        return parse(text, package)

    monkeypatch.setattr(stats_cache, "parsed_source", noted)
    monkeypatch.setattr(run_mutation, "collect", lambda tree, options, chosen: traced(chosen))
    return texts


def records(folder: Path) -> dict[str, bytes]:
    """Return the bytes of every file of a stats cache but its walks and the facts of its source files."""
    return {
        path.name: path.read_bytes() for path in folder.iterdir() if SUFFIX not in path.name and FACTS not in path.name
    }


def without(tree: Path, folder: Path) -> dict[str, bytes]:
    """Return the records a runner that keeps no walk stores."""
    collect_cached_stats(tree, folder, {}, TESTS, [], traced)
    return records(folder)


def stored(tree: Path, folder: Path) -> dict[str, bytes]:
    """Return the records the lab's runner stores in a folder that holds none, only the walks of earlier runs."""
    for name in records(folder) if folder.exists() else ():
        (folder / name).unlink()
    run_mutation.stats(tree, folder, TESTS, [], tree)
    return records(folder)


def walked(parsed: list[str]) -> bool:
    """Whether the runs since the last call parsed the modules no test file names."""
    found = FILES["scripts/part_05.py"] in parsed
    parsed.clear()
    return found


def answers(tree: Path, folder: Path | None) -> tuple[Any, ...]:
    """Return all a walk over every module finds: the closure, what each file reaches and what its scans find."""
    paths = tracked(tree)
    modules = {module_name(Path(path)): path for path in paths if path.endswith(".py")}
    inputs = KeptInputs(tree, modules, resources_of(paths), {}, folder=folder)
    closure = inputs.every_module()
    reached = {path: (inputs.records[False][path][:2], bool(inputs.records[False][path][2])) for path in closure}
    return closure, reached, {path: inputs.discovered[path] for path in closure if path.endswith(".py")}


def forget(folder: Path) -> None:
    """Drop the kept walks of a folder, so the next run walks with the facts of the source files alone."""
    for path in folder.glob(f"*{SUFFIX}"):
        path.unlink()


def facts_of(folder: Path) -> list[str]:
    """Return the kept facts, a line for each source file."""
    return (folder / FACTS).read_text().splitlines()


@pytest.mark.feature("lab-stats-kept-module-walk")
def test_a_kept_walk_stores_the_same_record_bytes_and_walks_no_module_again(
    tree: Path, tmp_path: Path, parsed: list[str]
) -> None:
    plain = without(tree, tmp_path / "plain")
    assert walked(parsed)
    lacking = run_mutation.kept(tree, tmp_path / "cache", TESTS, [])
    assert walked(parsed)
    assert stored(tree, tmp_path / "cache") == plain
    assert not walked(parsed)
    assert run_mutation.kept(tree, tmp_path / "cache", TESTS, []).keys() == {"stats"}
    assert not walked(parsed)
    assert {f"{item['key']}.json" for item in lacking["wanted"]} == {name for name in plain if name.endswith(".json")}


@pytest.mark.feature("lab-stats-kept-module-walk")
def test_a_kept_walk_answers_the_changed_files_and_the_discovery_as_its_own_walk(
    tree: Path, tmp_path: Path, parsed: list[str]
) -> None:
    changes = {"scripts/loader.py": {"lines": [1]}, "data/unread.txt": {"lines": [1]}}
    plain, first, second = tmp_path / "plain", tmp_path / "first", tmp_path / "second"
    keeping = partial(KeptInputs, folder=tmp_path)
    collect_cached_stats(tree, plain, changes, TESTS, [], traced)
    parsed.clear()
    for folder in (first, second):
        collect_cached_stats(tree, folder, changes, TESTS, [], traced, Batches(graph=keeping))
        assert records(folder) == records(plain)
        assert walked(parsed) is (folder == first)
    assert len(list(tmp_path.glob(f"*{SUFFIX}"))) == 1


def _edit(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tree / "scripts/part_07.py").write_text("value = 'other'\n")


def _edit_data(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tree / "data/loaded.json").write_text("5")


def _add(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tree / "data/more.json").write_text("6")
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)


def _python(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.version", "another")


def _code(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    module_walk.WALKERS[0].write_text("another = 1\n")


@pytest.mark.feature("lab-stats-kept-module-walk")
@pytest.mark.parametrize(
    ("change", "again"), [(_edit, False), (_edit_data, False), (_add, False), (_python, True), (_code, True)]
)
def test_a_walk_kept_for_another_content_list_code_or_python_is_never_used(
    change: Callable[[Path, pytest.MonkeyPatch], None],
    again: bool,
    tree: Path,
    tmp_path: Path,
    parsed: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    code = tmp_path / "walker.py"
    code.write_text("another = 0\n")
    monkeypatch.setattr(module_walk, "WALKERS", (code, *module_walk.WALKERS))
    run_mutation.kept(tree, tmp_path / "cache", TESTS, [])
    change(tree, monkeypatch)
    parsed.clear()
    run_mutation.kept(tree, tmp_path / "cache", TESTS, [])
    assert walked(parsed) is again
    assert len(list((tmp_path / "cache").glob(f"*{SUFFIX}"))) == 2
    assert stored(tree, tmp_path / "cache") == without(tree, tmp_path / "plain")
    assert answers(tree, tmp_path / "cache") == answers(tree, None)


@pytest.mark.feature("lab-stats-kept-module-walk")
def test_a_walk_over_a_file_that_changes_meanwhile_is_not_kept(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = KeptInputs._content

    def changing(inputs: KeptInputs) -> dict[str, str | None]:
        content = read(inputs)
        (tree / "scripts/part_07.py").write_text("value = 'other'\n")
        return content

    monkeypatch.setattr(KeptInputs, "_content", changing)
    run_mutation.kept(tree, tmp_path / "cache", TESTS, [])
    assert not list((tmp_path / "cache").glob(f"*{SUFFIX}"))


@pytest.mark.feature("lab-stats-kept-module-walk")
def test_a_broken_walk_is_walked_and_kept_again(tree: Path, tmp_path: Path, parsed: list[str]) -> None:
    run_mutation.kept(tree, tmp_path / "cache", TESTS, [])
    (file,) = (tmp_path / "cache").glob(f"*{SUFFIX}")
    whole = file.read_bytes()
    file.write_bytes(whole[:40])
    parsed.clear()
    run_mutation.kept(tree, tmp_path / "cache", TESTS, [])
    assert not walked(parsed)
    assert file.read_bytes() == whole


@pytest.mark.feature("lab-stats-kept-module-walk")
def test_a_pod_keeps_its_newest_walks_alone(tree: Path, tmp_path: Path) -> None:
    folder = tmp_path / "cache"
    seen: list[set[str]] = []
    for number in range(module_walk.KEPT + 2):
        (tree / "scripts/part_07.py").write_text(f"value = {number}\n")
        run_mutation.kept(tree, folder, TESTS, [])
        seen.append({path.name for path in folder.glob(f"*{SUFFIX}")})
    assert [len(names) for names in seen] == [1, 2, 3, 4, 4, 4]
    assert seen[0].isdisjoint(seen[-1])
    assert len(seen[-1] & seen[-2]) == module_walk.KEPT - 1


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_a_walk_over_other_content_parses_the_changed_file_alone(tree: Path, tmp_path: Path, parsed: list[str]) -> None:
    answers(tree, tmp_path)
    parsed.clear()
    (tree / "scripts/part_07.py").write_text(OTHER)
    found = answers(tree, tmp_path)
    assert parsed == [OTHER]
    assert found == answers(tree, None)


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_the_facts_of_one_text_differ_by_the_package_that_holds_it(tree: Path, tmp_path: Path) -> None:
    for package in ("left", "right"):
        (tree / f"scripts/{package}").mkdir()
        (tree / f"scripts/{package}/near.py").write_text(f"value = '{package}'\n")
        (tree / f"scripts/{package}/use.py").write_text("from . import near\n")
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
    for _ in range(2):
        forget(tmp_path)
        reached = answers(tree, tmp_path)[1]
        assert reached["scripts/left/use.py"][0][1] == {"scripts/left/near.py"}
        assert reached["scripts/right/use.py"][0][1] == {"scripts/right/near.py"}


@pytest.mark.feature("lab-stats-kept-module-facts")
@pytest.mark.parametrize("broken", ["", "{", "{}", "[1, 2, 3, 4, 5]", "[[], [], [], [[1]], false]"])
def test_facts_that_cannot_be_read_are_made_again_for_their_file_alone(
    broken: str, tree: Path, tmp_path: Path, parsed: list[str]
) -> None:
    whole = answers(tree, tmp_path)
    lines = facts_of(tmp_path)
    (row,) = [index for index, line in enumerate(lines) if "loaded.json" in line]
    spoilt = [*lines[:row], " ".join([*lines[row].split(" ")[:2], broken]), *lines[row + 1 :]]
    (tmp_path / FACTS).write_text("\n".join(spoilt))
    forget(tmp_path)
    parsed.clear()
    assert answers(tree, tmp_path) == whole
    assert parsed == [FILES["scripts/loader.py"]]
    assert sorted(facts_of(tmp_path)) == sorted(lines)


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_a_store_of_facts_that_is_no_text_is_made_again(tree: Path, tmp_path: Path) -> None:
    whole = answers(tree, tmp_path)
    lines = facts_of(tmp_path)
    (tmp_path / FACTS).write_bytes(b"\xff\xfe\x00")
    forget(tmp_path)
    assert answers(tree, tmp_path) == whole
    assert facts_of(tmp_path) == lines


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_two_walks_at_a_time_keep_the_facts_of_both(tree: Path, tmp_path: Path, parsed: list[str]) -> None:
    paths = ["scripts/part_01.py", "scripts/part_02.py"]
    walks = [module_walk.KeptFacts(tmp_path / FACTS) for _ in paths]
    for walk, path in zip(walks, paths, strict=True):
        walk.of(tree, path, None)
        walk.save()
    parsed.clear()
    later = module_walk.KeptFacts(tmp_path / FACTS)
    for path in paths:
        later.of(tree, path, stats_cache.runtime_digest(tree, path))
    assert parsed == []


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_facts_no_walk_used_for_some_days_are_dropped(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers(tree, tmp_path)
    count = len(facts_of(tmp_path))
    (tree / "scripts/part_07.py").write_text(OTHER)
    now = module_walk.today()
    for days, held in ((0, count + 1), (module_walk.FACTS_DAYS, count + 1), (module_walk.FACTS_DAYS + 1, count)):
        monkeypatch.setattr(module_walk, "today", lambda day=now + days: day)
        forget(tmp_path)
        answers(tree, tmp_path)
        assert len(facts_of(tmp_path)) == held


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_the_facts_keep_to_their_size_and_drop_those_of_other_content_first(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parsed: list[str]
) -> None:
    answers(tree, tmp_path)
    size = (tmp_path / FACTS).stat().st_size
    monkeypatch.setattr(module_walk, "FACTS_BYTES", size + 10)
    (tree / "scripts/part_07.py").write_text(OTHER)
    answers(tree, tmp_path)
    assert (tmp_path / FACTS).stat().st_size <= size + 10
    forget(tmp_path)
    parsed.clear()
    answers(tree, tmp_path)
    assert parsed == []
    monkeypatch.setattr(module_walk, "FACTS_BYTES", size // 2)
    (tree / "scripts/part_07.py").write_text("value = 'more'\n")
    assert answers(tree, tmp_path) == answers(tree, None)
    assert 0 < (tmp_path / FACTS).stat().st_size <= size // 2


def scanning(tree: Path) -> None:
    """Add files whose scans find the same files under other calls and folders the tree lacks."""
    for name, text in SCANNING.items():
        (tree / f"scripts/{name}.py").write_text(text)
    (tree / "far.json").write_text("8")
    subprocess.run(["git", "add", "-A"], cwd=tree, check=True)


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_scans_that_find_the_same_files_are_matched_once(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scanning(tree)
    whole = answers(tree, None)
    found: list[frozenset[str]] = []
    match = stats_cache.matched

    def noted(scan: stats_cache.Scan, names: frozenset[str], resources: dict[str, set[str]]) -> set[str]:
        found.append(frozenset(match(scan, names, resources)))
        return match(scan, names, resources)

    monkeypatch.setattr(stats_cache, "matched", noted)
    assert answers(tree, tmp_path) == whole
    assert len(found) == len(set(found)) == 5


@pytest.mark.feature("lab-stats-kept-module-facts")
@pytest.mark.parametrize("packaged", [False, True])
@pytest.mark.parametrize("folders", [(), ("lacking/",), ("data/",), ("data/", "lacking/", "scripts/")])
@pytest.mark.parametrize(
    ("kind", "pattern"),
    [
        *((kind, None) for kind in ("iterdir", "listdir", "scandir", "walk", "iter_modules", "walk_packages")),
        *(
            (kind, pattern)
            for kind in ("glob", "rglob")
            for pattern in (None, "", "*", "*.json", "far.json", "*ar.json", "[!f]ar.json", "o*", "o?d]", "[od", "*[y]")
        ),
    ],
)
def test_a_scan_finds_the_files_the_stats_cache_matches_for_it(
    kind: str, pattern: str | None, folders: tuple[str, ...], packaged: bool
) -> None:
    resources = resources_of([*FILES, "far.json", "data/bar.json", "scripts/odd]", "scripts/[od"])
    scan, names = stats_cache.Scan(kind, folders, packaged, pattern), frozenset({"tests.test_twin", "os"})
    endings = {"": set[str]().union(*resources.values())}
    found = module_walk.found_by(module_walk.alike(scan, names, resources), resources, endings)
    assert found == stats_cache.matched(scan, names if packaged else frozenset(), resources)


@pytest.mark.feature("lab-stats-kept-module-facts")
def test_a_file_changed_and_changed_back_added_renamed_or_deleted_is_found_as_a_walk_that_keeps_nothing_does(
    tree: Path, tmp_path: Path
) -> None:
    scanning(tree)
    first = answers(tree, tmp_path)
    changed, lacking = tree / "scripts/json_glob.py", tree / "lacking/new.json"

    def add() -> None:
        lacking.parent.mkdir()
        lacking.write_text("7")

    steps: list[Callable[[], object]] = [
        lambda: changed.write_text(FILES["scripts/scan.py"]),
        lambda: changed.write_text(SCANNING["json_glob"]),
        add,
        lambda: lacking.rename(lacking.with_name("other.json")),
        lambda: (lacking.with_name("other.json")).unlink(),
    ]
    seen = [first]
    for step in steps:
        step()
        subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
        seen.append(answers(tree, tmp_path))
        assert seen[-1] == answers(tree, None)
    assert seen[0] == seen[2] == seen[5]
    assert all(one != other for one, other in pairwise(seen))


@pytest.mark.feature("lab-stats-kept-module-facts")
@pytest.mark.parametrize("fault", ["", "content", "package", "nothing kept", "scans apart"])
def test_the_registered_check_fails_once_facts_are_used_for_another_file_or_never_kept(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import lab_kept_facts
    from scripts.swarm import fresh_proof

    name = module_walk.KeptFacts._name
    faults: dict[str, Callable[..., str]] = {
        "content": lambda kept, fingerprint, package: str(package),
        "package": lambda kept, fingerprint, package: name(kept, fingerprint, Path()),
    }
    if fault in faults:
        monkeypatch.setattr(module_walk.KeptFacts, "_name", faults[fault])
    if fault == "nothing kept":
        monkeypatch.setattr(module_walk.KeptFacts, "save", lambda kept: None)
    if fault == "scans apart":
        monkeypatch.setattr(module_walk, "alike", lambda scan, names, resources: scan)
    assert fresh_proof.CHECKS["lab-kept-facts"] is lab_kept_facts.changed_file_read_again
    assert fresh_proof._observe("lab-kept-facts") is not bool(fault)
