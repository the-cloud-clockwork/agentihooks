import ast
import subprocess
from pathlib import Path

import pytest

from scripts.ci_mutation.__main__ import branch_tests, main


@pytest.fixture(autouse=True)
def plugin_autoload_restored(monkeypatch):
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "")
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD")


def test_cli_uses_requested_revisions_budget_output_and_exit_code(tmp_path, monkeypatch, capsys):
    calls = []
    monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)

    def discover(root, base, head):
        calls.append((root, base, head))
        return {"hooks/sample.py": {2}}

    def gate(root, changes, output, budget, shard, stats, first):
        calls.append((root, changes, output, budget, shard, stats, first))
        return {"failed": True}

    def branch(root, base, head):
        calls.append(("branch", root, base, head))
        return ("tests/test_sample.py::test_new",)

    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", discover)
    monkeypatch.setattr("scripts.ci_mutation.__main__.branch_tests", branch)
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", gate)
    monkeypatch.setattr(
        "sys.argv",
        [
            "gate",
            "--base",
            "base",
            "--head",
            "head",
            "--budget",
            "13",
            "--output",
            "evidence",
            "--shard",
            "2",
            "--shards",
            "5",
        ],
    )
    assert main() == 1
    assert calls == [
        (tmp_path, "base", "head"),
        ("branch", tmp_path, "base", "head"),
        (
            tmp_path,
            {"hooks/sample.py": {2}},
            tmp_path / "evidence",
            13,
            (2, 5),
            None,
            ("tests/test_sample.py::test_new",),
        ),
    ]
    out = capsys.readouterr().out
    assert "Changed Python files: 1" in out
    assert "Tests new or changed on the branch, run first: 1" in out
    assert "Mutation shard: 3 of 5" in out
    assert __import__("os").environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] == "1"


def test_cli_defaults_and_success(tmp_path, monkeypatch):
    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate"])

    def discover(root, base, head):
        assert (root, base, head) == (tmp_path, "origin/dev", "HEAD")
        return {}

    def gate(root, changes, output, budget, shard, stats, first):
        assert (root, changes, output, budget, shard, stats, first) == (
            tmp_path,
            {},
            tmp_path / ".mutation-gate",
            1080,
            (0, 1),
            None,
            (),
        )
        return {"failed": False}

    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", discover)
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", gate)
    assert main() == 0


def graded(status: str) -> dict[str, object]:
    return {"files": [{"failures": [{"status": status}]}], "not_mutated": [], "failed": True}


@pytest.mark.feature("mutation-run-over-named-paths")
@pytest.mark.parametrize(
    ("report", "named", "code"),
    [
        (graded("survived"), True, 0),
        (graded("no tests"), True, 0),
        (graded("timeout"), True, 1),
        ({"files": [], "not_mutated": [{"path": "hooks/a.py", "reason": "over budget"}], "failed": True}, True, 1),
        (graded("survived"), False, 1),
    ],
)
def test_a_named_run_fails_only_when_it_is_incomplete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    report: dict[str, object],
    named: bool,
    code: int,
) -> None:
    targets: list[dict[str, set[int]]] = []

    def gate(root: Path, changes: dict[str, set[int]], *rest: object) -> dict[str, object]:
        targets.append(changes)
        return report

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate", *(["--paths", "hooks.a", "hooks.b"] if named else [])])
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda *_: {"hooks/changed.py": {7}})
    monkeypatch.setattr(
        "scripts.ci_mutation.__main__.named_files", lambda root, names: {name: {1} for name in names}, raising=False
    )
    monkeypatch.setattr("scripts.ci_mutation.__main__.branch_tests", lambda *_: ())
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", gate)
    assert main() == code
    assert targets == [{"hooks.a": {1}, "hooks.b": {1}} if named else {"hooks/changed.py": {7}}]
    assert ("Named Python files: 2" if named else "Changed Python files: 1") in capsys.readouterr().out.splitlines()


@pytest.mark.feature("mutation-run-over-named-paths")
def test_the_help_says_what_a_named_path_does(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["gate", "--help"])
    with pytest.raises(SystemExit):
        main()
    text = " ".join(capsys.readouterr().out.split())
    assert "[PATHS ...] mutate every line of these files, directories or modules --output" in text


