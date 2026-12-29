from collections.abc import Collection
from pathlib import Path

import pytest
import yaml

from hooks.doctrine.layers import Layer
from hooks.doctrine.loader import load
from hooks.doctrine.schema import Doctrine, KernelEntry, Section, parse


def _search(doctrine: Doctrine, query: str, roles: Collection[str], limit: int) -> list[tuple[str, str]]:
    from hooks.doctrine.search import search

    return search(doctrine, query, roles, limit)


@pytest.fixture
def merged(tmp_path: Path) -> Doctrine:
    package, bundle = tmp_path / "package", tmp_path / "bundle"
    package.mkdir()
    bundle.mkdir()
    (package / "ci.md").write_text(
        "---\nroles: [engineer]\n---\n# CI Manifesto\n"
        "## 3.1 Branch creation\nA sectionbodytoken belongs here.\n"
        "## 3.2 Landing\nA separateword belongs here.\n"
        "## 9 Unindexed\nDo not search unindexedtoken.\n"
    )
    (package / "doctrine.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "documents": {"ci": {"path": "ci.md"}},
                "sections": {
                    "ci.3.1": {"title": "Branch creation", "digest": "obsoleteword"},
                    "ci.3.2": {"title": "Landing", "digest": "worktree", "roles": []},
                    "ci.0": {
                        "title": "Master worktree",
                        "digest": "worktree off dev",
                        "text": "worktree off dev",
                        "roles": ["master"],
                    },
                },
            }
        )
    )
    (bundle / "doctrine.yaml").write_text(
        yaml.safe_dump(
            {
                "version": 1,
                "sections": {"ci.3.1": {"title": "Branch creation", "digest": "worktree off dev", "level": "trigger"}},
            }
        )
    )
    return load([Layer("package", package), Layer("bundle", bundle)])


@pytest.mark.parametrize("query", ["worktree off dev", "WORKTREE / off / DEV"])
@pytest.mark.feature("doctrine-bm25-search")
def test_worktree_off_dev_ranks_ci_3_1_first(merged: Doctrine, query: str) -> None:
    assert _search(merged, query, ["engineer"], 10) == [("ci.3.1", "Branch creation"), ("ci.3.2", "Landing")]
    assert _search(merged, "obsoleteword", ["engineer"], 10) == []


@pytest.mark.parametrize("query", ["", " / "])
@pytest.mark.feature("doctrine-bm25-search")
def test_empty_query_returns_nothing(merged: Doctrine, query: str) -> None:
    assert _search(merged, query, ["engineer"], 10) == []


@pytest.mark.feature("doctrine-bm25-search")
def test_identical_order_on_repeat(merged: Doctrine) -> None:
    first = _search(merged, "worktree off dev", ["engineer"], 10)
    assert first[0][0] == "ci.3.1"
    assert len(first) == 2
    assert all(_search(merged, "worktree off dev", ["engineer"], 10) == first for _ in range(5))


@pytest.mark.parametrize("field", ["title", "digest", "text"])
@pytest.mark.feature("doctrine-bm25-search")
def test_title_digest_and_text_are_searchable(tmp_path: Path, field: str) -> None:
    doctrine = parse({"version": 1, "sections": {"ci.3.1": {field: "needle"}}}, tmp_path)
    assert [key for key, _ in _search(doctrine, "needle", [], 1)] == ["ci.3.1"]


@pytest.mark.feature("doctrine-bm25-search")
def test_roles_filter_before_the_limit(merged: Doctrine) -> None:
    assert _search(merged, "worktree off dev", ["engineer"], 1) == [("ci.3.1", "Branch creation")]
    assert _search(merged, "worktree off dev", ["master"], 1) == [("ci.0", "Master worktree")]
    assert _search(merged, "worktree off dev", [], 10) == [("ci.3.2", "Landing")]


@pytest.mark.parametrize("limit", [0, -1, 1])
@pytest.mark.feature("doctrine-bm25-search")
def test_limit_is_an_upper_bound(merged: Doctrine, limit: int) -> None:
    assert len(_search(merged, "worktree off dev", ["engineer"], limit)) == max(limit, 0)


@pytest.mark.feature("doctrine-bm25-search")
def test_ties_sort_by_id_independently_of_insertion_order(tmp_path: Path) -> None:
    doctrine = parse({"version": 1, "sections": {"b": {"text": "same words"}, "a": {"text": "same words"}}}, tmp_path)
    assert _search(doctrine, "same words", [], 10) == [("a", "a"), ("b", "b")]


@pytest.mark.feature("doctrine-bm25-search")
def test_only_the_declared_section_body_is_searchable(merged: Doctrine) -> None:
    assert _search(merged, "sectionbodytoken", ["engineer"], 10) == [("ci.3.1", "Branch creation")]
    assert _search(merged, "separateword", ["engineer"], 10) == [("ci.3.2", "Landing")]
    assert _search(merged, "unindexedtoken", ["engineer"], 10) == []


@pytest.mark.feature("doctrine-bm25-search")
def test_hidden_sources_are_not_read(tmp_path: Path) -> None:
    doctrine = parse(
        {
            "version": 1,
            "sections": {
                "hidden": {"path": "missing.md", "roles": ["master"]},
                "open": {"digest": "needle"},
            },
        },
        tmp_path,
    )
    assert _search(doctrine, "needle", ["engineer"], 10) == [("open", "open")]


@pytest.mark.feature("doctrine-bm25-search")
def test_rule_files_and_kernel_text_are_searchable(tmp_path: Path) -> None:
    (tmp_path / "rule.md").write_text("# Rule\nKeep the ruleword.\n")
    doctrine = parse({"version": 1, "rules": {"rule.words": {"path": "rule.md"}}}, tmp_path)
    assert _search(doctrine, "ruleword", [], 10) == [("rule.words", "rule.words")]
    kernel = Doctrine(kernel={"kernel.floor": KernelEntry("kernel.floor", "Keep the kernelword")})
    assert _search(kernel, "kernelword", [], 10) == [("kernel.floor", "kernel.floor")]


@pytest.mark.feature("doctrine-bm25-search")
def test_bm25_matches_a_worked_score() -> None:
    from hooks.doctrine.search import rank

    assert rank({"a": "needle needle", "b": "other"}, "needle") == [("a", pytest.approx(0.8713850269896455))]
