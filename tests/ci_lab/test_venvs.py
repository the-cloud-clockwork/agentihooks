import ast
import fcntl
import hashlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scripts.ci_lab import sandbox, uv_cache, venvs

DOC = Path(__file__).resolve().parents[2] / "docs" / "reference" / "ci-lab.md"
DIGEST = "a" * 64
OTHER = "b" * 64
LOCK = ".github/test-requirements.lock"
EXCLUDES = ".github/test-excludes.txt"
MISSES = """  × No solution found when resolving dependencies:
  ╰─▶ Because uncached-dependency was not found in the
      cache and offline-fixture depends on uncached-dependency==1.0, and
      uncached-dependency was not found in the cache and bumped==2.1.0 needs to be
      downloaded from a registry and there is no version of newer==9.9, we can
      conclude that your requirements are unsatisfiable.
error: Network connectivity is disabled, but the requested data wasn't found in the cache for: `http://index/files/partial-1.0-py3-none-any.whl`"""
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
if config["say"]:
    print(config["say"], flush=True)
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

    def answer(
        self, code: int = 0, sleep: float = 0.0, hold: Path | None = None, step: str = "", say: str = ""
    ) -> None:
        config = {"record": str(self.record), "code": code, "sleep": sleep, "hold": "" if hold is None else str(hold)}
        (self.folder / "uv.json").write_text(json.dumps({**config, "step": step, "say": say}))

    def isolations(self) -> list[list[str]]:
        calls = self.folder / "bwrap.calls"
        return [line.split() for line in calls.read_text().splitlines()] if calls.exists() else []

    def seen(self) -> list[dict[str, Any]]:
        if not self.record.exists():
            return []
        return [json.loads(line) for line in self.record.read_text().splitlines()]


@pytest.fixture
def uv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Uv]:
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "uv"
    script.write_text(f"#!{sys.executable}\n{UV}")
    script.chmod(0o755)
    bwrap = folder / "bwrap"
    calls = folder / "bwrap.calls"
    bwrap.write_text(
        f'#!/bin/sh\nargs=""\nwhile [ "$1" != "--" ]; do args="$args $1"; shift; done\nshift\n'
        f'echo "$args" >> \'{calls}\'\nexec "$@"\n'
    )
    bwrap.chmod(0o755)
    fake = Uv(folder, tmp_path / "record.jsonl")
    fake.answer()
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CI_LAB_HOST_SECRET", "leak")
    yield fake
    networked = [call for call in fake.seen() if "UV_OFFLINE" not in call["env"]]
    assert not (networked and fake.isolations())


def _build(whitelist: dict[str, str] | None = None, timeout: float = 30.0) -> venvs.Build:
    ports = sandbox.PortAllocator(first=20000, last=20099, width=100)
    return venvs.Build(ports, {"KEEP": "1"} if whitelist is None else whitelist, timeout)


def _cached_build(tmp_path: Path) -> venvs.Build:
    node = tmp_path / "node"
    node.mkdir()
    (node / "warmed-lock").write_text("lock\n")
    (node / "entry").write_text("cached")
    return replace(_build(), node_cache=node)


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
        ports, temporary = sandbox.PortRange(first=20000, last=20099), Path(env["TMPDIR"])
        assert env == sandbox.environment(directory, ports, {**whitelist, **own}, temporary)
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


