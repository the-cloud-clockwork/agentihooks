#!/usr/bin/env bash
set -euo pipefail

case "$1" in
  version)
    if [[ "${REUSE_TREE:-false}" == true ]]; then
      TAGS=$(git tag --list 'v*' --sort=-version:refname)
      while read -r tag; do
        if [[ "$tag" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] && [[ "$(git rev-parse "$tag^{tree}")" == "$(git rev-parse HEAD^{tree})" ]]; then
          echo "next=${tag#v}" >> "$GITHUB_OUTPUT"
          echo 'existing=true' >> "$GITHUB_OUTPUT"
          exit 0
        fi
      done <<< "$TAGS"
    fi
    CURRENT=$(git tag --list 'v*' --sort=-version:refname | python3 -c 'import re, sys; print(next(t.strip()[1:] for t in sys.stdin if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+\n?", t)))')
    IFS='.' read -r MAJOR MINOR PATCH <<< "$CURRENT"
    case "$BUMP" in
      major) MAJOR=$((MAJOR + 1)); MINOR=0; PATCH=0 ;;
      minor) MINOR=$((MINOR + 1)); PATCH=0 ;;
      patch) PATCH=$((PATCH + 1)) ;;
      *) exit 1 ;;
    esac
    echo "current=$CURRENT" >> "$GITHUB_OUTPUT"
    echo "next=${MAJOR}.${MINOR}.${PATCH}" >> "$GITHUB_OUTPUT"
    echo 'existing=false' >> "$GITHUB_OUTPUT"
    ;;
  tag)
    test "$(git rev-parse HEAD)" = "$2"
    git tag "v$3" "$2"
    test "$(git rev-parse HEAD)" = "$2"
    test "$(git rev-parse "v$3^{commit}")" = "$2"
    ;;
  verify)
    python -m pip install --constraint .github/ci-tools/build.lock build==1.6.1
    python -m build --dependency-constraints-txt .github/ci-tools/build.lock
    python - "$3" <<'PY'
import sys
import zipfile
from email.parser import Parser
from pathlib import Path

wheel, = Path("dist").glob("*.whl")
with zipfile.ZipFile(wheel) as archive:
    metadata, = (name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
    version = Parser().parsestr(archive.read(metadata).decode())["Version"]
assert version == sys.argv[1], version
print(f"Tagged wheel version: {version}")
PY
    test "$(git rev-parse HEAD)" = "$2"
    test -z "$(git status --porcelain --untracked-files=no)"
    ;;
  remote-tag)
    for attempt in 0 1 2 3; do
      if reply=$(gh api --include --method POST "repos/$GITHUB_REPOSITORY/git/refs" -f "ref=refs/tags/v$3" -f "sha=$2" 2>&1); then
        exit 0
      fi
      printf '%s\n' "$reply" >&2
      status=''
      if [[ "$reply" =~ HTTP/[0-9.]+[[:space:]]+([0-9]{3}) ]]; then
        status="${BASH_REMATCH[1]}"
      elif [[ "$reply" =~ \(HTTP[[:space:]]+([0-9]{3})\) ]]; then
        status="${BASH_REMATCH[1]}"
      fi
      if [[ "$status" != 5[0-9][0-9] && "$status" != 422 ]]; then
        exit 1
      fi
      if found=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/tags/v$3" --jq .object.sha 2>&1); then
        if [[ "$found" == "$2" ]]; then exit 0; fi
        echo 'Release tag points to another commit' >&2
        exit 1
      fi
      if [[ "$found" != *'(HTTP 404)'* || "$status" == 422 || "$attempt" == 3 ]]; then
        printf '%s\n' "$found" >&2
        exit 1
      fi
      sleep "$((5 * 2 ** attempt))"
    done
    ;;
  notes)
    PREVIOUS=$(git tag --list 'v*' --sort=-version:refname | python3 -c 'import re, sys; print(next((t for t in map(str.strip, sys.stdin) if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", t) and t != sys.argv[1]), ""))' "v$3")
    PYTHONPATH="$(dirname "${BASH_SOURCE[0]}")/.." python3 - "$2" "$PREVIOUS" "v$3" > "$4" <<'PY'
import re
import subprocess
import sys

from scripts.ci_release_notes import BODY_LIMIT, GENERATED_ROOM, fit

ref, previous, tag = sys.argv[1:]
LIMIT = BODY_LIMIT - GENERATED_ROOM


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


if previous:
    paths = git("diff", "--name-only", "--no-renames", "--diff-filter=A", previous, ref, "--", "changelog.d/").split()
else:
    paths = git("ls-tree", "-r", "--name-only", ref, "--", "changelog.d/").split()
order = ["Added", "Changed", "Deprecated", "Removed", "Fixed", "Security"]
entries = []
for path in sorted(p for p in paths if p.endswith(".md") and p != "changelog.d/README.md"):
    heading, opened = "Changed", False
    for line in git("show", f"{ref}:{path}").splitlines():
        match = re.fullmatch(r"#{2,3}\s+(.+?)\s*", line)
        if match:
            heading, opened = match.group(1), False
        elif line.strip() and opened and not line.startswith("- "):
            entries[-1][2].append(line)
        elif line.strip():
            entries.append((path, heading, [line]))
            opened = True


def render(kept):
    sections = {}
    for _, heading, lines in kept:
        sections.setdefault(heading, []).extend(lines)
    names = sorted(sections, key=lambda n: (order.index(n) if n in order else len(order), n))
    return "## Changelog\n\n" + "\n".join(f"### {n}\n\n" + "\n".join(sections[n]) + "\n" for n in names) + "\n"


def added():
    graded = re.search(r"^Graded dev revision: ([0-9a-f]{40})$", git("show", "-s", "--format=%B", ref), re.MULTILINE)
    names = ["--format=", "--name-only", "--no-renames", "--diff-filter=A"]
    command = ["git", "log", *names, graded.group(1) if graded else ref, "--", "changelog.d/"]
    return subprocess.run(command, capture_output=True, text=True).stdout.split()


def shortened():
    age = {}
    for path in added():
        age.setdefault(path, len(age))
    ranked = sorted(entries, key=lambda e: (e[1] in ("Added", "Fixed"), age.get(e[0], len(age))))
    return fit(entries, ranked, render, LIMIT, (previous, tag), "the changelog.d folder")


if entries:
    print(shortened() if len(render(entries)) > LIMIT else render(entries), end="")
PY
    ;;
  unpublished)
    RELEASED=$(cat)
    git tag --merged "$2" --list 'v*' --sort=-version:refname | python3 -c '
import re, sys
tags = [t for t in map(str.strip, sys.stdin) if re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", t) and t != sys.argv[1]]
for tag in tags[:100]:
    if tag not in sys.argv[2].split():
        print(f"::warning title=Tag without a release::{tag} of main has no GitHub release")
' "v$3" "$RELEASED"
    ;;
  *) exit 1 ;;
esac
