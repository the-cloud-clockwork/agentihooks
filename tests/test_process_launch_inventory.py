from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType

import pytest


def inventory() -> ModuleType:
    return importlib.import_module("scripts.process_launch_inventory")


def source(root: Path, text: str, suffix: str = ".py") -> None:
    folder = root / "scripts"
    folder.mkdir(exist_ok=True)
    (folder / f"example{suffix}").write_text(text)


@pytest.mark.feature("owned-launch-inventory")
@pytest.mark.parametrize(
    "start",
    [
        "import subprocess\nsubprocess.Popen(['child'])\n",
        "import subprocess as sp\nsp.Popen(['child'])\n",
        "from subprocess import Popen as start\nstart(['child'])\n",
        "import asyncio\nasyncio.create_subprocess_exec('child')\n",
        "import os\nos.fork()\n",
        "def launch(deps):\n    deps.popen(['child'])\n",
        "import subprocess\nstart = subprocess.Popen\nstart(['child'])\n",
        "import subprocess\ndef launch(start=subprocess.Popen):\n    start(['child'])\n",
    ],
)
def test_new_launch_site_fails_even_when_imported_through_an_alias(tmp_path: Path, start: str) -> None:
    source(tmp_path, start)
    errors = inventory().check(tmp_path, {})
    assert len(errors) == 1 and "unlisted launch" in errors[0]


@pytest.mark.feature("owned-launch-inventory")
def test_registered_site_requires_a_known_policy_kind(tmp_path: Path) -> None:
    source(tmp_path, "from subprocess import Popen\nPopen(['child'])\n")
    sites = inventory().collect(tmp_path)
    assert len(sites) == 1
    key = sites[0].key
    assert "unknown kind" in inventory().check(tmp_path, {key: "unlisted-kind"})[0]
    assert inventory().check(tmp_path, {key: "hook-helper"}) == []


@pytest.mark.feature("owned-launch-inventory")
def test_second_launch_in_a_registered_function_is_also_checked(tmp_path: Path) -> None:
    source(tmp_path, "import subprocess\ndef start():\n    subprocess.Popen(['one'])\n")
    first = inventory().collect(tmp_path)[0].key
    source(tmp_path, "import subprocess\ndef start():\n    subprocess.Popen(['one'])\n    subprocess.Popen(['two'])\n")
    errors = inventory().check(tmp_path, {first: "hook-helper"})
    assert len(errors) == 1 and "unlisted launch" in errors[0]


@pytest.mark.feature("owned-launch-inventory")
def test_removed_launch_site_cannot_stay_in_the_inventory(tmp_path: Path) -> None:
    source(tmp_path, "import subprocess\nsubprocess.Popen(['child'])\n")
    key = inventory().collect(tmp_path)[0].key
    source(tmp_path, "value = 1\n")
    assert "stale launch" in inventory().check(tmp_path, {key: "hook-helper"})[0]


@pytest.mark.feature("owned-launch-inventory")
def test_synchronous_subprocess_has_the_explicit_bounded_child_policy(tmp_path: Path) -> None:
    source(tmp_path, "import subprocess\nsubprocess.run(['child'], timeout=30, check=True)\n")
    sites = inventory().collect(tmp_path)
    assert len(sites) == 1 and sites[0].bounded
    assert inventory().check(tmp_path, {}) == []


@pytest.mark.feature("owned-launch-inventory")
@pytest.mark.parametrize("operation", sorted(inventory().ASYNC | inventory().SYNC | {"scripts.mcp_client.connect"}))
def test_every_known_start_is_found_through_an_alias(tmp_path: Path, operation: str) -> None:
    module, _, name = operation.rpartition(".")
    source(tmp_path, f"from {module} import {name} as start\nstart('child')\n")
    [site] = inventory().collect(tmp_path)
    assert site.key == f"scripts/example.py:<module>:{operation}:1"


@pytest.mark.feature("owned-launch-inventory")
def test_a_source_that_names_no_start_is_not_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source(tmp_path, "import subprocess\nsubprocess.Popen(['child'])\n")
    (tmp_path / "scripts" / "quiet.py").write_text("value = 1\n")
    visited: list[str] = []
    starts = inventory().Starts

    def watched(path: str, may_detach: bool) -> object:
        visited.append(path)
        return starts(path, may_detach)

    monkeypatch.setattr(inventory(), "Starts", watched)
    assert len(inventory().collect(tmp_path)) == 1
    assert visited == ["scripts/example.py"]


