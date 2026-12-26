import ast
import json
import re
import subprocess
import unicodedata
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterable
from contextlib import contextmanager
from functools import cache
from pathlib import Path

from scripts.ci_test_helpers import helpers as ci_helpers

INTEGRATION = "refs/remotes/origin/dev"
HELD: dict[Path, tuple[dict[Path, str], dict[tuple[Path, bool], list[str]]]] = {}
TESTS = "actions/workflows/test.yml/runs"
SHARDS = (
    '.jobs[] | if (.name | startswith("mutation (")) then .conclusion'
    ' elif (.name | startswith("mutation-stats")) then (.conclusion as $job | .steps[]?'
    ' | select(.name == "Mutate the only shard in the statistics job" and .conclusion != "skipped")'
    ' | if $job == "success" then .conclusion else $job end)'
    " else empty end"
)


def changed_lines(diff: str) -> set[int]:
    lines = set()
    for match in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, re.MULTILINE):
        start = int(match[1])
        count = int(match[2]) if match[2] is not None else 1
        lines.update(range(start, start + count))
    return lines


def own_bases(root: Path, base: str, head: str, graded: Callable[[str], bool] = lambda sha: False) -> list[str]:
    """Return the bases whose changes the head owns; a head already on dev owns everything since the given one."""

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root).decode().strip()

    tip = git("rev-parse", head)
    given = git("merge-base", base, head)
    bases = {given}
    if git("for-each-ref", INTEGRATION):
        shared = git("merge-base", INTEGRATION, head)
        if shared == tip:
            return [given]
        bases.add(shared)
    unmerged = [f"--no-merged={own}" for own in bases]
    pushed = git("for-each-ref", "--merged", head, *unmerged, "--format=%(objectname)", "refs/remotes/origin").split()
    bases.update(sha for sha in set(pushed) - {tip} if graded(sha))
    return [given, *sorted(bases - {given})]


def graded_green(sha: str) -> bool:
    def api(path: str, *query: str) -> str:
        command = ["gh", "api", "-X", "GET", f"repos/{{owner}}/{{repo}}/{path}", *query]
        found = subprocess.run(command, capture_output=True, text=True)
        return found.stdout if found.returncode == 0 else ""

    runs = api(TESTS, "-f", f"head_sha={sha}", "-f", "event=pull_request", "--jq", ".workflow_runs[].id")
    for run in runs.split():
        found = api(f"actions/runs/{run}/jobs", "-f", "filter=all", "--paginate", "--jq", SHARDS).split()
        if found and all(conclusion == "success" for conclusion in found):
            return True
    return False


def discover_changes(root: Path, base: str | list[str], head: str) -> dict[str, set[int]]:
    bases = own_bases(root, base, head) if isinstance(base, str) else base
    for own in bases:
        # One numstat diff fetches the missing blobs of a blobless clone; each diff or show would fetch its own.
        subprocess.check_output(
            [
                "git",
                "diff",
                "--no-renames",
                "--numstat",
                own,
                head,
                "--",
                "hooks/*.py",
                "scripts/*.py",
                ".github/coverage/*.py",
                "tests/*.py",
            ],
            cwd=root,
        )
    given, *newer = [changes_since(root, own, head) for own in bases]
    weak = [weakened_tests(root, own, head) for own in bases[1:]]
    reached = [{path: set(select_tests(root, Path(path))) for path in changes} for changes in newer]
    found = {}
    for name, lines in given.items():
        kept = [
            lines if tests or oracle_changed(root, name, selected) else changes.get(name)
            for changes, tests, selected in zip(newer, weak, reached)
        ]
        if None not in kept:
            found[name] = lines.intersection(*kept)
    return found


def oracle_changed(root: Path, name: str, reached: dict[str, set[str]]) -> bool:
    killing = set(select_tests(root, Path(name)))
    return any(killing & tests for path, tests in reached.items() if path != name)


def is_test_file(path: str) -> bool:
    return Path(path).name.startswith("test_") and Path(path).suffix == ".py"


def weakened_tests(root: Path, base: str, head: str) -> set[str]:
    command = ["git", "diff", "--name-only", "--no-renames", "-z", base, head, "--", "tests"]
    names = subprocess.check_output(command, cwd=root).decode().split("\0")
    return {name for name in names if name and not adds_only_tests(root, base, head, name)}


