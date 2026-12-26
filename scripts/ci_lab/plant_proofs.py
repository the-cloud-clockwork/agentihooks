import json
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

CATALOG = Path("tests/ci_lab/plants")
IDENTITY = {
    "GIT_AUTHOR_NAME": "CI lab plant",
    "GIT_AUTHOR_EMAIL": "ci-lab@example.invalid",
    "GIT_COMMITTER_NAME": "CI lab plant",
    "GIT_COMMITTER_EMAIL": "ci-lab@example.invalid",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+00:00",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+00:00",
}


@dataclass(frozen=True)
class Pair:
    name: str
    base: str
    green: str
    red: str
    gate: str
    reason: str
    also: tuple[str, ...] = ()
    retry: bool = False
    clean: bool = False


def _git(root: Path, *arguments: str, data: str | None = None, environ: Mapping[str, str] | None = None) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *arguments],
        input=data,
        env={**os.environ, **(environ or {})},
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    ).stdout


def _addable(root: Path, revision: str, path: str) -> bool:
    module = re.fullmatch(r"tests/ci_lab/test_[a-z0-9_]+\.py", path) is not None
    return module and not _git(root, "ls-tree", revision, "--", path)


def _edited(root: Path, name: str, revision: str, edits: Sequence[Mapping[str, str]]) -> dict[str, tuple[str, str]]:
    files: dict[str, tuple[str, str]] = {}
    additions = sum(not edit["before"] for edit in edits)
    for edit in edits:
        path = edit["path"]
        if not edit["before"] and (additions > 1 or not _addable(root, revision, path)):
            raise ValueError(f"{name}: {path} has an edit with an empty old text")
        if path not in files:
            entry = _git(root, "ls-tree", revision, "--", path).split()
            if not entry and edit["before"]:
                raise ValueError(f"{name}: {path} is missing in the base")
            files[path] = (entry[0], _git(root, "show", f"{revision}:{path}")) if entry else ("100644", "")
        mode, source = files[path]
        if source.count(edit["before"]) != 1:
            raise ValueError(f"{name}: {path} must match its edit exactly once")
        files[path] = (mode, source.replace(edit["before"], edit["after"]))
    return files


def _tree(root: Path, revision: str, files: Mapping[str, tuple[str, str]]) -> str:
    directory = (root / _git(root, "rev-parse", "--git-path", "index").strip()).parent
    with TemporaryDirectory(dir=directory) as temporary:
        environ = {**os.environ, **IDENTITY, "GIT_INDEX_FILE": str(Path(temporary) / "index")}
        _git(root, "read-tree", revision, environ=environ)
        for path, (mode, source) in files.items():
            blob = _git(root, "hash-object", "-w", "--stdin", data=source).strip()
            _git(root, "update-index", "--add", "--cacheinfo", f"{mode},{blob},{path}", environ=environ)
        return _git(root, "write-tree", environ=environ).strip()


def prepare(root: Path, name: str, base: str) -> Pair:
    if re.fullmatch(r"[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)*", name) is None:
        raise ValueError("a plant name contains lowercase words and hyphens")
    fixture = json.loads((root / CATALOG / f"{name}.json").read_text())
    revision = _git(root, "rev-parse", "--verify", f"{base}^{{commit}}").strip()
    twin = fixture.get("twin", [])
    trees = [_tree(root, revision, _edited(root, name, revision, edits)) for edits in (twin, twin + fixture["edits"])]
    title = f"CI lab {name if twin else 'clean'} twin\n"
    green = _git(root, "commit-tree", trees[0], "-p", revision, data=title, environ=IDENTITY).strip()
    red = _git(root, "commit-tree", trees[1], "-p", green, data=f"CI lab {name} plant\n", environ=IDENTITY).strip()
    also, retry = tuple(fixture.get("also", ())), fixture.get("retry", False)
    return Pair(name, revision, green, red, fixture["gate"], fixture["reason"], also, retry, not twin)
