"""The persona a profile compiles to without a rendered home: `scripts.profiles.render.persona` and the
`agentihooks profile persona` command, on the synthetic bundle of the profile render tests."""

from pathlib import Path
from typing import Any

import pytest

from tests.test_profile_render import _tree_hashes
from tests.test_profile_render import overlays as overlays
from tests.test_profile_render import world as world


def _rendered(name: str, worn: list[str]) -> str:
    from scripts.profiles import render

    out = render.render_claude(name, overlays=worn)
    assert out is not None
    return (out / "CLAUDE.md").read_text()


@pytest.mark.feature("master-golden-rules")
@pytest.mark.parametrize("worn", [[], ["ov-a"], ["ov-b", "ov-a"]])
def test_the_persona_equals_the_one_a_render_writes_and_only_its_source_record_is_written(
    world: dict[str, Any], overlays: Path, tmp_path: Path, worn: list[str]
) -> None:
    from scripts.profiles import render

    rendered = _rendered("rb-eng", worn)
    scratch = tmp_path / "scratch"
    before = _tree_hashes(tmp_path, scratch)

    text = render.persona("rb-eng", scratch, worn)

    assert text == rendered
    assert [f"{name.upper()} RULE MARKER" in text for name in ("ov-a", "ov-b")] == ["ov-a" in worn, "ov-b" in worn]
    assert _tree_hashes(tmp_path, scratch) == before
    record = scratch / render.home_key("rb-eng", worn) / "persona" / "claude.sources.json"
    assert [path for path in scratch.rglob("*") if path.is_file()] == [record]
    assert render.persona("rb-eng", scratch, worn) == text


def test_the_persona_of_a_profile_with_no_overlay_needs_no_overlay_argument(
    world: dict[str, Any], tmp_path: Path
) -> None:
    from scripts.profiles import render

    assert render.persona("rb-role", tmp_path / "scratch") == _rendered("rb-role", [])


def test_the_persona_is_refused_one_character_past_the_ceiling_and_kept_at_it(
    world: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    text = render.persona("rb-role", tmp_path / "first")
    monkeypatch.setattr(render, "CEILING", len(text))
    assert render.persona("rb-role", tmp_path / "second") == text

    monkeypatch.setattr(render, "CEILING", len(text) - 1)
    refusal = f"Profile rb-role compiled to {len(text)} characters; Claude Code limit is {len(text) - 1}"
    with pytest.raises(ValueError) as refused:
        render.persona("rb-role", tmp_path / "third")
    assert str(refused.value) == refusal


def test_the_ceiling_is_the_claude_code_limit() -> None:
    from scripts.profiles import render

    assert render.CEILING == 150_000


def test_an_unknown_profile_has_no_persona(world: dict[str, Any], tmp_path: Path) -> None:
    from scripts.profiles import render

    with pytest.raises(ValueError, match="Profile 'rb-missing' not found"):
        render.persona("rb-missing", tmp_path / "scratch")
    assert not (tmp_path / "scratch").exists()


@pytest.mark.parametrize("worn", [[], ["ov-a"]])
def test_the_persona_command_prints_the_persona_and_nothing_else(
    world: dict[str, Any], overlays: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], worn: list[str]
) -> None:
    from scripts.profiles import render

    rendered = _rendered("rb-eng", worn)
    capsys.readouterr()
    options = [option for name in worn for option in ("--overlay", name)]

    assert render.main(["persona", "rb-eng", "--scratch", str(tmp_path / "scratch"), *options]) == 0

    printed = capsys.readouterr()
    assert printed.out == rendered
    assert printed.err == ""


def test_the_persona_command_fails_with_the_refusal_past_the_ceiling(
    world: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    size = len(render.persona("rb-role", tmp_path / "first"))
    monkeypatch.setattr(render, "CEILING", size - 1)

    assert render.main(["persona", "rb-role", "--scratch", str(tmp_path / "second")]) == 1

    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err == f"ERROR: Profile rb-role compiled to {size} characters; Claude Code limit is {size - 1}\n"


def test_the_persona_command_needs_a_scratch_folder(world: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.profiles import render

    with pytest.raises(SystemExit) as stopped:
        render.main(["persona", "rb-role"])

    assert stopped.value.code == 2
    assert "--scratch" in capsys.readouterr().err


def test_the_persona_command_and_its_options_are_explained(
    world: dict[str, Any], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import render

    monkeypatch.setenv("COLUMNS", "200")
    shown: list[str] = []
    for arguments in (["--help"], ["persona", "--help"]):
        with pytest.raises(SystemExit) as stopped:
            render.main(arguments)
        assert stopped.value.code == 0
        shown.append(" ".join(capsys.readouterr().out.split()))

    assert " persona Print the Claude persona a profile compiles to, rendering no home options: " in shown[0]
    assert " --overlay OVERLAY Wear this overlay; repeat for up to three --scratch" in shown[1]
    assert shown[1].endswith(" --scratch SCRATCH Folder that takes the persona's source record")
