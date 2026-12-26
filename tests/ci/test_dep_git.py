"""A git call loses the process mark when git's own trace shows that it never touched the repository."""

import json
import subprocess
from pathlib import Path

import pytest

from tests.ci.test_dep_children import recorded
from tests.dep_git import untraced

SETUP = (
    "from pathlib import Path\n"
    "ROOT = Path.cwd()\n"
    "NAMED = ('-c', 'user.name=t', '-c', 'user.email=t@t')\n"
    "def made(folder):\n"
    "    start('git', 'init', '-q', str(folder / 'one'))\n"
    "    start('git', '-C', str(folder / 'one'), *NAMED, 'commit', '-q', '--allow-empty', '-m', 'm')\n"
    "    return folder / 'one'\n"
)
FOLLOWED = {
    "version": "start('git', '--version')",
    "made": "made(tmp_path)",
    "clone": "start('git', 'clone', '-q', str(made(tmp_path)), str(tmp_path / 'two'))",
    "folder": "start('git', 'status', '--short', cwd=made(tmp_path))",
    "child": "start(sys.executable, '-c', \"import subprocess; subprocess.run(['git', 'init', '-q'], check=True)\", "
    "cwd=tmp_path)",
}
KEPT = {
    "listed": ("start('git', 'ls-files')", "git"),
    "named": ("start('git', 'clone', '-q', str(ROOT), str(tmp_path / 'two'))", "git"),
    "relative": ("start('git', 'clone', '-q', '.', str(tmp_path / 'two'))", "git"),
    "environment": (
        "start('git', 'log', '-1', cwd=tmp_path, env={**os.environ, 'GIT_DIR': str(ROOT / '.git')})",
        "git",
    ),
    "relative_folder": (
        "start('git', '--git-dir=' + os.path.relpath(ROOT / '.git', tmp_path), 'log', '-1', cwd=tmp_path)",
        "git",
    ),
    "relative_variable": (
        "place = os.path.relpath(ROOT / '.git', tmp_path)\n"
        "    start('git', 'log', '-1', cwd=tmp_path, env={**os.environ, 'GIT_DIR': place})",
        "git",
    ),
    "linked_folder": (
        "(tmp_path / 'link').symlink_to(ROOT)\n    start('git', '--git-dir=link/.git', 'log', '-1', cwd=tmp_path)",
        "git",
    ),
    "included": (
        "(tmp_path / '.gitconfig').write_text('[include]\\n    path = other\\n')\n"
        "    start('git', '--version', env={**os.environ, 'HOME': str(tmp_path)})",
        "git",
    ),
    "linked": (
        "(tmp_path / 'link').symlink_to(ROOT)\n    start('git', 'status', '--short', cwd=tmp_path / 'link')",
        "git",
    ),
    "opened": (
        "with (made(tmp_path) / '.git/config').open('a') as config:\n"
        "        config.write(f'[core]\\n    worktree = {ROOT}\\n')\n"
        "    start('git', '--git-dir=one/.git', 'status', '--short', cwd=tmp_path)",
        "git:repository",
    ),
    "hook": (
        "hook = made(tmp_path) / '.git/hooks/post-commit'\n    hook.parent.mkdir(exist_ok=True)\n"
        "    hook.write_text('#!/bin/sh\\n')\n    hook.chmod(0o755)\n"
        "    start('git', *NAMED, 'commit', '-q', '--allow-empty', '-m', 'n', cwd=tmp_path / 'one')",
        "git:post-commit",
    ),
    "alias": ("start('git', '-c', 'alias.z=!true', 'z', cwd=made(tmp_path))", "git:dashed"),
    "stub": (
        "(tmp_path / 'git').write_text('#!/bin/sh\\n')\n    (tmp_path / 'git').chmod(0o755)\n"
        "    start(str(tmp_path / 'git'), '--version')",
        "git",
    ),
    "silent": ("start('git', '--version', env={'GIT_TRACE2_EVENT': '0', 'PATH': os.environ['PATH']})", "git"),
}


