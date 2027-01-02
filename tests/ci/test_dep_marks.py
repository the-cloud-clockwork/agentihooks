"""The dependency recorder marks a test only for what it does that the record cannot follow."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import dep_manifest
from tests.dep_inputs import DepInputs

ROOT = Path(__file__).resolve().parents[2]


def marks(root: Path, modules: dict[str, str], **environment: str) -> dict[str, list[tuple[str, str]]]:
    """Run the modules in a nested session under the recorder and return each test's marks as kind and origin."""
    for name, text in modules.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    out = root / "inputs"
    tests = [name for name in modules if Path(name).name.startswith("test_")]
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", *tests],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": "", **environment},
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    lines = [json.loads(line) for report in out.glob("*.jsonl") for line in report.read_text().splitlines()]
    assert all(line["escapes"] is bool(line.get("reasons")) for line in lines)
    return {
        line["test"].split("::")[1]: [(kind, origin) for kind, origin, _ in line.get("reasons", ())] for line in lines
    }


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_module_that_only_imports_importlib_marks_nothing(tmp_path: Path) -> None:
    assert marks(
        tmp_path,
        {
            "helper.py": "import importlib\nimport importlib.util\nfrom importlib import metadata\nVALUE = 1\n",
            "test_sample.py": "import helper\ndef test_reads():\n    assert helper.VALUE == 1\n",
        },
    ) == {"test_reads": []}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_module_loaded_by_a_name_written_in_the_code_is_followed_without_a_mark(tmp_path: Path) -> None:
    modules = {
        "data.txt": "x",
        "target.py": "from pathlib import Path\nTEXT = Path('data.txt').read_text()\n",
        "test_sample.py": (
            "import importlib\n"
            "def test_first():\n    assert importlib.import_module('target').TEXT == 'x'\n"
            "def test_again():\n    assert importlib.import_module('target').TEXT == 'x'\n"
        ),
    }
    assert marks(tmp_path, modules) == {"test_first": [], "test_again": []}
    [report] = (tmp_path / "inputs").glob("*.jsonl")
    assert [json.loads(line)["files"] for line in report.read_text().splitlines()] == [["data.txt"], ["data.txt"]]


