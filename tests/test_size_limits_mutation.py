from pathlib import Path

import pytest

from scripts import size_limits
from tests import test_size_limits as checked_tree


@pytest.mark.feature("merge-queue-grades-size-limits-on-the-combined-tree")
@pytest.mark.parametrize("root_env", ["MUTATION_STATS_ROOT", "GITHUB_WORKSPACE"])
def test_an_instrumented_tree_grades_original_tracked_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, root_env: str
) -> None:
    tree = checked_tree._tree(tmp_path / "source", {"sample.py": "value = 1\n", str(size_limits.ALLOWLIST): "{}\n"})
    mutants = checked_tree._tree(
        tmp_path / "partial" / "mutants",
        {"sample.py": "value = 1\n" * 3001, str(size_limits.ALLOWLIST): "{}\n"},
    )
    monkeypatch.delenv("MUTATION_STATS_ROOT", raising=False)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(mutants))
    monkeypatch.setenv(root_env, str(tree))
    monkeypatch.setattr(checked_tree, "_ROOT", mutants)

    checked_tree.test_the_checked_out_tree_holds_the_size_limits()


@pytest.mark.feature("merge-queue-grades-size-limits-on-the-combined-tree")
@pytest.mark.parametrize("root_env", ["MUTATION_STATS_ROOT", "GITHUB_WORKSPACE"])
@pytest.mark.parametrize("instrumented", [False, True])
def test_oversized_original_tracked_source_stays_red(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, instrumented: bool, root_env: str
) -> None:
    tree = checked_tree._tree(
        tmp_path / "source",
        {"sample.py": "value = 1\n" * 3001, str(size_limits.ALLOWLIST): "{}\n"},
    )
    mutants = checked_tree._tree(
        tmp_path / "partial" / "mutants", {"sample.py": "value = 1\n", str(size_limits.ALLOWLIST): "{}\n"}
    )
    monkeypatch.delenv("MUTATION_STATS_ROOT", raising=False)
    monkeypatch.setenv("GITHUB_WORKSPACE", str(mutants))
    monkeypatch.setenv(root_env, str(tree if instrumented else mutants))
    monkeypatch.setattr(checked_tree, "_ROOT", mutants if instrumented else tree)

    with pytest.raises(AssertionError, match="sample.py breaks file-lines at 3001"):
        checked_tree.test_the_checked_out_tree_holds_the_size_limits()
