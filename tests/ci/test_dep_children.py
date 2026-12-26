"""A test that starts processes is reused only when every process of its tree reported what it read."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest

ROOT = Path(__file__).resolve().parents[2]
READ = "from pathlib import Path; import sys; Path(sys.argv[1]).read_text()"
PRELUDE = (
    "import os, subprocess, sys\nimport pytest\n"
    f"READ = {READ!r}\n"
    "def start(*command, **options):\n    subprocess.run(command, check=True, **options)\n"
)
STARTS = {
    "code": "start(sys.executable, '-c', READ, 'code.txt')",
    "clean": "start(sys.executable, '-c', READ, 'clean.txt', env={})",
    "module": "start(sys.executable, '-m', 'reader', 'module.txt')",
    "script": "start(sys.executable, 'reader.py', 'script.txt')",
    "shebang": "start('./reader-script', 'shebang.txt')",
    "path": "start(os.path.basename(sys.executable), '-c', READ, 'path.txt', env={'PATH': os.path.dirname(sys.executable)})",
    "isolated": "start(sys.executable, '-I', '-c', READ, 'isolated.txt')",
    "session": "start(sys.executable, '-c', READ, 'session.txt', start_new_session=True)",
    "grandchild": "start(sys.executable, '-c', 'import subprocess, sys; subprocess.run(sys.argv[1:], check=True)', "
    "sys.executable, '-c', READ, 'grandchild.txt')",
    "folder": "start(sys.executable, '-c', READ, '../folder.txt', cwd='pkg')",
}
UNFOLLOWED = {
    "program": ("start('true')", "true"),
    "shell": ("subprocess.run('exit 0', shell=True, check=True)", "sh"),
    "stub": ("start('./python', '-c', 'pass')", "python"),
    "siteless": ("start(sys.executable, '-S', '-c', 'pass')", Path(sys.executable).name),
    "grandchild": ("child(\"import subprocess; subprocess.run(['true'], check=True)\")", "true"),
    "system": ("child(\"import os; os.system('true')\")", "os.system"),
    "exec": ("child(\"import os; os.execvp('true', ['true'])\")", "os.exec"),
    "fork": ("child('import os; os.fork() or os._exit(0)')", "os.fork"),
    "preexec": ("start(sys.executable, '-c', 'pass', preexec_fn=lambda: None)", "preexec_fn"),
    "absent": ("child(\"import os; os.path.exists('absent.json')\")", "read.failed:absent.json"),
    "refused": ("child(\"try: open('absent.json')\\nexcept OSError: pass\")", "read.failed:absent.json"),
    "outside": ("child(\"open('../outside.txt').read()\")", "read.outside"),
    "spawn": (
        "child(\"import multiprocessing as m; m.get_context('spawn').Process(target=print).start()\")",
        "unstarted",
    ),
}


def recorded(root: Path, script: str, **environment: str) -> dict[str, dict[str, Any]]:
    """Run the script as a test module in a nested session under the recorder and return each test's line."""
    root.mkdir(exist_ok=True)
    (root / "test_sample.py").write_text(PRELUDE + script)
    out = root / "inputs"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "tests.dep_inputs", "-p", "no:cacheprovider", "test_sample.py"],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(ROOT), "DEP_INPUTS_DIR": str(out), "PYTEST_ADDOPTS": "", **environment},
        check=False,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    [report] = out.glob("*.jsonl")
    return {line["test"].split("::")[1]: line for line in map(json.loads, report.read_text().splitlines())}


@pytest.mark.feature("dep-child-tree-reports")
def test_a_changed_file_that_only_the_child_reads_makes_the_test_run_again(tmp_path: Path) -> None:
    (tmp_path / "child.txt").write_text("x")
    script = (
        "def test_child():\n    start(sys.executable, '-c', READ, 'child.txt')\ndef test_shell():\n    start('true')\n"
    )
    rows = recorded(tmp_path, script)
    manifest = {
        "version": 2,
        "units": [],
        "tests": {name: {"units": [], "files": row["files"], "escapes": row["escapes"]} for name, row in rows.items()},
    }
    unrelated: list[tuple[str, str | None, str | None]] = [("scripts/other.py", "A = 1\n", "A = 2\n")]
    assert dep_manifest.invalidated(manifest, [("child.txt", None, None)]) == ({"test_child"}, None)
    assert dep_manifest.invalidated(manifest, unrelated) == ({"test_shell"}, None)


