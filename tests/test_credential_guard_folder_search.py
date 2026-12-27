"""A content search over a folder prints no line of a credential file; every value here is made up."""

import shutil
import subprocess
from pathlib import Path

import pytest

from hooks.context import credential_guard as guard

pytestmark = pytest.mark.unit

PLANTED = "NEEDLE=made-up-value"
CREDENTIAL_NAMES = (".env", ".env.local", "conf/stack.env", "sub/.env", "sub/.netrc", "a/b/c/d/e/f/g/h/.env")
CODE_NAMES = ("a.py", "sub/c.py", "conf/d.md")
REPOSITORY = Path(__file__).resolve().parents[1]

SHELL_SEARCHES = [
    "grep -rn NEEDLE .",
    "grep -rnA3 NEEDLE .",
    "grep -d recurse NEEDLE .",
    "grep --recursive NEEDLE",
    "rgrep NEEDLE .",
    "grep -rn 'NEEDLE\\|x -c' .",
    "grep -rn NEEDLE --include='*' .",
    "grep -rn --include '.*' --include '*.py' NEEDLE .",
    "grep -n NEEDLE a.py .env*",
    "grep -n NEEDLE * conf/*",
    "if grep -rn NEEDLE .; then :; fi",
    "(grep -rn NEEDLE .)",
    "env LC_ALL=C grep -rn NEEDLE .",
    "timeout 20 grep -rn NEEDLE .",
    "find . -type f | xargs grep -n NEEDLE",
    "find . -type f -print0 | xargs -0 -n 20 grep -n NEEDLE",
    "find . -type f -exec grep -n NEEDLE {} +",
    "find . -type f -exec grep -n NEEDLE {} \\; -print",
    "git ls-files | xargs grep -n NEEDLE",
    "git grep -n NEEDLE",
    "git grep -n NEEDLE -- .",
    "git grep -n -e NEEDLE 2>/dev/null",
    "git grep -n NEEDLE # every file",
    "(git grep -n NEEDLE)",
    "git grep -n NEEDLE $(git rev-parse HEAD)",
    "git -C sub grep -n NEEDLE ..",
    "git --no-pager grep --untracked NEEDLE",
    "git grep --no-index NEEDLE .",
]


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for name in CREDENTIAL_NAMES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(PLANTED + "\n")
    for name in CODE_NAMES:
        (tmp_path / name).write_text("NEEDLE in code\n")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "-A", "-f"], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "plant"], cwd=tmp_path, check=True)
    return tmp_path


def _bash(command: str, cwd: Path) -> dict[str, object]:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}


def _grep(cwd: Path, **fields: str) -> dict[str, object]:
    return {
        "tool_name": "Grep",
        "tool_input": {"pattern": "NEEDLE", "output_mode": "content", **fields},
        "cwd": str(cwd),
    }


def _run(command: str, cwd: Path) -> str:
    return subprocess.run(["bash", "-c", command], cwd=cwd, capture_output=True, text=True).stdout


def _guarded(command: str, cwd: Path) -> str:
    verdict = guard.evaluate(_bash(command, cwd), allow_rewrite=True)
    assert verdict.block is None
    return str((verdict.rewrite or {"command": command})["command"])


@pytest.mark.parametrize("command", [*SHELL_SEARCHES, 'for f in a.py .e*; do grep -n NEEDLE "$f"; done'])
@pytest.mark.feature("credential-guard-folder-search")
def test_a_shell_search_over_a_folder_prints_code_and_no_credential_line(tree: Path, command: str) -> None:
    assert PLANTED in _run(command, tree)
    printed = _run(_guarded(command, tree), tree)
    assert "NEEDLE in code" in printed
    assert PLANTED not in printed


@pytest.mark.parametrize("command", SHELL_SEARCHES)
@pytest.mark.feature("credential-guard-folder-search")
def test_without_a_rewrite_the_search_is_refused_and_no_value_is_named(tree: Path, command: str) -> None:
    refusal = guard.evaluate(_bash(command, tree)).block
    assert refusal
    assert "Exclude credential files from the search" in refusal
    assert PLANTED not in refusal


@pytest.mark.parametrize(
    "command",
    [
        f"grep {guard.GREP_EXCLUDES} -rn NEEDLE .",
        f"grep -rn NEEDLE --include='*.py' {guard.GREP_EXCLUDES} .",
        "grep -rn NEEDLE --include='*.py' .",
        f"rg {guard.RG_EXCLUDES} NEEDLE .",
        "rg -g '*.{py,md}' NEEDLE .",
        "find . -type f | xargs grep -n NEEDLE " + guard.GREP_EXCLUDES,
        "git grep -n NEEDLE -- " + guard.GIT_EXCLUDES,
        "git grep -n NEEDLE -- '*.py'",
    ],
)
@pytest.mark.feature("credential-guard-folder-search")
def test_the_way_the_refusal_names_passes_without_a_rewrite(tree: Path, command: str) -> None:
    assert guard.evaluate(_bash(command, tree)) == guard.ALLOW


