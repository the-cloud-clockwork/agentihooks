import fcntl
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import sandbox, venvs
from tests.ci_lab import editable_head

DIGEST = "a" * 64
OTHER = "b" * 64
LOCK = ".github/test-requirements.lock"
EXCLUDES = ".github/test-excludes.txt"
UV = """
import json, os, pathlib, subprocess, sys, time
config = json.loads(pathlib.Path(sys.argv[0]).with_name("uv.json").read_text())
hook = "import json, os; print(json.dumps(dict(os.environ)))"
seen = subprocess.run([sys.executable, "-c", hook], capture_output=True, text=True, check=True).stdout
with open(config["record"], "a") as record:
    record.write(json.dumps({"argv": sys.argv[1:], "cwd": os.getcwd(), "env": json.loads(seen)}) + "\\n")
for _ in range(200):
    if not config["hold"] or os.path.exists(config["hold"]):
        break
    time.sleep(0.05)
time.sleep(config["sleep"])
if sys.argv[1] == "venv":
    pathlib.Path(sys.argv[-1]).mkdir(parents=True, exist_ok=True)
code = config["code"] if config["step"] in ("", sys.argv[1]) else 0
print("uv answered", code)
sys.exit(code)
"""


@dataclass(frozen=True)
class Uv:
    folder: Path
    record: Path

    def answer(self, code: int = 0, sleep: float = 0.0, hold: Path | None = None, step: str = "") -> None:
        config = {"record": str(self.record), "code": code, "sleep": sleep, "hold": "" if hold is None else str(hold)}
        (self.folder / "uv.json").write_text(json.dumps({**config, "step": step}))

    def seen(self) -> list[dict[str, Any]]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()]


@pytest.fixture
def uv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Uv:
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "uv"
    script.write_text(f"#!{sys.executable}\n{UV}")
    script.chmod(0o755)
    bwrap = folder / "bwrap"
    bwrap.write_text("#!/bin/sh\nexit 97\n")
    bwrap.chmod(0o755)
    fake = Uv(folder, tmp_path / "record.jsonl")
    fake.answer()
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CI_LAB_HOST_SECRET", "leak")
    return fake


def _build(whitelist: dict[str, str] | None = None, timeout: float = 30.0) -> venvs.Build:
    ports = sandbox.PortAllocator(first=20000, last=20099, width=100)
    return venvs.Build(ports, {"KEEP": "1"} if whitelist is None else whitelist, timeout)


def _tree(tmp_path: Path, name: str = "tree") -> Path:
    tree = tmp_path / name
    tree.mkdir()
    return tree


def _baked(tmp_path: Path, digest: str | None) -> Path:
    baked = tmp_path / "baked"
    baked.mkdir()
    if digest is not None:
        (baked / "lockfile.sha256").write_text(f"{digest}\n")
    return baked


def _built(tree: Path, venv: Path) -> list[dict[str, object]]:
    install = ["--constraint", str(tree / LOCK), "--excludes", str(tree / EXCLUDES), "-r", str(tree / "pyproject.toml")]
    steps = (
        ["venv", "--clear", "--python", sys.executable, str(venv)],
        ["pip", "install", "--python", str(venv / "bin" / "python"), *install, "--extra", "dev", "--extra", "all"],
    )
    return [{"argv": argv, "cwd": str(tree.resolve())} for argv in steps]


def _call(seen: dict[str, Any]) -> dict[str, object]:
    return {"argv": seen["argv"], "cwd": seen["cwd"]}


def test_the_baked_venv_lives_where_the_image_puts_it() -> None:
    assert venvs.BAKED == Path("/opt/agentihooks-venv")
    assert venvs.MARKER == "lockfile.sha256"


def test_the_baked_venv_serves_a_matching_digest(tmp_path: Path, uv: Uv) -> None:
    baked = _baked(tmp_path, DIGEST)
    assert venvs.venv_for(DIGEST, _tree(tmp_path), tmp_path / "venvs", _build(), baked) == (baked, False)
    assert uv.seen() == []
    assert not (tmp_path / "venvs").exists()


@pytest.mark.parametrize("baked_digest", [None, OTHER])
def test_a_digest_the_baked_venv_lacks_builds_its_own_venv(tmp_path: Path, uv: Uv, baked_digest: str | None) -> None:
    venv = tmp_path / "pod" / "venvs" / DIGEST
    tree = _tree(tmp_path)
    built = venvs.venv_for(DIGEST, tree, tmp_path / "pod" / "venvs", _build(), _baked(tmp_path, baked_digest))
    assert built == (venv, True)
    assert [_call(seen) for seen in uv.seen()] == _built(tree, venv)
    assert (venv / "lockfile.sha256").read_text() == f"{DIGEST}\n"


