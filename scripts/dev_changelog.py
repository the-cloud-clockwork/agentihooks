"""Renders the dev log: one page listing every commit on dev, grouped by day, with its changelog note and release status."""

from __future__ import annotations

import argparse
import re
import subprocess
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

DAYS_DEFAULT = 31
FIELD = "\x1f"
LOG_FORMAT = f"--format=%H{FIELD}%cI{FIELD}%s"
TITLE_SUFFIX = re.compile(r";\s*(?:task\s+\S+,\s*)?(?:refs|closes)\s+#\d+\s*$")
HEADING = re.compile(r"^###\s*(\w+)\s*\n+")
TAG_PATTERN = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
BULLET = re.compile(r"^-\s*")
GRADED = re.compile(r"Graded dev revision: ([0-9a-f]{40})")


@dataclass
class Fragment:
    """A changelog.d note a commit added, with its Keep a Changelog section."""

    kind: str
    body: str


@dataclass
class Release:
    """A stable tag and the dev revision it promoted."""

    tag: str
    graded_sha: str
    date: str


@dataclass
class Entry:
    """One dev commit as it appears on the dev log page."""

    sha: str
    when: datetime
    title: str
    fragment: Fragment | None
    release: str | None


def git(*args: str, repo: Path) -> str:
    """Runs git in ``repo`` and returns its stripped stdout."""
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def plain_title(subject: str) -> str:
    """The commit subject without its trailing ``; task ..., refs #N`` or ``; closes #N`` clause."""
    return TITLE_SUFFIX.sub("", subject).strip()


def split_fragment(text: str) -> Fragment:
    """A changelog.d fragment's Keep a Changelog heading and the note body under it."""
    match = HEADING.match(text)
    if not match:
        return Fragment("", text.strip())
    return Fragment(match.group(1), text[match.end() :].strip())


def added_fragment(repo: Path, sha: str) -> Fragment | None:
    """The changelog.d fragment ``sha`` added, if any."""
    changed = git("diff-tree", "--no-commit-id", "--name-status", "-r", sha, repo=repo).splitlines()
    added = [
        line.split("\t", 1)[1]
        for line in changed
        if line.startswith("A\t") and line.split("\t", 1)[1].startswith("changelog.d/")
    ]
    if not added:
        return None
    return split_fragment(git("show", f"{sha}:{added[0]}", repo=repo))


def dev_commits(repo: Path, dev_ref: str, since: datetime) -> list[tuple[str, datetime, str]]:
    """Every commit on ``dev_ref`` at or after ``since``, newest first."""
    records = git("log", dev_ref, LOG_FORMAT, f"--since={since.isoformat()}", repo=repo).splitlines()
    commits: list[tuple[str, datetime, str]] = []
    for record in records:
        sha, when, subject = record.split(FIELD)
        commits.append((sha, datetime.fromisoformat(when), subject))
    return commits


def topo_order(repo: Path, dev_ref: str) -> dict[str, int]:
    """Every commit reachable from ``dev_ref``, mapped to its position from oldest to newest."""
    shas = git("rev-list", "--topo-order", "--reverse", dev_ref, repo=repo).splitlines()
    return {sha: index for index, sha in enumerate(shas)}


def releases(repo: Path, dev_ref: str, order: dict[str, int]) -> list[Release]:
    """Every stable release tag, sorted by how far along ``dev_ref`` its graded revision reaches."""
    found: list[Release] = []
    for line in git("for-each-ref", "--format=%(refname:short)", "refs/tags", repo=repo).splitlines():
        if not TAG_PATTERN.fullmatch(line):
            continue
        body = git("cat-file", "-p", f"{line}^{{commit}}", repo=repo)
        match = GRADED.search(body)
        if not match or match.group(1) not in order:
            continue
        date = git("log", "-1", "--format=%cs", line, repo=repo).strip()
        found.append(Release(line, match.group(1), date))
    return sorted(found, key=lambda release: order[release.graded_sha])


def release_for(sha: str, order: dict[str, int], ordered_releases: list[Release]) -> str | None:
    """The oldest release whose graded revision reaches ``sha``, or ``None`` when it has not shipped yet."""
    if sha not in order:
        return None
    positions = [order[release.graded_sha] for release in ordered_releases]
    index = bisect_left(positions, order[sha])
    if index == len(ordered_releases):
        return None
    release = ordered_releases[index]
    return f"{release.tag} ({release.date})"


def build_entries(repo: Path, dev_ref: str = "origin/dev", days: int = DAYS_DEFAULT) -> list[Entry]:
    """Every dev commit of the last ``days`` days, newest first, with its fragment and release status."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    order = topo_order(repo, dev_ref)
    ordered_releases = releases(repo, dev_ref, order)
    entries: list[Entry] = []
    for sha, when, subject in dev_commits(repo, dev_ref, since):
        entries.append(
            Entry(
                sha=sha,
                when=when,
                title=plain_title(subject),
                fragment=added_fragment(repo, sha),
                release=release_for(sha, order, ordered_releases),
            )
        )
    return entries


def render_entry(entry: Entry, repository: str) -> str:
    """One entry's Markdown block."""
    link = f"https://github.com/{repository}/commit/{entry.sha}"
    when = entry.when.astimezone(timezone.utc).strftime("%H:%M UTC")
    status = entry.release or "**Unreleased**"
    lines = [f"- **{when}** — {entry.title} — [`{entry.sha[:12]}`]({link}) — {status}"]
    if entry.fragment is not None:
        label = f"**{entry.fragment.kind}:** " if entry.fragment.kind else ""
        for position, raw in enumerate(entry.fragment.body.splitlines()):
            line = BULLET.sub("", raw)
            prefix = label if position == 0 else ""
            lines.append(f"  {prefix}{line}" if line else "")
    return "<br>\n".join(lines)


def render_page(entries: list[Entry], repository: str, days: int) -> str:
    """The full dev log Markdown page, newest first, grouped by day, with unreleased entries called out at the top."""
    unreleased = [entry for entry in entries if entry.release is None]
    parts = [
        "---",
        "title: Dev Log",
        "nav_order: 2",
        "permalink: /devlog/",
        "---",
        "",
        "# Dev Log",
        "",
        f"Every commit on `dev`, newest first, for the last {days} days. Updated by CI after every push to `dev`.",
        "",
    ]
    if unreleased:
        parts += ["## Unreleased", ""]
        parts += [render_entry(entry, repository) for entry in unreleased]
        parts += [""]
    parts += ["## History", ""]
    current_day = ""
    for entry in entries:
        day = entry.when.astimezone(timezone.utc).strftime("%Y-%m-%d")
        if day != current_day:
            parts += [f"### {day}", ""]
            current_day = day
        parts.append(render_entry(entry, repository))
    if not entries:
        parts.append("No commits in this window.")
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    """Writes the dev log page for ``--repo`` to ``--out``."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--git-root", type=Path, default=Path("."))
    parser.add_argument("--dev-ref", default="origin/dev")
    parser.add_argument("--days", type=int, default=DAYS_DEFAULT)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    entries = build_entries(args.git_root, args.dev_ref, args.days)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_page(entries, args.repository, args.days))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
