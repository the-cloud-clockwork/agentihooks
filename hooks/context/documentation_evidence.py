import re
import subprocess
from pathlib import Path
from typing import Any

from hooks.context.credential_guard import sensitive_kind
from hooks.secrets import redact
from scripts.swarm_ledger import ledger_kinds

DOC_TYPES = {".md", ".mdx", ".rst", ".adoc"}
CODE_TYPES = {".py", ".sh", ".js", ".jsx", ".ts", ".tsx", ".go", ".rs", ".json", ".toml", ".yaml", ".yml"}
COMMON = {"class", "return", "True", "False", "None", "import", "from", "self", "pass", "with", "else"}


import json

GIT_OPTIONS = {"text": True, "stderr": subprocess.DEVNULL, "timeout": 10}
VERIFY_REVISION = ("rev-parse", "--verify", "--end-of-options")
DEFAULT_REVISION = "HEAD"
INTEGRATION = "refs/remotes/origin/dev"
HEAD_MOVES = ("reflog", "--format=%H %gs", DEFAULT_REVISION)
HEAD_REVISION = ("rev-parse", DEFAULT_REVISION)
DIFF_NAMES = ("diff", "--name-only", "-z")
DIFF_CONTENT = ("diff", "--no-ext-diff", "--unified=3")
TRACKED_FILES = ("ls-files", "-z")
COMMIT_SUBJECT = ("log", "-1", "--format=%s")
GH_OPTIONS: dict[str, Any] = {"text": True, "stderr": subprocess.DEVNULL, "timeout": 60}
DIFF_SECTION = re.compile(r"^(?=diff --git )", re.MULTILINE)
DIFF_PATH = re.compile(r"diff --git a/.+? b/(.+)")
EXCLUDED_DOCS = {"AGENTS.md", "CLAUDE.md"}
READ_OPTIONS = {"errors": "replace"}
REDACT_OPTIONS = {"mode": "memory"}
TERM_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,}")
TERM_LIMIT = 32
MATCH_LIMIT = 80
MATCH_LENGTH = 256
CHANGE_LIMIT = 24000
FILE_LIMIT = 80
SOURCE_LIMIT = 200
SOURCE_BYTES = 131072


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, **GIT_OPTIONS).strip()


