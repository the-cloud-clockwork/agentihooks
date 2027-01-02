"""Land a task worktree on dev in one command: fetch, rebase, prepush check and push, and again while dev moves."""

import ast
import io
import json
import os
import shlex
import subprocess
import symtable
import sys
import time
import tomllib
from collections.abc import Callable, Generator
from contextlib import contextmanager, redirect_stderr
from functools import partial
from pathlib import Path
from typing import Any

from hooks.context import blocker_window, landing_stop, swarm_heartbeat
from hooks.hook_manager import BlockAction, _check_shell_guards  # pyright: ignore[reportPrivateUsage]
from scripts import ci_prepush, type_gate
from scripts.ci_lab import lint_landing
from scripts.ci_prepush import type_proof
from scripts.gates import entry as gate_entry
from scripts.swarm import (
    expert_commands,
    expert_launch,
    expert_lineage,
    git_https,
    landed_names,
    publish,
    publish_queue,
    stack,
)
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, SwarmError

ATTEMPTS = 5
TYPED_PUSH = "git push origin HEAD:dev"
REASON_LINES = 40
STOOD = "land.stood"
SETTINGS = "pyproject.toml"
DECIDING = ("uv.lock", ".github/workflows/proofs.yml")
Guard = Callable[[Path, str], None]


