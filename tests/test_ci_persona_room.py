"""The persona room gate: `scripts.ci_persona_room` holds the compiled master persona to 5000 characters of room
under the Claude Code ceiling, and the lint actions job runs it with bundle dev and the kernel's brain profile."""

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_persona_room as room
from scripts.profiles import render
from scripts.swarm import brain_binding

ROOT = Path(__file__).resolve().parents[1]
MARKS = "<!-- profile: brain -->\n<!-- profile: swarm-brain -->\n"
CHECK = "Hold the compiled master persona to its room under the ceiling"
RECORD = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    "names = ('AGENTIHOOKS_HOME', 'AGENTIHOOKS_BUNDLE_PATH', 'AGENTIHOOKS_SWARM_BRAIN', 'AGENTIHOOKS_PROFILE')\n"
    "seen = {name: os.environ.get(name) for name in names}\n"
    "sys.stdout.write(json.dumps({'argv': sys.argv[1:], 'cwd': str(Path.cwd()), 'environ': seen}))\n"
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _checkout(root: Path, renderer: str) -> Path:
    for package in ("scripts", "scripts/profiles"):
        _write(root / package / "__init__.py", "")
    _write(root / "scripts/profiles/render.py", renderer)
    return root


def _bundle(root: Path, planted: int) -> Path:
    bundle = root / "bundle"
    master = "name: master\nextends: [package:master]\ndisclosure: off\nallowedOverlays: [brain, swarm-brain]\n"
    _write(bundle / ".claude/CLAUDE.md", "BUNDLE DIRECTIVE\n")
    _write(bundle / ".claude/rules/planted.md", "x" * planted)
    _write(bundle / "profiles/master/profile.yml", master)
    _write(bundle / "profiles/swarm-brain/profile.yml", "name: swarm-brain\nkind: overlay\nwears: [master]\n")
    _write(bundle / "profiles/swarm-brain/CLAUDE.md", "SWARM BRAIN CONNECTION\n")
    return bundle


def _brain(root: Path) -> Path:
    brain = root / "kernel/profiles/brain"
    _write(brain / "profile.yml", "name: brain\n")
    _write(brain / "CLAUDE.md", "BRAIN USAGE\n")
    return brain


def _measure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, planted: int, linked: list[str]
) -> tuple[int, str]:
    work = tmp_path / name
    arguments = ["--agentihooks", str(ROOT), "--bundle", str(_bundle(work, planted)), "--home", str(work / "new/home")]
    status = room.main([*arguments, *(option for pair in linked for option in ("--linked", pair))])
    return status, capsys.readouterr().out


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("PYTHONSAFEPATH", "")
    monkeypatch.setenv("HOME", str(tmp_path / "user"))
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "engineer")
    return f"brain={_brain(tmp_path)}"


def _steps() -> list[dict[str, Any]]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["lint-actions"]["steps"]


def _step(name: str) -> dict[str, Any]:
    return next(step for step in _steps() if step.get("name") == name)


def test_the_gate_measures_against_the_renderer_ceiling_and_wears_the_swarm_brain() -> None:
    assert room.CEILING == render.CEILING
    assert room.ROOM == 5_000
    assert room.ROLE == "master"
    assert room.RENDERER == render.__name__
    assert room.BRAIN == brain_binding.VARIABLE
    assert room.BINDING["status"] == brain_binding.REFUSED
    assert room.WORN == brain_binding.OVERLAY


def test_a_linked_profile_is_a_name_and_its_resolved_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)

    assert room.link("brain=kernel/profiles/brain") == {
        "name": "brain",
        "path": str((tmp_path / "kernel/profiles/brain").resolve()),
    }
    assert room.link("brain=/a=b") == {"name": "brain", "path": "/a=b"}


@pytest.mark.parametrize("pair", ["brain", "=kernel", "brain="])
def test_a_linked_profile_without_a_name_or_a_path_is_refused(pair: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError) as refused:
        room.link(pair)

    assert str(refused.value) == f"a linked profile is NAME=PATH, not {pair}"


def test_the_compiler_environment_drops_every_agentihooks_variable_and_sets_three(tmp_path: Path) -> None:
    caller = {"PATH": "/usr/bin", "AGENTIHOOKS_PROFILE": "engineer", "AGENTIHOOKS_SWARM": "sw", "HOME": "/home/u"}

    assert room.environment(tmp_path / "home", tmp_path / "bundle", caller) == {
        "PATH": "/usr/bin",
        "HOME": "/home/u",
        "AGENTIHOOKS_HOME": str(tmp_path / "home"),
        "AGENTIHOOKS_BUNDLE_PATH": str(tmp_path / "bundle"),
        "AGENTIHOOKS_SWARM_BRAIN": '{"status": "refused", "reason": "persona room check"}',
    }
    assert caller["AGENTIHOOKS_PROFILE"] == "engineer"