@pytest.mark.feature("owned-launch-inventory")
def test_one_named_file_is_scanned_alone(tmp_path: Path) -> None:
    source(tmp_path, "import subprocess\nsubprocess.Popen(['child'])\n")
    (tmp_path / "scripts" / "broken.py").write_text("subprocess.Popen(\n")
    [site] = inventory().python_starts(tmp_path, "scripts/example.py")
    assert site.key == "scripts/example.py:<module>:subprocess.Popen:1"


@pytest.mark.feature("owned-launch-inventory")
@pytest.mark.parametrize(("session", "looks"), [("", 0), (", start_new_session=True", 1)])
def test_a_recorder_is_looked_for_only_where_a_start_detaches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, session: str, looks: int
) -> None:
    source(tmp_path, f"import subprocess\ndef go():\n    subprocess.Popen(['child']{session})\n")
    looked: list[object] = []

    def records(_: object, node: object) -> bool:
        looked.append(node)
        return False

    monkeypatch.setattr(inventory().Starts, "records", records)
    [site] = inventory().collect(tmp_path)
    assert len(looked) == looks and site.unrecorded is bool(looks)


@pytest.mark.feature("owned-launch-inventory")
@pytest.mark.parametrize(
    "text",
    [
        "value = f'{Popen([1])}'\n",
        "value = lambda: Popen([1])\n",
        "value = [Popen([1]) for _ in range(2)]\n",
        "value = {'one': (1, Popen([1]))}['one']\n",
        "value = Popen([1]).stdout\n",
        "@Popen([1])\ndef go(): pass\n",
        "def go(value=Popen([1])): pass\n",
        "match 1:\n    case 1 if Popen([1]):\n        pass\n",
    ],
)
def test_a_start_inside_any_expression_is_found(tmp_path: Path, text: str) -> None:
    source(tmp_path, "from subprocess import Popen\n" + text)
    assert len(inventory().collect(tmp_path)) == 1


@pytest.mark.feature("owned-launch-inventory")
@pytest.mark.parametrize("start", ["python -m child &\n", "docker run image\n", "tmux new-session -d\n"])
def test_shell_background_container_and_session_starts_require_classification(tmp_path: Path, start: str) -> None:
    source(tmp_path, "#!/usr/bin/env bash\nset -euo pipefail\n" + start, ".sh")
    errors = inventory().check(tmp_path, {})
    assert errors and all("unlisted launch" in error for error in errors)


@pytest.mark.feature("owned-launch-inventory")
def test_repository_launch_inventory_is_complete_and_registered_in_prepush(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import ci_prepush

    root = Path(__file__).resolve().parents[1]
    assert inventory().check(root, inventory().load(root)) == []
    monkeypatch.setattr(ci_prepush, "_redis", lambda: None)
    monkeypatch.setattr(ci_prepush.hold_expiry, "live", lambda *_: True)
    steps = ci_prepush.launch_inventory_step(root)
    assert any("scripts.process_launch_inventory" in command for _, command in steps)


@pytest.mark.feature("owned-launch-inventory")
@pytest.mark.parametrize(
    "text",
    [
        'curl "https://example.invalid/path?one=1&two=2"\n',
        'value="$(gh api "repos/x?one=1&two=2")"\n',
        "value=$((7 & 3))\n",
        'printf "%s" "one&two"\n',
        "cat <<'TEXT'\nthis isn't a command & nothing starts\nTEXT\n",
    ],
)
def test_shell_data_and_arithmetic_are_not_background_launches(tmp_path: Path, text: str) -> None:
    source(tmp_path, "#!/usr/bin/env bash\nset -euo pipefail\n" + text, ".sh")
    assert inventory().check(tmp_path, {}) == []


@pytest.mark.feature("owned-launch-inventory")
def test_retired_local_inventory_step_does_not_change_the_ci_inventory_contract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import ci_prepush

    folder = tmp_path / "scripts"
    folder.mkdir()
    (folder / "process_launch_inventory.py").write_text("")
    monkeypatch.setattr(ci_prepush, "_redis", lambda: None)
    monkeypatch.setattr(ci_prepush.hold_expiry, "live", lambda *_: False)
    assert ci_prepush.launch_inventory_step(tmp_path) == []
    source(tmp_path, "import subprocess\nsubprocess.Popen(['child'])\n")
    assert "unlisted launch" in inventory().check(tmp_path, {})[0]
