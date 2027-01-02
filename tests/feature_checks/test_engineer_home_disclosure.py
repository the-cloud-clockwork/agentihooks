import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.profiles import binding
from scripts.swarm import fresh_proof


def _check() -> bool:
    return importlib.import_module("scripts.feature_checks.engineer_home_disclosure").check()


def _start(home: Path, target: str, text: str) -> None:
    path = home / binding.PERSONAS[target]
    path.write_text(text)
    record = json.loads((home / binding.FILE).read_text())
    record["persona"] = binding.digest(path)
    (home / binding.FILE).write_text(json.dumps(record))


def with_engineer_home(root: Path, target: str) -> Path:
    home = root / target
    home.mkdir(parents=True)
    sources = root / f"{target}.sources.json"
    sources.write_text("[]")
    (home / ".agentihooks-render.json").write_text(json.dumps({"compiled": True}))
    (home / binding.FILE).write_text(
        json.dumps(
            {
                "profile": "engineer",
                "harness": target,
                "home": str(home.resolve()),
                "sources": binding.digest(sources),
            }
        )
    )
    _start(home, target, "Engineer\n")
    return home


@pytest.fixture(params=("claude", "codex"))
def mounted(request: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, str]:
    target = str(request.param)
    for variable in binding.HOMES.values():
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", target)
    home = with_engineer_home(tmp_path, target)
    monkeypatch.setenv(binding.HOMES[target], str(home))
    return home, target


@pytest.mark.feature("engineer-home-disclosure")
def test_registered_check_reads_the_mounted_engineer_home(mounted: tuple[Path, str]) -> None:
    assert fresh_proof.CHECKS["engineer-home-disclosure"]()


@pytest.mark.parametrize("switch", (False, None, "true", 1))
@pytest.mark.feature("engineer-home-disclosure")
def test_disclosure_off_or_invalid_fails(mounted: tuple[Path, str], switch: object) -> None:
    home, _ = mounted
    (home / ".agentihooks-render.json").write_text(json.dumps({"compiled": switch}))
    assert not _check()


@pytest.mark.parametrize("size", (0, 16000, 16001))
@pytest.mark.feature("engineer-home-disclosure")
def test_empty_or_over_limit_start_fails(mounted: tuple[Path, str], size: int) -> None:
    home, target = mounted
    _start(home, target, "x" * size)
    assert not _check()


@pytest.mark.feature("engineer-home-disclosure")
def test_character_limit_counts_unicode_characters(mounted: tuple[Path, str]) -> None:
    home, target = mounted
    _start(home, target, "界" * 15999)
    assert _check()


@pytest.mark.parametrize("file", (binding.FILE, ".agentihooks-render.json", "start", "sources"))
@pytest.mark.feature("engineer-home-disclosure")
def test_missing_home_evidence_fails(mounted: tuple[Path, str], file: str) -> None:
    home, target = mounted
    path = home / file
    if file == "start":
        path = home / binding.PERSONAS[target]
    elif file == "sources":
        path = home.parent / f"{target}.sources.json"
    path.unlink()
    assert not _check()


@pytest.mark.parametrize("file", (binding.FILE, ".agentihooks-render.json"))
@pytest.mark.parametrize("content", ("{", "[]", "null"))
@pytest.mark.feature("engineer-home-disclosure")
def test_invalid_metadata_fails(mounted: tuple[Path, str], file: str, content: str) -> None:
    home, _ = mounted
    (home / file).write_text(content)
    assert not _check()


@pytest.mark.feature("engineer-home-disclosure")
def test_wrong_profile_or_changed_start_fails(mounted: tuple[Path, str]) -> None:
    home, target = mounted
    record = json.loads((home / binding.FILE).read_text())
    record["profile"] = "master"
    (home / binding.FILE).write_text(json.dumps(record))
    assert not _check()
    record["profile"] = "engineer"
    (home / binding.FILE).write_text(json.dumps(record))
    (home / binding.PERSONAS[target]).write_text("Changed")
    assert not _check()


@pytest.mark.feature("engineer-home-disclosure")
def test_missing_selected_home_fails(mounted: tuple[Path, str], monkeypatch: pytest.MonkeyPatch) -> None:
    _, target = mounted
    monkeypatch.delenv(binding.HOMES[target])
    assert not _check()


@pytest.mark.feature("engineer-home-disclosure")
def test_unknown_target_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "unknown")
    assert not _check()
