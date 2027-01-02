import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.ci_changelog_fragments import expected_name
from scripts.ci_gate_dispatch import PROMOTED
from scripts.ci_mutation.scope import select_tests
from scripts.ci_prepush import type_proof
from scripts.module_groups import PAGE, contributor_page, coordination
from scripts.swarm import hold_expiry
from scripts.swarm import store as stores

STAMP = "ci_prepush"
GRADED = "ci_prepush.graded"
BASE = "origin/dev"
MAIN = "origin/main"
WORKERS = "2"
LINTED = ("hooks/", "scripts/", "tests/")
ALLOWLIST = "tests/SIZE_ALLOWLIST.json"
GRADER = "scripts/size_limits.py"
TYPE_GRADER = "scripts/type_gate.py"
FEATURE_MAP = "feature-map.json"
FEATURE_FRAGMENTS = "feature-map.d"
FEATURE_GRADER = "scripts/feature_map.py"
FRAGMENTS = "changelog.d"
FRAGMENT_GRADER = "scripts/ci_changelog_fragments.py"
FRAGMENT_STEP = "changelog fragments"
SIZE_STEP = "size limits"
COMMENT_STEP = "Python comments"
ENTRY_STEP = "changed feature entries"
RULE_FOLDERS = (".semgrep/", ".semgrep-incidents/")
ENTRY_READS = (FEATURE_MAP, FEATURE_GRADER, "scripts/locked_tests.py", "scripts/__init__.py", *RULE_FOLDERS)
PULL_READ_TIMEOUT = 3
RELEASED = "origin/main"
EXCEPTIONS = "tests/SWALLOWED_EXCEPTIONS_ALLOWLIST.json"
COMMENT_GRADER = "scripts/no_comments.py"
COMMENT_FREE = "tests/COMMENT_FREE_PATHS.json"
PACKAGE = "scripts/ci_prepush/"
WHOLE = frozenset({ALLOWLIST, GRADER, COMMENT_GRADER, COMMENT_FREE})
SKILL_GRADER = "scripts/ci_prepush/deleted_skills.py"
GATE_GRADERS = ("scripts/design_rules.py", "scripts/swallowed_exceptions.py", "scripts/ci_prepush/gate_lint.py")
UNTESTED_GRADER = "scripts/ci_prepush/untested.py"
WARNED = "::warning::"
UNTESTED_HOLD = "_untested_step"
MODULE_PAGE_GRADER = "scripts/module_groups.py"
MODULE_PAGE_HOLD = "_module_page_step"
DEAD_NAMES_GRADER = "scripts/ci_prepush/dead_names.py"
DEAD_NAMES_LIST = "tests/DEAD_CODE_ALLOWLIST.json"
DEAD_NAMES_HOLD = "_dead_names_step"
PATCHED_GRADER = "scripts/ci_patched_names.py"
PATCHED_HOLD = "_patched_names_step"
PUBLIC_PAGES = ("docs", "evidence", "changelog.d", "README.md")
WORDS_GRADER = "scripts/docs_sanity.py"
WORDS_BASELINE = "tests/DOCS_SANITY_BASELINE.json"
DOCS_WORDS_HOLD = "_docs_words_step"
WALL_CLOCK_GRADER = "scripts/ci_wall_clock.py"
WALL_CLOCK_HOLD = "_wall_clock_step"
RUNNER_CLASSES_GRADER = "scripts/ci_runner_classes.py"
RUNNER_CLASSES_HOLD = "_runner_classes_step"
SDK_TESTS_GRADER = "scripts/ci_prepush/sdk_tests.py"
SDK_TESTS_HOLD = "_sdk_tests_step"
EXECUTOR_SOURCES = (
    ".github/workflows/protected-execution.yml",
    ".github/workflows/trusted-actors.json",
    "scripts/ci_executor/",
    "scripts/ci_runner_trust.py",
)
RELEASED_MAP_HOLD = "_released_map_step"
FRESH_CHECKS_GRADER = "scripts/ci_prepush/fresh_checks_proof.py"
FRESH_CHECKS_HOLD = "_fresh_checks_step"
OWED = "ci_prepush.owed"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def stamp_path(root: Path) -> Path:
    return Path(_git(root, "rev-parse", "--absolute-git-dir")) / STAMP


def passed(root: Path) -> bool:
    try:
        path = stamp_path(root)
        return path.is_file() and path.read_text().strip() == _git(root, "rev-parse", "HEAD")
    except (subprocess.CalledProcessError, OSError):
        return False


def lands(root: Path) -> bool:
    """Whether HEAD passed and its landing has nothing left to ask GitHub."""
    if not passed(root):
        return False
    owed = stamp_path(root).with_name(OWED)
    return not owed.is_file() or owed.read_text().strip() != _git(root, "rev-parse", "HEAD")


def changed(root: Path, base: str) -> list[str]:
    return _git(root, "diff", "--name-only", "--diff-filter=d", f"{base}...HEAD").splitlines()


