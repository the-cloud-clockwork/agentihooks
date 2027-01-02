"""A landing of scripts that only GitHub workflows start closes on its commit and a green job that ran them."""

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_test_plan
from scripts.swarm import ci_only_sources, fresh_proof, merge_queue, store
from scripts.swarm.store import SwarmError
from tests.store_double import StoreDouble
from tests.swarm import landed_scripts
from tests.swarm.landed_scripts import SHA, GitHub, checkout, step_of

COMMIT = f"https://github.com/{fresh_proof.PACKAGE}/commit/{SHA}"
NAMED = "registered fresh session check"
PROVE = "docker/ci-docker/prove"
ROUNDS, MANY = f"{PROVE}/large-image-rounds.sh", f"{PROVE}/many-files.sh"
DRILL, STARTER = "scripts/packaging/failover_drill.py", "scripts/packaging/workstation-failover-drill.sh"
HOST = "tests/integration/workstation_failover/host.py"
SCRIPT, HELPER, ORPHAN = "ci/proof.sh", "ci/lib/check.py", "ci/orphan.sh"
STEP = "Prove it"
LEFT = "collected.json"
WORKFLOW = f"""
on: {{push: {{branches: [dev]}}}}
jobs:
  check:
    steps:
      - name: Read what another checkout holds
        run: python "$RUNNER_TEMP/grader/scripts/absent.py" --glob 'tests/*.py'
      - name: {STEP}
        run: bash ci/proof.sh
"""


@pytest.fixture(scope="module")
def dev() -> dict[str, str]:
    return checkout()


@pytest.fixture
def small() -> dict[str, str]:
    return {
        "pyproject.toml": '[project.scripts]\napp = "runtime:main"\n',
        "runtime.py": "def main():\n    return None\n",
        ".github/workflows/check.yml": WORKFLOW,
        SCRIPT: 'here=$(dirname "$0")\npython "$here/lib/check.py" "$1"\n',
        HELPER: "value = 1\n",
        ORPHAN: 'echo "$1"\n',
    }


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """A store that keeps a verdict from one call to the next, as a real close has."""
    client = StoreDouble()

    def shared() -> StoreDouble:
        return client

    monkeypatch.setattr(store, "shared_client", shared)


def answered(monkeypatch: pytest.MonkeyPatch, github: GitHub, *changed: str) -> GitHub:
    github.changed = list(changed)

    def unloaded(*args: Any) -> bool:
        return False

    def record(*args: Any) -> None:
        return None

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return github.download(reader, path, deadline=deadline)

    monkeypatch.setattr(fresh_proof, "_read", github.read)
    monkeypatch.setattr(fresh_proof, "_unloaded", unloaded)
    monkeypatch.setattr(ci_test_plan, "find_record", record)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    return github


def unmarked() -> str:
    return fresh_proof.unmarked({"id": "t1", "change": "diagnostic", "pr_url": COMMIT})


def marked() -> str:
    return fresh_proof.require(None, "sw", {"id": "t1", "change": "fix", "pr_url": COMMIT})


def image(sources: dict[str, str]) -> GitHub:
    steps = [step_of("ci-docker-image.yml", name) for name in ("large-image-rounds.sh", "own-disk.sh")]
    return GitHub(sources, "ci-docker-image.yml", "image", *steps)


def smoke(sources: dict[str, str]) -> GitHub:
    return GitHub(sources, "test.yml", "swarm-image / smoke", step_of("swarm-smoke.yml", STARTER))