def test_the_persona_is_compiled_by_the_checkout_own_renderer_in_the_checkout(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path / "head", RECORD)
    environ = room.environment(tmp_path / "home", tmp_path / "bundle", {**os.environ, "PYTHONSAFEPATH": ""})

    seen = json.loads(room.compiled(checkout, tmp_path / "scratch", environ))

    assert seen == {
        "argv": ["persona", "master", "--scratch", str(tmp_path / "scratch")],
        "cwd": str(checkout),
        "environ": {
            "AGENTIHOOKS_HOME": str(tmp_path / "home"),
            "AGENTIHOOKS_BUNDLE_PATH": str(tmp_path / "bundle"),
            "AGENTIHOOKS_SWARM_BRAIN": '{"status": "refused", "reason": "persona room check"}',
            "AGENTIHOOKS_PROFILE": None,
        },
    }


@pytest.mark.parametrize(
    ("renderer", "reason"),
    [
        (
            "import sys\nprint('first', file=sys.stderr)\nprint('ERROR: too long ', file=sys.stderr)\nsys.exit(1)\n",
            "ERROR: too long",
        ),
        ("import sys\nprint('half a persona')\nprint('said on stdout')\nsys.exit(2)\n", "said on stdout"),
        ("import sys\nsys.exit(3)\n", "the renderer exited 3"),
    ],
)
def test_a_renderer_that_fails_is_a_refusal_carrying_its_last_line(tmp_path: Path, renderer: str, reason: str) -> None:
    checkout = _checkout(tmp_path / "head", renderer)

    with pytest.raises(ValueError) as refused:
        room.compiled(checkout, tmp_path / "scratch", {**os.environ, "PYTHONSAFEPATH": ""})

    assert str(refused.value) == reason


@pytest.mark.feature("master-golden-rules")
def test_a_persona_with_exactly_the_room_holds_and_one_character_more_fails() -> None:
    text = MARKS + "x" * (145_000 - len(MARKS))

    assert room.verdict(text, ["brain", "swarm-brain"]) == (
        0,
        "the master persona compiles to 145000 characters and keeps 5000 of room under 150000",
    )
    assert room.verdict(text + "x", ["brain", "swarm-brain"]) == (
        1,
        "::error::The master persona compiles to 145001 characters and keeps 4999 of room under 150000; it must keep "
        "5000. Move text out of the persona, to a skill or a file beside the role, before adding to it.",
    )


@pytest.mark.feature("master-golden-rules")
@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("<!-- profile: brain -->\n", "swarm-brain"),
        ("<!-- profile: swarm-brain -->\n", "brain"),
        ("<!-- profile: brains -->\n" + "x" * 149_000, "brain and swarm-brain"),
    ],
)
def test_a_persona_compiled_without_a_named_profile_fails_whatever_its_room(text: str, names: str) -> None:
    assert room.verdict(text, ["brain", "swarm-brain"]) == (
        1,
        f"::error::The master persona compiled without {names}, so its count is not the count of a master launch.",
    )


@pytest.mark.feature("master-golden-rules")
def test_the_gate_compiles_the_shipped_master_role_and_fails_a_planted_rule_that_takes_the_room(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], launch: str
) -> None:
    status, line = _measure(tmp_path, capsys, "small", 10, [launch])
    count = int(line.split()[5])
    assert (status, line) == (
        0,
        f"the master persona compiles to {count} characters and keeps {150_000 - count} of room under 150000\n",
    )
    assert json.loads((tmp_path / "small/new/home/state.json").read_text()) == {
        "linked_profiles": [{"name": "brain", "path": str((tmp_path / "kernel/profiles/brain").resolve())}]
    }
    fits = 10 + 145_000 - count

    assert _measure(tmp_path, capsys, "fits", fits, [launch]) == (
        0,
        "the master persona compiles to 145000 characters and keeps 5000 of room under 150000\n",
    )
    assert _measure(tmp_path, capsys, "short", fits + 1, [launch]) == (
        1,
        "::error::The master persona compiles to 145001 characters and keeps 4999 of room under 150000; it must keep "
        "5000. Move text out of the persona, to a skill or a file beside the role, before adding to it.\n",
    )
    assert _measure(tmp_path, capsys, "over", fits + 5_001, [launch]) == (
        1,
        "::error::The master persona did not compile: ERROR: Profile master compiled to 150001 characters; "
        "Claude Code limit is 150000\n",
    )