def adds_only_tests(root: Path, base: str, head: str, name: str) -> bool:
    if not is_test_file(name):
        return False
    old, new = (blob(root, rev, name) for rev in (base, head))
    if new is None:
        return False
    previous = ast.parse(old or b"").body
    nodes = ast.parse(new).body
    before = Counter(ast.dump(node) for node in previous)
    after = Counter(ast.dump(node) for node in nodes)
    added = after - before
    names = Counter(bound for node in nodes for bound in bindings(node))
    extra = names - Counter(bound for node in previous for bound in bindings(node))
    if before - after or any(names[bound] > 1 for bound in extra):
        return False
    imports = ast.Import | ast.ImportFrom
    return all(
        is_test(node) and (old is None or not isinstance(node, imports)) for node in nodes if added[ast.dump(node)]
    )


def blob(root: Path, rev: str, name: str) -> bytes | None:
    shown = subprocess.run(["git", "show", f"{rev}:{name}"], cwd=root, capture_output=True)
    return shown.stdout if shown.returncode == 0 else None


def test_units(source: bytes | None) -> dict[str, str]:
    """Map each collectable test function in a test module to the text of its syntax tree."""
    found: dict[str, str] = {}
    if source is None:
        return found

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef) and child.name.startswith("Test"):
                visit(child, f"{prefix}{child.name}::")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) and child.name.startswith("test"):
                found[prefix + child.name] = ast.dump(child)

    visit(ast.parse(source), "")
    return found


def branch_tests(root: Path, base: str, head: str) -> tuple[str, ...]:
    """Name every test function the branch adds or changes since it left base, as pytest node ids.

    A CI checkout leaves old contents on the server. The line counts make git fetch them all at once, where reading
    each file would fetch it alone.
    """
    fork = subprocess.check_output(["git", "merge-base", base, head], cwd=root).decode().strip()
    command = ["git", "diff", "--numstat", "--no-renames", "-z", fork, head, "--", "tests"]
    found: set[str] = set()
    for row in subprocess.check_output(command, cwd=root).decode().split("\0"):
        name = row.rpartition("\t")[2]
        if not is_test_file(name):
            continue
        before = test_units(blob(root, fork, name))
        found.update(
            f"{name}::{unit}" for unit, tree in test_units(blob(root, head, name)).items() if before.get(unit) != tree
        )
    return tuple(sorted(found))


def is_test(node: ast.stmt) -> bool:
    if isinstance(node, ast.Import | ast.ImportFrom):
        return True
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return node.name.startswith("test_") and marked(node)
    if isinstance(node, ast.ClassDef):
        methods = all(isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and is_test(item) for item in node.body)
        return node.name.startswith("Test") and marked(node) and methods
    return False


