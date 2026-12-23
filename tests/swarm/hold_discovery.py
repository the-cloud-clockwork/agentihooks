"""Finds every hold, code that refuses or delays an agent's work, in the claim, stop, push and close paths by reading
their source, never by a list kept by hand.

A path is a set of entry functions, each read by how it refuses. `chain`: the calls its or chain and its if tests ask.
`filters`: the calls of the lambdas that judge one task. `raises` and `texts`: each refusal the function raises or each
reason it returns, and each function it calls that does. `steps`: the check steps it collects. `reasons`: the texts it
puts on a list. The second and later refusal of one function carry their ordinal, so one more is a new hold.
"""

import ast
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from importlib.util import find_spec
from pathlib import Path

RAISED = ("BlockAction", "SwarmError", "PublicationRefusal")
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
    Entry("claim", "scripts.hub.admission", "refusal", "chain"),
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


@cache
def source(module: str) -> str:
    """The text of a module of this repository, empty for one outside it."""
    try:
        spec = find_spec(module)
    except (ImportError, ValueError):
        return ""
    inside = spec is not None and spec.origin and Path(spec.origin).is_relative_to(ROOT)
    return Path(str(spec.origin)).read_text() if spec and inside else ""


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
        for alias in node.names if isinstance(node, ast.ImportFrom) and node.module else ():
            if (alias.asname or alias.name) == name:
                whole = f"{node.module}.{alias.name}"
                return (whole, "") if source(whole) else (str(node.module), alias.name)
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
    raises = [node.exc for node in ast.walk(function) if isinstance(node, ast.Raise)]
    return sum(isinstance(exc, ast.Call) and _called(exc).split(".")[-1] in RAISED for exc in raises)


def _branches(value: ast.expr | None) -> Iterator[ast.expr]:
    if isinstance(value, ast.BoolOp):
        for operand in value.values:
            yield from _branches(operand)
    elif isinstance(value, ast.IfExp):
        yield from _branches(value.body)
        yield from _branches(value.orelse)
    elif isinstance(value, ast.NamedExpr):
        yield from _branches(value.value)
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
    own = _counted(function.name, refusals(function))
    return own | {
        name
        for name in _calls(function)
        if (found := _definition(tree, name)) and found != function and refusals(found)
    }


def _raises(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    return _refusing(tree, function, _raised)


def _texts(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    return _refusing(tree, function, _returned)


def _chain(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    asked: list[ast.expr] = []
    for node in ast.walk(function):
        if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or) or isinstance(node, ast.IfExp):
            asked.extend(_branches(node))
        elif isinstance(node, ast.If) and not isinstance(node.test, ast.BoolOp):
            asked.extend(_branches(node.test))
    return {_called(value) for value in asked if isinstance(value, ast.Call)} | _raises(tree, function)


def _filters(tree: ast.Module, function: ast.FunctionDef) -> set[str]:
    judged = [node for node in ast.walk(function) if isinstance(node, ast.Lambda)]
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