@pytest.mark.feature("lab-venv-build-sandbox")
@pytest.mark.parametrize("whitelist", [{"KEEP": "1"}, {"KEEP": "1", "PATH": "/opt/lab/bin"}])
def test_a_build_hook_sees_only_the_whitelist_and_the_sandbox_environment(
    tmp_path: Path, uv: Uv, whitelist: dict[str, str]
) -> None:
    root = tmp_path / "venvs"
    venvs.venv_for(DIGEST, _tree(tmp_path), root, _build(whitelist), _baked(tmp_path, None))
    seen = uv.seen()
    assert len(seen) == 2
    for call in seen:
        env = call["env"]
        directory = Path(env["HOME"]).parent
        assert "CI_LAB_HOST_SECRET" not in env
        own = {"PATH": whitelist.get("PATH", os.defpath)}
        assert env == sandbox.environment(directory, sandbox.PortRange(first=20000, last=20099), {**whitelist, **own})
        assert directory.parent == root / "builds"
    assert list((root / "builds").iterdir()) == []


def test_a_built_venv_is_reused_for_its_digest_only(tmp_path: Path, uv: Uv) -> None:
    baked = _baked(tmp_path, None)
    tree, other_tree = _tree(tmp_path), _tree(tmp_path, "other")
    first, built = venvs.venv_for(DIGEST, tree, tmp_path / "venvs", _build(), baked)
    again, rebuilt = venvs.venv_for(DIGEST, other_tree, tmp_path / "venvs", _build(), baked)
    other, fresh = venvs.venv_for(OTHER, other_tree, tmp_path / "venvs", _build(), baked)
    assert first == again == tmp_path / "venvs" / DIGEST
    assert other == tmp_path / "venvs" / OTHER
    assert (built, rebuilt, fresh) == (True, False, True)
    assert [_call(seen) for seen in uv.seen()] == [*_built(tree, first), *_built(other_tree, other)]


@pytest.mark.feature("lab-venv-build-sandbox")
def test_a_failed_build_leaves_no_marker_and_builds_again(tmp_path: Path, uv: Uv) -> None:
    baked, tree, root = _baked(tmp_path, None), _tree(tmp_path), tmp_path / "venvs"
    uv.answer(code=3)
    message = f"^uv venv for {re.escape(str(tree))} ended with code 3; its log is {re.escape(str(root / 'builds'))}/"
    with pytest.raises(sandbox.CannotRun, match=message):
        venvs.venv_for(DIGEST, tree, root, _build(), baked)
    assert not (root / DIGEST / "lockfile.sha256").exists()
    (kept,) = (root / "builds").iterdir()
    assert (kept / "log.txt").read_text() == "uv answered 3\n"
    uv.answer()
    assert venvs.venv_for(DIGEST, tree, root, _build(), baked) == (root / DIGEST, True)
    steps = _built(tree, root / DIGEST)
    assert [_call(seen) for seen in uv.seen()] == [steps[0], *steps]


@pytest.mark.feature("lab-venv-build-sandbox")
def test_a_failed_install_names_its_step_and_keeps_only_its_log(tmp_path: Path, uv: Uv) -> None:
    baked, tree, root = _baked(tmp_path, None), _tree(tmp_path), tmp_path / "venvs"
    uv.answer(code=4, step="pip")
    message = (
        f"^uv pip install for {re.escape(str(tree))} ended with code 4; its log is {re.escape(str(root / 'builds'))}/"
    )
    with pytest.raises(sandbox.CannotRun, match=message):
        venvs.venv_for(DIGEST, tree, root, _build(), baked)
    assert not (root / DIGEST / "lockfile.sha256").exists()
    (kept,) = (root / "builds").iterdir()
    assert (kept / "log.txt").read_text() == "uv answered 4\n"
    assert [_call(seen) for seen in uv.seen()] == _built(tree, root / DIGEST)


@pytest.mark.feature("lab-venv-build-sandbox")
def test_a_build_past_its_time_limit_is_cannot_run(tmp_path: Path, uv: Uv) -> None:
    tree, root = _tree(tmp_path), tmp_path / "venvs"
    uv.answer(sleep=5.0)
    with pytest.raises(sandbox.CannotRun, match=f"^uv venv for {re.escape(str(tree))} ended with code None; "):
        venvs.venv_for(DIGEST, tree, root, _build(timeout=1.0), _baked(tmp_path, None))
    assert not (root / DIGEST / "lockfile.sha256").exists()


def test_a_worker_without_uv_cannot_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(sandbox.CannotRun, match="^uv is not installed, so a venv cannot be built$"):
        venvs.venv_for(DIGEST, _tree(tmp_path), tmp_path / "venvs", _build(), _baked(tmp_path, None))
    assert not (tmp_path / "venvs" / DIGEST).exists()