def land(
    slug: str,
    agent: AgentRecord,
    repo: str,
    ledger: LedgerClient,
    seated: Callable[[], None] | None = None,
    earlier: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Land the task worktree this command runs in, or the one the task owns, on dev while the agent holds the task.

    An expert claims no task: it lands its own worktree, or the one it runs in that an earlier expert of its lineage
    left, while seated, which raises once it lost its seat, passes.
    """

    def held() -> dict[str, Any]:
        if seated is None:
            return publish.task_row(slug, agent, ledger)
        seated()
        return {}

    root, primary, _ = publish.publishing_root(repo, held(), agent, earlier)
    if root is None:
        following = (
            f"agentihooks swarm {shlex.quote(slug)} prepare"
            if seated is None
            else "run land in your own worktree, or in the one an earlier expert of your lineage left"
        )
        raise SwarmError(f"task worktree missing; Next: {following}")

    def guard(root: Path, slug: str) -> None:
        held()
        judge(root, slug)

    unstopped(root, slug)
    return onto_dev(root, publish.gate_python(primary), slug, guard=guard)


def unstopped(root: Path, slug: str) -> None:
    """Raise the panic mode or stop of landings that holds this landing, before the fetch and rebase change the
    worktree."""
    if held := blocker_window.held_push(str(root), "dev", slug) or landing_stop.checked(_payload(root)):
        raise SwarmError(held)


def command(store: Any, slug: str, agent: AgentRecord, worker: Callable[[], AgentRecord], repo: str) -> None:
    """Land for an expert by its seat and for anyone else by the claim of the worker, and print what landed."""
    if agent.lane == expert_launch.LANE:
        seated = partial(expert_commands.lands, store, slug, agent)
        earlier = expert_lineage.experts(store, slug, agent.task)
        landed = land(slug, agent, repo, LedgerClient(), seated, earlier)
    else:
        landed = land(slug, worker(), repo, LedgerClient())
    print(json.dumps(landed))


def onto_dev(
    root: Path, python: str, slug: str, attempts: int = ATTEMPTS, guard: Guard | None = None
) -> dict[str, Any]:
    """Rebase the worktree on dev, check it and push it, starting again at most attempts times while dev moves.

    A retry checks again only what the commits dev gained can have changed. A conflict, a red check, a finding of the
    type proof that still stands, new Python of dev that touches the landed code before a type proof of both, a guard's
    refusal or a push refused with dev unmoved raises the reason, and nothing lands.
    """
    if publish.git(root, "status", "--porcelain", "--untracked-files=no"):
        raise SwarmError("commit or set aside the tracked changes first; land takes the committed HEAD")
    began, refused = time.monotonic(), ""
    steps: list[dict[str, float]] = []
    asked = _asked(root)
    fetched = _fetch(root)
    if asked:
        _stand(root, asked)
    for attempt in range(1, attempts + 1):
        took: dict[str, float] = {"attempt": attempt, "fetch": fetched}
        steps.append(took)
        with _timed(took, "rebase"):
            _rebase(root)
        head = publish.git(root, "rev-parse", "HEAD")
        if _ancestor(root, head, ci_prepush.BASE):
            raise SwarmError("nothing to land: dev already holds every commit of this worktree")
        with _timed(took, "check"):
            _check(root, python, head)
        _unheld(root, asked)
        if asked:
            _ungraded(root)
        (guard or judge)(root, slug)
        _lint(root, slug)
        with _timed(took, "push"):
            pushed = git_https.run(["git", "push", "origin", f"{head}:dev"], cwd=root)
        if pushed.returncode:
            refused = pushed.stderr.strip()
            fetched = _fetch(root)
        if not pushed.returncode or _ancestor(root, head, ci_prepush.BASE):
            if asked:
                _stood(root).unlink(missing_ok=True)
            return _landed(root, head, began, steps)
        if _ancestor(root, ci_prepush.BASE, head):
            raise SwarmError(f"the push to dev was refused and dev did not move: {refused}")
        print(f"land: dev moved during attempt {attempt} of {attempts}", file=sys.stderr, flush=True)
    raise SwarmError(f"dev moved during each of {attempts} attempts, so nothing landed; run land again. {refused}")


def _lint(root: Path, slug: str) -> None:
    if not (unknown := lint_landing.check(root, slug)):
        return
    asked = _asked(root)
    _unheld(root, asked)
    if not asked or not asked.found or asked.found[0][0] != type_proof.GREEN:
        raise SwarmError(f"{unknown}; landing needs a green GitHub proof of its current tree")
    print(f"land: {unknown}; GitHub proof is green: {asked.found[0][1]}", file=sys.stderr, flush=True)


def _asked(root: Path) -> type_proof.Asked | None:
    """Ask GitHub for the type proof of HEAD, which the rebase of a landing replaces, or nothing off GitHub."""
    repository = publish_queue.github(publish.git(root, "remote", "get-url", "origin"))
    if repository is None:
        return None
    head, tree = publish.git(root, "rev-parse", "HEAD", "HEAD^{tree}").split()
    branch = ci_prepush._fragment_branch(root, ci_prepush.BASE)  # pyright: ignore[reportPrivateUsage]
    return type_proof.Asked(type_proof.Push(repository, head, tree, branch, True), proof=type_proof.landing_kind())


def _unheld(root: Path, asked: type_proof.Asked | None) -> None:
    """Raise the findings of the type proof that still stand in HEAD."""
    if asked and (standing := asked.standing(root, type_proof.READ_S)):
        named = "\n".join(standing)
        raise SwarmError(
            f"the type proof {asked.found[0][1]} holds this landing, nothing was pushed; repair each finding, or run "
            f"the proof again when another file repaired it:\n{named}"
        )


def _stood(root: Path) -> Path:
    """The file that holds the commit of dev the landed code was last proven on, until the landing is through."""
    return ci_prepush.stamp_path(root).with_name(STOOD)


def _stand(root: Path, asked: type_proof.Asked) -> None:
    """Keep the commit of dev HEAD stands on, unless a landing that did not go through kept an older one and GitHub
    holds no green proof of HEAD."""
    stood = _stood(root)
    if stood.is_file():
        asked.reader.join(type_proof.READ_S)
        if not asked.found or asked.found[0][0] != type_proof.GREEN:
            return
    stood.write_text(publish.git(root, "merge-base", ci_prepush.BASE, "HEAD"))


def _ungraded(root: Path) -> None:
    """Raise what dev gained since the kept commit that touches the landed Python, with the way to a type proof of
    both, unless GitHub holds a green one of HEAD's tree or does not answer."""
    stood, base = _stood(root), publish.git(root, "merge-base", ci_prepush.BASE, "HEAD")
    if not (touching := _touching(root, stood.read_text(), base)) or not (asked := _asked(root)):
        return
    _unheld(root, asked)
    if not asked.found:
        return
    state, link = asked.found[0]
    if state == type_proof.GREEN:
        stood.write_text(base)
        return
    ref = f"{asked.push.branch or 'proof'}-{asked.push.head[:12]}"
    following = {
        "unfinished": f"wait for its proof, {link}",
        "red": f"repair what its proof names, {link}, or run its failed job again when a runner broke it",
    }.get(
        state,
        f"prove it:\ngit push origin HEAD:refs/heads/{ref}\ngh workflow run proofs.yml --ref {ref} -f proof={type_proof.landing_kind()}",
    )
    named = "\n".join(touching[:REASON_LINES])
    if more := len(touching[REASON_LINES:]):
        named += f"\nand {more} more"
    raise SwarmError(
        f"dev gained Python or type settings that touch this landing and no {type_proof.landing_kind()} proof of the rebased tree is green, nothing was "
        f"pushed:\n{named}\nBefore you land this tree again, {following}"
    )


def _touching(root: Path, older: str, base: str) -> list[str]:
    """Name what decides every type proof and changed on dev from older to base, and each Python file dev gained beside
    each landed one it touches: the same file, a module the landed one imports, or a file that reads what the landing
    changed of it, save an import that only passes through a package initializer."""

    def imports(since: str, until: str) -> dict[str, set[str]]:
        names = publish.git(root, "diff", "--name-only", "--no-renames", since, until, "--", "*.py").splitlines()
        return {name: _imported(root, name) for name in names}

    if older == base or not (landed := imports(base, "HEAD")):
        return []
    modules = {type_gate.module_name(own) for own in landed}
    return _settling(root, older, base) + [
        f"{new} touches {own}"
        for new, read in imports(older, base).items()
        for own, drawn in landed.items()
        if new == own
        or (type_gate.module_name(new) in drawn and not _passes(root, own, new, older))
        or (
            type_gate.module_name(own) in read
            and not _passes(root, new, own, older)
            and _reads(root, new, own, base, modules)
        )
    ]


def _settling(root: Path, older: str, base: str) -> list[str]:
    """Name the lock file, the proof workflow and the type settings that changed on dev from older to base."""

    def settings(commit: str) -> object:
        try:
            return tomllib.loads(publish.git(root, "show", f"{commit}:{SETTINGS}")).get("tool", {}).get("basedpyright")
        except (SwarmError, ValueError):
            return None

    names = publish.git(root, "diff", "--name-only", "--no-renames", older, base, "--", *DECIDING).splitlines()
    if settings(older) != settings(base):
        names.append(SETTINGS)
    return [f"{name} touches every type proof" for name in names]


def _reads(root: Path, reader: str, changed: str, base: str, modules: set[str]) -> bool:
    """Whether a file can read what the landing changed of a module it imports, also when that cannot be told."""
    try:
        before, after = publish.git(root, "show", f"{base}:{changed}"), (root / changed).read_text()
        return landed_names.reads(reader, (root / reader).read_text(), changed, before, after, modules)
    except (OSError, SyntaxError, ValueError, SwarmError):
        return True


def _imported(root: Path, name: str) -> set[str]:
    try:
        return type_gate.imported(name, (root / name).read_bytes())
    except (OSError, SyntaxError, ValueError):
        return set()


def _passes(root: Path, reader: str, changed: str, older: str) -> bool:
    """Whether a file only passes through a changed package initializer: it imports modules below the package, and the
    initializer binds none of their names, now or at the older commit."""
    if Path(changed).name != "__init__.py":
        return False
    try:
        bound = _bound((root / changed).read_text()) | _bound(publish.git(root, "show", f"{older}:{changed}"))
        nodes = list(ast.walk(ast.parse((root / reader).read_bytes())))
    except (OSError, SyntaxError, ValueError, SwarmError):
        return False
    package, folder = type_gate.module_name(changed), (root / changed).parent
    return not any(_takes(node, reader, package, folder, bound) for node in nodes)


def _bound(source: str) -> set[str]:
    symbols = symtable.symtable(source, "__init__.py", "exec").get_symbols()
    return {symbol.get_name() for symbol in symbols if symbol.is_assigned() or symbol.is_imported()}


def _takes(node: ast.AST, reader: str, package: str, folder: Path, bound: set[str]) -> bool:
    """Whether an import statement of a file can take a name of the package's own initializer."""

    def within(name: str) -> bool:
        return f"{name}.".startswith(f"{package}.")

    if isinstance(node, ast.Import):
        return any(within(alias.name) and (alias.asname is None or alias.name == package) for alias in node.names)
    if not isinstance(node, ast.ImportFrom):
        return False
    if not (drawn := {name for name in type_gate.imported(reader, ast.unparse(node).encode()) if within(name)}):
        return False
    below = {name.removeprefix(f"{package}.").split(".")[0] for name in drawn - {package}}
    modules = {name for name in below if (folder / f"{name}.py").is_file() or (folder / name).is_dir()}
    return not below or below != modules or bool(below & bound)


def _landed(root: Path, head: str, began: float, steps: list[dict[str, float]]) -> dict[str, Any]:
    try:
        swarm_heartbeat.outcome(_payload(root))
    except Exception as exc:
        print(f"land: the push landed but was not recorded on the swarm: {exc}", file=sys.stderr, flush=True)
    url = stack.public_url(publish.git(root, "remote", "get-url", "origin"))
    if (named := publish_queue.github(url)) is not None:
        url = f"https://github.com/{'/'.join(named)}"
    seconds = round(time.monotonic() - began, 1)
    return {"head": head, "commit": f"{url}/commit/{head}", "seconds": seconds, "attempts": steps}


@contextmanager
def _timed(took: dict[str, float], step: str) -> Generator[None]:
    since = time.monotonic()
    yield
    took[step] = round(time.monotonic() - since, 1)
    print(f"land: {step} took {took[step]}s", file=sys.stderr, flush=True)


def _fetch(root: Path) -> float:
    """Fetch dev, and main for the gate lint stage, and return the seconds it took.

    dev alone is fetched where the first call fails: the origin holds no main, or a parallel fetch in a worktree of the
    same clone took the ref they share.
    """
    since = time.monotonic()
    command = ["git", "fetch", "--no-tags", "origin", "dev"]
    if git_https.run([*command, "main"], cwd=root).returncode:
        publish.execute(command, root)
    return round(time.monotonic() - since, 1)


def _ancestor(root: Path, older: str, newer: str) -> bool:
    command = ["git", "merge-base", "--is-ancestor", older, newer]
    return subprocess.run(command, cwd=root, capture_output=True).returncode == 0


def _rebase(root: Path) -> None:
    git = ["git", "-C", str(root)]
    done = subprocess.run([*git, "rebase", ci_prepush.BASE], capture_output=True, text=True)
    if not done.returncode:
        return
    unmerged = subprocess.run([*git, "diff", "--name-only", "--diff-filter=U"], capture_output=True, text=True)
    subprocess.run([*git, "rebase", "--abort"], capture_output=True)
    if not (names := unmerged.stdout.splitlines()):
        raise SwarmError(f"the rebase on dev failed: {done.stderr.strip() or done.stdout.strip()}")
    raise SwarmError(
        f"the rebase on dev conflicts in {', '.join(names)}; the worktree is back on its own head. "
        f"Next: git -C {shlex.quote(str(root))} rebase {ci_prepush.BASE}, resolve it, then land again"
    )


def _check(root: Path, python: str, head: str) -> None:
    """Run the worktree's own prepush check on head unless head already passed it for a landing."""
    from scripts.ci_prepush import hive_profiles

    if hive_profiles.needed(publish.git(root, "remote", "get-url", "origin"), True) and hive_profiles.main(
        ["--root", str(root)]
    ):
        raise SwarmError("the pinned hive profile compatibility proof is missing or red; nothing was pushed")
    if ci_prepush.lands(root):
        return
    command = [python, "-m", "scripts.ci_prepush", "--landing"]
    if not (root / "scripts" / "ci_prepush" / "__main__.py").is_file():
        command = [python, "-I", str(Path(__file__).with_name("publish_gate.py"))]
    red = f"the prepush check is red on {head[:12]}, nothing was pushed; fix it on this rebased head:\n"
    ci_prepush.show_warnings(publish.prepush(command, root, red))
    if not ci_prepush.passed(root) or publish.git(root, "rev-parse", "HEAD") != head:
        raise SwarmError("the committed HEAD has no passing prepush evidence")


def _payload(root: Path) -> dict[str, Any]:
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": f"cd {shlex.quote(str(root))} && {TYPED_PUSH}"},
        "cwd": str(root),
        "session_id": os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID", ""),
    }


def judge(root: Path, slug: str) -> None:
    """Have every guard that judges a typed push to dev judge this one, and raise its refusal."""
    payload = _payload(root)
    if held := blocker_window.held_push(str(root), "dev", slug):
        raise SwarmError(held)
    try:
        _check_shell_guards(payload)
    except BlockAction as blocked:
        raise SwarmError(str(blocked)) from blocked
    reason = io.StringIO()
    with redirect_stderr(reason):
        refused = gate_entry.main(["quiet", "one-push"], stdin=io.StringIO(json.dumps(payload)))
    if refused:
        raise SwarmError(reason.getvalue().strip())
