import json
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any, cast

from scripts.profiles import binding
from scripts.profiles.render import split_key


def _git(repo: str, *args: str) -> str:
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=5)
    if result.returncode:
        raise ValueError("recorded source revision unavailable")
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
        roots[locator.get("repo", "")].update(_roots(locator["path"], target))
    names: set[str] = set()
    for repo, folders in roots.items():
        revision = data.get("revisions", {}).get(repo)
        if repo and revision:
            entries = _git(repo, "ls-tree", "-r", "--name-only", revision, "--", *sorted(map(str, folders)))
            for entry in entries.splitlines():
                file = Path(entry)
                if file.name == "SKILL.md" and file.parent.parent in folders:
                    names.add(file.parent.name)
        else:
            for folder in folders:
                root = Path(repo) / folder if repo else folder
                names.update(path.parent.name for path in root.glob("*/SKILL.md") if path.is_file())
    return names


def grade(home: Path, label: str, current: tuple[Path, ...] = ()) -> tuple[list[str], bool]:
    try:
        data = binding.inspect(home, split_key(home.parent.name)[0], home.name)
        rows = json.loads((home.parent / f"{home.name}.sources.json").read_text())
        if not isinstance(rows, list) or not rows:
            raise ValueError("recorded source manifest empty")
        expected = (
            set(data["skills"])
            if "skills" in data
            else _historical_skills(cast(list[dict[str, Any]], rows), data, home.name)
        )
        present = {path.parent.name for path in (home / "skills").glob("*/SKILL.md") if path.is_file()}
        errors = [f"role {label} skills missing {name}" for name in sorted(expected - present)]
        if home.name == "claude" and (home / "rules").exists():
            errors.append(f"role {label} rules directory unexpected")
        live = {root.name: str(root) for root in current}
        revisions = cast(dict[str, str | None], data.get("revisions", {}))
        stale = any(
            revision and _git(live.get(Path(repo).name, repo), "rev-parse", "HEAD") != revision
            for repo, revision in revisions.items()
        )
        return errors, stale
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return [f"role {label} compiled profile evidence invalid"], False
