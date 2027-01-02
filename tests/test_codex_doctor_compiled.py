import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.profiles import doctrine
from scripts.targets.codex_doctor import compiled_home
from scripts.targets.codex_target import CodexAdapter
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import FRONT, _install
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import world as world

SKILL = FRONT[0]
START = "AGENTS.md is under 32768 bytes"
LIMIT = "no project_doc_max_bytes in config.toml"
CACHE = "every skill copy matches its record and none is a link"


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    capsys.readouterr()
    CodexAdapter().doctor()
    return capsys.readouterr().out.splitlines()


def _state(lines: list[str], text: str) -> str:
    found = [line.strip()[:4] for line in lines if text in line]
    assert len(found) == 1, lines
    return found[0]


def _skills() -> Path:
    return Path.home() / ".agents" / "skills"


def _pad(size: int) -> None:
    start = Path.home() / ".codex" / "AGENTS.md"
    start.write_bytes(start.read_bytes() + b"x" * (size - start.stat().st_size))


def _limit() -> None:
    config = Path.home() / ".codex" / "config.toml"
    config.write_text(f"project_doc_max_bytes = 65536\n{config.read_text()}")


def _linked() -> None:
    source = Path.home() / "operator-skill"
    source.mkdir()
    (_skills() / "operator-skill").symlink_to(source)


@pytest.fixture
def compiled(machine: Any, doctrine_world: dict[str, Path]) -> None:
    disclose(doctrine_world["profiles"])
    _install(machine, "codex")


@pytest.mark.feature("codex-doctor-compiled-home")
@pytest.mark.usefixtures("compiled")
def test_a_clean_compiled_home_passes_the_three_checks(capsys: pytest.CaptureFixture[str]) -> None:
    _pad(32_767)
    lines = _lines(capsys)
    assert [_state(lines, text) for text in (START, LIMIT, CACHE)] == ["[OK]"] * 3


@pytest.mark.feature("codex-doctor-compiled-home")
@pytest.mark.usefixtures("compiled")
@pytest.mark.parametrize(
    ("fault", "failed", "named"),
    [
        (lambda: _pad(32_768), START, "32768"),
        (_limit, LIMIT, "65536"),
        (lambda: (_skills() / SKILL / "SKILL.md").write_text("changed"), CACHE, SKILL),
        (lambda: shutil.rmtree(_skills() / SKILL), CACHE, SKILL),
        (_linked, CACHE, "operator-skill"),
    ],
    ids=["start-too-long", "limit-set", "copy-changed", "copy-missing", "link"],
)
def test_each_fault_fails_its_own_check_by_name(
    capsys: pytest.CaptureFixture[str], fault: Callable[[], object], failed: str, named: str
) -> None:
    fault()
    lines = _lines(capsys)
    states = {text: _state(lines, text) for text in (START, LIMIT, CACHE)}
    assert states == {text: "[!!]" if text == failed else "[OK]" for text in (START, LIMIT, CACHE)}
    assert named in next(line for line in lines if failed in line)


@pytest.mark.feature("codex-doctor-compiled-home")
@pytest.mark.usefixtures("compiled")
def test_the_doctor_leaves_an_operator_link_in_place(capsys: pytest.CaptureFixture[str]) -> None:
    _linked()
    _lines(capsys)
    assert (_skills() / "operator-skill").is_symlink()


@pytest.mark.feature("codex-doctor-compiled-home")
def test_an_inline_home_has_none_of_the_checks(machine: Any, capsys: pytest.CaptureFixture[str]) -> None:
    _install(machine, "codex")
    _linked()
    lines = _lines(capsys)
    assert not [line for line in lines for text in (START, LIMIT, CACHE) if text in line]


@pytest.mark.feature("codex-doctor-compiled-home")
def test_the_doctor_counts_the_skills_of_a_codex_home_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    home = tmp_path / "own-codex"
    (home / "skills" / "one").mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert _state(_lines(capsys), f"1 skill(s) in {home / 'skills'}") == "[OK]"


@pytest.mark.feature("codex-doctor-compiled-home")
def test_a_home_with_no_recorded_copy_says_so_and_a_missing_start_file_fails(tmp_path: Path) -> None:
    (tmp_path / doctrine.DIR).mkdir()
    (tmp_path / "skills" / "own").mkdir(parents=True)
    assert compiled_home(tmp_path, None, tmp_path / "skills") == [
        (False, f"{START}: 0"),
        (True, f"{LIMIT}: unset"),
        (True, f"{CACHE}: 0 recorded"),
    ]
