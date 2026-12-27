"""A test that starts a program under the system call tracer is reused only when its whole tree was followed."""

import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest
from tests.ci.test_dep_children import recorded

TRACER = pytest.mark.skipif(
    os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted" and shutil.which("strace") is None,
    reason="only the image of our own runners holds strace",
)
BASH = "PYTHON = sys.executable\ndef bash(code, *words, **options):\n    start('bash', '-c', code, *words, **options)\n"
FOLLOWED = {
    "word": ("bash('cat word.txt')", ["word.txt"]),
    "redirect": ("bash('read -r line < redirect.txt || true')", ["redirect.txt"]),
    "source": ("bash('. ./source.txt')", ["source.txt"]),
    "script": ("start('bash', 'script.sh')", ["below.txt", "script.sh"]),
    "folder": ("bash('cd pkg && cat ../folder.txt')", ["folder.txt"]),
    "cwd": ("bash('cat ../cwd.txt', cwd='pkg')", ["cwd.txt"]),
    "looked": ("bash('[[ -f looked.txt ]]')", ["looked.txt"]),
    "python": ('bash(\'"$0" -I -c "$1" python.txt\', PYTHON, READ)', ["python.txt"]),
    "piped": ("bash('cat piped.txt | (sleep 0; cat) > /dev/null')", ["piped.txt"]),
    "linked": ("bash('d=$(mktemp -d); ln -s \"$PWD\" $d/to; cat $d/to/linked.txt; rm -r $d')", ["linked.txt"]),
    "env": ("start('env', 'A=1', 'cat', 'env.txt')", ["env.txt"]),
    "list": ("bash('ls pages')", ["pages/"]),
    "nothing": ("bash('exit 0')", []),
}
KEPT = {
    "absent": ("bash('[[ -f absent.txt ]] || true')", "read.failed:absent.txt"),
    "git": ("bash('cat .git/HEAD')", "git:repository"),
    "outside": ("bash('cat ../outside.txt')", "read.outside"),
    "shell": ("subprocess.run('exit 0', shell=True, check=True)", "sh"),
    "preexec": ("bash('exit 0', preexec_fn=lambda: None)", "preexec_fn"),
}
LINES = {
    "whole": ('7 openat(AT_FDCWD</r>, "a", O_RDONLY) = 3</r/a>', {"/r/a"}, set(), set()),
    "bare": ('7 access("a", R_OK) = 0', {"/r/a"}, set(), set()),
    "written": ('7 openat(AT_FDCWD</r>, "a", O_WRONLY|O_CREAT, 0666) = 3</r/a>', set(), set(), set()),
    "spelled": ('7 openat(AT_FDCWD</r>, "O_WRONLY", O_RDONLY) = 3</r/O_WRONLY>', {"/r/O_WRONLY"}, set(), set()),
    "missing": ('7 stat("a", 0x7ffd) = -1 ENOENT (No such file or directory)', set(), {"/r/a"}, set()),
    "escaped": ('7 openat(AT_FDCWD</r>, "\\303\\251\\"", O_RDONLY) = 3</r/\\303\\251">', {'/r/é"'}, set(), set()),
    "split": (
        '7 openat(AT_FDCWD</r>, "a", O_RDONLY <unfinished ...>\n7 <... openat resumed>) = 3</r/a>',
        {"/r/a"},
        set(),
        set(),
    ),
    "moved": ('7 chdir("sub") = 0\n7 access("a", R_OK) = 0', {"/r/a", "/r/sub", "/r/sub/a"}, set(), set()),
    "renamed": ('7 rename("a", "/t/b") = 0', {"/r/a"}, set(), set()),
    "own socket": ('7 connect(3<socket:[1]>, {sa_family=AF_UNIX, sun_path="/t/s"}, 110) = 0', set(), set(), set()),
    "socket": (
        '7 connect(3<socket:[1]>, {sa_family=AF_UNIX, sun_path="/run/docker.sock"}, 110) = 0',
        set(),
        set(),
        {"connect"},
    ),
    "mount": ('7 mount("/r", "/t/m", NULL, MS_BIND, NULL) = 0', set(), set(), {"mount"}),
    "ring": ("7 io_uring_setup(8, {flags=0}) = 3<anon_inode:[io_uring]>", set(), set(), {"io_uring_setup"}),
    "unread": ("7 something new", set(), set(), {"strace:something new"}),
}


def row(root: Path, body: str, **environment: str) -> dict[str, Any]:
    return recorded(root, BASH + f"def test_one():\n    {body}\n", **environment)["test_one"]


@pytest.mark.feature("dep-traced-program-reads")
@TRACER
def test_a_changed_file_that_only_the_started_shell_reads_makes_the_test_run_again(tmp_path: Path) -> None:
    (tmp_path / "planted.txt").write_text("x")
    found = row(tmp_path, "bash('cat planted.txt')")
    tests = {"test_one": {"units": [], "files": found["files"], "escapes": found["escapes"]}}
    manifest = {"version": 2, "units": [], "tests": tests}
    assert dep_manifest.invalidated(manifest, [("planted.txt", None, None)]) == ({"test_one"}, None)
    assert dep_manifest.invalidated(manifest, [("scripts/other.py", "A = 1\n", "A = 2\n")]) == (set(), None)
    assert "tests/dep_strace.py" in dep_manifest.RECORDERS


