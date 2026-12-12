from pathlib import Path

import pytest

from scripts.ci_test_helpers import helper_file, helpers, is_test_file, main

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def _write(root: Path, name: str, text: str = "") -> None:
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_modules_run_by_workflows_actions_and_scripts_map_to_their_files(tmp_path: Path) -> None:
    _write(tmp_path, ".github/workflows/a.yml", "run: python -m tests.alpha --root .\n")
    _write(tmp_path, ".github/actions/x/action.yaml", "run: python3 -I -m tests.pkg.beta\n")
    _write(tmp_path, ".github/scripts/c.sh", "python -m tests.gamma\n")
    _write(tmp_path, ".github/workflows/d.yml", 'run: "$HOME/venv/bin/python" -m tests.delta --base HEAD\n')
    _write(tmp_path, ".github/workflows/notes.md", "python -m tests.ignored\n")
    for name in ("alpha.py", "pkg/beta.py", "gamma/__main__.py", "delta.py", "ignored.py"):
        _write(tmp_path, f"tests/{name}")
    assert helpers(tmp_path) == ["tests/alpha.py", "tests/delta.py", "tests/gamma/__main__.py", "tests/pkg/beta.py"]


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_test_files_conftest_and_missing_modules_are_left_out(tmp_path: Path) -> None:
    _write(
        tmp_path,
        ".github/workflows/a.yml",
        "python -m tests.test_alpha\npython -m tests.pkg.conftest\npython -m tests.gone\npython -m tests.kept\n",
    )
    for name in ("test_alpha.py", "pkg/conftest.py", "kept.py"):
        _write(tmp_path, f"tests/{name}")
    assert helpers(tmp_path) == ["tests/kept.py"]


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_a_tree_without_a_github_folder_has_no_helpers(tmp_path: Path) -> None:
    assert helpers(tmp_path) == []


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_a_module_file_wins_over_a_package_main(tmp_path: Path) -> None:
    _write(tmp_path, "tests/both.py")
    _write(tmp_path, "tests/both/__main__.py")
    assert helper_file(tmp_path, "tests.both") == "tests/both.py"
    assert helper_file(tmp_path, "tests.none") is None


@pytest.mark.parametrize(
    ("path", "test"),
    [("tests/test_a.py", True), ("tests/x/conftest.py", True), ("tests/queue_shards.py", False)],
)
@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_test_files_are_named_test_or_conftest(path: str, test: bool) -> None:
    assert is_test_file(path) is test


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_the_command_prints_one_helper_per_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, ".github/workflows/a.yml", "python -m tests.alpha\npython -m tests.beta\n")
    _write(tmp_path, "tests/alpha.py")
    _write(tmp_path, "tests/beta.py")
    assert main([str(tmp_path)]) == 0
    assert capsys.readouterr().out == "tests/alpha.py\ntests/beta.py\n"


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_the_command_reads_the_root_from_its_first_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, ".github/workflows/a.yml", "python -m tests.alpha\n")
    _write(tmp_path, "tests/alpha.py")
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr("sys.argv", ["ci_test_helpers", str(tmp_path)])
    assert main() == 0
    assert capsys.readouterr().out == "tests/alpha.py\n"


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_a_runner_with_undecodable_bytes_still_lists_its_helpers(tmp_path: Path) -> None:
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "a.yml").write_bytes(b"name: \xff\xfe\nrun: python -m tests.alpha\n")
    _write(tmp_path, "tests/alpha.py")
    assert helpers(tmp_path) == ["tests/alpha.py"]


@pytest.mark.feature("mutation-and-semgrep-cover-ci-test-helpers")
def test_this_tree_lists_the_queue_shards_helper_and_no_test_file() -> None:
    found = helpers(ROOT)
    assert "tests/queue_shards.py" in found
    assert not [path for path in found if is_test_file(path)]
