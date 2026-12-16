import argparse
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.profiles import measure, render
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.test_profile_render import world as world


@pytest.mark.feature("profile-disclosure-static")
def test_static_load_measures_the_disclosed_home_without_launching_a_harness(
    disclosed: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    renderer = Mock(return_value=disclosed)
    monkeypatch.setattr(measure, "_render_scratch", renderer)
    monkeypatch.setattr(measure, "measure", Mock(side_effect=AssertionError("live harness")))
    assert measure.main(parser.parse_args(["--static", "engineer"])) == 0
    renderer.assert_called_once()
    name, scratch = renderer.call_args.args
    assert name == "engineer" and not scratch.exists()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "engineer (claude) static start load"
    persona = (disclosed / "CLAUDE.md").read_bytes()
    assert lines[1].split() == ["persona", str(len(persona)), "bytes", str(len(persona.splitlines())), "lines"]
    assert [line.split("bytes")[0].strip().rsplit(maxsplit=1)[0] for line in lines[2:]] == [
        "start floors",
        "role",
        "path rules",
        "index",
        "other",
        "on demand",
        "skills listed",
    ]
    for column in (-4, -2):
        assert sum(int(line.split()[column]) for line in lines[2:7]) == int(lines[1].split()[column])
    assert lines[-2].split()[-3:] == ["lines", "10", "docs"]
    assert lines[-1].split()[-4:] == ["2", "lines", "2", "skills"]


@pytest.mark.feature("profile-disclosure-static")
def test_static_load_identifies_an_inline_profile(doctrine_world: dict[str, Path]) -> None:
    home = render.render_claude("engineer")
    assert home is not None
    lines = measure.static(home)
    assert "no disclosure key" in lines[1]
    assert [line.split("bytes")[0].strip().rsplit(maxsplit=1)[0] for line in lines[2:-2]] == [
        "shared",
        "profiles",
        "rules",
        "path rules",
        "manifestos",
        "other",
        "index",
    ]
    for column in (-4, -2):
        assert sum(int(line.split()[column]) for line in lines[2:-2]) == int(lines[0].split()[column])
    assert lines[-2].split()[-6:] == ["0", "bytes", "0", "lines", "0", "docs"]
    assert lines[-1].split()[-2:] == ["4", "skills"]


@pytest.mark.feature("profile-disclosure-static")
@pytest.mark.parametrize("name", ["", ".", "..", "../engineer", "nested/engineer", "/absolute", "engineer/"])
def test_static_load_rejects_non_names_before_rendering(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(measure.subprocess, "run", run)
    with pytest.raises(measure.MeasureError, match="profile name"):
        measure._render_scratch(name, tmp_path)
    run.assert_not_called()


@pytest.mark.feature("profile-disclosure-static")
def test_static_load_refuses_redirected_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock()
    monkeypatch.setattr(measure.subprocess, "run", run)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "profiles").symlink_to(tmp_path)
    with pytest.raises(measure.MeasureError, match="scratch"):
        measure._render_scratch("engineer", scratch)
    run.assert_not_called()


@pytest.mark.feature("profile-disclosure-static")
@pytest.mark.parametrize("extra", [["--without", "plugins"], ["--breakdown"], ["--agent", "codex"]])
def test_static_load_rejects_live_options(extra: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    assert measure.main(parser.parse_args(["--static", "engineer", *extra])) == 1
    assert "--static requires Claude" in capsys.readouterr().err
