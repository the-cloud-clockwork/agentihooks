import importlib
from pathlib import Path

import pytest


@pytest.mark.feature("mutation-stats-subprocess-reads")
@pytest.mark.parametrize(
    "unknown",
    [
        "",
        "clone(child_stack=NULL, flags=SIGCHLD) = 8",
        "socket(AF_INET, SOCK_STREAM, 0) = 3",
        'openat(AT_FDCWD, "input.json", O_RDONLY <unfinished ...>',
    ],
)
def test_native_git_reads_require_a_finished_known_child(tmp_path: Path, unknown: str) -> None:
    native_reads = importlib.import_module("scripts.ci_mutation.native_reads").native_reads

    root = tmp_path / "repo"
    root.mkdir()
    (root / "input.json").write_text("{}")
    trace = tmp_path / "child.trace"
    trace.write_text(
        f'7 openat(AT_FDCWD<{root}>, "input.json", O_RDONLY) = 3<{root}/input.json>\n'
        + (f"7 {unknown}\n" if unknown else "")
        + "7 exit_group(0) = ?\n"
    )
    assert native_reads(trace, root, (str(root) + "/",), tmp_path / "output") == (
        None if unknown else {str(root / "input.json")}
    )


@pytest.mark.feature("mutation-stats-subprocess-reads")
@pytest.mark.parametrize(
    "ending", ["", '7 openat(AT_FDCWD, "missing.json", O_RDONLY) = -1 ENOENT (No such file)\n7 exit_group(0) = ?\n']
)
def test_unknown_or_missing_native_inputs_stay_incomplete(tmp_path: Path, ending: str) -> None:
    native_reads = importlib.import_module("scripts.ci_mutation.native_reads").native_reads

    trace = tmp_path / "child.trace"
    trace.write_text(ending)
    assert native_reads(trace, tmp_path, (str(tmp_path) + "/",), tmp_path / "output") is None