@pytest.mark.feature("dep-child-tree-reports")
def test_ten_kinds_of_start_record_the_file_the_child_alone_reads_and_carry_no_mark(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    for name in STARTS:
        (tmp_path / f"{name}.txt").write_text("x")
    (tmp_path / "reader.py").write_text(READ.replace("; ", "\n") + "\n")
    script = tmp_path / "reader-script"
    script.write_text(f"#!{sys.executable}\n" + READ.replace("; ", "\n") + "\n")
    script.chmod(0o755)
    rows = recorded(tmp_path, "".join(f"def test_{name}():\n    {start}\n" for name, start in STARTS.items()))
    assert {name: rows[f"test_{name}"].get("reasons") for name in STARTS} == dict.fromkeys(STARTS)
    for name in STARTS:
        read = {found for found in rows[f"test_{name}"]["files"] if found.endswith(".txt")}
        assert read == {f"{name}.txt"}


@pytest.mark.feature("dep-child-tree-reports")
def test_a_start_that_did_not_report_or_did_what_cannot_be_followed_keeps_the_mark(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    (root / "pkg").mkdir(parents=True)
    (tmp_path / "scratch").mkdir()
    (tmp_path / "outside.txt").write_text("x")
    stub = root / "python"
    stub.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    stub.chmod(0o755)
    script = "def child(code):\n    start(sys.executable, '-c', code)\n" + "".join(
        f"def test_{name}():\n    {start}\n" for name, (start, _) in UNFOLLOWED.items()
    )
    rows = recorded(root, script, TMPDIR=str(tmp_path / "scratch"))
    assert {name: rows[f"test_{name}"].get("reasons") for name in UNFOLLOWED} == {
        name: [[f"subprocess.Popen:{kept}", "test_sample.py", False]] for name, (_, kept) in UNFOLLOWED.items()
    }


@pytest.mark.feature("dep-child-tree-reports")
def test_one_child_without_a_report_keeps_the_mark_beside_children_that_reported(tmp_path: Path) -> None:
    rows = recorded(
        tmp_path,
        "def test_mixed():\n"
        "    for flags in ([], ['-S'], []):\n        start(sys.executable, *flags, '-c', 'pass')\n"
        "def test_failed():\n    with pytest.raises(FileNotFoundError):\n        start('no-such-program')\n",
    )
    python = Path(sys.executable).name
    assert rows["test_mixed"]["reasons"] == [[f"subprocess.Popen:{python}", "test_sample.py", False]]
    assert rows["test_failed"]["reasons"] == [["subprocess.Popen:no-such-program", "test_sample.py", False]]


@pytest.mark.feature("dep-child-tree-reports")
def test_a_child_that_still_runs_keeps_the_mark_until_it_ends(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text(
        "RUNNING = []\ndef pytest_unconfigure():\n    for process in RUNNING:\n        process.kill()\n"
    )
    serve = "import sys; print('up', flush=True); sys.stdin.read()"
    script = (
        "import conftest\n"
        "def serve():\n"
        f"    process = subprocess.Popen([sys.executable, '-c', {serve!r}], stdin=-1, stdout=-1)\n"
        "    process.stdout.readline()\n    return process\n"
        "@pytest.fixture(scope='session')\n"
        "def server():\n    process = serve()\n    yield\n    process.communicate()\n"
        "def test_ends(server):\n    pass\n"
        "def test_stays():\n    conftest.RUNNING.append(serve())\n"
    )
    rows = recorded(tmp_path, script)
    assert rows["test_ends"]["escapes"] is False
    assert rows["test_stays"]["reasons"] == [["subprocess.Popen:running", "test_sample.py", False]]


@pytest.mark.feature("dep-child-tree-reports")
def test_the_hook_of_another_recorder_that_runs_later_marks_nothing(tmp_path: Path) -> None:
    def hook(name: str) -> str:
        return hashlib.sha256(str(tmp_path / name / "children").encode()).hexdigest()

    other = next(name for name in map("other{}".format, range(1000)) if hook(name) > hook("inputs"))
    (tmp_path / other).mkdir()
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\nfrom tests.dep_inputs import DepInputs\n"
        f"other = DepInputs(Path({other!r}).resolve(), Path.cwd())\nother.follow_children()\n"
        "def pytest_unconfigure():\n    other.pytest_unconfigure(None)\n"
    )
    (tmp_path / "grandchild.txt").write_text("x")
    row = recorded(tmp_path, f"def test_nested():\n    {STARTS['grandchild']}\n")["test_nested"]
    assert (row["files"], row.get("reasons")) == (["grandchild.txt"], None)


@pytest.mark.feature("dep-child-tree-reports")
def test_the_hook_of_a_recorder_copied_elsewhere_marks_nothing(tmp_path: Path) -> None:
    root, suite = tmp_path / "repository", tmp_path / "suite"

    def hook(name: str) -> str:
        return hashlib.sha256(str(root / name / "children").encode()).hexdigest()

    other = next(name for name in map("other{}".format, range(1000)) if hook(name) > hook("inputs"))
    for folder in (root / other, suite, tmp_path / "scratch"):
        folder.mkdir(parents=True)
    for name in ("dep_inputs.py", "dep_child.py"):
        shutil.copy(ROOT / "tests" / name, suite / name)
    (root / "conftest.py").write_text(
        "import importlib.util\nfrom pathlib import Path\n"
        f"spec = importlib.util.spec_from_file_location('copied', {str(suite / 'dep_inputs.py')!r})\n"
        "copied = importlib.util.module_from_spec(spec)\nspec.loader.exec_module(copied)\n"
        f"other = copied.DepInputs(Path({other!r}).resolve(), Path.cwd())\nother.follow_children()\n"
        "def pytest_unconfigure():\n    other.pytest_unconfigure(None)\n"
    )
    script = "def child():\n    start(sys.executable, '-c', 'pass')\n@pytest.fixture\ndef held():\n    child()\n"
    row = recorded(root, script + "def test_child(held):\n    child()\n", TMPDIR=str(tmp_path / "scratch"))[
        "test_child"
    ]
    assert [kind for kind, *_ in row.get("reasons", ()) if kind.startswith("subprocess")] == []


@pytest.mark.feature("dep-child-tree-reports")
def test_a_child_reports_the_folders_it_lists_and_the_files_it_looks_at(tmp_path: Path) -> None:
    (tmp_path / "pages").mkdir()
    (tmp_path / "pages" / "one.md").write_text("x")
    (tmp_path / "seen.json").write_text("x")
    script = (
        "def test_lists():\n    start(sys.executable, '-c', \"import os; os.listdir('pages')\")\n"
        "def test_looks():\n    start(sys.executable, '-c', \"import os; os.path.exists('seen.json')\")\n"
        "def test_removes():\n"
        "    code = 'import os, shutil, tempfile; made = tempfile.mkdtemp(); os.makedirs(made + \"/a/b\")'\n"
        "    start(sys.executable, '-c', code + '; shutil.rmtree(made)')\n"
        "def test_descriptor():\n"
        '    code = \'import os; pages = os.open("pages", os.O_RDONLY); os.chdir("/"); os.listdir(pages)\'\n'
        "    start(sys.executable, '-c', code + '; os.open(\"one.md\", os.O_RDONLY, dir_fd=pages)')\n"
    )
    rows = recorded(tmp_path, script)
    assert {name: (row["files"], row["escapes"]) for name, row in rows.items()} == {
        "test_lists": (["pages/"], False),
        "test_looks": (["seen.json"], False),
        "test_removes": ([], False),
        "test_descriptor": (["pages/", "pages/one.md"], False),
    }


@pytest.mark.feature("dep-child-tree-reports")
def test_a_message_server_keeps_the_mark_only_when_its_start_can_reach_the_repository(tmp_path: Path) -> None:
    root, scratch = tmp_path / "repository", tmp_path / "scratch"
    root.mkdir()
    (root / "server.conf").write_text("{}")
    for name in ("bin", "script"):
        (scratch / name).mkdir(parents=True)
    for folder in (scratch / "bin", root):
        shutil.copy(str(shutil.which("true")), folder / "nats-server")
    (scratch / "script" / "nats-server").write_text("#!/bin/sh\nexit 0\n")
    (scratch / "script" / "nats-server").chmod(0o755)
    configs = {
        "own": '{"jetstream": {"store_dir": "' + str(scratch / "store") + '"}}',
        "include": "include ./more.conf",
        "root": '{"tls": {"cert_file": "' + str(root / "server.conf") + '"}}',
        "beside": "tls { cert_file: server.conf }",
        "variable": "jetstream { store_dir: $STORE }",
        "subject": '{"permissions": {"publish": ["$JS.API.>"]}}',
    }
    for name, text in configs.items():
        (scratch / f"{name}.conf").write_text(text)
    server = str(scratch / "bin" / "nats-server")
    starts = {
        "plain": (server, "-js", "-p", "-1", "-sd", str(scratch / "store")),
        **{name: (server, "-c", str(scratch / f"{name}.conf")) for name in configs},
        "word": (server, "-c", "server.conf"),
        "joined": (server, "--config=server.conf"),
        "script": (str(scratch / "script" / "nats-server"), "-js"),
        "held": (str(root / "nats-server"), "-js"),
    }
    script = "".join(f"def test_{name}():\n    start(*{command!r})\n" for name, command in starts.items())
    nested = f"import subprocess; subprocess.run([{server!r}, '-js'], check=True)"
    script += f"def test_nested():\n    start(sys.executable, '-c', {nested!r})\n"
    rows = recorded(root, script, TMPDIR=str(scratch))
    mark = [["subprocess.Popen:nats-server", "test_sample.py", False]]
    unmarked = {"plain", "own", "subject", "nested"}
    assert {name.removeprefix("test_"): row.get("reasons") for name, row in rows.items()} == {
        name: None if name in unmarked else mark for name in (*starts, "nested")
    }