def tests_for(root: Path, names: list[str]) -> list[str]:
    selected = set()
    for name in names:
        path = Path(name)
        if path.suffix != ".py":
            continue
        if path.parts[0] == "tests" and path.name.startswith("test_"):
            selected.add(name)
        elif path.parts[0] == "tests":
            pattern = "test_*.py" if path.parent == Path("tests") else "**/test_*.py"
            selected.update(found.relative_to(root).as_posix() for found in (root / path.parent).glob(pattern))
        selected.update(select_tests(root, path))
    return sorted(selected, key=lambda name: (Path(name).parent.as_posix(), name))


def _snapshot(root: Path, revision: str, folder: Path, *paths: str) -> Path:
    """Check out the files of a revision under paths, every file when none is named, into folder through a private
    index and return it."""
    index = {**os.environ, "GIT_INDEX_FILE": f"{folder}.index"}
    subprocess.run(["git", "-C", str(root), "read-tree", revision], check=True, env=index)
    names = _git(root, "ls-tree", "-r", "-z", "--name-only", revision, *paths)
    subprocess.run(
        ["git", "-C", str(root), "checkout-index", "-z", "--stdin", f"--prefix={folder}/"],
        input=names,
        text=True,
        check=True,
        env=index,
    )
    return folder


def _comment_step(root: Path, revision: str, grade: Path) -> list[tuple[str, list[str]]]:
    protected = _git(root, "ls-tree", revision, "scripts/no_comments.py")
    if not protected and not (root / "scripts/no_comments.py").is_file():
        return []
    snapshot = _snapshot(root, revision, grade / "comments-base")
    grader = snapshot / "scripts/no_comments.py"
    if not grader.is_file():
        grader = root / "scripts/no_comments.py"
    return [(COMMENT_STEP, [sys.executable, "-I", str(grader), "--base", str(snapshot), "--head", str(root)])]


def _fragment_branch(root: Path, base: str) -> str:
    """Return the branch a push names its changelog fragment after, as CI names a pull request head.

    That is the remote branch the checked out branch tracks, unless it tracks the ref base names, by its remote tracking
    name or by its name on the remote, otherwise the checked out branch; a detached HEAD names none.
    """
    branch = _git(root, "branch", "--show-current")
    if not branch:
        return ""
    head = f"refs/heads/{branch}"
    upstream = _git(root, "for-each-ref", "--format=%(upstream)", head)
    if not upstream:
        return branch
    tracked = _git(root, "for-each-ref", "--format=%(upstream:remoteref)", head)
    if _git(root, "rev-parse", "--symbolic-full-name", base) in (upstream, tracked):
        return branch
    return tracked.removeprefix("refs/heads/")


def _pull_request_open(root: Path, branch: str) -> bool:
    """Return whether the origin remote's GitHub repository holds an open pull request from branch.

    A remote outside GitHub holds none. A read GitHub cannot answer prints why and counts as none, so the push grades as
    it did before its pull request opened.
    """
    from scripts.swarm import merge_queue, publish_queue
    from scripts.swarm.store import SwarmError

    repository = publish_queue.github(_git(root, "ls-remote", "--get-url", "origin"))
    if repository is None:
        return False
    owner, name = repository
    variables = {"owner": owner, "name": name, "branch": branch}
    try:
        data = merge_queue.graphql(publish_queue.QUERY, variables, timeout=PULL_READ_TIMEOUT)
    except SwarmError as exc:
        print(f"ci_prepush: changelog fragments graded as before a pull request; GitHub did not answer: {exc}")
        return False
    return bool(data["repository"]["pullRequests"]["nodes"])


def _dependency_fragments(root: Path, base: str, branch: str, folder: Path) -> None:
    """Write into folder the fragment each open dependency of HEAD adds under its own name, so it counts as base.

    An open dependency is an origin branch base has not merged, other than the pushed branch and the remote branch the
    checkout tracks, which HEAD continues rather than builds on. Only a fragment HEAD adds is looked up, as the merge
    base of HEAD and the branch named for it holds it, so a dependency that took commits after HEAD was cut counts too.
    """
    tracked = _git(
        root, "for-each-ref", "--format=%(upstream)", _git(root, "rev-parse", "--symbolic-full-name", "HEAD")
    )
    owners: dict[str, str] = {}
    for ref in _git(root, "branch", "--remotes", f"--no-merged={base}", "--format=%(refname)").splitlines():
        name = ref.removeprefix("refs/remotes/origin/")
        if name != branch and ref != tracked:
            owners[expected_name(name)] = ref
    for path in sorted((root / FRAGMENTS).glob("*.md")):
        fragment = f"{FRAGMENTS}/{path.name}"
        if fragment in owners and not (folder / fragment).is_file():
            point = _git(root, "merge-base", owners[fragment], "HEAD")
            shown = subprocess.run(["git", "-C", str(root), "show", f"{point}:{fragment}"], capture_output=True)
            if shown.returncode == 0:
                (folder / fragment).write_bytes(shown.stdout)