@pytest.mark.parametrize(
    "command", ["git grep -n NEEDLE HEAD~1", "git grep -n NEEDLE HEAD~1 -- '*.env'", "git grep -n --cached NEEDLE"]
)
@pytest.mark.feature("credential-guard-folder-search")
def test_a_git_search_of_files_no_folder_holds_any_more_is_refused(tree: Path, command: str) -> None:
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    for name in CREDENTIAL_NAMES:
        (tree / name).unlink()
    if "--cached" not in command:
        subprocess.run([*git, "commit", "-qam", "drop"], cwd=tree, check=True)
    assert PLANTED in _run(command, tree)
    assert guard.evaluate(_bash(command, tree)).block
    assert guard.evaluate(_bash("git grep -n NEEDLE HEAD -- '*.py'", tree)) == guard.ALLOW


@pytest.mark.feature("credential-guard-folder-search")
def test_an_untracked_credential_file_refuses_only_the_git_searches_that_read_it(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", "."], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("NEEDLE in code\n")
    subprocess.run(["git", "add", "a.py"], cwd=tmp_path, check=True)
    (tmp_path / ".env").write_text(PLANTED + "\n")
    assert guard.evaluate(_bash("git grep -n NEEDLE", tmp_path)) == guard.ALLOW
    assert PLANTED not in _run("git grep -n NEEDLE", tmp_path)
    assert guard.evaluate(_bash("git grep -n --untracked NEEDLE", tmp_path)).block


@pytest.mark.parametrize(
    "command", ["grep -rn NEEDLE .>/dev/stdout", "grep -rn NEEDLE conf&>/dev/stdout", "rg NEEDLE .&"]
)
@pytest.mark.feature("credential-guard-folder-search")
def test_an_operator_glued_to_the_folder_does_not_hide_it(tree: Path, command: str) -> None:
    assert guard.evaluate(_bash(command, tree)).block


@pytest.mark.parametrize("folder", ["build", "dist"])
@pytest.mark.feature("credential-guard-folder-search")
def test_a_build_folder_is_scanned_too(tmp_path: Path, folder: str) -> None:
    (tmp_path / folder).mkdir()
    (tmp_path / folder / ".env").write_text(PLANTED + "\n")
    assert guard.evaluate(_bash("grep -rn NEEDLE .", tmp_path)).block


@pytest.mark.feature("credential-guard-folder-search")
def test_a_startup_file_the_refusal_names_can_be_left_out_by_name(tmp_path: Path) -> None:
    (tmp_path / ".bashrc").write_text(PLANTED + "\n")
    refusal = guard.evaluate(_bash("grep -rn NEEDLE .", tmp_path)).block
    assert refusal and ".bashrc" in refusal
    assert guard.evaluate(_bash("grep -rn --exclude=.bashrc NEEDLE .", tmp_path)) == guard.ALLOW


@pytest.fixture
def startup_tree(tmp_path: Path) -> Path:
    (tmp_path / "sub").mkdir()
    for name in guard.SHELL_RC:
        (tmp_path / name).write_text(PLANTED + "\n")
        (tmp_path / "sub" / name).write_text(PLANTED + "\n")
    (tmp_path / "a.py").write_text("NEEDLE in code\n")
    subprocess.run(["git", "init", "-q", "."], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A", "-f"], cwd=tmp_path, check=True)
    return tmp_path


@pytest.mark.parametrize(
    "command",
    ["grep -rn NEEDLE .", "git grep -n NEEDLE", "find . -type f | xargs grep -n NEEDLE", "rg --hidden NEEDLE ."],
)
@pytest.mark.feature("credential-guard-folder-search")
def test_a_narrowed_search_prints_no_line_of_a_shell_startup_file(startup_tree: Path, command: str) -> None:
    rewritten = _guarded(command, startup_tree)
    assert [name for name in sorted(guard.SHELL_RC) if name not in rewritten] == []
    if command.startswith("rg") and not shutil.which("rg"):
        return
    assert PLANTED in _run(command, startup_tree)
    printed = _run(rewritten, startup_tree)
    assert "NEEDLE in code" in printed
    assert PLANTED not in printed


@pytest.mark.parametrize(
    "command",
    [
        f"grep {guard.GREP_EXCLUDES} -rn NEEDLE .",
        f"rg --hidden {guard.RG_EXCLUDES} NEEDLE .",
        f"git grep -n NEEDLE -- {guard.GIT_EXCLUDES}",
    ],
)
@pytest.mark.feature("credential-guard-folder-search")
def test_the_way_the_refusal_names_leaves_startup_files_out(startup_tree: Path, command: str) -> None:
    assert guard.evaluate(_bash(command, startup_tree)) == guard.ALLOW


@pytest.mark.feature("credential-guard-folder-search")
def test_the_grep_tool_excludes_name_each_credential_file_once() -> None:
    names = guard.GREP_TOOL_EXCLUDES.partition("{")[2].partition("}")[0].split(",")
    assert sorted(names) == sorted({".env", ".env.*", "*.env", *guard.CREDENTIAL_FILES, *guard.SHELL_RC})


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("rg -L NEEDLE .", "rg {} -L NEEDLE ."),
        ("rg -tsql NEEDLE", "rg {} -tsql NEEDLE"),
        ("rg --hidden -g '.*' NEEDLE .", "rg --hidden -g '.*' {} NEEDLE ."),
        ("rg --hidden -ng '.env*' NEEDLE .", "rg --hidden -ng '.env*' {} NEEDLE ."),
        ("rg --glob='.env' NEEDLE .", "rg --glob='.env' {} NEEDLE ."),
    ],
)
@pytest.mark.feature("credential-guard-folder-search")
def test_rg_leaves_credential_files_out_after_the_globs_of_the_caller(tree: Path, command: str, expected: str) -> None:
    rewritten = _guarded(command, tree)
    assert rewritten == expected.format(guard.RG_EXCLUDES)
    if shutil.which("rg"):
        assert PLANTED not in _run(rewritten, tree)