def test_a_second_caller_waits_for_the_running_build(tmp_path: Path, uv: Uv) -> None:
    hold = tmp_path / "hold"
    uv.answer(hold=hold)
    baked, tree = _baked(tmp_path, None), _tree(tmp_path)
    built: list[tuple[Path, bool]] = []

    def call() -> None:
        built.append(venvs.venv_for(DIGEST, tree, tmp_path / "venvs", _build(), baked))

    first, second = threading.Thread(target=call), threading.Thread(target=call)
    first.start()
    for _ in range(200):
        if uv.record.exists():
            break
        time.sleep(0.05)
    with (tmp_path / "venvs" / f"{DIGEST}.lock").open() as held, pytest.raises(BlockingIOError):
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    second.start()
    hold.touch()
    first.join(10)
    second.join(10)
    assert sorted(built) == [(tmp_path / "venvs" / DIGEST, False), (tmp_path / "venvs" / DIGEST, True)]
    assert [_call(seen) for seen in uv.seen()] == _built(tree, tmp_path / "venvs" / DIGEST)


def _layout(tmp_path: Path) -> Path:
    venv = tmp_path / "venv"
    purelib = venv / "lib" / "python3.12" / "site-packages"
    (purelib / "pkg").mkdir(parents=True)
    (purelib / "pkg" / "__init__.py").write_text("")
    (purelib / "one.pth").write_text("")
    (venv / "include").mkdir()
    (venv / "bin").mkdir()
    (venv / "bin" / "tool").write_text("#!/bin/sh\n")
    (venv / "bin" / "python").symlink_to("/usr/bin/python3")
    (venv / "bin" / "python3").symlink_to("python")
    (venv / "lib64").symlink_to("lib")
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (venv / venvs.MARKER).write_text(f"{DIGEST}\n")
    return venv


