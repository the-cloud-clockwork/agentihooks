import ast
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scripts.events import nats_names, nkey
from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.hive import execution_events, nats_grant, presence
from scripts.hub import outages, reconciler, slots

pytestmark = pytest.mark.unit

ROOT = Path(outages.__file__).resolve().parents[2]
HUB = Path(outages.__file__).resolve().parent
NOT_A_BUS = frozenset({("preemption.py", "self._source")})
Function = ast.FunctionDef | ast.AsyncFunctionDef


def _value(module: ModuleType, node: ast.expr) -> object:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return getattr(module, node.id, None)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return getattr(getattr(module, node.value.id, None), node.attr, None)
    return None


def _named(module: ModuleType, node: ast.expr, loops: dict[str, ast.expr], local: frozenset[str]) -> tuple[str, ...]:
    if isinstance(node, ast.Name) and node.id in loops:
        each = _value(module, loops[node.id])
        return tuple(each) if isinstance(each, tuple) and all(isinstance(name, str) for name in each) else ()
    if isinstance(node, ast.Name) and node.id in local:
        return ()
    value = _value(module, node)
    return (value,) if isinstance(value, str) else ()


def _local(function: ast.AST) -> frozenset[str]:
    inside = list(ast.walk(function))
    stored = {one.id for one in inside if isinstance(one, ast.Name) and isinstance(one.ctx, ast.Store)}
    return frozenset(stored | {one.arg for one in inside if isinstance(one, ast.arg)})


def _opens(
    module: ModuleType, node: ast.AST, loops: dict[str, ast.expr], local: frozenset[str] = frozenset()
) -> Iterator[tuple[str, str, tuple[str, ...]]]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
        local = local | _local(node)
    for loop in (node, *getattr(node, "generators", ())):
        if isinstance(loop, ast.For | ast.comprehension) and isinstance(loop.target, ast.Name):
            loops = {**loops, loop.target.id: loop.iter}
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "state":
        named = [*node.args, *(keyword.value for keyword in node.keywords)]
        names = _named(module, named[0], loops, local) if named else ()
        yield f"{node.lineno}:{node.col_offset}", ast.unparse(node.func.value), names
    for child in ast.iter_child_nodes(node):
        yield from _opens(module, child, loops, local)


def _hub() -> Iterator[tuple[str, ModuleType, ast.Module]]:
    for path in sorted(HUB.rglob("*.py")):
        dotted = ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        yield path.relative_to(HUB).as_posix(), import_module(dotted), ast.parse(path.read_text())


def _hub_opens() -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for file, module, tree in _hub():
        for place, receiver, names in _opens(module, tree, {}):
            if (file, receiver) not in NOT_A_BUS:
                found[f"{file}:{place}"] = names
    return found


def _calls(node: ast.AST, inside: tuple[Function, ...] = ()) -> Iterator[tuple[ast.Call, tuple[Function, ...]]]:
    if isinstance(node, Function):
        inside = (*inside, node)
    if isinstance(node, ast.Call):
        yield node, inside
    for child in ast.iter_child_nodes(node):
        yield from _calls(child, inside)


def _handed(call: ast.Call, name: str, position: int) -> ast.expr | None:
    if len(call.args) > position:
        return call.args[position]
    return next((one.value for one in call.keywords if one.arg == name), None)


def _of_a_swarm(
    bus: ast.expr | None, inside: tuple[Function, ...], tree: ast.Module, asked: frozenset[str] = frozenset()
) -> bool:
    """Whether a bus is a swarm's own: what `for_swarm` answers, a name given nothing else in its function, or a
    parameter that every call of its function in the module hands such a bus."""
    if isinstance(bus, ast.Call):
        return isinstance(bus.func, ast.Attribute) and bus.func.attr == "for_swarm"
    if not isinstance(bus, ast.Name) or not inside:
        return False
    function, name = inside[-1], bus.id
    given = [
        one.value
        for one in ast.walk(function)
        if isinstance(one, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in one.targets)
    ]
    if given:
        return all(_of_a_swarm(value, inside, tree, asked) for value in given)
    takes = [one.arg for one in function.args.args if one.arg != "self"]
    if name not in takes or function.name in asked:
        return False
    handed = [
        (_handed(call, name, takes.index(name)), callers)
        for call, callers in _calls(tree)
        if getattr(call.func, "attr", getattr(call.func, "id", "")) == function.name
    ]
    return bool(handed) and all(_of_a_swarm(one, callers, tree, asked | {function.name}) for one, callers in handed)


def _hub_scoped() -> dict[str, tuple[tuple[str, ...], bool]]:
    """Every place where the hub's code opens a store of a swarm's scope, with the names it opens there and whether
    the bus it opens them on is that swarm's own."""
    found, scoped = dict[str, tuple[tuple[str, ...], bool]](), set(SCOPED_STATE_BUCKETS)
    for file, module, tree in _hub():
        names = {place: named for place, _, named in _opens(module, tree, {})}
        for call, inside in _calls(tree):
            named = names.get(f"{call.lineno}:{call.col_offset}", ())
            if isinstance(call.func, ast.Attribute) and call.func.attr == "state" and scoped & set(named):
                found[f"{file}:{call.lineno}:{call.col_offset}"] = named, _of_a_swarm(call.func.value, inside, tree)
    return found


def _may(claims: dict[str, Any], subject: str) -> bool:
    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
    return nats_names.permits(nkey.encode_jwt(account, user.public, "probe", claims), subject)


@pytest.mark.feature("hub-grant-names-every-reactor-store")
def test_every_store_the_hub_s_own_code_opens_is_one_its_login_may_write():
    opened = _hub_opens()
    read = {name for names in opened.values() for name in names}
    assert {outages.BUCKET, reconciler.CLAIMS, *slots.BUCKETS} <= read
    assert not sorted(place for place, names in opened.items() if not names)
    granted = set(nats_grant.CONTROLLER_BUCKETS)
    assert not {place: names for place, names in opened.items() if not set(names) <= granted}


@pytest.mark.feature("hub-grant-names-every-reactor-store")
def test_every_store_of_a_swarm_s_scope_is_opened_on_that_swarm_s_own_bus():
    opened = _hub_scoped()
    read = {name for names, _ in opened.values() for name in names}
    assert {presence.BUCKET, reconciler.CLAIMS, execution_events.STARTS} <= read
    assert not sorted(place for place, (_, of_a_swarm) in opened.items() if not of_a_swarm)


@pytest.mark.feature("hub-grant-names-every-reactor-store")
def test_only_the_hub_s_login_may_write_the_store_of_the_outage_watch():
    write = f"$KV.{outages.BUCKET}.{outages.INDEX}"
    others = (
        nats_grant.member_claims("UPROBE"),
        nats_grant.member_claims("UPROBE", ("probe",), member="probe", master=True, state_admin=True),
        nats_grant.hive_join_claims("UPROBE"),
    )
    hub = nats_grant.controller_claims()
    assert hub["pub"]["allow"] and _may(hub, write)
    assert not any(_may(claims, write) for claims in others)