def _fragment_step(root: Path, base: str, revision: str, grade: Path, branch: str) -> list[tuple[str, list[str]]]:
    """Return the changelog fragment step graded as CI's lint job grades a pull request.

    The checker comes from the base tip, as the lint job runs the dev tip copy, and grades the head against a snapshot
    of the merge base fragments, so fragments the base gained or lost since the branch point count as neither added
    nor changed. The fragment is named after branch, else the branch the checkout pushes to.
    """
    if not _git(root, "ls-tree", base, FRAGMENT_GRADER):
        return []
    if not _git(root, "ls-tree", revision, FRAGMENTS):
        print(
            f"ci_prepush: changelog fragments skipped; the merge base {revision[:12]} holds no {FRAGMENTS} "
            "to grade against."
        )
        return []
    branch = branch or _fragment_branch(root, base)
    if not branch:
        print("ci_prepush: changelog fragments skipped; HEAD is on no branch to name the fragment from.")
        return []
    grader = grade / "ci_changelog_fragments.py"
    grader.write_text(_git(root, "show", f"{base}:{FRAGMENT_GRADER}") + "\n")
    folder = _snapshot(root, revision, grade / "fragments-base", FRAGMENTS)
    _dependency_fragments(root, base, branch, folder)
    command = [sys.executable, "-I", str(grader), "--base", str(folder), "--head", str(root)]
    return [(FRAGMENT_STEP, [*command, "--branch", branch])]


def _type_step(root: Path, base: str, revision: str, grade: Path) -> list[tuple[str, list[str]]]:
    """Return the strict type gate step in the CI matched environment, graded as CI grades it.

    The baseline comes from the merge base and the grader from the base tip, falling back to the head's own gate
    when the base tip has none.
    """
    if _git(root, "ls-tree", base, TYPE_GRADER):
        grader = grade / "type_gate.py"
        grader.write_bytes(
            subprocess.run(["git", "-C", str(root), "show", f"{base}:{TYPE_GRADER}"], capture_output=True).stdout
        )
    elif (root / TYPE_GRADER).is_file():
        grader = root / TYPE_GRADER
    else:
        return []
    snapshot = _snapshot(root, revision, grade / "types-base")
    return [
        (
            "strict types",
            [
                sys.executable,
                "-m",
                "scripts.type_env",
                "--grader",
                str(grader),
                "--root",
                str(root),
                "--direct-importers",
                "--base",
                str(snapshot),
                "--head",
                str(root),
            ],
        )
    ]


def _snapshot_sources(root: Path, merge_base: str, grade: Path) -> None:
    """Write each merge base source file the size allowlist names into ``grade``, so the grader can match a moved unit."""
    entries = json.loads((grade / ALLOWLIST).read_text())
    for path in sorted({key.rpartition("::")[0] or key for key in entries}):
        shown = subprocess.run(["git", "-C", str(root), "show", f"{merge_base}:{path}"], capture_output=True, text=True)
        if shown.returncode == 0:
            target = grade / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(shown.stdout)


def _size_files(root: Path, grade: Path, own: set[str]) -> set[str]:
    """Return the files whose size grade the branch can change: its own, and those of the allowlist entries it edits.

    A list the grader cannot read adds none, since the grader refuses it."""
    before = json.loads((grade / ALLOWLIST).read_text())
    try:
        after = json.loads((root / ALLOWLIST).read_text())
    except (OSError, ValueError):
        return own
    edited = {unit for unit in before.keys() | after.keys() if before.get(unit) != after.get(unit)}
    return own | {unit.rpartition("::")[0] or unit for unit in edited}


def _size_step(root: Path, revision: str, grade: Path, own: set[str]) -> list[tuple[str, list[str]]]:
    for name in (ALLOWLIST, GRADER):
        if not _git(root, "ls-tree", revision, name):
            print(f"ci_prepush: size limits skipped; the merge base {revision[:12]} holds no {name} to grade against.")
            return []
    for name in (ALLOWLIST, GRADER):
        target = grade / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_git(root, "show", f"{revision}:{name}") + "\n")
    _snapshot_sources(root, revision, grade)
    command = [sys.executable, "-I", str(grade / GRADER), "--base", str(grade), "--head", str(root)]
    if "--files" in (grade / GRADER).read_text():
        command += ["--files", *sorted(_size_files(root, grade, own))]
    return [(SIZE_STEP, command)]


def _is_agentihooks(root: Path) -> bool:
    """Whether ``pyproject.toml`` names the project agentihooks; a tree with no readable name is not it."""
    try:
        declared = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
        return declared["project"]["name"] == "agentihooks"
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _lint_steps(root: Path) -> list[tuple[str, list[str]]]:
    held = [folder for folder in LINTED if (root / folder).is_dir()]
    if not held:
        print(
            f"ci_prepush: ruff check and ruff format skipped; the repository holds none of {', '.join(LINTED)} to lint."
        )
        return []
    steps = [
        ("ruff check", [sys.executable, "-m", "ruff", "check", *held]),
        ("ruff format", [sys.executable, "-m", "ruff", "format", "--check", *held]),
    ]
    if not _is_agentihooks(root):
        return steps
    if (root / "scripts/fastmcp_lint.py").is_file():
        steps.append(("FastMCP source contract", [sys.executable, "-m", "scripts.fastmcp_lint", "--root", str(root)]))
    if (root / "scripts/ci_memory_room.py").is_file():
        steps.append(("test memory room", [sys.executable, "-m", "scripts.ci_memory_room", "--root", str(root)]))
    return steps


