"""The connectors key of a profile: how a chain merges it, where the rendered home keeps it, and who uses it."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from hooks.connectors.settings import MAX_BYTES, Setting, settings
from hooks.context import profile_chain
from scripts.profiles import doctrine

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


def _chain(folder: Path, *profiles: dict[str, Any]) -> list[tuple[str, Path]]:
    dirs: list[tuple[str, Path]] = []
    for position, manifest in enumerate(profiles):
        path = folder / f"p{position}"
        path.mkdir()
        (path / "profile.yml").write_text(yaml.safe_dump(manifest))
        dirs.append((path.name, path))
    return dirs


@pytest.mark.feature("connector-profile-key")
def test_a_later_profile_changes_a_setting_or_turns_a_connector_off(tmp_path: Path) -> None:
    dirs = _chain(
        tmp_path,
        {"connectors": {"brain": {"every": 20, "max_bytes": 900}, "project-rules": None}},
        {},
        {"connectors": {"brain": {"every": 5}, "project-rules": False, "never-on": False}},
    )
    assert profile_chain.connectors(dirs[:2]) == {"brain": {"every": 20, "max_bytes": 900}, "project-rules": {}}
    assert profile_chain.connectors(dirs) == {"brain": {"every": 5, "max_bytes": 900}}


@pytest.mark.feature("connector-profile-key")
@pytest.mark.parametrize(
    "declared", [["brain"], {"brain": "on"}, {"brain": True}, {"brain": {"often": 1}}, {"brain": {"every": -1}}]
)
def test_a_wrong_setting_is_refused_with_the_name_of_its_profile(tmp_path: Path, declared: object) -> None:
    with pytest.raises(ValueError, match="profile p0"):
        profile_chain.connectors(_chain(tmp_path, {"connectors": declared}))


@pytest.mark.feature("connector-profile-key")
def test_the_rendered_home_keeps_the_connectors_where_the_host_reads_them(tmp_path: Path) -> None:
    dirs = _chain(tmp_path, {"disclosure": {}, "connectors": {"brain": {"every": 5}}})
    declared = doctrine.declared(dirs)
    assert declared is not None
    for name, chain in (("with", dirs), ("without", [])):
        doctrine.write(tmp_path / name, doctrine.plan(declared, doctrine.Layers({}, chain, {}, [], {}, []), tmp_path))
    assert settings(tmp_path / "with") == {"brain": Setting(5, MAX_BYTES)}
    assert settings(tmp_path / "without") == {}
    with pytest.raises(doctrine.DoctrineError, match="connectors brain need a chain with the disclosure key"):
        doctrine.declared(_chain(tmp_path / "with", {"connectors": {"brain": {}}}))


@pytest.mark.feature("connector-off-by-default")
def test_no_shipped_profile_names_a_connector() -> None:
    shipped = sorted((ROOT / "profiles").rglob("profile.yml"))
    assert len(shipped) > 5
    naming = [path for path in shipped if "connectors" in (yaml.safe_load(path.read_text()) or {})]
    assert naming == [], "his order of 14 December: a hook that only puts text into a session goes"
