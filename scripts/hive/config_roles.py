import json
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from scripts.profiles import binding, compiled
from scripts.profiles.render import STAMP, split_key


def _git(repo: str, *args: str) -> str:
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=5)
    if result.returncode:
        raise ValueError
    return result.stdout.strip()


def _roots(path: str, target: str) -> set[Path]:
    source = Path(path)
    if ".claude" in source.parts:
        index = source.parts.index(".claude")
        root = Path(*source.parts[:index])
    elif source.parent.name == "rules":
        return {source.parent.parent / "skills"}
    else:
        root = source.parent
    roots = {root / ".claude" / "skills"}
    if target == "codex":
        roots.add(root / ".codex" / "skills")
    return roots


def _historical_skills(rows: list[dict[str, Any]], data: dict[str, Any], target: str) -> set[str]:
    roots: dict[str, set[Path]] = defaultdict(set)
    for row in rows:
        locator = row["locator"]
        roots[locator["repo"]].update(_roots(locator["path"], target))
    names: set[str] = set()
    for repo, folders in roots.items():
        revision = data["revisions"].get(repo)
        if repo:
            entries = _git(repo, "ls-tree", "-r", "--name-only", revision, "--", *sorted(map(str, folders)))
            for entry in entries.splitlines():
                file = Path(entry)
                if file.name == "SKILL.md" and file.parent.parent in folders:
                    names.add(file.parent.name)
    return names


def grade(
    home: Path, label: str, current: tuple[Path, ...] = (), notes: list[str] | None = None
) -> tuple[list[str], bool]:
    try:
        data = binding.inspect(home, split_key(home.parent.name)[0], home.name)
        rows: list[dict[str, Any]] = json.loads((home.parent / f"{home.name}.sources.json").read_text())
        if type(rows) is not list or not rows:
            raise ValueError
        expected = set(data["skills"]) if "skills" in data else _historical_skills(rows, data, home.name)
        unversioned = "skills" not in data and any(not row["locator"]["repo"] for row in rows)
        if unversioned:
            expected.update(path.name for path in (home / "skills").iterdir() if path.is_dir() or path.is_symlink())
            if notes is not None:
                notes.append("legacy package skill inventory unavailable")
        present = {path.parent.name for path in (home / "skills").glob("*/SKILL.md") if path.is_file()}
        errors = [f"role {label} skills missing {name}" for name in sorted(expected - present)]
        if home.name == "claude" and (home / compiled.RULES).exists():
            stamp: dict[str, Any] = json.loads((home / STAMP).read_text())
            if stamp.get(compiled.KEY) is not True:
                errors.append(f"role {label} rules directory unexpected")
        live = {root.name: str(root) for root in current}
        revisions: dict[str, str | None] = data["revisions"]
        stale = unversioned or any(
            revision and _git(live.get(Path(repo).name, repo), "rev-parse", "HEAD") != revision
            for repo, revision in revisions.items()
        )
        return errors, stale
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return [f"role {label} compiled profile evidence invalid"], False