def _feature_step(root: Path, base: str) -> list[tuple[str, list[str]]]:
    if not (root / FEATURE_MAP).is_file() or not (root / FEATURE_GRADER).is_file():
        return []
    from scripts.feature_map import is_test_file

    touched = _git(root, "diff", "--name-only", "--no-renames", f"{base}...HEAD").splitlines()
    command = [sys.executable, "-m", "scripts.feature_map", "--root", str(root)]
    steps: list[tuple[str, list[str]]] = []
    if names := [name for name in touched if is_test_file(name)]:
        steps.append(("feature markers", [*command, "--files", *names]))
    if any(name == FEATURE_MAP or name.startswith((f"{FEATURE_FRAGMENTS}/", ".semgrep/features/")) for name in touched):
        steps.append(("feature rule ownership", [*command, "--rule-ownership"]))
    return steps


def _redis() -> Any:
    """Return the swarm's Redis, or None where none answers or no client is installed, as on the lint runner. Every hold
    then stays in force."""
    try:
        return stores.connect().redis
    except (stores.Unreachable, ModuleNotFoundError):
        return None


def _deleted_skill_warning(root: Path, base: str) -> list[str]:
    """Return the command that warns of linked local profiles listing a skill the push deletes, or nothing when it
    deletes no skill or the repository holds no such check."""
    if not (root / SKILL_GRADER).is_file():
        return []
    gone = _git(root, "diff", "--name-only", "--no-renames", "--diff-filter=D", f"{base}...HEAD", "--", "profiles")
    manifests = [path for name in gone.splitlines() if (path := Path(name)).name == "SKILL.md"]
    names = sorted({path.parent.name for path in manifests if path.parent.parent.name == "skills"})
    return [sys.executable, "-m", "scripts.ci_prepush.deleted_skills", *names] if names else []


def _frozen_warnings(root: Path, base: str) -> list[str]:
    """Return one warning per frozen gate file this push gives content the registry on main does not accept. The
    promotion to main refuses it and the branch tests do not show it."""
    from scripts import gate_protected

    if subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "-q", MAIN], capture_output=True).returncode:
        return []
    merge_base = _git(root, "merge-base", base, "HEAD")
    return gate_protected._frozen_problems(root, merge_base, MAIN, "HEAD")  # pyright: ignore[reportPrivateUsage]


def _type_proof(root: Path, base: str, branch: str, landing: bool) -> type_proof.Asked | None:
    """Ask GitHub for the proof of the pushed tree, or nothing when the push changes no Python file or its origin
    is not on GitHub. It only warns, so it is no step of the plan, whose steps are holds."""
    from scripts.swarm import publish_queue

    names = _git(root, "diff", "--name-only", "--no-renames", f"{base}...HEAD").splitlines()
    if not any(name.endswith(".py") for name in names):
        return None
    repository = publish_queue.github(_git(root, "ls-remote", "--get-url", "origin"))
    if repository is None:
        return None
    head, tree = _git(root, "rev-parse", "HEAD", "HEAD^{tree}").split()
    push = type_proof.Push(repository, head, tree, branch or _fragment_branch(root, base), landing)
    return type_proof.Asked(push, proof=type_proof.landing_kind() if landing else "type-gate")


def show_warnings(output: str) -> None:
    """Show the warning lines of a green check whose output the caller took."""
    for line in output.splitlines():
        if line.startswith(WARNED):
            print(line, file=sys.stderr)


def _fetch(root: Path) -> None:
    """Fetch dev and the last release in one round trip, dev alone where the origin holds no main."""
    command = ["git", "-C", str(root), "fetch", "--no-tags", "origin", "dev", "main"]
    if subprocess.run(command, capture_output=True).returncode:
        _git(root, "fetch", "--no-tags", "origin", "dev")


def _release(root: Path) -> str:
    """Return the dev revision main last released, or nothing when this clone cannot name or read it."""
    git = ["git", "-C", str(root)]
    message = subprocess.run([*git, "log", "-1", "--format=%B", RELEASED], capture_output=True, text=True).stdout
    if not (named := PROMOTED.search(message)):
        return ""
    held = subprocess.run([*git, "cat-file", "-e", f"{named[1]}^{{commit}}"], capture_output=True)
    return named[1] if held.returncode == 0 else ""


def _gate_lint_step(root: Path, base: str, grade: Path) -> list[tuple[str, list[str]]]:
    """Return the step that runs the gate's design rules and swallowed exception check over the pushed files, or none
    when no Python file changed or the repository holds no such graders."""
    names = _git(root, "diff", "--name-only", "--no-renames", f"{base}...HEAD").splitlines()
    if not any(name.endswith(".py") for name in names) or not all((root / name).is_file() for name in GATE_GRADERS):
        return []
    if not (release := _release(root)):
        print(f"ci_prepush: gate lint skipped; {RELEASED} names no released dev revision this clone holds.")
        return []
    snapshot = _snapshot(root, release, grade / "release", EXCEPTIONS, *names)
    command = [sys.executable, "-m", "scripts.ci_prepush.gate_lint", "--base", str(snapshot), "--head", str(root)]
    return [("gate lint", [*command, *names])]


