"""The build gate: a swarm engineer or CI agent edits and commits only inside its traced plan and task territory.

Areas are repo-relative path prefixes: the kept pieces of a passing trace-plan verdict for the current plan.md, and the
task's territory on the ledger. Every edit before that verdict is refused. The task work folder, ~/scratchpad and a
file outside any git work tree are exempt. An unchecked verdict lets every edit through, counted in the gate log.
"""

import os
import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from scripts.gates import log
from scripts.gates.base import Call, Decision, Who
from scripts.gates.identity import program_index, simple_commands
from scripts.swarm import naming, trace_plan
from scripts.swarm_ledger import ledger_workspace

if TYPE_CHECKING:
    from scripts.gates.verdicts import Verdicts

LANES = frozenset({"eng", "ci", "review"})
EDIT_TOOLS = {"Edit": "file_path", "Write": "file_path", "MultiEdit": "file_path", "NotebookEdit": "notebook_path"}
SERENA = "mcp__serena__"
SERENA_EDITS = frozenset(
    {
        "replace_symbol_body",
        "insert_after_symbol",
        "insert_before_symbol",
        "replace_content",
        "replace_in_files",
        "rename_symbol",
        "safe_delete_symbol",
        "create_text_file",
    }
)
PATCH_START = "*** Begin Patch"
PATCH_TARGET = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE)
ALL_SHORT = re.compile(r"^-[A-Za-z]*a[A-Za-z]*$")
SHOWN = 5
NO_VALUE = ""
WHOLE_PROJECT = ""
ALWAYS = (trace_plan.CLEARANCE.as_posix(), trace_plan.CLEARANCE_FOLDER.as_posix())


def _area(entry):
    return str(entry).strip().removeprefix("./").rstrip("/")


def within(path: str, areas: list[str], repo: str) -> bool:
    """True when path, inside repository repo, falls under an area written plain or as repo/area or repo:area."""
    forms = [form for area in map(_area, areas) if area for form in _forms(area, repo)]
    return any(path == form or path.startswith(form + "/") for form in forms)


def _forms(area: str, repo: str) -> tuple[str, ...]:
    """The area as written, and the area inside repo when it opens with repo and a slash or a colon."""
    return (area, area.removeprefix(f"{repo}/"), _area(area.removeprefix(f"{repo}:"))) if repo else (area,)


def git_root(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _serena_repository(call: Call) -> str:
    from hooks.context.serena_binding import activated_root, root_for

    directory = root_for(call.session, call.agent) or activated_root(call.session, call.agent) or call.cwd
    root = git_root(Path(directory).resolve()) if directory else None
    return naming.repo_name(root) if root else NO_VALUE


def task_territory(ledger_dir, slug, task):
    from scripts.swarm_ledger.storage import read_ledger

    doc = read_ledger(ledger_dir, slug, f"tasks/{task}") or {}
    row = next((t for t in doc.get("tasks", []) if isinstance(t, dict) and t.get("id") == task), {})
    return list(row.get("territory") or [])


def task_ids(ledger_dir: Path, slug: str) -> tuple[str, ...]:
    from scripts.swarm_ledger.storage import read_ids

    return read_ids(ledger_dir, slug, "tasks")


def _git_commits(command, cwd):
    """(directory, all tracked changes) for each git commit in command, following cd and git -C."""
    where = Path(cwd)
    for words in simple_commands(command):
        index = program_index(words)
        if index is None:
            continue
        program, rest = PurePosixPath(words[index]).name, iter(words[index + 1 :])
        if program == "cd":
            where = where / os.path.expanduser(next(rest, "~"))
        elif program == "git":
            yield from _commit_in(rest, where)


def _commit_in(rest, directory):
    for word in rest:
        if word == "-C":
            directory = directory / next(rest, NO_VALUE)
        elif word == "-c":
            next(rest, None)
        elif not word.startswith("-"):
            if word == "commit":
                yield directory, any(arg == "--all" or ALL_SHORT.match(arg) for arg in rest)
            return


def _git_names(directory: Path, everything: bool) -> list[str]:
    """Files a commit in directory records, less those whose content equals a merge head origin/dev holds."""
    names = _diff_names(directory, "HEAD" if everything else "--cached") or []
    if _git(directory, "merge-base", "--is-ancestor", "MERGE_HEAD", "origin/dev").returncode == 0:
        beside_dev = _diff_names(directory, *([] if everything else ["--cached"]), "MERGE_HEAD")
        names = [name for name in names if beside_dev is None or name in beside_dev]
    return names


def _diff_names(directory: Path, *against: str) -> list[str] | None:
    out = _git(directory, "diff", "--name-only", "-z", *against)
    return [name for name in out.stdout.split("\0") if name] if out.returncode == 0 else None


def _git(directory: Path, *words: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(directory), *words], capture_output=True, text=True)


def _patch_targets(call, key):
    body = str(call.tool_input.get("content"))
    found = PATCH_TARGET.findall(body) if PATCH_START in body else []
    return [target.strip() for target in found] or [call.tool_input.get(key)]