def _links(view: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for folder, dirs, files in view.walk():
        for name in (*dirs, *files):
            path = folder / name
            if path.is_symlink():
                found[str(path.relative_to(view))] = str(path.readlink())
    return found


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_view_links_every_venv_entry_and_keeps_relative_link_text(tmp_path: Path) -> None:
    venv = _layout(tmp_path)
    attempt = tmp_path / "attempt"
    attempt.mkdir()

    view = venvs.view(venv, attempt)

    assert view.parent == attempt
    folders = ("", "bin", "lib", "lib/python3.12", "lib/python3.12/site-packages")
    assert all((view / name).is_dir() and not (view / name).is_symlink() for name in folders)
    purelib = "lib/python3.12/site-packages"
    assert _links(view) == {
        "pyvenv.cfg": str(venv / "pyvenv.cfg"),
        venvs.MARKER: str(venv / venvs.MARKER),
        "include": str(venv / "include"),
        "lib64": "lib",
        "bin/tool": str(venv / "bin" / "tool"),
        "bin/python": "/usr/bin/python3",
        "bin/python3": "python",
        f"{purelib}/pkg": str(venv / purelib / "pkg"),
        f"{purelib}/one.pth": str(venv / purelib / "one.pth"),
    }


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_file_written_into_a_view_stays_out_of_the_venv(tmp_path: Path) -> None:
    venv = _layout(tmp_path)
    attempt = tmp_path / "attempt"
    attempt.mkdir()

    view = venvs.view(venv, attempt)
    (view / "lib" / "python3.12" / "site-packages" / "two.pth").write_text("")
    (view / "bin" / "new-tool").write_text("")

    assert sorted(path.name for path in (venv / "lib" / "python3.12" / "site-packages").iterdir()) == ["one.pth", "pkg"]
    assert sorted(path.name for path in (venv / "bin").iterdir()) == ["python", "python3", "tool"]


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_view_leaves_the_marker_check_reading_the_shared_venv(tmp_path: Path) -> None:
    venv = _layout(tmp_path)
    attempt = tmp_path / "attempt"
    attempt.mkdir()

    venvs.view(venv, attempt)

    assert venvs.venv_for(DIGEST, _tree(tmp_path), tmp_path / "venvs", _build(), venv) == (venv, False)


HEAD_PROBE = """import importlib.metadata, importlib.util, json
dist = importlib.metadata.distribution("ci-lab-head")
url = json.loads(dist.read_text("direct_url.json"))
print(json.dumps([dist.version, url, importlib.util.find_spec("ci_lab_stale_only") is None]))
"""


def _staled(tmp_path: Path) -> tuple[Path, Path, Path]:
    venv = _layout(tmp_path)
    info = editable_head.stale(venv)
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    return venv, info, venvs.view(venv, attempt)


@pytest.mark.feature("lab-test-unit-editable-head")
def test_release_unlinks_only_the_view_entries_of_the_stale_install(tmp_path: Path) -> None:
    venv, info, view = _staled(tmp_path)
    before, record = editable_head.listing(venv), (info / "RECORD").read_bytes()

    venvs.release(view, editable_head.NAME)

    assert editable_head.listing(view) == {"site": ["one.pth", "pkg"], "bin": ["python", "python3", "tool"]}
    assert editable_head.listing(venv) == before
    assert (info / "RECORD").read_bytes() == record


@pytest.mark.feature("lab-test-unit-editable-head")
def test_the_head_build_takes_its_backend_from_the_wheelhouse_the_image_bakes() -> None:
    assert venvs.WHEELHOUSE == Path("/opt/wheelhouse")


@pytest.mark.feature("lab-test-unit-editable-head")
@pytest.mark.parametrize("wheelhouse", [True, False])
def test_the_head_installs_editable_and_offline_from_the_tree_with_the_view_python(
    tmp_path: Path, uv: Uv, monkeypatch: pytest.MonkeyPatch, wheelhouse: bool
) -> None:
    _, _, view = _staled(tmp_path)
    tree, runs, house = editable_head.head(tmp_path / "tree"), tmp_path / "runs", tmp_path / "wheelhouse"
    runs.mkdir()
    if wheelhouse:
        house.mkdir()
    monkeypatch.setattr(venvs, "WHEELHOUSE", house)

    outcome = venvs.editable(view, tree, runs, _build(), net=True)

    links = ["--find-links", str(house)] if wheelhouse else []
    install = ["pip", "install", "--offline", "--no-index", *links, "--no-deps", "--no-cache"]
    (call,) = uv.seen()
    argv = [*install, "--python", str(view / "bin" / "python"), "--editable", str(tree)]
    assert _call(call) == {"argv": argv, "cwd": str(tree.resolve())}
    eggs = view / "eggs"
    own = {
        "PATH": os.defpath,
        "KEEP": "1",
        "SETUPTOOLS_SCM_PRETEND_VERSION": "0.dev0",
        "DIST_EXTRA_CONFIG": str(eggs / "egg_info.cfg"),
    }
    directory = Path(call["env"]["HOME"]).parent
    assert call["env"] == sandbox.environment(directory, sandbox.PortRange(first=20000, last=20099), own)
    assert directory.parent == runs
    assert (eggs / "egg_info.cfg").read_text() == f"[egg_info]\negg_base = {eggs}\n"
    assert outcome is not None
    assert (outcome.code, outcome.log.read_text()) == (0, "uv answered 0\n")
    assert editable_head.listing(view)["site"] == ["one.pth", "pkg"]


@pytest.mark.feature("lab-test-unit-editable-head")
def test_a_tree_without_a_project_installs_nothing(tmp_path: Path, uv: Uv) -> None:
    _, _, view = _staled(tmp_path)
    before = editable_head.listing(view)

    assert venvs.editable(view, _tree(tmp_path), tmp_path, _build(), net=True) is None

    assert uv.seen() == []
    assert editable_head.listing(view) == before


@pytest.mark.feature("lab-test-unit-editable-head")
def test_a_worker_without_uv_cannot_install_the_head(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, view = _staled(tmp_path)
    before = editable_head.listing(view)
    monkeypatch.setenv("PATH", str(tmp_path))

    with pytest.raises(sandbox.CannotRun, match="^uv is not installed, so the head cannot be installed$"):
        venvs.editable(view, editable_head.head(tmp_path / "tree"), tmp_path, _build(), net=True)

    assert editable_head.listing(view) == before


@pytest.mark.feature("lab-test-unit-editable-head")
def test_a_view_resolves_metadata_imports_and_console_scripts_to_the_editable_head(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    info = editable_head.stale(venv)
    before, record = editable_head.listing(venv), (info / "RECORD").read_bytes()
    tree = editable_head.head(tmp_path / "tree")
    for path in (*tree.iterdir(), tree):
        path.chmod(path.stat().st_mode & ~0o222)
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    view = venvs.view(venv, attempt)

    outcome = venvs.editable(view, tree, attempt, _build(), net=True)

    assert outcome is not None
    assert outcome.code == 0, outcome.log.read_text()
    run = {"cwd": tmp_path, "env": {"PATH": os.defpath}, "capture_output": True, "text": True, "check": True}
    found = subprocess.run([str(view / "bin" / "python"), "-c", HEAD_PROBE], **run)
    url = {"url": tree.resolve().as_uri(), "dir_info": {"editable": True}}
    assert json.loads(found.stdout) == [editable_head.VERSION, url, True]
    assert subprocess.run([str(view / "bin" / editable_head.SCRIPT)], **run).stdout == "head\n"
    assert editable_head.listing(venv) == before
    assert (info / "RECORD").read_bytes() == record