def _released_map_step(
    root: Path, merge_base: str, grade: Path, entries_stand: bool = False
) -> list[tuple[str, list[str]]]:
    """Return the steps over the feature map, or none when the branch leaves the map alone or the repository holds no
    validator. The entries the branch adds or changes are checked unless their last green check stands, and that check
    does not retire. The comparison with the released map is left out when this clone names no release or the hold is
    retired. The hold's number is the red dev push runs per landing, a weak sign: a fault the comparison finds turns
    lint of the full gate red, not a dev push run."""
    parts = (FEATURE_MAP, FEATURE_FRAGMENTS)
    touched = _git(root, "diff", "--name-only", "--no-renames", merge_base, "HEAD", "--", *parts)
    if not touched or not (root / FEATURE_GRADER).is_file():
        return []
    grader = [sys.executable, "-m", "scripts.feature_map", "--root", str(root)]
    steps: list[tuple[str, list[str]]] = []
    if not entries_stand:
        before = _snapshot(root, merge_base, grade / "merge-base-map", *parts)
        steps.append((ENTRY_STEP, [*grader, "--changed", str(before)]))
    if (release := _release(root)) and hold_expiry.live(_redis(), RELEASED_MAP_HOLD):
        released = _snapshot(root, release, grade / "released-map", *parts)
        steps.append(("released feature map", [*grader, "--released", str(released)]))
    return steps


def _untested_step(root: Path, base: str) -> list[tuple[str, list[str]]]:
    """Return the step that refuses an added module no test reaches, or none when the branch adds no Python file, the
    repository holds no such check or the hold is retired. A renamed file is not an added one. Its number is the red dev
    push runs per landing, which can be red for any cause, not only an untested module."""
    added = _git(root, "diff", "--name-only", "-z", "--find-renames", "--diff-filter=A", f"{base}...HEAD")
    names = [name for name in added.split("\0") if name.endswith(".py")]
    if not names or not (root / UNTESTED_GRADER).is_file() or not hold_expiry.live(_redis(), UNTESTED_HOLD):
        return []
    return [("untested modules", [sys.executable, "-m", "scripts.ci_prepush.untested", "--base", base, *names])]


def _module_page_step(root: Path, base: str) -> list[tuple[str, list[str]]]:
    """Return the step that refuses a push whose modules the module groups page does not match or that leaves a
    contributor page naming a Python file or module that does not exist, or none when the branch adds, removes and moves
    no module of that page, removes no Python file and touches no contributor page, the repository holds no such check
    or page, or the hold is retired. Its number is the red dev push runs per landing, which can be red for any cause,
    not only the page."""
    listing = ("diff", "--name-only", "-z", "--no-renames")
    turned, gone, touched = (
        _git(root, *listing, f"--diff-filter={kind}", f"{base}...HEAD").split("\0") for kind in ("AD", "D", "AMD")
    )
    concerned = coordination(turned) or any(map(contributor_page, touched)) or any(n.endswith(".py") for n in gone)
    if not concerned or not all((root / name).is_file() for name in (MODULE_PAGE_GRADER, PAGE)):
        return []
    if not hold_expiry.live(_redis(), MODULE_PAGE_HOLD):
        return []
    return [("module groups page", [sys.executable, "-m", "scripts.module_groups", "--base", base])]


def _dead_names_step(root: Path, merge_base: str, own: set[str]) -> list[tuple[str, list[str]]]:
    """Return the step that refuses a push which removes a name the list of allowed dead code still counts, or none when
    the branch changes no file of that list, the repository holds no such check or list, or the hold is retired. Its
    number is the red dev push runs per landing, which can be red for any cause, not only the list."""
    if not all((root / name).is_file() for name in (DEAD_NAMES_GRADER, DEAD_NAMES_LIST)):
        return []
    if not _git(root, "ls-tree", merge_base, DEAD_NAMES_LIST):
        return []
    listed = sorted(own & json.loads(_git(root, "show", f"{merge_base}:{DEAD_NAMES_LIST}")).keys())
    if not listed or not hold_expiry.live(_redis(), DEAD_NAMES_HOLD):
        return []
    command = [sys.executable, "-m", "scripts.ci_prepush.dead_names", "--base", merge_base, *listed]
    return [("dead code list", command)]


def _patched_names_step(root: Path, merge_base: str, own: set[str]) -> list[tuple[str, list[str]]]:
    """Return the step that refuses a push which takes a name out of a module while a test still patches it there by its
    name in text, or none when the branch changes no module, the repository holds no such check or the hold is retired.
    Its number is the red dev push runs per landing, which can be red for any cause, not only a patched name."""
    modules = sorted(name for name in own if name.startswith(("hooks/", "scripts/")) and name.endswith(".py"))
    if not modules or not (root / PATCHED_GRADER).is_file() or not hold_expiry.live(_redis(), PATCHED_HOLD):
        return []
    command = [sys.executable, "-m", "scripts.ci_patched_names", "--base", merge_base, *modules]
    return [("patched names", command)]