def probe(sources: dict[str, str]) -> GitHub:
    return GitHub(sources, "check.yml", "check", STEP)


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_an_unrelated_folder_word_does_not_parse_the_source(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    target = "ci/proof.sh"
    sources = {**small, "service.py": "LABEL = 'ci'\n"}
    parsed: list[str] = []
    original = ci_only_sources.ast.parse

    def measured(source: str, *args: Any, **kwargs: Any) -> Any:
        parsed.append(source)
        return original(source, *args, **kwargs)

    monkeypatch.setattr(ci_only_sources.ast, "parse", measured)
    tree = ci_only_sources.Tree(frozenset(sources), sources)
    assert not isinstance(tree.place(target), ci_only_sources.Held)
    assert sources["service.py"] not in parsed


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_a_chain_of_scripts_reads_each_action_and_each_command_once(monkeypatch: pytest.MonkeyPatch) -> None:
    action, command = "runs: {using: composite, steps: [{run: echo tidy}]}\n", "python ci/three.py"
    sources = {
        ".github/workflows/check.yml": WORKFLOW.replace("bash ci/proof.sh", command),
        ".github/actions/tidy/action.yml": action,
        "ci/one.py": "value = 1\n",
        "ci/two.py": "COMMAND = ['python', 'ci/one.py']\n",
        "ci/three.py": "COMMAND = ['python', 'ci/two.py']\n",
    }
    read: list[str] = []

    def counted(original: Callable[[str], Any]) -> Callable[[str], Any]:
        def measured(text: str) -> Any:
            read.append(text)
            return original(text)

        return measured

    for name in ("_load", "_started", "_lists_own_folder"):
        monkeypatch.setattr(ci_only_sources, name, counted(getattr(ci_only_sources, name)))
    placed = ci_only_sources.Tree(frozenset(sources), sources).place("ci/one.py")
    assert placed == {ci_only_sources.Step(".github/workflows/check.yml", "check", STEP)}
    assert [read.count(text) for text in (action, "echo tidy", command, sources["ci/one.py"])] == [1, 1, 1, 1]


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize("path", [".github/scripts/lock-ci-tools.sh", "scripts/process_launch_inventory.py"])
def test_a_service_listing_child_folders_does_not_name_their_parent_scripts(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    service = Path(__file__).resolve().parents[2] / "scripts/swarm_ledger/server_code.py"
    sources = {
        **small,
        path: "value = 1\n",
        "scripts/swarm_ledger/server_code.py": service.read_text(),
        ".github/workflows/check.yml": WORKFLOW.replace(SCRIPT, path),
    }
    answered(monkeypatch, probe(sources), path)
    assert unmarked() == ""
    assert marked() == ""


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize(
    ("path", "text", "held"),
    [
        ("scripts/probe.py", "FOLDER = ROOT / 'scripts'\nfound = list(FOLDER.iterdir())\n", True),
        (".github/scripts/probe.py", "FOLDER = ROOT / 'scripts'\nfound = list(FOLDER.iterdir())\n", False),
        (".github/scripts/probe.py", "found = list((ROOT / '.github' / 'scripts').iterdir())\n", True),
        ("scripts/probe.py", "found = list((ROOT / '.github' / 'scripts').iterdir())\n", False),
        ("scripts/child/probe.py", "FOLDER = ROOT / 'scripts' / 'child'\nfound = list(FOLDER.iterdir())\n", True),
        ("scripts/probe.py", "FOLDER = ROOT / 'scripts' / 'child'\nfound = list(FOLDER.iterdir())\n", False),
        ("scripts/probe.py", "found = run(ROOT / 'scripts' / name)\n", True),
        (
            "scripts/probe.py",
            "found = [run(ROOT / 'scripts' / name) for name in ('child', 'other') for name in configured_names]\n",
            True,
        ),
        (
            "scripts/probe.py",
            "found = [[run(ROOT / 'scripts' / name) for name in configured_names] for name in ('child', 'other')]\n",
            True,
        ),
        (
            "scripts/probe.py",
            "found = [run(ROOT / 'scripts' / name) for name in ('child', 'other') for name, value in configured_names]\n",
            True,
        ),
        (".github/scripts/probe.py", "found = run(ROOT / name / 'scripts' / file)\n", True),
        (".github/scripts/probe.py", "found = run(ROOT / 'scripts' / name)\n", False),
        (".github/scripts/probe.py", "found = run(ROOT / '.github' / 'scripts' / f'{name}.py')\n", True),
        ("scripts/probe.py", "found = run(ROOT / 'scripts' / f'{name}.py')\n", True),
        ("scripts/probe.py", "found = [run(ROOT / 'scripts' / name) for name in ('probe.py', 'other.py')]\n", True),
        (
            "scripts/child/probe.py",
            "FOLDERS = [ROOT / 'scripts' / name for name in ('child', 'other')]\nfound = [p for f in FOLDERS for p in f.iterdir()]\n",
            True,
        ),
    ],
)
def test_folder_loaders_keep_their_full_scope(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, path: str, text: str, held: bool
) -> None:
    sources = {
        **small,
        path: "value = 1\n",
        "service.py": text,
        ".github/workflows/check.yml": WORKFLOW.replace(SCRIPT, path),
    }
    answered(monkeypatch, probe(sources), path)
    refusals = (marked(),) if path.startswith(".github/") else (unmarked(), marked())
    for refusal in refusals:
        if held:
            assert NAMED in refusal and path in refusal and "service.py" in refusal
        else:
            assert refusal == ""


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_two_proof_scripts_of_the_image_close_on_the_job_that_ran_them(
    dev: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    answered(monkeypatch, image(dev), ROUNDS, MANY, "changelog.d/a.md")
    assert unmarked() == ""
    assert marked() == ""


def without_python_consumers_for_ci(sources: dict[str, str], target: str) -> dict[str, str]:
    from scripts.swarm import ci_only_sources

    tree = ci_only_sources.Tree(frozenset(sources), sources)
    return {
        name: text
        for name, text in sources.items()
        if name == target or not (name.endswith(".py") and tree.names(target, name, text))
    }


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_failover_drill_closes_on_the_smoke_job_of_a_gate_red_for_another_job(
    dev: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    landed = without_python_consumers_for_ci(dev, DRILL)
    answered(monkeypatch, smoke(landed), DRILL, HOST)
    assert unmarked() == ""


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_the_launch_inventory_names_another_ci_script_without_starting_it(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    inventory = json.dumps({f"{HELPER}:main:subprocess.run:1": "bounded-child"})
    answered(monkeypatch, probe({**small, "scripts/process_launches.json": inventory}), SCRIPT, HELPER)
    assert (unmarked(), marked()) == ("", "")


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_reader_classification_stops_after_a_real_runtime_consumer_is_proven(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import ci_only_sources

    texts = {
        SCRIPT: "echo proof\n",
        "runtime.json": json.dumps({"command": SCRIPT}),
        "unrelated.py": "value = 1\n",
    }
    tree = ci_only_sources.Tree(frozenset(texts), texts)
    seen: list[str] = []
    original = ci_only_sources.Tree.names

    def names(self: ci_only_sources.Tree, target: str, where: str, text: str) -> bool:
        seen.append(where)
        return original(self, target, where, text)

    monkeypatch.setattr(ci_only_sources.Tree, "names", names)
    assert tree.place(SCRIPT) == ci_only_sources.Held(SCRIPT, "it is also named in runtime.json")
    assert seen == ["runtime.json"]


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.usefixtures("kept")
def test_a_script_a_session_check_also_loads_is_refused_by_name_and_it_alone(
    dev: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = answered(monkeypatch, image(dev), ROUNDS, DRILL)
    for refusal in (unmarked(), marked()):
        assert NAMED in refusal and DRILL in refusal
        assert ROUNDS not in refusal
    assert github.archives == 1


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_a_script_nobody_starts_is_refused_by_name_and_holds_no_other(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = answered(monkeypatch, probe(small), SCRIPT, HELPER, ORPHAN)
    for refusal in (unmarked(), marked()):
        assert NAMED in refusal and ORPHAN in refusal
        assert SCRIPT not in refusal and HELPER not in refusal
    github.changed = [SCRIPT, HELPER]
    assert (unmarked(), marked()) == ("", "")


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("runtime.py", "from ci.lib import check\n"),
        ("runtime.py", "def main():\n    import ci.lib.check as probe\n"),
        ("runtime.py", "import importlib\n\n\ndef main(name):\n    return importlib.import_module(f'ci.lib.{name}')\n"),
        (
            "runtime.py",
            "import importlib\nNAMES = ['check']\nfound = [importlib.import_module('ci.lib.' + n) for n in NAMES]\n",
        ),
        ("runtime.py", "import pkgutil\nfrom ci import lib\nfound = list(pkgutil.iter_modules(lib.__path__))\n"),
        ("runtime.py", "from .. import absent\nfrom ci.lib import check\n"),
        ("runtime.py", "FOLDER = ROOT / 'ci' / 'lib'\nfound = [load(path) for path in FOLDER.glob('*.py')]\n"),
        ("runtime.py", "def main(name):\n    return run(ROOT / 'ci' / 'lib' / f'{name}.py')\n"),
        ("ci/lib/loader.py", "from . import check\n"),
        ("hooks/guard.py", "COMMAND = ['python', 'ci/lib/check.py']\n"),
        ("deploy/run.sh", 'for one in "$ROOT"/ci/lib/*.py; do python "$one"; done\n'),
        ("deploy/run.sh", 'python "$ROOT/lib/check.py"\n'),
        ("Dockerfile", 'CMD ["python", "/app/ci/lib/check.py"]\n'),
        ("deploy/chart.yaml", "command: [python, -m, ci.lib.check]\n"),
        ("deploy/process_launches.json", '{"command": ["python", "ci/lib/check.py"]}\n'),
        ("scripts/process_launches.json.extra", '{"command": ["python", "ci/lib/check.py"]}\n'),
        ("profiles/engineer/skills/probe/SKILL.md", "Run `python ci/lib/check.py`.\n"),
        ("pyproject.toml", '[project.scripts]\napp = "ci.lib.check:main"\n'),
    ],
)
def test_a_file_an_agent_a_hive_or_a_session_also_runs_needs_its_check(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, path: str, text: str
) -> None:
    answered(monkeypatch, probe({**small, path: text}), SCRIPT, HELPER)
    for refusal in (unmarked(), marked()):
        assert NAMED in refusal and HELPER in refusal and path in refusal


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("runtime.py", "import importlib\n\n\ndef main(name):\n    return importlib.import_module(f'steps.{name}')\n"),
        ("runtime.py", "LABEL = 'check'\n"),
        ("deploy/Dockerfile", "COPY <<'SCRIPT' /usr/local/bin/check.py\nSCRIPT\nENTRYPOINT [\"check.py\"]\n"),
        ("deploy/check.py", "value = 2\n"),
        ("deploy/run.sh", "sha256sum -c ci/lib/check.py.sha256\n"),
        ("docs/ci.md", "The job runs ci/lib/check.py.\n"),
        ("tests/test_probe.py", "from ci.lib import check\n"),
    ],
)
def test_a_text_that_starts_something_else_does_not_hold_the_script(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, path: str, text: str
) -> None:
    answered(monkeypatch, probe({**small, path: text}), HELPER)
    assert (unmarked(), marked()) == ("", "")


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize(
    "broken",
    [
        {"job": {"conclusion": "failure"}},
        {"step": {"conclusion": "skipped"}},
        {"step": {"conclusion": "failure"}},
        {"step": {"name": "Another step"}},
        {"job": {"name": "other / check"}},
        {"run": {"head_branch": "feature"}},
        {"run": {"status": "in_progress"}},
        {"run": {"conclusion": "cancelled"}},
        {"comparison": "behind"},
        {"comparison": "diverged"},
    ],
)
def test_a_script_no_green_job_ran_after_its_landing_waits_for_one(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, broken: dict[str, Any]
) -> None:
    github = answered(monkeypatch, probe(small), SCRIPT)
    github.jobs[0].update(broken.get("job", {}))
    github.jobs[0]["steps"][0].update(broken.get("step", {}))
    github.run.update(broken.get("run", {}))
    github.comparison = broken.get("comparison", "ahead")
    for refusal in (unmarked(), marked()):
        assert "green" in refusal and SCRIPT in refusal and NAMED not in refusal


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize("allowed", ["step", "job"])
def test_a_step_that_may_fail_proves_nothing(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, allowed: str
) -> None:
    line = "        run: bash ci/proof.sh\n" if allowed == "step" else "  check:\n"
    pad = "        " if allowed == "step" else "    "
    small[".github/workflows/check.yml"] = WORKFLOW.replace(line, f"{line}{pad}continue-on-error: true\n")
    answered(monkeypatch, probe(small), SCRIPT)
    assert unmarked() != "" and marked() != ""


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize(
    "command",
    [
        "shellcheck ci/proof.sh",
        "'[[ -f ci/proof.sh ]]'",
        "cat ci/proof.sh",
        "cp ci/proof.sh other/proof.sh",
        "python -m ruff check ci/proof.sh",
        "bash -n ci/proof.sh",
        "bash ci/proof.sh || true",
        "echo ci/proof.sh",
    ],
)
def test_a_step_that_only_reads_a_script_or_passes_over_its_failure_starts_nothing(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    small[".github/workflows/check.yml"] = WORKFLOW.replace("bash ci/proof.sh", command)
    answered(monkeypatch, probe(small), SCRIPT)
    for refusal in (unmarked(), marked()):
        assert NAMED in refusal and SCRIPT in refusal


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize(
    "command",
    [
        "timeout 60 bash ci/proof.sh",
        "MODE=fast ./ci/proof.sh",
        'echo "tag=$(bash ci/proof.sh)" >> "$GITHUB_OUTPUT"',
        "bash ci/each.sh ci/proof.sh",
    ],
)
def test_a_step_that_starts_a_script_in_another_form_counts(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    small[".github/workflows/check.yml"] = WORKFLOW.replace("run: bash ci/proof.sh", f"run: |\n          {command}")
    answered(monkeypatch, probe(small), SCRIPT)
    assert (unmarked(), marked()) == ("", "")


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_a_script_its_starter_only_reads_is_started_by_nobody(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    small[SCRIPT] = 'cat "$(dirname "$0")/lib/check.py"\n'
    answered(monkeypatch, probe(small), HELPER)
    assert NAMED in unmarked() and NAMED in marked()


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.parametrize("through", ["action", "script", "called", "matrix"])
def test_a_script_is_traced_through_what_github_puts_between_it_and_the_job(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch, through: str
) -> None:
    path, github = ".github/workflows/check.yml", probe(small)
    if through == "action":
        small[path] = WORKFLOW.replace("run: bash ci/proof.sh", "uses: ./.github/actions/prove")
        small[".github/actions/prove/action.yml"] = "runs: {using: composite, steps: [{run: bash ci/proof.sh}]}\n"
    elif through == "script":
        small[path] = WORKFLOW.replace("bash ci/proof.sh", "bash .github/scripts/prove.sh")
        small[".github/scripts/prove.sh"] = 'bash "$GITHUB_WORKSPACE/ci/proof.sh"\n'
    elif through == "called":
        small[path] = WORKFLOW.replace("on: {push: {branches: [dev]}}", "on: {workflow_call: }")
        small[".github/workflows/gate.yml"] = (
            "on: {workflow_dispatch: }\njobs: {smoke: {uses: ./.github/workflows/check.yml}}\n"
        )
        github.workflow, github.jobs[0]["name"] = "gate.yml", "smoke / check"
    else:
        small[path] = WORKFLOW.replace("  check:\n", "  check:\n    name: check ${{ matrix.size }}\n")
        github.jobs[0]["name"] = "check large"
    answered(monkeypatch, github, SCRIPT)
    assert (unmarked(), marked()) == ("", "")


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_a_tree_github_did_not_return_whole_places_nothing(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = answered(monkeypatch, probe(small), SCRIPT)
    github.truncated = True
    assert NAMED in unmarked() and NAMED in marked()


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_a_github_that_does_not_answer_keeps_the_task_open_and_closes_it_later(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = answered(monkeypatch, probe(small), SCRIPT)
    github.gone = True
    with pytest.raises(SwarmError, match="could not read what"):
        unmarked()
    assert marked() != ""
    github.gone = False
    assert (unmarked(), marked()) == ("", "")


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
@pytest.mark.usefixtures("kept")
def test_a_landed_tree_is_read_once(small: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    github = answered(monkeypatch, probe(small), SCRIPT)
    github.comparison = "behind"
    assert "green" in unmarked()
    github.comparison = "ahead"
    assert (unmarked(), marked()) == ("", "")
    assert github.archives == 1


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_an_archive_that_lacks_a_listed_file_judges_nothing(
    small: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    github = answered(monkeypatch, probe(small), SCRIPT)
    github.unlisted = ["runtime.py"]
    with pytest.raises(SwarmError, match="could not read what"):
        unmarked()
    assert marked() != ""


@pytest.mark.feature("ci-script-fix-closes-on-its-job")
def test_a_file_a_job_left_in_the_checkout_is_no_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracked = {"pyproject.toml": "", "scripts/run.sh": "bash ci/proof.sh\n", ".github/workflows/check.yml": WORKFLOW}
    left = {LEFT: json.dumps([SCRIPT]), "scripts/left.json": json.dumps([SCRIPT])}
    for name, text in {**tracked, **left}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", *tracked], cwd=tmp_path, check=True)
    monkeypatch.setattr(landed_scripts, "ROOT", tmp_path)
    assert checkout() == tracked
