import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import module_walk, run_mutation
from scripts.ci_lab.module_walk import SUFFIX, KeptInputs
from scripts.ci_mutation import stats_cache
from scripts.ci_mutation.stats_cache import Batches, collect_cached_stats

LOADS = "import importlib\nimport sys\n\nimportlib.import_module(sys.argv[0])\n"
TESTS = ["tests/test_first.py", "tests/test_second.py", "tests/test_twin.py", "tests/test_static.py"]
PARTS = 12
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
    """Return the bytes of every file of a stats cache but its walks."""
    return {path.name: path.read_bytes() for path in folder.iterdir() if SUFFIX not in path.name}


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
@pytest.mark.parametrize("change", [_edit, _edit_data, _add, _python, _code])
def test_a_walk_kept_for_another_content_list_code_or_python_is_never_used(
    change: Callable[[Path, pytest.MonkeyPatch], None],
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
    assert walked(parsed)
    assert stored(tree, tmp_path / "cache") == without(tree, tmp_path / "plain")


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
    assert walked(parsed)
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