def _docs_words_step(root: Path, merge_base: str, grade: Path) -> list[tuple[str, list[str]]]:
    """Return the steps that refuse a word the docs sanity scanner refuses in a public page the branch adds or changes
    and a baseline number a touched page no longer needs, or none when it touches no such page, the merge base holds no
    scanner or baseline, or the hold is retired. The words are graded by the scanner and baseline of the merge base, as
    in the dev push job; the numbers by those of the push and without keywords, as in the unit suite. Its number is the
    red dev push runs per landing, which can be red for any cause, not only a refused word."""
    listing = ("diff", "--name-only", "-z", "--no-renames")
    span = (merge_base, "HEAD", "--", *PUBLIC_PAGES)
    touched = [name for name in _git(root, *listing, *span).split("\0") if name]
    pages = [name for name in _git(root, *listing, "--diff-filter=d", *span).split("\0") if name]
    held = _git(root, "ls-tree", "--name-only", merge_base, WORDS_GRADER, WORDS_BASELINE).splitlines()
    if not touched or len(held) < 2 or not hold_expiry.live(_redis(), DOCS_WORDS_HOLD):
        return []
    steps: list[tuple[str, list[str]]] = []
    if pages:
        folder = _snapshot(root, merge_base, grade / "words-base", WORDS_GRADER, WORDS_BASELINE)
        command = [sys.executable, "-I", str(folder / WORDS_GRADER), "--keywords-env", "DOCS_SANITY_KEYWORDS"]
        steps.append(("public page words", [*command, "--baseline", str(folder / WORDS_BASELINE), "--", *pages]))
    if (root / WORDS_GRADER).is_file() and (root / WORDS_BASELINE).is_file():
        command = [sys.executable, "-I", WORDS_GRADER, "--stale", "--baseline", WORDS_BASELINE, "--", *touched]
        steps.append(("public page baseline", command))
    return steps


def _wall_clock_step(root: Path, own: set[str]) -> list[tuple[str, list[str]]]:
    """Return the step that refuses a changed test which asserts elapsed seconds without the wall clock mark, or none
    when the branch adds or changes no Python file under tests, the repository holds no such check or the hold is
    retired. The lint job of the gate still reads the whole folder. Its number is the red dev push runs per landing,
    which can be red for any cause, not only a missing mark."""
    tests = sorted(name for name in own if name.startswith("tests/") and name.endswith(".py"))
    names = [name for name in tests if (root / name).is_file()]
    if not names or not (root / WALL_CLOCK_GRADER).is_file() or not hold_expiry.live(_redis(), WALL_CLOCK_HOLD):
        return []
    return [("wall clock markers", [sys.executable, "-m", "scripts.ci_wall_clock", "--files", *names])]


def _runner_classes_step(root: Path, own: set[str]) -> list[tuple[str, list[str]]]:
    """Return the step that refuses a push whose protected executor breaks the runner policy, or none when the branch
    changes neither that workflow nor what renders it, the repository holds no such check or the hold is retired. The
    lint job of the gate runs the same check. Its number is the red dev push runs per landing, which can be red for any
    cause, not only the policy."""
    if not any(name.startswith(EXECUTOR_SOURCES) for name in own) or not (root / RUNNER_CLASSES_GRADER).is_file():
        return []
    if not hold_expiry.live(_redis(), RUNNER_CLASSES_HOLD):
        return []
    return [("runner policy", [sys.executable, "-m", "scripts.ci_runner_classes"])]


def _sdk_tests_step(root: Path, own: set[str]) -> list[tuple[str, list[str]]]:
    """Return the step that refuses a test file which loads the MCP SDK while tests are collected, or none when the
    branch adds or changes no Python file of the linted folders, the repository holds no such check or the hold is
    retired. The whole test run still reads every test file. Its number is the red dev push runs per landing, which can
    be red for any cause, not only such a file."""
    sources = sorted(name for name in own if name.startswith(LINTED) and name.endswith(".py"))
    names = [name for name in sources if (root / name).is_file()]
    if not names or not (root / SDK_TESTS_GRADER).is_file() or not hold_expiry.live(_redis(), SDK_TESTS_HOLD):
        return []
    return [("test files that load the MCP SDK", [sys.executable, "-m", "scripts.ci_prepush.sdk_tests", *names])]


def _fresh_checks_command(root: Path, base: str, branch: str) -> list[str]:
    """Return the command that asks GitHub for the green run of the test of each changed list, the fresh session checks
    among them, or nothing when the push changes none, dev holds HEAD already or the repository holds no such check or
    no GitHub origin. The landing asks it to refuse an unproven fresh session check while that hold is live."""
    from scripts.ci_prepush import fresh_checks_proof
    from scripts.swarm import publish_queue

    if not (root / FRESH_CHECKS_GRADER).is_file():
        return []
    own = sorted(_differing(root, _git(root, "merge-base", base, "HEAD"), "HEAD"))
    tests = fresh_checks_proof.needed(root, base, own)
    if not tests:
        return []
    held = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", "HEAD", BASE], capture_output=True)
    repository = publish_queue.github(_git(root, "ls-remote", "--get-url", "origin"))
    if not held.returncode or repository is None:
        return []
    command = [sys.executable, "-m", "scripts.ci_prepush.fresh_checks_proof", "--base", base]
    command += ["--repository", "/".join(repository), "--branch", branch or _git(root, "branch", "--show-current")]
    return [*command, "--tests", *tests]


def _fresh_checks_notice(command: list[str]) -> str:
    from scripts.ci_prepush import fresh_checks_proof

    branch, _, *tests = command[command.index("--branch") + 1 :]
    return f"this push {fresh_checks_proof.notice(branch, tests)}"


def _differing(root: Path, older: str, newer: str) -> set[str]:
    return set(_git(root, "diff", "--name-only", "--no-renames", "-z", older, newer).split("\0")) - {""}


