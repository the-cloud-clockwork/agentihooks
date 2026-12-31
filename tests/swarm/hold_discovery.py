"""Finds every hold, code that refuses or delays an agent's work, in the claim, stop, push and close paths by reading
their source, never by a list kept by hand.

A path is a set of entry functions, each read by how it refuses. `chain`: the calls its or chain asks, and those of an
if test whose body leaves the function. `filters`: the calls of the lambdas that judge one task. `raises` and `texts`:
each refusal the function, or a function it calls, raises or returns as a reason. `steps`: the check steps it collects.
`reasons`: the texts it puts on a list. The second and later refusal of one function carry their ordinal, so one more is
a new hold.
"""

import ast
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from importlib.util import find_spec
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Entry:
    path: str
    module: str
    function: str
    kind: str


ENTRIES = (
    Entry("claim", "scripts.tick.steps.claims", "claim_view", "filters"),
    Entry("claim", "scripts.swarm.readiness", "snapshot", "filters"),
    Entry("claim", "scripts.swarm.admission_view", "admits", "filters"),
    Entry("claim", "scripts.hub.admission", "admit", "chain"),
    Entry("claim", "scripts.hub.admission", "_offered", "chain"),
    Entry("claim", "scripts.hub.admission", "_admitted", "chain"),
    Entry("claim", "scripts.hub.admission", "_taken", "chain"),
    Entry("claim", "scripts.hub.admission", "refusal", "chain"),
    Entry("claim", "scripts.swarm.readiness", "unplaceable", "texts"),
    Entry("stop", "hooks.hook_manager", "_stop_block_for", "chain"),
    Entry("stop", "hooks.hook_manager", "on_stop", "raises"),
    Entry("stop", "scripts.swarm_ledger.ledger_hook", "stop_reasons", "reasons"),
    Entry("push", "hooks.hook_manager", "_check_shell_guards", "chain"),
    Entry("push", "hooks.context.branch_guard", "check_branch_guard", "raises"),
    Entry("push", "hooks.context.prepush_guard", "check_prepush", "raises"),
    Entry("push", "scripts.ci_prepush", "plan", "steps"),
    Entry("push", "scripts.swarm.publish", "publish", "raises"),
    Entry("push", "scripts.swarm.publish", "grade_and_push", "raises"),
    Entry("close", "scripts.swarm.cli", "cmd_done", "raises"),
    Entry("close", "scripts.swarm.cli", "cmd_ready", "raises"),
    Entry("close", "scripts.swarm.ready", "check", "raises"),
    Entry("close", "scripts.swarm.done_gate", "refuse", "chain"),
    Entry("close", "scripts.swarm.done_gate", "refusal", "texts"),
    Entry("close", "scripts.swarm.done_gate", "off_dev", "texts"),
    Entry("close", "scripts.swarm_ledger.ledger_tasks", "_done_refusal", "texts"),
    Entry("close", "scripts.swarm_ledger.ledger_tasks", "update_refusal", "texts"),
)


def tracked(path: Path, root: Path = ROOT) -> Path:
    """The tracked file for ``path``: beside a mutants copy, whose trampolines repeat each function once per mutant."""
    return root.parent / path.relative_to(root) if root.name == "mutants" else path


@cache
def source(module: str) -> str:
    """The text of a module of this repository, empty for one outside it."""
    try:
        spec = find_spec(module)
    except (ImportError, ValueError):
        return ""
    inside = spec is not None and spec.origin and Path(spec.origin).is_relative_to(ROOT)
    return tracked(Path(str(spec.origin))).read_text() if spec and inside else ""


@cache
def parsed(text: str) -> ast.Module:
    return ast.parse(text)