@pytest.mark.feature("master-golden-rules")
def test_the_gate_fails_when_a_linked_profile_is_not_in_the_compiled_persona(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], launch: str
) -> None:
    spare = _write(tmp_path / "spare/profile.yml", "name: spare\n").parent

    assert _measure(tmp_path, capsys, "spare", 10, [launch, f"spare={spare}"]) == (
        1,
        "::error::The master persona compiled without spare, so its count is not the count of a master launch.\n",
    )


@pytest.mark.feature("master-golden-rules")
@pytest.mark.parametrize("left_out", ["", "brain", "swarm-brain"])
def test_the_gate_reads_a_compiled_start_and_fails_when_an_overlay_gave_it_no_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], launch: str, left_out: str
) -> None:
    bundle = _bundle(tmp_path, 10)
    manifest = bundle / "profiles/master/profile.yml"
    manifest.write_text(manifest.read_text().replace("disclosure: off", "disclosure: on"))
    for folder in (tmp_path / "kernel/profiles/brain", bundle / "profiles/swarm-brain"):
        if folder.name == left_out:
            (folder / "CLAUDE.md").unlink()
        else:
            _write(
                folder / "doctrine.yaml",
                f"version: 1\nkernel:\n  profile/{folder.name}/preamble: {{path: CLAUDE.md}}\n",
            )

    status = room.main(
        ["--agentihooks", str(ROOT), "--bundle", str(bundle), "--linked", launch, "--home", str(tmp_path / "new/home")]
    )

    line = capsys.readouterr().out
    if left_out:
        assert (status, line) == (
            1,
            f"::error::The master persona compiled without {left_out}, so its count is not the count of a master "
            "launch.\n",
        )
    else:
        assert status == 0, line
        assert int(line.split()[5]) < render.START_CEILING


def test_the_gate_refuses_a_home_that_exists(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    with pytest.raises(FileExistsError):
        room.main(["--agentihooks", str(ROOT), "--bundle", str(tmp_path / "bundle"), "--home", str(home)])

    assert list(home.iterdir()) == []


def test_the_renderer_is_run_once_in_the_checkout_and_its_output_read_as_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, "persona", "")

    monkeypatch.setattr(subprocess, "run", run)

    assert room.compiled(tmp_path / "head", tmp_path / "scratch", {"PATH": "bin"}) == "persona"

    renderer = [sys.executable, "-m", "scripts.profiles.render", "persona", "master"]
    options = {"cwd": tmp_path / "head", "env": {"PATH": "bin"}, "capture_output": True, "encoding": "utf-8"}
    assert calls == [([*renderer, "--scratch", str(tmp_path / "scratch")], options)]


def test_the_gate_compiles_the_given_checkout_with_a_scratch_folder_under_its_new_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[tuple[Path, Path, dict[str, str]]] = []

    def compiled(agentihooks: Path, scratch: Path, environ: Mapping[str, str]) -> str:
        seen.append((agentihooks, scratch, dict(environ)))
        return MARKS

    monkeypatch.setattr(room, "compiled", compiled)
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "engineer")
    monkeypatch.chdir(tmp_path)
    here = Path.cwd()
    home = here / "new/home"

    assert room.main(["--agentihooks", "head", "--bundle", "bundle", "--home", "new/home"]) == 0

    assert capsys.readouterr().out == (
        f"the master persona compiles to {len(MARKS)} characters and keeps {150_000 - len(MARKS)} of room under "
        "150000\n"
    )
    assert seen == [(here / "head", home / "scratch", room.environment(home, here / "bundle", os.environ))]
    assert json.loads((home / "state.json").read_text()) == {"linked_profiles": []}


@pytest.mark.parametrize("missing", ["--agentihooks", "--bundle", "--home"])
def test_the_gate_needs_its_checkout_its_bundle_and_its_home(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    given = {"--agentihooks": str(ROOT), "--bundle": str(tmp_path / "bundle"), "--home": str(tmp_path / "home")}
    arguments = [part for option, value in given.items() if option != missing for part in (option, value)]

    with pytest.raises(SystemExit) as refused:
        room.main(arguments)

    assert refused.value.code == 2
    assert f"the following arguments are required: {missing}\n" in capsys.readouterr().err
    assert not (tmp_path / "home").exists()


def test_the_gate_explains_itself_and_each_of_its_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "200")

    with pytest.raises(SystemExit) as shown:
        room.main(["--help"])

    assert shown.value.code == 0
    printed = " ".join(capsys.readouterr().out.split())
    assert "Hold the compiled master persona to its room under the ceiling. options:" in printed
    assert "--agentihooks AGENTIHOOKS The checkout whose master role is compiled --bundle" in printed
    assert "--bundle BUNDLE The bundle the persona compiles with --linked" in printed
    assert "--linked LINKED A linked profile, NAME=PATH --home" in printed
    assert printed.endswith("--home HOME A new folder for the compiler's home")