def marked(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> bool:
    return all(ast.unparse(mark).startswith("pytest.mark.") for mark in node.decorator_list)


def bindings(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.Import | ast.ImportFrom):
        return [alias.asname or alias.name.split(".")[0] for alias in node.names]
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return [node.name]
    return []


def moved_lines(root: Path, comparison: str) -> dict[str, set[int]]:
    """Name the head lines one whole diff colours as moved unchanged, so moves between files count too."""
    command = [
        "git",
        "-c",
        "core.quotePath=false",
        "diff",
        "--no-renames",
        "--no-ext-diff",
        "--color=always",
        "--color-moved=blocks",
        "--color-moved-ws=allow-indentation-change",
        "--ws-error-highlight=none",
        "--src-prefix=a/",
        "--dst-prefix=b/",
        "-U0",
        comparison,
        "--",
        "hooks/",
        "scripts/",
        ".github/coverage/",
        *ci_helpers(root),
    ]
    moved: dict[str, set[int]] = {}
    current: set[int] = set()
    line, header = 0, False
    for raw in subprocess.check_output(command, cwd=root).decode().splitlines():
        text = re.sub(r"\x1b\[[0-9;]*m", "", raw)
        hunk = re.match(r"@@ -\d+(?:,\d+)? \+(\d+)", text)
        if text.startswith("diff --git "):
            header = True
        elif header and text.startswith("+++ "):
            path = text.removeprefix("+++ ").removesuffix("\t")
            current = moved.setdefault((json.loads(path) if path.startswith('"') else path).removeprefix("b/"), set())
        elif hunk:
            header, line = False, int(hunk[1])
        elif not header and text.startswith("+"):
            if raw.startswith("\x1b[1;36m"):
                current.add(line)
            line += 1
    return moved


def changes_since(root: Path, base: str, head: str, only: Collection[str] | None = None) -> dict[str, set[int]]:
    comparison = f"{base}...{head}"
    names = (
        subprocess.check_output(
            [
                "git",
                "diff",
                "--name-only",
                "-z",
                comparison,
                "--",
                "hooks/",
                "scripts/",
                ".github/coverage/",
                *ci_helpers(root),
            ],
            cwd=root,
        )
        .decode()
        .split("\0")
    )
    fork = subprocess.check_output(["git", "merge-base", base, head], cwd=root).decode().strip()
    moved = moved_lines(root, comparison)
    changes = {}
    for name in names:
        path = Path(name)
        if path.suffix != ".py" or not (root / path).is_file() or (only is not None and name not in only):
            continue
        if bare_tree(blob(root, fork, name)) == bare_tree(blob(root, head, name)):
            continue
        diff = subprocess.check_output(["git", "diff", "-U0", comparison, "--", name], cwd=root).decode()
        if lines := changed_lines(diff) - moved[name]:
            changes[name] = lines
    return changes


def named_files(root: Path, names: list[str]) -> dict[str, set[int]]:
    """Select every line of each tracked Python file a file, directory or dotted module name covers."""
    command = ["git", "ls-files", "-z", "hooks/", "scripts/", ".github/coverage/", *ci_helpers(root)]
    tracked = subprocess.check_output(command, cwd=root).decode().split("\0")
    covered = [path for path in tracked if path.endswith(".py")]
    found: dict[str, set[int]] = {}
    for name in names:
        dotted = name.replace(".", "/")
        folders = tuple(f"{folder.rstrip('/')}/" for folder in (name, dotted))
        matched = [path for path in covered if path in {name, f"{dotted}.py"} or path.startswith(folders)]
        if not matched:
            raise ValueError(f"{name} names no Python file the mutation gate covers")
        for path in matched:
            found[path] = set(range(1, len((root / path).read_text().splitlines()) + 1))
    return found


def bare_tree(source: bytes | None) -> str:
    tree = ast.parse(source or b"")
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            if ast.get_docstring(node) is not None:
                node.body = node.body[1:]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and not node.decorator_list:
            node.returns = None
            for arg in ast.walk(node.args):
                if isinstance(arg, ast.arg):
                    arg.annotation = None
    return ast.dump(tree)


def module_name(path: Path) -> str:
    parts = path.with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def resolve_imports(
    imports: Iterable[tuple[int | None, str | None, tuple[str, ...]]], package: tuple[str, ...]
) -> frozenset[str]:
    names = set()
    for level, module, aliases in imports:
        if level is None:
            names.update(aliases)
            continue
        base = package[: len(package) - level + 1] if level else ()
        module = ".".join([*base, *([module] if module else [])])
        names.add(module)
        names.update(f"{module}.{alias}" for alias in aliases)
    return frozenset(names)


@cache
def imported_names(text: str, package: tuple[str, ...]) -> frozenset[str]:
    return resolve_imports(module_facts(text)[0], package)


@cache
def module_facts(text: str) -> tuple[tuple[tuple[int | None, str | None, tuple[str, ...]], ...], frozenset[str]]:
    imports, functions = [], set()
    pending = [(ast.parse(text), "")]
    while pending:
        node, prefix = pending.pop()
        if isinstance(node, ast.Import):
            imports.append((None, None, tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.ImportFrom):
            imports.append((node.level, node.module, tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            functions.add(prefix + node.name)
            prefix += node.name + "."
        elif isinstance(node, ast.ClassDef):
            prefix += node.name + "."
        pending.extend(
            (child, prefix)
            for child in ast.iter_child_nodes(node)
            if isinstance(child, ast.stmt | ast.excepthandler | ast.match_case)
        )
    return tuple(imports), frozenset(functions)


@cache
def mentions(text: str) -> tuple[bool, frozenset[str]]:
    normalized = unicodedata.normalize("NFKC", text)
    return re.search(r"\bfrom\W*\.", normalized) is not None, frozenset(re.findall(r"\w+", normalized))


def mentioned(text: str, words: list[frozenset[str]]) -> bool:
    relative, tokens = mentions(text)
    return relative or any(parts <= tokens for parts in words)


def select_tests(root: Path, source: Path, helpers: bool = True) -> list[str]:
    """Name the test modules reaching source, read from the tests folder a plan holds or freshly otherwise."""
    if (held := HELD.get(root)) is None:
        return reaching_tests(root, source, helpers, read_tests(root))
    texts, chosen = held
    if (source, helpers) not in chosen:
        chosen[source, helpers] = reaching_tests(root, source, helpers, texts)
    return list(chosen[source, helpers])


def untested(root: Path, path: str, chosen: list[str]) -> str:
    """Return why the gate refuses a changed file that holds a function while no test module is chosen for it, or
    nothing when it does not."""
    if chosen or not any(
        isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        for node in ast.walk(ast.parse((root / path).read_text()))
    ):
        return ""
    return f"{path}: not mutated, no matching or importing test modules"


def read_tests(root: Path) -> dict[Path, str]:
    """Return the text of every Python file under root's tests folder in path order."""
    return {path: path.read_text() for path in sorted((root / "tests").rglob("*.py")) if path.is_file()}


@contextmanager
def held_tests(root: Path, texts: dict[Path, str] | None = None) -> Generator[None]:
    """Read root's tests folder once, or take the given texts for it, and reuse it, and each selection made from it,
    until the block ends."""
    HELD[root] = (read_tests(root) if texts is None else texts, {})
    try:
        yield
    finally:
        del HELD[root]


def held_text(path: Path) -> str:
    """Return a test file's text from the folder a plan holds, reading it when no plan holds it."""
    for texts, _ in HELD.values():
        if path in texts:
            return texts[path]
    return path.read_text()


def reaching_tests(root: Path, source: Path, helpers: bool, texts: dict[Path, str]) -> list[str]:
    """Name the test modules among texts that name or import source, through helper modules when helpers is set."""
    module = module_name(source)
    named = re.compile(rf"(?<![\w.]){re.escape(module)}(?!\w)")

    def importing(modules: set[str]) -> set[Path]:
        words = [frozenset(name.split(".")) for name in modules]
        return {
            path
            for path, text in texts.items()
            if mentioned(text, words) and imported_names(text, path.relative_to(root).parent.parts) & modules
        }

    reaching = {
        path
        for path, text in texts.items()
        if (module in text and named.search(text))
        or source.as_posix().startswith(".github/coverage/")
        and source.as_posix() in text
        or path.name == f"test_{source.stem}.py"
        or source.suffix == ".js"
        and source.name in text
    } | importing({module})
    added: set[Path] = set() if helpers is False else reaching
    while added:
        added = importing({module_name(path.relative_to(root)) for path in added}) - reaching
        reaching |= added
    return [path.relative_to(root).as_posix() for path in texts if path in reaching and path.name.startswith("test_")]


def any_reaching_tests(root: Path, source: Path, texts: dict[Path, str]) -> list[str]:
    """Name some test modules among texts that reach source, or none when select_tests names none over all of texts.

    Every rule of reaching_tests for a file that reaches source itself needs the last part of the module name in its
    text, or its name. Only helpers among those files lead further, so without one the other texts are never split."""
    word = module_name(source).rpartition(".")[2]
    near = {
        path: text
        for path, text in texts.items()
        if word in text or word in unicodedata.normalize("NFKC", text) or path.name == f"test_{source.stem}.py"
    }
    with held_tests(root, near):
        tests = select_tests(root, source, helpers=False)
    if tests or all(is_test_file(path.name) for path in near):
        return tests
    with held_tests(root, texts):
        return select_tests(root, source)


def test_file(entry: str) -> str:
    return entry.partition("::")[0]


def selects(entry: str, test: str) -> bool:
    test = selected_name(test)
    return test == entry or test.startswith((f"{entry}::", f"{entry}["))


def selected_name(test: str) -> str:
    return re.sub(r"@[^\[\]]*$", "", test)