@pytest.mark.feature("mutation-run-over-named-paths")
def test_an_unknown_name_ends_the_command_before_any_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate", "--paths", "hooks/missing.py"])
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", lambda *_: pytest.fail("mutated"))
    with pytest.raises(SystemExit) as refused:
        main()
    assert refused.value.code == 2
    assert "hooks/missing.py names no Python file the mutation gate covers" in capsys.readouterr().err


def test_cli_names_every_failing_clean_baseline_test_in_the_job_summary(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n")
    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr("sys.argv", ["gate"])
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda root, base, head: {})
    failing = ["tests/test_a.py::test_one - AssertionError: no", "tests/test_b.py::test_two"]
    monkeypatch.setattr(
        "scripts.ci_mutation.__main__.run_gate", lambda *args: {"failed": True, "failing_tests": failing}
    )
    assert main() == 1
    assert summary.read_text() == (
        "earlier\n"
        "### Mutation clean baseline failed\n\n"
        "- `tests/test_a.py::test_one - AssertionError: no`\n"
        "- `tests/test_b.py::test_two`\n"
    )


def test_cli_leaves_the_job_summary_alone_without_failing_tests(tmp_path, monkeypatch):
    summary = tmp_path / "summary.md"
    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr("sys.argv", ["gate"])
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda root, base, head: {})
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", lambda *args: {"failed": True})
    assert main() == 1
    assert not summary.exists()


def test_cli_passes_the_original_checkout_to_cached_collectors(tmp_path, monkeypatch):
    import os

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate"])
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda *args: {})
    for folder in ("", str(tmp_path / "cache")):
        monkeypatch.setenv("MUTATION_STATS_CACHE", folder)
        monkeypatch.setenv("MUTATION_STATS_ROOT", "previous")
        expected = str(tmp_path) if folder else "previous"

        def gate(*args):
            assert os.environ["MUTATION_STATS_ROOT"] == expected
            return {"failed": False}

        monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", gate)
        assert main() == 0


@pytest.mark.parametrize(
    ("extra", "part", "line"),
    [
        ([], None, "Mutation stats from shared"),
        (["--stats-part", "1", "--stats-parts", "3"], (1, 3), "Mutation stats part: 2 of 3"),
    ],
)
def test_cli_passes_shared_stats_keyed_to_the_resolved_head(tmp_path, monkeypatch, capsys, extra, part, line):
    from scripts.ci_mutation.stats import SharedStats

    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate", "--head", "topic", "--stats", "shared", *extra])
    runs = []

    def run(command, **kwargs):
        runs.append((command, kwargs))
        return __import__("subprocess").CompletedProcess(command, 0, "abc123\n", "")

    def gate(root, changes, output, budget, shard, stats, first):
        assert stats == SharedStats(tmp_path / "shared", "abc123", part)
        return {"failed": False}

    monkeypatch.setattr("scripts.ci_mutation.__main__.subprocess.run", run)
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda root, base, head: {})
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", gate)
    assert main() == 0
    assert runs == [
        (["git", "rev-parse", "topic"], {"cwd": tmp_path, "capture_output": True, "text": True, "check": True})
    ]
    assert line in capsys.readouterr().out


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--stats-part", "0"], "--stats-part 0 needs --stats and is outside 0 to 0"),
        (
            ["--stats", "s", "--stats-part", "2", "--stats-parts", "2"],
            "--stats-part 2 needs --stats and is outside 0 to 1",
        ),
        (["--stats", "s", "--stats-part", "-1"], "--stats-part -1 needs --stats and is outside 0 to 0"),
    ],
)
def test_cli_refuses_a_stats_part_outside_its_matrix_or_without_a_folder(tmp_path, monkeypatch, capsys, args, message):
    monkeypatch.setattr("sys.argv", ["gate", *args])
    monkeypatch.setattr("scripts.ci_mutation.__main__.run_gate", lambda *args: pytest.fail("ran without a valid part"))
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert capsys.readouterr().err.rstrip().endswith(f"error: {message}")


def test_cli_accepts_the_first_stats_part_of_a_single_part_matrix(tmp_path, monkeypatch):
    from scripts.ci_mutation.stats import SharedStats

    (tmp_path / "hooks").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate", "--stats", "s", "--stats-part", "0"])
    monkeypatch.setattr(
        "scripts.ci_mutation.__main__.subprocess.run",
        lambda command, **kwargs: __import__("subprocess").CompletedProcess(command, 0, "abc\n", ""),
    )
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda root, base, head: {})
    calls = []
    monkeypatch.setattr(
        "scripts.ci_mutation.__main__.run_gate",
        lambda root, changes, output, budget, shard, stats, first: calls.append(stats) or {"failed": False},
    )
    assert main() == 0
    assert calls == [SharedStats(tmp_path / "s", "abc", (0, 1))]