def _defined(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    return next((node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == name), None)


def _called(call: ast.Call) -> str:
    return ast.unparse(call.func).removeprefix("self.")


def _imported(tree: ast.Module, name: str) -> tuple[str, str]:
    """The module an imported name comes from and its name there, or the module itself and no name."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        for alias in node.names:
            if (alias.asname or alias.name) == name:
                whole = f"{node.module}.{alias.name}"
                return (whole, "") if source(whole) else (node.module, alias.name)
    return "", ""


def _definition(tree: ast.Module, name: str) -> ast.FunctionDef | None:
    """The function a call names: one of the same source, or one imported from this repository, through a re-export too."""
    if found := _defined(tree, name):
        return found
    head, _, rest = name.partition(".")
    module, imported = _imported(tree, head)
    wanted = imported or rest
    return _definition(parsed(source(module)), wanted) if module and wanted else None


def _raised(function: ast.AST) -> int:
    """The exceptions a function raises by class; a bare raise or one of a caught exception passes one on."""
    raises = [node.exc for node in ast.walk(function) if isinstance(node, ast.Raise)]
    classes = [ast.unparse(exc.func if isinstance(exc, ast.Call) else exc) for exc in raises if exc is not None]
    return sum(name.split(".")[-1].lstrip("_")[:1].isupper() for name in classes)


def _branches(value: ast.expr | None) -> Iterator[ast.expr]:
    """What an expression decides on: the operands of its and, or and not, and the branches of its conditional."""
    if isinstance(value, ast.BoolOp):
        for operand in value.values:
            yield from _branches(operand)
    elif isinstance(value, ast.IfExp):
        yield from _branches(value.body)
        yield from _branches(value.orelse)
    elif isinstance(value, ast.NamedExpr):
        yield from _branches(value.value)
    elif isinstance(value, ast.UnaryOp):
        yield from _branches(value.operand)
    elif value is not None:
        yield value


def _text(value: ast.expr) -> bool:
    if isinstance(value, ast.Constant):
        return isinstance(value.value, str) and " " in value.value
    formatted = isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "format"
    return formatted or isinstance(value, ast.JoinedStr) or (isinstance(value, ast.Name) and value.id.isupper())


def _returned(function: ast.AST) -> int:
    returns = [node.value for node in ast.walk(function) if isinstance(node, ast.Return)]
    return sum(_text(value) for returned in returns for value in _branches(returned))


def _calls(node: ast.AST) -> set[str]:
    return {_called(call) for call in ast.walk(node) if isinstance(call, ast.Call)}


def _counted(name: str, count: int) -> set[str]:
    return {name if number == 1 else f"{name} {number}" for number in range(1, count + 1)}


def _refusing(tree: ast.Module, function: ast.FunctionDef, refusals: Callable[[ast.AST], int]) -> set[str]:
    found = _counted(function.name, refusals(function))
    for name in _calls(function):
        called = _definition(tree, name)
        if called is not None and called != function:
            found |= _counted(name, refusals(called))
    return found


def _raises(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    return _refusing(tree, function, _raised)


def _texts(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    return _refusing(tree, function, _returned)


def _ends(node: ast.If) -> bool:
    """Whether the body of an if leaves the function, so its test can refuse."""
    return any(isinstance(inner, ast.Return | ast.Raise) for step in node.body for inner in ast.walk(step))


def _chain(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    asked: list[ast.expr] = []
    for node in ast.walk(function):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) or isinstance(node, ast.IfExp):
            asked.extend(_branches(node))
        elif isinstance(node, ast.If) and _ends(node):
            asked.extend(_branches(node.test))
    found = _raises(tree, function)
    for name in {_called(value) for value in asked if isinstance(value, ast.Call)}:
        called = _definition(tree, name)
        found |= _counted(name, max(1, _returned(called) if called else 0))
    return found


def _filters(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    sorting = [node.value for node in ast.walk(function) if isinstance(node, ast.keyword) and node.arg == "key"]
    judged = [node for node in ast.walk(function) if isinstance(node, ast.Lambda) and node not in sorting]
    return {name for node in judged if [arg.arg for arg in node.args.args] == ["task"] for name in _calls(node)}


def _steps(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    return {name for name in _calls(function) if name.endswith(("_step", "_steps"))}


def _reasons(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    listed = [value for node in ast.walk(function) if isinstance(node, ast.List) for value in node.elts]
    for call in ast.walk(function):
        if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "append":
            listed.extend(call.args)
    return _counted(function.name, sum(_text(value) for value in listed))


KINDS: dict[str, Callable[[ast.Module, ast.FunctionDef], set[str]]] = {
    "chain": _chain,
    "filters": _filters,
    "raises": _raises,
    "texts": _texts,
    "steps": _steps,
    "reasons": _reasons,
}


def holds(entry: Entry, text: str = "") -> set[str]:
    """The holds of one entry function, in its own source or in ``text`` when given."""
    tree = parsed(text or source(entry.module))
    function = _defined(tree, entry.function)
    assert function is not None, f"{entry.module} has no {entry.function}"
    return KINDS[entry.kind](tree, function)


def _asked_in(text: str) -> set[str]:
    tree = parsed(text)
    named = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    asked = [
        call.args[1]
        for call in ast.walk(tree)
        if isinstance(call, ast.Call) and _called(call) == "hold_expiry.live" and len(call.args) == 2
    ]
    return {str(named.get(arg.id) if isinstance(arg, ast.Name) else ast.literal_eval(arg)) for arg in asked}


def asked_live(*texts: str) -> set[str]:
    """The registered names the code, or ``texts`` beside it, asks ``hold_expiry.live`` about before it holds."""
    files = [path.read_text() for folder in ("hooks", "scripts") for path in (ROOT / folder).rglob("*.py")]
    asking = [text for text in (*files, *texts) if "hold_expiry.live(" in text]
    return {name for text in asking for name in _asked_in(text)}