def plan_areas(
    folder: Path, who: Who, registered: tuple[str, ...], state: dict[str, Any]
) -> tuple[str, str | list[str]]:
    """(pass, the kept pieces' areas), (unchecked, []) or (fail, the refusal)."""
    trace = f"agentihooks swarm {who.swarm} trace-plan"
    try:
        pieces = trace_plan.parse((folder / trace_plan.PLAN).read_text(), who.task, registered)
    except OSError:
        return (
            trace_plan.FAIL,
            f"build gate: no traced plan yet. Write {folder / trace_plan.PLAN}, {trace_plan.FORMAT}, then run {trace}",
        )
    except ValueError as exc:
        return trace_plan.FAIL, f"build gate: {exc}, then run {trace}"
    record = trace_plan.load(folder)
    if record.get("plan_hash") != trace_plan.plan_hash(pieces, state):
        return trace_plan.FAIL, f"build gate: plan.md has no verdict for its current text. Run {trace}"
    if record["verdict"] == trace_plan.UNCHECKED:
        return trace_plan.UNCHECKED, []
    if record["verdict"] != trace_plan.PASS:
        reasons = " and ".join(record["reasons"])
        return trace_plan.FAIL, f"build gate: the plan failed its trace: {reasons}. Revise plan.md and run {trace}"
    return trace_plan.PASS, [area for row in record["pieces"] if row["kept"] for area in row["areas"]]


def refusal(who, outside, areas, plan):
    shown = ", ".join(outside[:SHOWN]) + (f" and {len(outside) - SHOWN} more" if len(outside) > SHOWN else "")
    return (
        f"build gate: outside your traced plan: {shown}. Kept areas and territory: {', '.join(areas) or 'none'}. "
        f"If the task needs it, append a piece to {plan}, {trace_plan.FORMAT}, and run "
        f"agentihooks swarm {who.swarm} trace-plan; otherwise propose it: agentihooks api --slug {who.swarm} "
        f'--as {who.name} followup add "<text>"'
    )


def committed_paths(directory: Path, revision: str = "HEAD") -> list[tuple[str, str]]:
    root = git_root(directory)
    if root is None:
        raise RuntimeError("cannot compare landing with origin/dev outside a Git repository")
    result = _git(root, "diff", "--name-only", "--no-renames", "-z", f"origin/dev...{revision}", "--")
    if result.returncode:
        raise RuntimeError("cannot compare landing with origin/dev; the committed diff could not be read")
    repo = naming.repo_name(root)
    return [(repo, path) for path in result.stdout.split("\0") if path]


def scope_decision(
    call: Call,
    who: Who,
    state: "Verdicts",
    environ: Mapping[str, str],
    touched: Callable[[Call, Path], list[tuple[str, str]]],
) -> Decision:
    if not (who.pinned and who.task) or naming.lane_of(who.name) not in LANES:
        return Decision()
    folder = ledger_workspace.folder(who.swarm, who.task)
    paths = touched(call, folder)
    if not paths:
        return Decision()
    ledger_dir = Path(environ.get("LEDGER_DIR") or Path.home() / "development-ledger").expanduser()
    from scripts.swarm_ledger.storage import read_ledger

    doc = read_ledger(ledger_dir, who.swarm, f"tasks/{who.task}") or {}
    status, value = plan_areas(folder, who, task_ids(ledger_dir, who.swarm), trace_plan.intent(doc, who.task))
    if status == trace_plan.UNCHECKED:
        reason = f"unchecked plan, edit allowed: {', '.join(path for _, path in paths[:SHOWN])}"
        log.append(state.slug, log.Row.of(state.gate, "count", who, call.tool, reason), state.home)
        return Decision()
    if status != trace_plan.PASS:
        return Decision.deny(value)
    outside = [(repo, path) for repo, path in paths if not within(path, [*value, *ALWAYS], repo)]
    if outside:
        territory = task_territory(ledger_dir, who.swarm, who.task)
        value = value + territory
        outside = [(repo, path) for repo, path in outside if not within(path, territory, repo)]
    if outside:
        return Decision.deny(refusal(who, [path for _, path in outside], value, folder / trace_plan.PLAN))
    return Decision()


class BuildGate:
    name = "build"
    default_mode = "observe"

    def __init__(self, environ=None):
        self.environ = os.environ if environ is None else environ

    def matches(self, call):
        if call.tool in EDIT_TOOLS:
            return True
        if call.tool.startswith(SERENA):
            return call.tool[len(SERENA) :] in SERENA_EDITS
        return call.tool == "Bash" and "commit" in call.command and any(_git_commits(call.command, call.cwd))

    def touched(self, call: Call, folder: Path) -> list[tuple[str, str]]:
        """(repository, path inside it) for each file the call edits or commits."""
        if call.tool.startswith(SERENA):
            scope = call.tool_input.get("relative_path") or WHOLE_PROJECT
            return [] if call.tool_input.get("dry_run") else [(_serena_repository(call), _area(scope))]
        if call.tool == "Bash":
            commits = _git_commits(call.command, call.cwd)
            return sorted(
                {
                    (naming.repo_name(directory), name)
                    for directory, everything in commits
                    for name in _git_names(directory, everything)
                }
            )
        exempt = [folder.resolve(), (Path.home() / "scratchpad").resolve()]
        found = []
        for named in filter(None, _patch_targets(call, EDIT_TOOLS[call.tool])):
            path = (Path(call.cwd) / named).resolve()
            root = git_root(path)
            if root is None or any(path.is_relative_to(ex) for ex in exempt):
                continue
            found.append((naming.repo_name(root), path.relative_to(root).as_posix()))
        return found

    def decide(self, call: Call, who: Who, state: "Verdicts") -> Decision:
        return scope_decision(call, who, state, self.environ, self.touched)