@pytest.mark.feature("mutation-stats-inline-one-pass")
@pytest.mark.parametrize(
    ("plan", "extra", "folder", "cached"),
    [
        ('{"shards": 1, "stats_parts": 1}', ["--stats-part", "0"], "cache", False),
        ('{"shards": 2, "stats_parts": 1}', ["--stats-part", "0"], "cache", True),
        ('{"shards": 1, "stats_parts": 2}', ["--stats-part", "0", "--stats-parts", "2"], "cache", True),
        ('{"shards": 1, "stats_parts": 1}', [], "cache", True),
        (None, ["--stats-part", "0"], "cache", True),
        ('{"shards": 1, "stats_parts": 1}', ["--stats-part", "0"], None, False),
    ],
)
def test_only_the_stats_part_feeding_the_only_shard_collects_without_the_stats_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan: str | None,
    extra: list[str],
    folder: str | None,
    cached: bool,
) -> None:
    import os

    monkeypatch.chdir(tmp_path)
    if plan is not None:
        (tmp_path / ".mutation-plan.json").write_text(plan)
    if folder is None:
        monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    else:
        monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / folder))
    monkeypatch.setenv("MUTATION_STATS_ROOT", "previous")
    monkeypatch.setattr("sys.argv", ["gate", "--stats", "s", *extra])
    monkeypatch.setattr(
        "scripts.ci_mutation.__main__.subprocess.run",
        lambda command, **kwargs: subprocess.CompletedProcess(command, 0, "abc\n", ""),
    )
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda root, base, head: {})
    seen: list[tuple[str | None, str]] = []
    monkeypatch.setattr(
        "scripts.ci_mutation.__main__.run_gate",
        lambda *args: (
            seen.append((os.environ.get("MUTATION_STATS_CACHE"), os.environ["MUTATION_STATS_ROOT"]))
            or {"failed": False}
        ),
    )
    assert main() == 0
    assert seen == [(str(tmp_path / "cache"), str(tmp_path)) if cached else (None, "previous")]


@pytest.mark.parametrize(("shard", "shards"), [("3", "3"), ("-1", "2"), ("0", "0")])
def test_cli_refuses_a_shard_outside_its_matrix(tmp_path, monkeypatch, capsys, shard, shards):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate", "--shard", shard, "--shards", shards])
    monkeypatch.setattr("scripts.ci_mutation.__main__.discover_changes", lambda *args: pytest.fail("graded"))
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert capsys.readouterr().err.endswith(f"error: --shard {shard} is outside 0 to {int(shards) - 1}\n")


def test_browser_preflight_skips_test_only_changes(tmp_path, monkeypatch, capsys):
    from scripts.ci_mutation import browser

    monkeypatch.chdir(tmp_path)

    def discover(root, base, head):
        assert (root, base, head) == (tmp_path, "base", "HEAD")
        return {}

    monkeypatch.setattr(browser, "discover_changes", discover)
    monkeypatch.setattr("sys.argv", ["browser", "--base", "base"])
    output = tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert browser.main() == 0
    assert output.read_text() == "browser=false\n"
    assert "Selected mutation tests: 0" in capsys.readouterr().out


@pytest.mark.parametrize(("given", "bases"), [("earlier,merged", ["earlier", "merged"]), ("", [""])])
@pytest.mark.parametrize("entry", ["gate", "browser"])
def test_resolved_bases_from_the_plan_are_graded_as_given(tmp_path, monkeypatch, entry, given, bases):
    from scripts.ci_mutation import __main__ as gate
    from scripts.ci_mutation import browser

    module = gate if entry == "gate" else browser
    (tmp_path / "hooks").mkdir()
    (tmp_path / "scripts").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    calls = []

    def discover(root, base, head):
        calls.append((root, base, head))
        return {}

    monkeypatch.setattr(module, "discover_changes", discover)
    monkeypatch.setattr(gate, "run_gate", lambda *args: {"failed": False})
    monkeypatch.setattr("sys.argv", [entry, "--bases", given])
    assert module.main() == 0
    assert calls == [(tmp_path, bases, "HEAD")]


