import argparse
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.profiles import measure, render
from tests.profiles.doctrine_world import disclose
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
    monkeypatch.setattr(measure, "render_scratch", renderer)
    monkeypatch.setattr(measure, "measure", Mock(side_effect=AssertionError("live harness")))
    assert measure.main(parser.parse_args(["--static", "engineer"])) == 0
    renderer.assert_called_once()
    name, agent, scratch = renderer.call_args.args
    assert (name, agent) == ("engineer", "claude") and not scratch.exists()
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "engineer (claude) static start load"
    _check_disclosed(lines, disclosed / "CLAUDE.md")


def _check_disclosed(lines: list[str], path: Path) -> None:
    persona = path.read_bytes()
    sizes = (str(len(persona)), "bytes", str(len(persona.decode())), "characters", str(len(persona.splitlines())))
    assert lines[1].split() == ["persona", *sizes, "lines"]
    assert [line.split("bytes")[0].strip().rsplit(maxsplit=1)[0] for line in lines[2:]] == [
        "start floors",
        "role",
        "path rules",
        "index",
        "other",
        "on demand",
        "skills listed",
    ]
    for column in (-6, -4, -2):
        assert sum(int(line.split()[column]) for line in lines[2:7]) == int(lines[1].split()[column])
    assert len(persona) > len(persona.decode())
    assert lines[-2].split()[-3:] == ["lines", "10", "docs"]
    assert lines[-1].split()[-4:] == ["2", "lines", "2", "skills"]


@pytest.mark.feature("profile-disclosure-static")
@pytest.mark.parametrize(("agent", "name"), [("codex", "AGENTS.md"), ("copilot", "copilot-instructions.md")])
def test_static_load_measures_codex_and_copilot_homes(
    doctrine_world: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    agent: str,
    name: str,
) -> None:
    disclose(doctrine_world["profiles"])
    home = (render.render_codex if agent == "codex" else render.render_copilot)("engineer")
    assert home is not None
    monkeypatch.setattr(measure, "render_scratch", Mock(return_value=home))
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    capsys.readouterr()
    assert measure.main(parser.parse_args(["--static", "engineer", "--agent", agent])) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"engineer ({agent}) static start load"
    _check_disclosed(lines, home / name)


@pytest.mark.feature("profile-disclosure-static")
@pytest.mark.parametrize("agent", ["claude", "codex", "copilot"])
def test_static_load_renders_the_asked_harness(agent: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(return_value=Mock(returncode=0))
    monkeypatch.setattr(measure.subprocess, "run", run)
    assert measure.render_scratch("engineer", agent, tmp_path) == tmp_path / "profiles" / "engineer" / agent
    argv = run.call_args.args[0]
    assert argv[argv.index("--target") + 1] == agent


@pytest.mark.feature("profile-disclosure-static")
def test_a_live_measure_refuses_copilot(capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    with pytest.raises(SystemExit) as refused:
        measure.main(parser.parse_args(["engineer", "--agent", "copilot"]))
    assert refused.value.code == 2
    assert "copilot has only a static measure; add --static" in capsys.readouterr().err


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
    for column in (-6, -4, -2):
        assert sum(int(line.split()[column]) for line in lines[2:-2]) == int(lines[0].split()[column])
    assert lines[-2].split()[-8:] == ["0", "bytes", "0", "characters", "0", "lines", "0", "docs"]
    assert lines[-1].split()[-2:] == ["4", "skills"]


@pytest.mark.feature("profile-disclosure-static")
@pytest.mark.parametrize("name", ["", ".", "..", "../engineer", "nested/engineer", "/absolute", "engineer/"])
def test_static_load_rejects_non_names_before_rendering(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr(measure.subprocess, "run", run)
    with pytest.raises(measure.MeasureError, match="profile name"):
        measure.render_scratch(name, "claude", tmp_path)
    run.assert_not_called()


@pytest.mark.feature("profile-disclosure-static")
def test_static_load_refuses_redirected_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock()
    monkeypatch.setattr(measure.subprocess, "run", run)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "profiles").symlink_to(tmp_path)
    with pytest.raises(measure.MeasureError, match="scratch"):
        measure.render_scratch("engineer", "claude", scratch)
    run.assert_not_called()


@pytest.mark.feature("profile-disclosure-static")
@pytest.mark.parametrize("extra", [["--without", "plugins"], ["--breakdown"]])
def test_static_load_rejects_live_options(extra: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    assert measure.main(parser.parse_args(["--static", "engineer", *extra])) == 1
    assert "--static cannot be combined with --breakdown or --without" in capsys.readouterr().err


@pytest.mark.feature("profile-character-breakdown")
@pytest.mark.parametrize("agent", ["claude", "codex"])
@pytest.mark.parametrize("flags", [["--chars"], ["--breakdown", "--chars"], ["--static", "--breakdown", "--chars"]])
def test_character_breakdown_reads_rendered_files_without_a_harness(
    agent: str,
    flags: list[str],
    disclosed: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    renderer = Mock(return_value=disclosed)
    monkeypatch.setattr(measure, "render_scratch", renderer)
    monkeypatch.setattr(measure, "measure", Mock(side_effect=AssertionError("live harness")))
    monkeypatch.setattr(measure, "_breakdown", Mock(side_effect=AssertionError("live breakdown")))
    assert measure.main(parser.parse_args(["engineer", "--agent", agent, *flags])) == 0
    renderer.assert_called_once()
    assert renderer.call_args.args[:2] == ("engineer", agent)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"engineer ({agent}) static start load"
    _check_disclosed(lines, disclosed / "CLAUDE.md")


@pytest.mark.feature("profile-character-breakdown")
def test_character_breakdown_refuses_live_ablation(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parser = argparse.ArgumentParser()
    measure.add_arguments(parser)
    monkeypatch.setattr(measure, "static_load", Mock(side_effect=AssertionError("rendered despite invalid options")))
    monkeypatch.setattr(measure, "measure", Mock(side_effect=AssertionError("live harness")))
    args = parser.parse_args(["engineer", "--breakdown", "--chars", "--without", "hooks"])
    assert measure.main(args) == 1
    assert "--chars cannot be combined with --without" in capsys.readouterr().err