def scratch(tmp_path: Path) -> Path:
    """Make the nested session's repository, with a commit of its own, beside the folder its tests write to."""
    root = tmp_path / "repository"
    (tmp_path / "scratch").mkdir()
    named = ("-c", "user.name=t", "-c", "user.email=t@t")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), *named, "commit", "-q", "--allow-empty", "-m", "m"], check=True)
    return root


@pytest.mark.feature("dep-git-calls-followed")
def test_a_git_call_that_stays_outside_the_repository_carries_no_mark(tmp_path: Path) -> None:
    root = scratch(tmp_path)
    script = SETUP + "".join(f"def test_{name}(tmp_path):\n    {call}\n" for name, call in FOLLOWED.items())
    rows = recorded(root, script, TMPDIR=str(tmp_path / "scratch"))
    assert {name: (rows[f"test_{name}"]["files"], rows[f"test_{name}"].get("reasons")) for name in FOLLOWED} == {
        name: ([], None) for name in FOLLOWED
    }


@pytest.mark.feature("dep-git-calls-followed")
def test_a_git_call_that_touches_the_repository_or_starts_another_program_keeps_the_mark(tmp_path: Path) -> None:
    root = scratch(tmp_path)
    script = SETUP + "".join(f"def test_{name}(tmp_path):\n    {call}\n" for name, (call, _) in KEPT.items())
    rows = recorded(root, script, TMPDIR=str(tmp_path / "scratch"))
    assert {name: rows[f"test_{name}"].get("reasons") for name in KEPT} == {
        name: [[f"subprocess.Popen:{kept}", "test_sample.py", False]] for name, (_, kept) in KEPT.items()
    }


@pytest.mark.feature("dep-git-calls-followed")
def test_a_session_inside_a_recorded_one_counts_the_reads_of_its_tests_and_none_of_the_recorders(
    tmp_path: Path,
) -> None:
    inner = tmp_path / "inner"
    inner.mkdir()
    (inner / "read.txt").write_text("x")
    tests = (
        "def test_homeless():\n    start('git', '--version', env={'PATH': os.environ['PATH']})\n"
        "def test_opens():\n    os.close(os.open('read.txt', os.O_RDONLY))\n"
        "def test_looks():\n    os.stat('read.txt')\n"
    )
    outer = (
        "def test_outer():\n"
        "    import json\n    from pathlib import Path\n    from tests.ci.test_dep_children import recorded\n"
        f"    rows = recorded(Path({str(inner)!r}), {tests!r})\n"
        f"    Path({str(tmp_path / 'rows.json')!r}).write_text(json.dumps(rows))\n"
    )
    recorded(tmp_path / "outer", outer)
    rows = json.loads((tmp_path / "rows.json").read_text())
    assert {name: (row["files"], row.get("reasons")) for name, row in rows.items()} == {
        "test_homeless": ([], None),
        "test_opens": (["read.txt"], None),
        "test_looks": (["read.txt"], None),
    }


@pytest.mark.feature("dep-git-calls-followed")
@pytest.mark.parametrize(
    "lines, cause",
    [
        (['{"event": "start", "sid": "a", "argv": ["git", "gc"]}', '{"event": "exit", "sid": "a"}'], ""),
        (['{"event": "start", "sid": "a", "argv": ["git", "gc"]}'], "git:unended"),
        (['{"event": "start", "sid": "a/b", "argv": ["git", "gc"]}', '{"event": "exit", "sid": "a/b"}'], "git"),
        (['{"event": "start", "sid": "a", "argv": ["/usr/bin/git", "gc"]}', '{"event": "exit", "sid": "a"}'], ""),
        ([], "git"),
        (['{"event": "start", "si'], "git:trace"),
    ],
)
def test_a_call_counts_only_with_a_whole_trace_of_its_own(lines: list[str], cause: str) -> None:
    assert untraced([("git", "gc")], lines, ("/repository/",)) == cause