def test_browser_preflight_uses_mutation_test_selection(tmp_path, monkeypatch, capsys):
    from scripts.ci_mutation import browser

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_page.py").write_text('import pytest\npytest.importorskip("playwright.sync_api")\n')
    monkeypatch.chdir(tmp_path)
    calls = []

    def select(root, source):
        calls.append((root, source))
        return ["tests/test_page.py"]

    monkeypatch.setattr(browser, "discover_changes", lambda *args: {"scripts/page.py": {1}})
    monkeypatch.setattr(browser, "select_tests", select)
    monkeypatch.setattr("sys.argv", ["browser", "--base", "base"])
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert browser.main() == 0
    assert calls == [(tmp_path, Path("scripts/page.py"))]
    assert "Browser required: true" in capsys.readouterr().out


def test_browser_detection_follows_local_imports_and_parent_fixtures(tmp_path):
    from scripts.ci_mutation.browser import needs_browser

    folder = tmp_path / "tests/page"
    folder.mkdir(parents=True)
    test = folder / "test_page.py"
    test.write_text("from .helper import render\n")
    helper = folder / "helper.py"
    helper.write_text("from tests.page import shared\n")
    (folder / "shared.py").write_text("from playwright.sync_api import sync_playwright\n")
    assert needs_browser(tmp_path, ["tests/page/test_page.py"]) is True
    helper.write_text("")
    (tmp_path / "tests/conftest.py").write_text("import playwright.async_api\n")
    assert needs_browser(tmp_path, ["tests/page/test_page.py"]) is True


def test_browser_detection_skips_plain_tests_and_handles_import_cycles(tmp_path):
    from scripts.ci_mutation.browser import needs_browser

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_plain.py").write_text("from tests import helper\n")
    (tmp_path / "tests/helper.py").write_text("import tests.test_plain\n")
    assert needs_browser(tmp_path, ["tests/test_plain.py"]) is False


def test_browser_detection_does_not_follow_unrelated_application_imports(tmp_path):
    from scripts.ci_mutation.browser import needs_browser

    (tmp_path / "tests").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "tests/test_plain.py").write_text("from scripts import app\n")
    (tmp_path / "tests/conftest.py").write_text("from scripts import app\n")
    (tmp_path / "scripts/app.py").write_text("def render():\n    import playwright.sync_api\n")
    assert needs_browser(tmp_path, ["tests/test_plain.py"]) is False


def test_browser_preflight_defaults_and_appends_output(tmp_path, monkeypatch, capsys):
    from scripts.ci_mutation import browser

    def discover(root, base, head):
        assert (root, base, head) == (tmp_path, "origin/dev", "HEAD")
        return {}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(browser, "discover_changes", discover)
    monkeypatch.setattr("sys.argv", ["browser"])
    output = tmp_path / "outputs"
    output.write_text("earlier=output\n")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    assert browser.main() == 0
    assert output.read_text() == "earlier=output\nbrowser=false\n"
    assert capsys.readouterr().out == "Selected mutation tests: 0\nBrowser required: false\n"


def test_browser_local_imports_resolve_parent_package_and_uppercase_module(tmp_path):
    from scripts.ci_mutation.browser import imported_paths

    folder = tmp_path / "tests/sub"
    folder.mkdir(parents=True)
    (tmp_path / "tests/helper.py").touch()
    (folder / "__init__.py").touch()
    (tmp_path / "tests/X.py").touch()
    test = folder / "test_page.py"
    nodes = list(ast.walk(ast.parse("from .. import helper\nfrom tests import sub\nfrom tests.X import render\n")))
    assert imported_paths(tmp_path, test, nodes) == [
        tmp_path / "tests/helper.py",
        folder / "__init__.py",
        tmp_path / "tests/X.py",
    ]


def test_browser_detection_checks_package_initializers_and_dynamic_calls(tmp_path):
    from scripts.ci_mutation.browser import needs_browser

    folder = tmp_path / "tests/package"
    folder.mkdir(parents=True)
    test = folder / "test_page.py"
    test.write_text("")
    initializer = folder / "__init__.py"
    initializer.write_text("import playwright.sync_api\n")
    assert needs_browser(tmp_path, ["tests/package/test_page.py"]) is True
    initializer.write_text("")
    test.write_text('print("ordinary string")\n')
    assert needs_browser(tmp_path, ["tests/package/test_page.py"]) is False
    test.write_text('import importlib\nimportlib.import_module("playwright")\n')
    assert needs_browser(tmp_path, ["tests/package/test_page.py"]) is True