@pytest.mark.feature("dep-traced-program-reads")
@TRACER
def test_a_followed_start_names_what_its_tree_read_and_carries_no_mark(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    for folder in (root / "pkg", root / "pages", tmp_path / "scratch"):
        folder.mkdir(parents=True)
    for name in FOLLOWED:
        (root / f"{name}.txt").write_text("")
    (root / "below.txt").write_text("")
    (root / "script.sh").write_text("cat below.txt\n")
    script = BASH + "".join(f"def test_{name}():\n    {start}\n" for name, (start, _) in FOLLOWED.items())
    rows = recorded(root, script, TMPDIR=str(tmp_path / "scratch"))
    assert {name: rows[f"test_{name}"].get("reasons") for name in FOLLOWED} == dict.fromkeys(FOLLOWED)
    assert {name: rows[f"test_{name}"]["files"] for name in FOLLOWED} == {
        name: files for name, (_, files) in FOLLOWED.items()
    }


@pytest.mark.feature("dep-traced-program-reads")
@TRACER
def test_a_start_whose_inputs_are_not_proven_keeps_the_mark_and_names_the_cause(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    (root / ".git").mkdir(parents=True)
    (root / ".git" / "HEAD").write_text("x")
    (tmp_path / "scratch").mkdir()
    (tmp_path / "outside.txt").write_text("x")
    script = BASH + "".join(f"def test_{name}():\n    {start}\n" for name, (start, _) in KEPT.items())
    rows = recorded(root, script, TMPDIR=str(tmp_path / "scratch"))
    assert {name: rows[f"test_{name}"].get("reasons") for name in KEPT} == {
        name: [[f"subprocess.Popen:{kept}", "test_sample.py", False]] for name, (_, kept) in KEPT.items()
    }


@pytest.mark.feature("dep-traced-program-reads")
@TRACER
def test_a_followed_start_keeps_its_words_output_status_and_process(tmp_path: Path) -> None:
    body = (
        "code = 'echo $$ \"$0\"; echo wrong >&2; exit 7'\n"
        "    begun = subprocess.Popen(['bash', '-c', code], stdout=-1, stderr=-1, text=True)\n"
        "    out, wrong = begun.communicate()\n"
        "    assert (out, wrong, begun.returncode) == (f'{begun.pid} bash\\n', 'wrong\\n', 7)\n"
        "    assert begun.args == ['bash', '-c', code]\n"
        "    killed = subprocess.run(['bash', '-c', 'kill -TERM $$'])\n"
        "    assert killed.returncode == -15"
    )
    assert row(tmp_path, body).get("reasons") is None


@pytest.mark.feature("dep-traced-program-reads")
@TRACER
def test_a_program_left_behind_holds_no_pipe_and_keeps_the_mark_until_it_ends(tmp_path: Path) -> None:
    body = (
        "code = 'sleep 60 > /dev/null 2>&1 & echo $!'\n"
        "    done = subprocess.run(['bash', '-c', code], capture_output=True, text=True, timeout=20)\n"
        "    LEFT.append(int(done.stdout))"
    )
    script = (
        "import os, signal\nLEFT = []\n@pytest.fixture(scope='session', autouse=True)\n"
        f"def ending():\n    yield\n    os.kill(LEFT[0], signal.SIGKILL)\ndef test_one():\n    {body}\n"
        "def test_two():\n    pass\n"
    )
    root = tmp_path / "ended"
    assert recorded(root, script)["test_one"].get("reasons") is None
    kept = script.replace("os.kill(LEFT[0], signal.SIGKILL)", "pass").replace("sleep 60", "sleep 15")
    assert recorded(tmp_path / "kept", kept)["test_one"]["reasons"] == [
        ["subprocess.Popen:running", "test_sample.py", False]
    ]


@pytest.mark.feature("dep-traced-program-reads")
@TRACER
def test_no_ended_tracer_stays_behind_after_the_programs_it_followed(tmp_path: Path) -> None:
    body = (
        "from pathlib import Path\n    import time\n    for _ in range(5):\n        bash('exit 0')\n"
        "    def left():\n        found = []\n        for status in Path('/proc').glob('[0-9]*/stat'):\n"
        "            try:\n                text = status.read_text()\n            except OSError:\n                continue\n"
        "            found += [text] if '(strace) Z' in text else []\n        return found\n"
        "    limit = time.monotonic() + 10\n"
        "    while left() and time.monotonic() < limit:\n        time.sleep(0.05)\n    assert left() == []"
    )
    row(tmp_path, body)


@pytest.mark.feature("dep-traced-program-reads")
def test_a_machine_without_the_tracer_keeps_the_mark(tmp_path: Path) -> None:
    (tmp_path / "conftest.py").write_text("from tests import dep_strace\ndep_strace.tracer = lambda: None\n")
    assert row(tmp_path, "bash('exit 0')")["reasons"] == [["subprocess.Popen:bash", "test_sample.py", False]]


@pytest.mark.feature("dep-traced-program-reads")
@pytest.mark.parametrize("name", LINES)
def test_the_reader_of_a_trace_takes_each_line_for_what_it_tells(name: str) -> None:
    from tests.dep_strace import Trace

    text, reads, missing, causes = LINES[name]
    trace = Trace("/r", ("/r/",), ("/t/",))
    trace.follow(['7 execve("/usr/bin/bash", ["b"...], 0x7ffd /* 9 vars */) = 0', *text.splitlines()])
    assert (trace.reads, trace.missing, trace.causes, trace.whole) == (reads, missing, causes, False)
    trace.follow(["7 +++ exited with 0 +++"])
    assert trace.whole


@pytest.mark.feature("dep-traced-program-reads")
def test_a_trace_is_whole_only_once_every_process_it_names_ended() -> None:
    from tests.dep_strace import Trace

    trace = Trace("/r", ("/r/",), ("/t/",))
    assert not trace.whole
    trace.follow(["7 clone(child_stack=NULL, flags=SIGCHLD) = 8", "7 +++ exited with 0 +++"])
    assert not trace.whole
    trace.follow(["8 +++ killed by SIGKILL +++"])
    assert (trace.whole, trace.pids) == (True, {7, 8})