@pytest.mark.feature("dep-marks-what-a-test-does")
@pytest.mark.parametrize(
    "load",
    [
        "importlib.import_module('tar' + part)",
        "importlib.util.spec_from_file_location('tar' + part, 'target.py')",
        "importlib.reload(importlib.import_module('target'))",
        "runpy.run_path('tar' + part + '.py')",
        "runpy.run_module('tar' + part)",
        "pkgutil.resolve_name('tar' + part + ':VALUE')",
    ],
)
def test_each_test_that_loads_a_module_by_a_computed_name_keeps_its_mark(tmp_path: Path, load: str) -> None:
    modules = {
        "target.py": "VALUE = 1\n",
        "test_sample.py": (
            "import importlib, importlib.util, pkgutil, runpy\n"
            f"def loaded(part):\n    return {load}\n"
            "def test_first():\n    assert loaded('get')\n"
            "def test_cached():\n    assert loaded('get')\n"
            "def test_other():\n    pass\n"
        ),
    }
    mark = ("importlib", "test_sample.py")
    assert marks(tmp_path, modules) == {"test_first": [mark], "test_cached": [mark], "test_other": []}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_name_written_beside_a_computed_load_does_not_hide_its_mark(tmp_path: Path) -> None:
    modules = {
        "target.py": "VALUE = 1\n",
        "test_sample.py": (
            "import importlib\nfrom unittest import mock\n"
            "def loaded(name):\n"
            "    label = 'target.VALUE'\n"
            "    return label and importlib.import_module(name)\n"
            "def test_beside():\n    assert loaded('target')\n"
            "def test_patched():\n    with mock.patch('target.VALUE', 2):\n        pass\n"
        ),
    }
    assert marks(tmp_path, modules) == {"test_beside": [("importlib", "test_sample.py")], "test_patched": []}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_computed_load_at_import_marks_the_importers_of_that_module_alone(tmp_path: Path) -> None:
    modules = {
        "target.py": "VALUE = 1\n",
        "loader.py": "import importlib\nVALUE = importlib.import_module('tar' + 'get'.lower()).VALUE\n",
        "plain.py": "VALUE = 1\n",
        "test_first.py": "import loader, plain\ndef test_first():\n    assert loader.VALUE == plain.VALUE\n",
        "test_later.py": "import loader\ndef test_later():\n    assert loader.VALUE\n",
        "test_plain.py": "import plain\ndef test_plain():\n    assert plain.VALUE\n",
    }
    mark = ("importlib", "loader.py")
    assert marks(tmp_path, modules) == {"test_first": [mark], "test_later": [mark], "test_plain": []}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_test_that_starts_a_process_keeps_its_mark(tmp_path: Path) -> None:
    script = (
        "import subprocess\ndef test_starts():\n    subprocess.run(['true'], check=True)\ndef test_plain():\n    pass\n"
    )
    assert marks(tmp_path, {"test_sample.py": script}) == {
        "test_starts": [("subprocess.Popen:true", "test_sample.py")],
        "test_plain": [],
    }


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_test_that_reads_outside_the_repository_keeps_its_mark(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    (tmp_path / "outside.txt").write_text("x")
    (tmp_path / "scratch").mkdir()
    script = (
        "import os\nfrom pathlib import Path\n"
        "def test_outside():\n    assert Path('../outside.txt').read_text()\n"
        "def test_scratch(tmp_path):\n"
        "    (tmp_path / 'own.txt').write_text('x')\n    assert (tmp_path / 'own.txt').read_text()\n"
        "def test_system():\n    assert Path('/proc/self/stat').read_text() and Path(os.__file__).read_text()\n"
    )
    assert marks(root, {"test_sample.py": script}, TMPDIR=str(tmp_path / "scratch")) == {
        "test_outside": [("read.outside", "test_sample.py")],
        "test_scratch": [],
        "test_system": [],
    }


@pytest.mark.feature("dep-follows-the-file-type-table")
def test_the_file_type_table_an_import_reads_is_recorded_by_its_digest_without_a_mark(tmp_path: Path) -> None:
    root, table = tmp_path / "repository", tmp_path / "mime.types"
    root.mkdir()
    table.write_text("text/x-first first\n")
    (tmp_path / "outside.txt").write_text("x")
    (tmp_path / "scratch").mkdir()
    modules = {
        "types_user.py": f"import mimetypes\nmimetypes.knownfiles = [{str(table)!r}]\nmimetypes.init()\n",
        "test_sample.py": (
            "import types_user\nfrom pathlib import Path\n"
            "def test_table():\n    assert types_user.mimetypes.guess_type('a.first')[0]\n"
            "def test_other():\n    assert Path('../outside.txt').read_text()\n"
        ),
        "test_plain.py": "def test_plain():\n    pass\n",
    }
    found = marks(root, modules, TMPDIR=str(tmp_path / "scratch"))
    assert found == {"test_table": [], "test_other": [("read.outside", "test_sample.py")], "test_plain": []}
    manifest = dep_manifest.build(root / ".coverage", list((root / "inputs").glob("*.jsonl")), root, "c", "e")
    readers = {"test_sample.py::test_table", "test_sample.py::test_other"}
    assert dep_manifest.outdated(manifest) == set()
    table.write_text("text/x-second second\n")
    assert dep_manifest.outdated(manifest) == readers
    table.unlink()
    assert dep_manifest.outdated(manifest) == readers


@pytest.mark.feature("dep-marks-what-a-test-does")
@pytest.mark.parametrize("listed", ["os.listdir('pages')", "list(Path('pages').iterdir())", "glob.glob('pages/*')"])
def test_a_listed_repository_folder_is_recorded_by_name_without_a_mark(tmp_path: Path, listed: str) -> None:
    root = tmp_path / "repository"
    modules = {
        "pages/one.md": "x",
        "lister.py": "from pathlib import Path\nNAMES = list(Path('.').glob('*.md'))\n",
        "test_sample.py": (
            "import glob, os\nfrom pathlib import Path\n"
            f"def test_lists():\n    assert {listed}\n"
            "def test_own(tmp_path):\n    assert os.listdir(tmp_path) == []\n"
            "def test_imports():\n    import json.tool\n"
            "def test_descriptor():\n    held = os.open('pages', os.O_RDONLY)\n    assert os.listdir(held)\n"
        ),
        "test_module.py": "import lister\ndef test_module():\n    assert lister.NAMES == []\n",
    }
    assert marks(root, modules, TMPDIR=str(tmp_path)) == {
        "test_lists": [],
        "test_own": [],
        "test_imports": [],
        "test_descriptor": [],
        "test_module": [],
    }
    [report] = (root / "inputs").glob("*.jsonl")
    files = {line["test"].split("::")[1]: line["files"] for line in map(json.loads, report.read_text().splitlines())}
    assert (files["test_lists"], files["test_module"], files["test_own"]) == (["pages/"], ["./"], [])
    assert files["test_descriptor"] == ["pages/"]


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_failed_look_at_a_file_the_harness_writes_marks_nothing(tmp_path: Path) -> None:
    looks = [
        "Path('reused.json').is_file()",
        "Path('durations.json').exists()",
        "os.path.exists('__editable__.sample-1.finder.__path_hook__')",
        "os.path.exists('.hypothesis')",
        "os.path.exists('<string>')",
        "pkgutil.extend_path(['pages'], 'sample')",
    ]
    script = "import os, pkgutil\nfrom pathlib import Path\n" + "".join(
        f"def test_look{number}():\n    {look}\n" for number, look in enumerate(looks)
    )
    found = marks(tmp_path, {"test_sample.py": script + "def test_missing():\n    Path('absent.json').exists()\n"})
    assert found.pop("test_missing") == []
    assert found == {f"test_look{number}": [] for number in range(len(looks))}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_pattern_that_only_names_the_import_function_marks_nothing(tmp_path: Path) -> None:
    modules = {
        "pattern.py": "import re\nLAUNCH = re.compile(r'\\b(?:eval|__import__)\\b')\n",
        "caller.py": "NAME = __import__('json').__name__\n",
        "test_pattern.py": "import pattern\ndef test_pattern():\n    assert pattern.LAUNCH\n",
        "test_caller.py": "import caller\ndef test_caller():\n    assert caller.NAME\n",
    }
    assert marks(tmp_path, modules) == {"test_pattern": [], "test_caller": [("__import__", "caller.py")]}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_the_browser_question_of_the_coverage_plugin_is_no_look_of_the_test_that_runs(tmp_path: Path) -> None:
    script = (
        "from pathlib import Path\nfrom tests.dep_child import HOOK\n"
        "def test_first():\n    assert HOOK\n"
        "def test_look():\n    assert not Path('tests/absent.json').exists()\n"
    )
    options = f"--cov=. --cov-report= --cov-config={ROOT}/.github/coverage/coverage.ini -p tests.browser_coverage"
    assert marks(tmp_path, {"tests/test_sample.py": script}, PYTEST_ADDOPTS=options) == {
        "test_first": [],
        "test_look": [],
    }


@pytest.mark.feature("dep-marks-what-a-test-does")
@pytest.mark.parametrize("followed", [False, True])
def test_a_name_opened_below_a_folder_descriptor_is_judged_by_its_real_place(
    tmp_path: Path, request: pytest.FixtureRequest, followed: bool
) -> None:
    if followed:
        outer = DepInputs(tmp_path / "outer", tmp_path / "elsewhere")
        outer.follow_children()
        request.addfinalizer(lambda: outer.pytest_unconfigure(request.config))
    root = tmp_path / "repository"
    script = (
        "import os, shutil\nimport pytest\n"
        "def test_removes(tmp_path):\n"
        "    (tmp_path / 'store' / 'streams' / 'msgs').mkdir(parents=True)\n"
        "    shutil.rmtree(tmp_path / 'store')\n"
        "@pytest.fixture\n"
        "def store(tmp_path):\n"
        "    (tmp_path / 'store' / 'streams').mkdir(parents=True)\n"
        "    yield\n    shutil.rmtree(tmp_path / 'store')\n"
        "def test_removed_after(store):\n    assert os.open in os.supports_dir_fd\n"
        "def test_reads():\n"
        "    pages = os.open('pages', os.O_RDONLY)\n"
        "    os.close(os.open('one.md', os.O_RDONLY, dir_fd=pages))\n"
        "def test_missing():\n"
        "    pages = os.open('pages', os.O_RDONLY)\n"
        "    with pytest.raises(FileNotFoundError):\n        os.open('two.md', os.O_RDONLY, dir_fd=pages)\n"
    )
    assert marks(root, {"pages/one.md": "x", "test_sample.py": script}, TMPDIR=str(tmp_path)) == {
        "test_removes": [],
        "test_removed_after": [],
        "test_reads": [],
        "test_missing": [],
    }
    [report] = (root / "inputs").glob("*.jsonl")
    files = {line["test"].split("::")[1]: line["files"] for line in map(json.loads, report.read_text().splitlines())}
    assert (files["test_removes"], files["test_reads"], files["test_missing"]) == ([], ["pages/one.md"], ["pages/"])


WRAPPER = (
    "import builtins\nimport pytest\n"
    "@pytest.fixture\n"
    "def counted(monkeypatch):\n"
    "    real = builtins.__import__\n"
    "    def counting(*args, **kwargs):\n"
    "        return real(*args, **kwargs)\n"
    "    monkeypatch.setattr(builtins, '__import__', counting)\n"
)


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_a_wrapper_that_hands_each_import_on_unchanged_marks_nothing(tmp_path: Path) -> None:
    script = "def test_plain():\n    pass\ndef test_counted(counted):\n    import json.tool\n"
    modules = {"tests/conftest.py": WRAPPER, "tests/test_sample.py": script}
    assert marks(tmp_path, modules) == {"test_plain": [], "test_counted": []}


@pytest.mark.feature("dep-marks-what-a-test-does")
@pytest.mark.parametrize(
    ("written", "instead"),
    [
        ("return real(*args, **kwargs)", "return real('json')"),
        ("return real(*args, **kwargs)", "return real('js' + 'on', *args[1:], **kwargs)"),
        ("return real(*args, **kwargs)", "args = ('json', *args[1:]); return real(*args, **kwargs)"),
        ("return real(*args, **kwargs)", "kwargs['level'] = 0; return real(*args, **kwargs)"),
        ("    def counting", "    real('json')\n    def counting"),
        ("    def counting", "    kept = [real]\n    def counting"),
        ("    def counting", "    other = builtins\n    def counting"),
        ("    monkeypatch", "    counting('js' + 'on')\n    monkeypatch"),
        ("'__import__', counting", "'__import__', lambda *args, **kwargs: None"),
    ],
)
def test_a_wrapper_that_can_ask_for_a_module_itself_keeps_the_mark(tmp_path: Path, written: str, instead: str) -> None:
    assert WRAPPER.count(written) == 1
    modules = {
        "tests/conftest.py": WRAPPER.replace(written, instead),
        "tests/test_sample.py": "def test_plain():\n    pass\n",
    }
    assert marks(tmp_path, modules) == {"test_plain": [("__import__", "tests/conftest.py")]}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_the_bus_factory_loads_its_backends_by_written_imports(tmp_path: Path) -> None:
    backend = "def open_bus(config):\n    return __name__\n"
    modules = {
        "events/__init__.py": "",
        "events/bus.py": "class Bus:\n    pass\n",
        "events/config.py": "class BusConfig:\n    def __init__(self, backend):\n        self.backend = backend\n",
        "events/memory.py": backend,
        "events/nats.py": backend,
        "events/factory.py": (ROOT / "scripts/events/factory.py").read_text().replace("scripts.events", "events"),
        "test_sample.py": (
            "from events import config, factory\n"
            "def test_memory():\n    assert factory.open_bus(config.BusConfig('memory')) == 'events.memory'\n"
            "def test_nats():\n    assert factory.open_bus(config.BusConfig('nats')) == 'events.nats'\n"
        ),
    }
    assert marks(tmp_path, modules) == {"test_memory": [], "test_nats": []}


@pytest.mark.feature("dep-marks-what-a-test-does")
def test_the_tick_ports_load_their_contracts_by_written_imports(tmp_path: Path) -> None:
    source = (ROOT / "scripts/tick/ports/__init__.py").read_text()
    modules = {
        "ports/__init__.py": source.replace("scripts.tick.ports", "ports"),
        "ports/contracts.py": "class Unsupported(Exception):\n    pass\n",
        "ports/tools.py": "class Tools:\n    pass\n",
        "user.py": "from ports import Tools, Unsupported\nNAMES = [Tools.__name__, Unsupported.__name__]\n",
        "test_sample.py": "import user\ndef test_names():\n    assert user.NAMES == ['Tools', 'Unsupported']\n",
    }
    assert marks(tmp_path, modules) == {"test_names": []}