def test_browser_cycles_do_not_hide_later_tests_or_revisit_modules(tmp_path, monkeypatch):
    from scripts.ci_mutation import browser

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_page.py").write_text("import playwright.sync_api\n")
    (tmp_path / "tests/test_cycle.py").write_text("import tests.helper\n")
    (tmp_path / "tests/helper.py").write_text("import tests.test_cycle\n")
    original = browser.imported_paths
    seen = set()

    def imports(root, path, nodes):
        assert path not in seen
        seen.add(path)
        return original(root, path, nodes)

    monkeypatch.setattr(browser, "imported_paths", imports)
    assert browser.needs_browser(tmp_path, ["tests/test_page.py", "tests/test_cycle.py"]) is True


def _commit(root: Path, files: dict[str, str | None], message: str) -> str:
    for name, text in files.items():
        path = root / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", message], cwd=root, check=True, capture_output=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


def _repository(tmp_path: Path) -> tuple[Path, str]:
    subprocess.run(["git", "init", "-q", "-b", "dev", str(tmp_path)], check=True)
    base = _commit(
        tmp_path,
        {
            "tests/test_a.py": "def test_kept():\n    pass\n\n\ndef test_changed():\n    assert 1\n",
            "tests/test_gone.py": "def test_gone():\n    pass\n",
            "tests/helper.py": "def test_like():\n    pass\n",
        },
        "base",
    )
    return tmp_path, base


def test_branch_tests_name_every_test_the_branch_adds_or_changes(tmp_path):
    root, base = _repository(tmp_path)
    head = _commit(
        root,
        {
            "tests/test_a.py": (
                "import os\n\n\ndef test_kept():\n    pass\n\n\ndef test_changed():\n    assert 2\n\n\n"
                "def helper():\n    pass\n\n\ndef test_new():\n    pass\n"
            ),
            "tests/test_b.py": (
                "class TestB:\n    def test_x(self):\n        pass\n\n"
                "    class TestInner:\n        async def test_z(self):\n            pass\n\n\n"
                "class Helper:\n    def test_y(self):\n        pass\n"
            ),
            "tests/test_gone.py": None,
            "tests/helper.py": "def test_like():\n    assert 1\n",
        },
        "branch",
    )
    assert branch_tests(root, base, head) == (
        "tests/test_a.py::test_changed",
        "tests/test_a.py::test_new",
        "tests/test_b.py::TestB::TestInner::test_z",
        "tests/test_b.py::TestB::test_x",
    )


def test_branch_tests_are_empty_when_the_branch_leaves_every_test_alone(tmp_path):
    root, base = _repository(tmp_path)
    head = _commit(root, {"hooks/sample.py": "def f():\n    return 1\n"}, "branch")
    assert branch_tests(root, base, head) == ()


def test_branch_tests_measure_from_where_the_branch_left_its_base(tmp_path):
    root, base = _repository(tmp_path)
    subprocess.run(["git", "checkout", "-q", "-b", "topic"], cwd=root, check=True)
    head = _commit(root, {"tests/test_c.py": "def test_c():\n    pass\n"}, "topic")
    subprocess.run(["git", "checkout", "-q", "dev"], cwd=root, check=True)
    moved = _commit(root, {"tests/test_d.py": "def test_d():\n    pass\n"}, "dev moved")
    assert branch_tests(root, moved, head) == ("tests/test_c.py::test_c",)
    assert branch_tests(root, base, head) == ("tests/test_c.py::test_c",)


@pytest.mark.parametrize(("args", "base"), [(["--bases", "first,second"], "first"), ([], "origin/dev")])
def test_cli_reads_branch_tests_from_the_first_base_only_when_code_changed(tmp_path, monkeypatch, args, base):
    from scripts.ci_mutation import __main__ as gate

    (tmp_path / "hooks").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["gate", *args])
    calls, firsts = [], []
    monkeypatch.setattr(gate, "branch_tests", lambda root, given, head: calls.append(given) or ("t::test_n",))
    monkeypatch.setattr(gate, "run_gate", lambda *args: firsts.append(args[-1]) or {"failed": False})
    monkeypatch.setattr(gate, "discover_changes", lambda root, given, head: {"hooks/a.py": {1}})
    assert gate.main() == 0
    monkeypatch.setattr(gate, "discover_changes", lambda root, given, head: {})
    assert gate.main() == 0
    assert calls == [base]
    assert firsts == [("t::test_n",), ()]