@pytest.mark.feature("credential-guard-folder-search")
def test_rg_case_blind_globs_do_not_bring_a_credential_file_back(tree: Path) -> None:
    rewritten = _guarded("rg --hidden --iglob '.*' NEEDLE .", tree)
    assert "--iglob '.*' --iglob '!.env'" in rewritten
    if shutil.which("rg"):
        assert PLANTED not in _run(rewritten, tree)


@pytest.mark.parametrize(
    "command", ["rg NEEDLE conf/*", "find . -type f | xargs rg NEEDLE", "ag NEEDLE", "ag NEEDLE conf", "ack NEEDLE ."]
)
@pytest.mark.feature("credential-guard-folder-search")
def test_a_search_no_exclude_can_narrow_is_refused(tree: Path, command: str) -> None:
    refusal = guard.evaluate(_bash(command, tree), allow_rewrite=True).block
    assert refusal and "--exclude=.env" in refusal


@pytest.mark.feature("credential-guard-folder-search")
def test_find_roots_are_scanned_when_xargs_feeds_the_search(
    tree: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    clean = tmp_path_factory.mktemp("clean")
    assert guard.evaluate(_bash(f"find {tree} -type f | xargs rg NEEDLE", clean)).block
    assert guard.evaluate(_bash(f"find {clean} -type f | xargs rg NEEDLE", tree)) == guard.ALLOW


@pytest.mark.parametrize(
    "command",
    [
        "grep -rl NEEDLE .",
        "grep -rc NEEDLE .",
        "rg -l NEEDLE",
        "rg --files-with-matches NEEDLE .",
        "git grep -l NEEDLE",
        "git grep --name-only NEEDLE",
        "grep -n NEEDLE a.py",
        "cat a.py | grep NEEDLE",
        "ps aux | grep NEEDLE",
        "command -v rg",
        "echo grep -r NEEDLE .",
        "git log --grep=NEEDLE",
        "docker exec box grep -r NEEDLE /srv",
        "find . -name '*.py' | xargs grep -n NEEDLE",
        "grep -n NEEDLE .env.example",
    ],
)
@pytest.mark.feature("credential-guard-folder-search")
def test_a_search_that_opens_no_credential_file_is_left_alone(tree: Path, command: str) -> None:
    (tree / ".env.example").write_text("NEEDLE=\n")
    assert guard.evaluate(_bash(command, tree), allow_rewrite=True) == guard.ALLOW


@pytest.mark.parametrize("glob", ["", "*.py", "*", ".*", "*.{py,env}", "!.env"])
@pytest.mark.feature("credential-guard-folder-search")
def test_the_grep_tool_over_a_folder_leaves_credential_files_out(tree: Path, glob: str) -> None:
    verdict = guard.evaluate(_grep(tree, path=str(tree), glob=glob), allow_rewrite=True)
    assert verdict.block is None
    narrowed = f"{glob} {guard.GREP_TOOL_EXCLUDES}".strip()
    assert verdict.rewrite == {"glob": narrowed}
    if shutil.which("rg"):
        parts = [part for word in narrowed.split() for part in ("--glob", word)]
        printed = subprocess.run(["rg", "--hidden", *parts, "NEEDLE", "."], cwd=tree, capture_output=True, text=True)
        assert "NEEDLE in code" in printed.stdout or glob == ".*"
        assert PLANTED not in printed.stdout


@pytest.mark.feature("credential-guard-folder-search")
def test_the_grep_tool_without_a_path_searches_the_working_folder(tree: Path) -> None:
    assert guard.evaluate(_grep(tree), allow_rewrite=True).rewrite == {"glob": guard.GREP_TOOL_EXCLUDES}
    assert guard.evaluate(_grep(tree)).block


@pytest.mark.parametrize("glob", ["", "*", ".*", "**/*", "*.{py,env}", "!.env", "conf/**"])
@pytest.mark.feature("credential-guard-folder-search")
def test_the_grep_tool_is_refused_where_the_call_can_not_be_rewritten(tree: Path, glob: str) -> None:
    refusal = guard.evaluate(_grep(tree, path=".", glob=glob)).block
    assert refusal and guard.GREP_TOOL_EXCLUDES in refusal
    assert PLANTED not in refusal


@pytest.mark.parametrize(
    "fields",
    [
        {"glob": guard.GREP_TOOL_EXCLUDES},
        {"glob": "*.py"},
        {"glob": "src/**/*.{py,md}"},
        {"type": "py"},
        {"output_mode": "files_with_matches"},
        {"output_mode": "count"},
        {"path": "a.py"},
        {"path": ".env.example"},
    ],
)
@pytest.mark.feature("credential-guard-folder-search")
def test_the_grep_tool_passes_when_no_credential_file_can_print(tree: Path, fields: dict[str, str]) -> None:
    (tree / ".env.example").write_text("NEEDLE=\n")
    assert guard.evaluate(_grep(tree, **fields)) == guard.ALLOW


@pytest.mark.parametrize("glob", [".env", "*.py,.env", "*.py stack.env"])
@pytest.mark.feature("credential-guard-folder-search")
def test_a_grep_tool_glob_that_names_a_credential_file_stays_refused(tree: Path, glob: str) -> None:
    assert guard.evaluate(_grep(tree, glob=glob), allow_rewrite=True).block


@pytest.mark.feature("credential-guard-folder-search")
def test_glob_lists_names_and_read_opens_no_folder(tree: Path) -> None:
    listing = {"tool_name": "Glob", "tool_input": {"pattern": "**/*", "path": str(tree)}, "cwd": str(tree)}
    assert guard.evaluate(listing, allow_rewrite=True) == guard.ALLOW
    read = {"tool_name": "Read", "tool_input": {"file_path": str(tree / "conf/stack.env")}, "cwd": str(tree)}
    assert guard.evaluate(read, allow_rewrite=True).block


@pytest.mark.feature("credential-guard-folder-search")
def test_a_folder_too_large_to_scan_is_refused_until_the_search_leaves_credentials_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(4):
        (tmp_path / f"{number}.py").write_text("NEEDLE in code\n")
    monkeypatch.setattr(guard, "SCAN_MAX_ENTRIES", 3)
    assert guard.evaluate(_bash("grep -rn NEEDLE .", tmp_path)).block
    assert guard.evaluate(_bash(f"grep {guard.GREP_EXCLUDES} -rn NEEDLE .", tmp_path)) == guard.ALLOW


@pytest.mark.feature("credential-guard-folder-search")
def test_a_normal_search_over_this_repository_prints_the_same_lines() -> None:
    command = "grep -rn --include='*.py' 'def decide_grep' hooks"
    expected = _run(command, REPOSITORY)
    assert "credential_guard.py" in expected
    assert _run(_guarded(command, REPOSITORY), REPOSITORY) == expected


@pytest.mark.feature("credential-guard-folder-search")
def test_a_normal_grep_tool_search_over_this_repository_is_not_refused() -> None:
    assert guard.evaluate(_grep(REPOSITORY, path=str(REPOSITORY / "hooks")), allow_rewrite=True).block is None
    assert guard.evaluate(_grep(REPOSITORY, path=str(REPOSITORY / "hooks"))) == guard.ALLOW