@pytest.mark.feature("lab-env-carries-brain-package")
def test_a_prepared_environment_installs_the_hash_locked_brain_once(
    tmp_path: Path, uv: Uv, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _tree(tmp_path)
    lock = tree / "scripts/packaging/brain.lock"
    lock.parent.mkdir(parents=True)
    lock.write_bytes((Path(__file__).resolve().parents[2] / "scripts/packaging/brain.lock").read_bytes())
    source = tmp_path / "brain-image"
    source.mkdir()
    marker = hashlib.sha256(lock.read_bytes()).hexdigest()
    (source / venvs.MARKER).write_text(marker)
    (source / uv_cache.MARKER).write_text(marker)
    (source / "archive").write_text("verified archive")
    monkeypatch.setattr(venvs, "BRAIN_CACHE", source, raising=False)
    root, baked = tmp_path / "venvs", _baked(tmp_path, None)
    environment, built = venvs.venv_for(DIGEST, tree, root, _build(), baked)
    again, rebuilt = venvs.venv_for(DIGEST, tree, root, _build(), baked)
    assert (built, again, rebuilt) == (True, environment, False)
    cache = uv_cache.cache_for(source, root / "brain")
    assert (cache / "archive").read_text() == "verified archive"
    assert uv.seen()[-1]["argv"] == [
        "pip",
        "install",
        "--python",
        str(environment / "bin/python"),
        "--offline",
        "--cache-dir",
        str(cache),
        "--no-deps",
        "--require-hashes",
        "-r",
        "scripts/packaging/brain.lock",
    ]
    assert len(uv.seen()) == 3


@pytest.mark.feature("lab-env-carries-brain-package")
def test_a_brain_lock_the_image_does_not_hold_refuses_before_preparation(
    tmp_path: Path, uv: Uv, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _tree(tmp_path)
    lock = tree / "scripts/packaging/brain.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("a newer pinned brain archive\n")
    source = tmp_path / "brain-image"
    source.mkdir()
    (source / venvs.MARKER).write_text("another lock")
    monkeypatch.setattr(venvs, "BRAIN_CACHE", source, raising=False)
    with pytest.raises(sandbox.CannotRun, match="brain lock.*image"):
        venvs.venv_for(DIGEST, tree, tmp_path / "venvs", _build(), _baked(tmp_path, None))
    assert uv.seen() == []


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


@pytest.mark.feature("lab-venv-offline-cache")
def test_venv_builds_run_offline_without_network_on_the_worker_copy_of_the_node_cache(tmp_path: Path, uv: Uv) -> None:
    root, build = tmp_path / "venvs", _cached_build(tmp_path)
    venvs.venv_for(DIGEST, _tree(tmp_path), root, build, _baked(tmp_path, None))
    calls = uv.seen()
    assert len(calls) == 2
    cache = uv_cache.cache_for(tmp_path / "node", root)
    assert (cache / "entry").read_text() == "cached"
    offline = {"UV_CACHE_DIR": str(cache), "UV_OFFLINE": "1", "UV_PYTHON_DOWNLOADS": "never", "UV_LINK_MODE": "copy"}
    assert [{name: call["env"].get(name) for name in offline} for call in calls] == [offline, offline]
    assert uv.isolations() == [["--dev-bind", "/", "/", "--unshare-net", "--die-with-parent"]] * 2


@pytest.mark.feature("lab-venv-offline-cache")
def test_a_build_the_cache_cannot_serve_names_each_miss(tmp_path: Path, uv: Uv) -> None:
    tree, root = _tree(tmp_path), tmp_path / "venvs"
    uv.answer(code=1, step="pip", say=MISSES)
    message = (
        f"^uv cache miss for {re.escape(str(tree))}: uncached-dependency, bumped==2.1.0, newer==9.9, "
        f"http://index/files/partial-1.0-py3-none-any.whl; its log is {re.escape(str(root / 'builds'))}/[^/]+/log.txt$"
    )
    with pytest.raises(sandbox.CannotRun, match=message):
        venvs.venv_for(DIGEST, tree, root, _cached_build(tmp_path), _baked(tmp_path, None))
    assert not (root / DIGEST / "lockfile.sha256").exists()


@pytest.mark.feature("lab-venv-offline-cache")
def test_an_offline_build_that_fails_for_another_reason_names_its_step(tmp_path: Path, uv: Uv) -> None:
    tree, root = _tree(tmp_path), tmp_path / "venvs"
    uv.answer(code=4, step="pip")
    with pytest.raises(sandbox.CannotRun, match=f"^uv pip install for {re.escape(str(tree))} ended with code 4; "):
        venvs.venv_for(DIGEST, tree, root, _cached_build(tmp_path), _baked(tmp_path, None))


@pytest.mark.feature("lab-venv-offline-cache")
def test_an_offline_build_past_its_time_limit_is_no_cache_miss(tmp_path: Path, uv: Uv) -> None:
    tree, root = _tree(tmp_path), tmp_path / "venvs"
    uv.answer(sleep=10.0, say=MISSES)
    build = replace(_cached_build(tmp_path), timeout=2.0)
    with pytest.raises(sandbox.CannotRun, match=f"^uv venv for {re.escape(str(tree))} ended with code None; "):
        venvs.venv_for(DIGEST, tree, root, build, _baked(tmp_path, None))


@pytest.mark.feature("lab-venv-offline-cache")
def test_a_worker_without_a_node_cache_builds_as_before(tmp_path: Path, uv: Uv) -> None:
    root = tmp_path / "venvs"
    venvs.venv_for(DIGEST, _tree(tmp_path), root, _build(), _baked(tmp_path, None))
    assert uv.isolations() == []
    assert not (root / "uv-cache").exists()


def _section(heading: str) -> str:
    return DOC.read_text().split(f"\n{heading}\n", 1)[1].split("\n#", 1)[0]


def _spans(row: str) -> list[str]:
    (line,) = [line for line in _section("### Head venv builds").splitlines() if line.startswith(f"| {row} |")]
    return re.findall(r"`([^`]+)`", line)


def _raised(module: ModuleType, step: str) -> set[str]:
    """Every message module's CannotRun raises can give for step, its values written the way the page writes them,
    leaving out the copies a mutation run adds."""
    placeholders = {
        "MARKER": module.MARKER,
        "step": step,
        "tree": "<tree>",
        "source": "<source>",
        "reason": "<reason>",
        "outcome.code": "<n>",
        "outcome.log": "<log>",
        "', '.join(misses)": "<packages>",
    }
    messages = set()
    for owner in ast.parse(Path(str(module.__file__)).read_text()).body:
        if re.search(r"__mutmut_\d+$", getattr(owner, "name", "")):
            continue
        for node in ast.walk(owner):
            if isinstance(node, ast.Call) and ast.unparse(node.func) == "CannotRun":
                (message,) = node.args
                parts = message.values if isinstance(message, ast.JoinedStr) else [message]
                messages.add(
                    "".join(
                        placeholders[ast.unparse(part.value)]
                        if isinstance(part, ast.FormattedValue)
                        else ast.literal_eval(part)
                        for part in parts
                    )
                )
    return messages


@pytest.mark.feature("lab-venv-doc-drift")
@pytest.mark.parametrize("offline", [True, False])
def test_the_reference_page_gives_the_commands_and_offline_variables_of_a_build(
    tmp_path: Path, uv: Uv, offline: bool
) -> None:
    tree, root, cached = _tree(tmp_path), tmp_path / "venvs", _cached_build(tmp_path)
    venvs.venv_for(DIGEST, tree, root, cached if offline else _build(), _baked(tmp_path, None))
    names = {
        str(root / DIGEST): "root/<digest>",
        str(tree): "<tree>",
        sys.executable: "<worker python>",
        str(uv_cache.cache_for(tmp_path / "node", root)): "<copy>",
    }

    def written(text: str) -> str:
        for value, name in names.items():
            text = text.replace(value, name)
        return text

    calls = uv.seen()
    assert _spans("Commands") == ["uv", *(written(" ".join(call["argv"])) for call in calls)]
    documented = {span for span in _spans("Environment") if span.startswith("UV_")} if offline else set()
    for call in calls:
        given = {f"{name}={value}" for name, value in call["env"].items() if name.startswith("UV_")}
        assert {written(variable) for variable in given} == documented


@pytest.mark.feature("lab-venv-doc-drift")
def test_the_reference_page_lists_every_message_a_failed_build_raises(tmp_path: Path, uv: Uv) -> None:
    baked, tree, root = _baked(tmp_path, None), _tree(tmp_path), tmp_path / "venvs"
    raised = _raised(uv_cache, "")
    for command in ("venv", "pip"):
        uv.answer(code=1, step=command)
        with pytest.raises(sandbox.CannotRun, match="^uv .+ for ") as failure:
            venvs.venv_for(DIGEST, tree, root, _build(), baked)
        raised |= _raised(venvs, str(failure.value).removeprefix("uv ").partition(" for ")[0])
    documented = re.findall(r"^\| `([^`]+)` \|", _section("#### Build failures"), re.MULTILINE)
    assert sorted(documented) == sorted(raised)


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


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_view_is_the_folder_named_venv_in_the_attempt_folder(tmp_path: Path) -> None:
    venv = _layout(tmp_path)
    attempt = tmp_path / "attempt"
    attempt.mkdir()

    assert venvs.view(venv, attempt) == attempt / "venv"


@pytest.mark.feature("lab-test-unit-private-venv-view")
def test_a_linked_site_packages_folder_leaves_lib_a_link_in_the_view(tmp_path: Path) -> None:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "lib" / "python3.12").mkdir(parents=True)
    shared = tmp_path / "shared-site-packages"
    shared.mkdir()
    (venv / "lib" / "python3.12" / "site-packages").symlink_to(shared)
    attempt = tmp_path / "attempt"
    attempt.mkdir()

    view = venvs.view(venv, attempt)

    assert _links(view) == {"lib": str(venv / "lib")}


@pytest.mark.feature("lab-head-packages-loaded")
def test_a_build_whose_lock_the_node_loaded_runs_offline_from_that_cache(uv: Uv, tmp_path: Path) -> None:
    tree, build, baked = _tree(tmp_path), _cached_build(tmp_path), _baked(tmp_path, None)
    loaded = tmp_path / "node" / "heads" / DIGEST
    loaded.mkdir(parents=True)
    (loaded / "raised").write_text("raised")
    (loaded / "warmed-lock").write_text(f"{DIGEST} 1\n")
    venvs.venv_for(DIGEST, tree, tmp_path / "venvs", build, baked)
    [cache] = {call["env"]["UV_CACHE_DIR"] for call in uv.seen()}
    assert (Path(cache) / "raised").read_text() == "raised"
    assert {call["env"]["UV_OFFLINE"] for call in uv.seen()} == {"1"}
    assert len(uv.isolations()) == len(uv.seen())