@pytest.mark.feature("master-golden-rules")
def test_lint_actions_reads_bundle_dev_with_the_app_token_before_it_measures() -> None:
    steps = _steps()
    token = next(step for step in steps if step.get("id") == "app-token")
    checkout = next(step for step in steps if step.get("id") == "bundle-checkout")
    kernel = _step("Check out kernel marker vector authority")
    check = _step(CHECK)

    assert token["with"]["repositories"] == "antoncore,agentihooks-bundle"
    assert token["with"]["permission-contents"] == "read"
    assert set(checkout) == {"name", "id", "if", "env", "run"}
    assert checkout["if"] == "${{ !cancelled() && steps.app-token.outcome == 'success' }}"
    assert checkout["env"] == {
        "GH_TOKEN": "${{ steps.app-token.outputs.token }}",
        "REPOSITORY": "the-cloud-clockwork/agentihooks-bundle",
        "REF": "dev",
    }
    assert checkout["run"].splitlines() == [
        "set -euo pipefail",
        'mkdir "$RUNNER_TEMP/bundle"',
        'names=$(gh api "repos/$REPOSITORY/tarball/$REF" | tar -xzv --strip-components=1 -C "$RUNNER_TEMP/bundle")',
        "root=${names%%/*}",
        "revision=${root##*-}",
        '[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::The archive of $REPOSITORY names no commit."; exit 1; }',
        'echo "revision=$revision" >> "$GITHUB_OUTPUT"',
    ]
    assert kernel["with"]["path"] == ".marker-kernel"
    assert max(steps.index(token), steps.index(kernel)) < steps.index(checkout) < steps.index(check)


@pytest.mark.feature("master-golden-rules")
def test_lint_actions_measures_the_head_with_the_grader_copy_of_the_gate() -> None:
    check = _step(CHECK)

    assert set(check) == {"name", "if", "run"}
    assert check["if"] == "${{ !cancelled() }}"
    assert check["run"].splitlines() == [
        'if [[ -f "$RUNNER_TEMP/grader/scripts/ci_persona_room.py" ]]; then',
        '  cd "$RUNNER_TEMP/grader"',
        "fi",
        'python -m scripts.ci_persona_room --agentihooks "$GITHUB_WORKSPACE" --bundle "$RUNNER_TEMP/bundle" '
        '--linked "brain=$GITHUB_WORKSPACE/.marker-kernel/agentibrain/profiles/brain" '
        '--home "$RUNNER_TEMP/persona-home"',
    ]


@pytest.mark.parametrize(("graded", "ran"), [(True, "grader"), (False, "head")])
def test_the_gate_step_runs_the_grader_copy_and_the_head_copy_only_while_the_grader_has_none(
    tmp_path: Path, graded: bool, ran: str
) -> None:
    grader = tmp_path / "runner/grader"
    grader.mkdir(parents=True)
    for root, name in ((tmp_path, "head"), (grader, "grader")):
        if name == "head" or graded:
            _write(root / "scripts/__init__.py", "")
            source = f"import sys\nfrom pathlib import Path\nPath({str(tmp_path / 'ran')!r}).write_text({name!r} + ' ' + ' '.join(sys.argv[1:]))\n"
            _write(root / "scripts/ci_persona_room.py", source)
    env = dict(os.environ, RUNNER_TEMP=str(tmp_path / "runner"), GITHUB_WORKSPACE=str(tmp_path), PYTHONSAFEPATH="")

    done = subprocess.run(
        ["bash", "-e", "-c", _step(CHECK)["run"]], cwd=tmp_path, env=env, capture_output=True, text=True, check=False
    )

    assert done.returncode == 0, done.stderr
    assert (tmp_path / "ran").read_text() == (
        f"{ran} --agentihooks {tmp_path} --bundle {tmp_path}/runner/bundle "
        f"--linked brain={tmp_path}/.marker-kernel/agentibrain/profiles/brain --home {tmp_path}/runner/persona-home"
    )