def _moved(root: Path, merge_base: str) -> set[str] | None:
    """Return the files that can grade differently than at the last green head, or None when everything can.

    They differ between the two heads or between the bases the heads are graded against. Everything can grade differently
    when no green head is recorded or when the check itself, a grader or its list is among them.
    """
    record = stamp_path(root).with_name(GRADED)
    if not record.is_file():
        return None
    head, base = record.read_text().split()
    moved = _differing(root, head, "HEAD") | _differing(root, base, merge_base)
    if any(name in WHOLE or name.startswith(PACKAGE) for name in moved):
        return None
    return moved


def _record(root: Path, base: str, merge_base: str, branch: str, head: str) -> None:
    """Record the green head and its merge base for the next landing check, or nothing to reuse when the base holds the
    fragment grader but the fragment step was skipped, since that head proves no fragment."""
    record = stamp_path(root).with_name(GRADED)
    graded = _git(root, "ls-tree", merge_base, FRAGMENTS) and (branch or _fragment_branch(root, base))
    if graded or not _git(root, "ls-tree", base, FRAGMENT_GRADER):
        record.write_text(f"{head} {merge_base}\n")
    else:
        record.unlink(missing_ok=True)


def _fragment_stands(root: Path, base: str, merge_base: str, branch: str, moved: set[str]) -> bool:
    """Whether the fragment grade holds: its grader did not move and the branch adds only the fragment its present name
    asks for, so neither an opened pull request nor a merged dependency can turn it red."""
    listing = ("diff", "--name-only", "-z", "--no-renames", "--diff-filter=A", merge_base, "HEAD", "--", FRAGMENTS)
    added = set(_git(root, *listing).split("\0")) - {""}
    branch = branch or _fragment_branch(root, base)
    return FRAGMENT_GRADER not in moved and bool(branch) and added == {expected_name(branch)}


def _entries_stand(root: Path, own: set[str], moved: set[str]) -> bool:
    """Whether the check of the changed feature entries holds: the validator, the map file and the rules did not move
    and the entries the branch changes name no file that did."""
    entries = [root / name for name in own if name.startswith(f"{FEATURE_FRAGMENTS}/")]
    if not entries or FEATURE_MAP in own or any(name.startswith(ENTRY_READS) for name in moved):
        return False
    text = "".join(entry.read_text() for entry in entries if entry.is_file())
    return not any(name in text for name in moved)


def _standing(root: Path, base: str, merge_base: str, branch: str, own: set[str], moved: set[str] | None) -> set[str]:
    """Return the steps whose verdict at the last green head holds for HEAD, none once a moved file is one the branch
    changes. Each reads only the branch's files and what is named here; a step that reads the whole tree never stands."""
    if moved is None or moved & own:
        return set()
    whole = all((root / name).exists() for name in moved)
    stands = {
        SIZE_STEP: ALLOWLIST not in own,
        COMMENT_STEP: whole and COMMENT_FREE not in own,
        FRAGMENT_STEP: _fragment_stands(root, base, merge_base, branch, moved),
        ENTRY_STEP: whole and _entries_stand(root, own, moved),
    }
    return {step for step, held in stands.items() if held}


def launch_inventory_step(root: Path) -> list[tuple[str, list[str]]]:
    if not (root / "scripts" / "process_launch_inventory.py").is_file():
        return []
    if not hold_expiry.live(_redis(), "launch_inventory_step"):
        return []
    return [
        ("process launch inventory", [sys.executable, "-m", "scripts.process_launch_inventory", "--root", str(root)])
    ]


def plan(root: Path, base: str, grade: Path, branch: str = "", landing: bool = False) -> list[tuple[str, list[str]]]:
    merge_base = _git(root, "merge-base", base, "HEAD")
    python = sys.executable
    moved = _moved(root, merge_base) if landing else None
    own = _differing(root, merge_base, "HEAD")
    standing = _standing(root, base, merge_base, branch, own, moved)
    if standing:
        print(f"ci_prepush: left out, green since the last check: {', '.join(sorted(standing))}")
    steps = _lint_steps(root)
    steps.extend(launch_inventory_step(root))
    steps.extend(_feature_step(root, base))
    if SIZE_STEP not in standing:
        steps.extend(_size_step(root, merge_base, grade, own))
    if COMMENT_STEP not in standing:
        steps.extend(_comment_step(root, merge_base, grade))
    if FRAGMENT_STEP not in standing:
        steps.extend(_fragment_step(root, base, merge_base, grade, branch))
    steps.extend(_gate_lint_step(root, base, grade))
    steps.extend(_released_map_step(root, merge_base, grade, ENTRY_STEP in standing))
    steps.extend(_untested_step(root, base))
    steps.extend(_module_page_step(root, base))
    steps.extend(_dead_names_step(root, merge_base, own))
    steps.extend(_patched_names_step(root, merge_base, own))
    steps.extend(_docs_words_step(root, merge_base, grade))
    steps.extend(_wall_clock_step(root, own))
    steps.extend(_runner_classes_step(root, own))
    steps.extend(_sdk_tests_step(root, own))
    from hooks.context.local_test_guard import local_tests_allowed

    if not local_tests_allowed():
        return steps
    steps.extend(_type_step(root, base, merge_base, grade))
    if tests := tests_for(root, changed(root, base)):
        steps.append(("tests", [python, "-m", "pytest", "-n", WORKERS, "--dist", "loadgroup", "-q", *tests]))
    return steps


