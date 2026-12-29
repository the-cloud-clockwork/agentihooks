"""The fresh session check that a profile's own switch decides whether its homes start with compiled doctrine."""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.feature_checks import compiled_home
from scripts.swarm import fresh_proof


def _longer(root: Path) -> None:
    (root / "claude" / "CLAUDE.md").write_text("long " * compiled_home.START_LIMIT)


def _pasted(root: Path) -> None:
    start = root / "claude" / "CLAUDE.md"
    start.write_text(start.read_text() + compiled_home.WORDS)


def _no_rules(root: Path) -> None:
    shutil.rmtree(root / "claude" / "rules")


def _always_rule(root: Path) -> None:
    (root / "claude" / "rules" / "always.md").write_text("Loads for every file.\n")


def _no_triggers(root: Path) -> None:
    (root / "claude" / ".agentihooks-triggers.json").unlink()


def _raised_limit(root: Path) -> None:
    config = root / "codex" / "config.toml"
    config.write_text(f"project_doc_max_bytes = 65536\n{config.read_text()}")


def _foreign_path_rule(root: Path) -> None:
    (root / "claude" / "rules" / "foreign.md").write_text('---\npaths: ["**/*.py"]\n---\nForeign rule.\n')


def _package_rule_without_paths(root: Path) -> None:
    folder = root / "claude" / "rules"
    path = next(path for path in folder.iterdir() if path.name != f"{compiled_home.RULE}.md")
    path.write_text("A package rule without its path conditions.\n")


@pytest.fixture(scope="module")
def homes(tmp_path_factory: pytest.TempPathFactory) -> dict[bool, Path]:
    return {on: compiled_home.rendered(tmp_path_factory.mktemp("homes") / str(on), on) for on in (True, False)}


@pytest.mark.feature("compiled-home-switch")
def test_the_check_passes_on_this_package() -> None:
    import subprocess

    try:
        result = fresh_proof.CHECKS["compiled-home-switch"]()
    except subprocess.CalledProcessError as exc:
        pytest.fail(f"{exc}\n{exc.stdout}\n{exc.stderr}")
    assert result is True


@pytest.mark.feature("compiled-home-switch")
def test_each_switch_gives_only_its_own_kind_of_home(homes: dict[bool, Path]) -> None:
    start = (homes[True] / "claude" / "CLAUDE.md").read_text()
    rules = sorted(path.name for path in (homes[True] / "claude" / "rules").iterdir())
    assert [compiled_home.compiled(homes[on]) for on in (True, False)] == [True, False], (start, rules)
    assert [compiled_home.inline(homes[on]) for on in (True, False)] == [False, True]


@pytest.mark.feature("compiled-home-switch")
@pytest.mark.parametrize(
    "damage",
    [
        _longer,
        _pasted,
        _no_rules,
        _always_rule,
        _foreign_path_rule,
        _package_rule_without_paths,
        _no_triggers,
        _raised_limit,
    ],
)
def test_the_check_fails_once_a_part_of_a_compiled_home_is_wrong(
    homes: dict[bool, Path], tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    root = tmp_path / "root"
    shutil.copytree(homes[True], root, symlinks=True)
    assert compiled_home.compiled(root)
    damage(root)
    assert compiled_home.compiled(root) is False


@pytest.mark.feature("compiled-home-switch")
@pytest.mark.parametrize(
    "part",
    [
        "Synthetic compiler kernel.",
        "Synthetic compiler role.",
        "probe.3 — Trigger proof — bash.python → doctrine://probe.3",
    ],
)
def test_the_check_refuses_a_missing_startup_part(homes: dict[bool, Path], tmp_path: Path, part: str) -> None:
    root = tmp_path / "root"
    shutil.copytree(homes[True], root, symlinks=True)
    assert compiled_home.compiled(root)
    start = root / "claude" / "CLAUDE.md"
    start.write_text(start.read_text().replace(part, ""))
    assert compiled_home.compiled(root) is False