def matches(root: Path, sources: list[str], text: str) -> list[dict]:
    terms = list(dict.fromkeys(word for word in TERM_PATTERN.findall(text) if word not in COMMON))[:TERM_LIMIT]
    if not terms:
        return []
    pattern = re.compile(r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b", re.IGNORECASE)
    found = []
    for name in sources:
        for number, line in enumerate((root / name).read_text(**READ_OPTIONS).splitlines(), 1):
            if pattern.search(line):
                found.append({"path": name, "line": number, "text": redact(line, **REDACT_OPTIONS)[:MATCH_LENGTH]})
                if len(found) == MATCH_LIMIT:
                    return found
    return found


def _is_ancestor(root: Path, older: str, newer: str) -> bool:
    return not subprocess.run(["git", "merge-base", "--is-ancestor", older, newer], cwd=root, **GIT_OPTIONS).returncode


def _delivered_base(root: Path, base: str, head: str) -> str:
    try:
        integrated = git(root, "merge-base", INTEGRATION, head)
    except subprocess.CalledProcessError:
        return base
    if not _is_ancestor(root, base, integrated):
        return base if _is_ancestor(root, integrated, base) else integrated
    entries = (line.partition(" ") for line in git(root, *HEAD_MOVES).splitlines())
    authored = {commit for commit, _, subject in entries if subject.startswith("commit")}
    on_integration = git(root, "rev-list", f"{base}..{integrated}").split()
    return base if authored.intersection(on_integration) else integrated


def _kept(name: str) -> bool:
    return bool(name) and not sensitive_kind(name) and Path(name).suffix in CODE_TYPES | DOC_TYPES


def _local_changes(root: Path, base: str, head: str) -> tuple[list[str], str]:
    base = git(root, "merge-base", base, head) if base else head
    base = _delivered_base(root, base, head)
    files = [name for name in git(root, *DIFF_NAMES, base, head).split("\0") if _kept(name)]
    changes = git(root, *DIFF_CONTENT, base, head, "--", *files[:FILE_LIMIT]) if files else ""
    return files, changes


def _gh(*args: str) -> str:
    return subprocess.check_output(["gh", *args], **GH_OPTIONS)


def pull_request_diff(url: str) -> str:
    return _gh("pr", "diff", url, "--color", "never")


def commit_diff(link: str) -> str:
    repository, _, commit = link.removeprefix("https://github.com/").partition("/commit/")
    return _gh("api", f"repos/{repository}/commits/{commit}", "-H", "Accept: application/vnd.github.diff")


def delivered_commits(source: dict[str, Any]) -> list[str]:
    """The commit links a source task recorded, empty when it names none.

    Its evidence counts only for a kind that stores its landed commit there, and beside text only for the commits the
    done gate takes as the task's own. The done gate is imported here because the session start hook loads this module
    and needs none of it.
    """
    from scripts.swarm import done_gate

    proof: dict[str, str] = source.get("proof") or {}
    evidence = proof.get("evidence", "") if ledger_kinds.kind(source) in done_gate.COMMITTED else ""
    recorded: tuple[str, str] = (evidence, source.get("pr_url") or "")
    for text in recorded:
        links = text.split()
        if links and all(map(done_gate.COMMIT_LINK.fullmatch, links)):
            return links
        if own := _commits_beside_text(source, text):
            return own
    return []


def _commits_beside_text(source: dict[str, Any], text: str) -> list[str]:
    from scripts.swarm import done_gate
    from scripts.swarm.store import SwarmError

    links = dict.fromkeys(found[0] for found in done_gate.COMMIT_LINK.finditer(text))
    own = {link: done_gate.own_commit(source, link) for link in links}
    if None in own.values():
        raise SwarmError(f"GitHub did not answer whether the commits of task {source['id']} are its own")
    return [link for link, lands in own.items() if lands]


def delivered_changes(source: dict[str, Any]) -> tuple[list[str], str]:
    diffs = [commit_diff(link) for link in delivered_commits(source)]
    if not diffs and source.get("pr_url"):
        diffs = [pull_request_diff(source["pr_url"])]
    sections = [section for diff in diffs for section in DIFF_SECTION.split(diff) if section]
    kept = [(match.group(1), section) for section in sections if (match := DIFF_PATH.match(section))]
    kept = [(name, section) for name, section in kept if _kept(name)]
    return list(dict.fromkeys(name for name, _ in kept)), "".join(section for _, section in kept[:FILE_LIMIT])


def collect(root: Path, base: str, context: dict | None = None) -> dict:
    root = Path(root)
    context = context or {}
    try:
        head = git(root, *VERIFY_REVISION, context.get("branch") or DEFAULT_REVISION)
    except subprocess.CalledProcessError:
        head = git(root, *HEAD_REVISION)
    if context.get("id"):
        files, changes = delivered_changes(context)
    else:
        files, changes = _local_changes(root, base, head)
    tracked = git(root, *TRACKED_FILES).split("\0")
    sources = sorted(
        name
        for name in tracked
        if Path(name).suffix in DOC_TYPES
        and not sensitive_kind(name)
        and Path(name).name not in EXCLUDED_DOCS
        and not (root / name).is_symlink()
        and (root / name).is_file()
        and (root / name).stat().st_size <= SOURCE_BYTES
    )[:SOURCE_LIMIT]
    content = "\n".join(
        line[1:] for line in changes.splitlines() if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )
    return {
        "head": head,
        "files": files,
        "changes": redact(changes, **REDACT_OPTIONS)[:CHANGE_LIMIT],
        "summary": redact(git(root, *COMMIT_SUBJECT, head), **REDACT_OPTIONS),
        "doc_sources": sources,
        "docs": matches(root, sources, content or context.get("description", context.get("title", ""))),
        "source_task": json.loads(redact(json.dumps(context), **REDACT_OPTIONS)),
    }