def _took(label: str, since: float) -> None:
    print(f"ci_prepush: {label} took {time.monotonic() - since:.2f}s")


def _fresh_checks_step(
    root: Path,
    proof: list[str],
    landing: bool,
    execute: Callable[..., subprocess.CompletedProcess[Any]],
    env: dict[str, str],
) -> bool:
    from scripts.ci_prepush import fresh_checks_proof
    from scripts.swarm import hold_expiry

    if not proof:
        return True
    if not landing:
        print(f"{WARNED}{_fresh_checks_notice(proof)}")
        return True
    print("ci_prepush: fresh session checks")
    sys.stdout.flush()
    command = [*proof, "--refuse"] if hold_expiry.live(_redis(), FRESH_CHECKS_HOLD) else proof
    return execute(command, cwd=root, env=env).returncode != fresh_checks_proof.REFUSED


def run(
    root: Path,
    base: str,
    execute: Callable[..., subprocess.CompletedProcess[Any]] = subprocess.run,
    branch: str = "",
    required: bool = False,
    landing: bool = False,
) -> int:
    began = time.monotonic()
    stamp = stamp_path(root)
    stamp.unlink(missing_ok=True)
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        print("ci_prepush: commit or set aside the tracked changes first; the gates grade HEAD.")
        return 1
    if base == BASE and not landing:
        _fetch(root)
    merge_base = _git(root, "merge-base", base, "HEAD")
    env = {name: value for name, value in os.environ.items() if "REDIS" not in name and name != "GITHUB_EVENT_NAME"}
    pull_request = {**env, "GITHUB_EVENT_NAME": "pull_request"}
    failed = []
    asked = _type_proof(root, base, branch, landing)
    with tempfile.TemporaryDirectory() as grade:
        for name, command in plan(root, base, Path(grade), branch, landing):
            started = time.monotonic()
            requires = name == FRAGMENT_STEP and (required or _pull_request_open(root, command[-1]))
            print(f"ci_prepush: {name}")
            sys.stdout.flush()
            if command[1] == "-m" and importlib.util.find_spec(command[2]) is None:
                print(f"ci_prepush: missing gate tool {command[2]}; interpreter: {command[0]}")
                failed.append(name)
            elif execute(command, cwd=root, env=pull_request if requires else env).returncode != 0:
                failed.append(name)
            _took(name, started)
    for problem in _frozen_warnings(root, base):
        print(f"{WARNED}{problem}")
    if warning := _deleted_skill_warning(root, base):
        print("ci_prepush: deleted skills")
        sys.stdout.flush()
        execute(warning, cwd=root, env=env)
    for line in asked.warnings(root) if asked and not failed else []:
        print(f"{WARNED}{line}")
    _took("the gate", began)
    if failed:
        print(f"ci_prepush: {', '.join(failed)} failed; fix them, commit and run again before pushing.")
        return 1
    head = _git(root, "rev-parse", "HEAD")
    proof = _fresh_checks_command(root, base, branch)
    if not _fresh_checks_step(root, proof, landing, execute, env):
        print("ci_prepush: fresh session proof is missing; follow the command above and land again.")
        return 1
    stamp.with_name(OWED).write_text(head if proof and not landing else "")
    stamp.write_text(head)
    _record(root, base, merge_base, branch, head)
    print(f"ci_prepush: every cheap gate passed on {head[:12]}; push it.")
    return 0


def refresh_types(
    root: Path, base: str, execute: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> int:
    """Refresh the type baseline entries the pull request type gate grades against the merge base.

    The head's own type gate measures them in the CI matched environment against a snapshot of the merge base. Without
    the opt in for local runs no checker starts.
    """
    from hooks.context.local_test_guard import local_tests_allowed

    if not local_tests_allowed():
        print(
            "ci_prepush: local type checks are disabled, so the baseline is not refreshed. Push the branch and run the "
            "type proof: gh workflow run proofs.yml --ref BRANCH -f proof=type-gate. "
            "Set AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true to opt in to local runs.",
            file=sys.stderr,
        )
        return 1
    if base == BASE:
        _git(root, "fetch", "--no-tags", "origin", "dev")
    with tempfile.TemporaryDirectory() as grade:
        snapshot = _snapshot(root, _git(root, "merge-base", base, "HEAD"), Path(grade) / "types-base")
        command = [
            sys.executable,
            "-m",
            "scripts.type_env",
            "--grader",
            str(root / TYPE_GRADER),
            "--root",
            str(root),
            "--write",
            "--base",
            str(snapshot),
            "--head",
            str(root),
        ]
        return execute(command, cwd=root).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE)
    parser.add_argument("--refresh-types", action="store_true")
    parser.add_argument("--branch", default="")
    parser.add_argument("--require-fragment", action="store_true")
    parser.add_argument("--landing", action="store_true")
    args = parser.parse_args(argv)
    root = Path(_git(Path.cwd(), "rev-parse", "--show-toplevel"))
    if args.refresh_types:
        return refresh_types(root, args.base)
    return run(root, args.base, branch=args.branch, required=args.require_fragment, landing=args.landing)
