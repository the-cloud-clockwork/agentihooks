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
Scope = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef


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


def _calls(node: ast.AST, inside: tuple[Scope, ...] = ()) -> Iterator[tuple[ast.Call, tuple[Scope, ...]]]:
    if isinstance(node, Scope):
        inside = (*inside, node)
    if isinstance(node, ast.Call):
        yield node, inside
    for child in ast.iter_child_nodes(node):
        yield from _calls(child, inside)


def _own(scope: ast.AST) -> Iterator[ast.AST]:
    for child in ast.iter_child_nodes(scope):
        yield child
        if not isinstance(child, Scope):
            yield from _own(child)


def _takes(scope: Scope) -> list[str]:
    if isinstance(scope, ast.ClassDef):
        return []
    held = scope.args
    rest = [one.arg for one in (held.vararg, held.kwarg) if one]
    return [one.arg for one in (*held.posonlyargs, *held.args, *held.kwonlyargs)] + rest


def _handed(call: ast.Call, name: str, position: int) -> ast.expr | None:
    if any(isinstance(one, ast.Starred) for one in call.args) or any(one.arg is None for one in call.keywords):
        return None
    if 0 <= position < len(call.args):
        return call.args[position]
    return next((one.value for one in call.keywords if one.arg == name), None)


def _handed_one(function: Scope, name: str, inside: tuple[Scope, ...], tree: ast.Module, asked: frozenset[str]) -> bool:
    if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) or function.decorator_list:
        return False
    called, method = function.name, len(inside) > 1 and isinstance(inside[-2], ast.ClassDef)
    if called in asked:
        return False
    places = [one.arg for one in (*function.args.posonlyargs, *function.args.args)][int(method) :]
    position = places.index(name) if name in places else -1

    def refers(node: ast.AST) -> bool:
        if not method:
            return isinstance(node, ast.Name) and node.id == called and isinstance(node.ctx, ast.Load)
        if not isinstance(node, ast.Attribute) or node.attr != called:
            return False
        return called.startswith("_") or getattr(node.value, "id", "") in ("self", "cls")

    calls = [(call, callers) for call, callers in _calls(tree) if refers(call.func)]
    if len(calls) != sum(1 for node in ast.walk(tree) if refers(node)):
        return False
    hands = [(_handed(call, name, position), function in callers, callers) for call, callers in calls]
    outside = [(one, callers) for one, within, callers in hands if not (within and getattr(one, "id", "") == name)]
    return bool(outside) and all(_of_a_swarm(one, callers, tree, asked | {called}) for one, callers in outside)


def _of_a_swarm(
    bus: ast.expr | None, inside: tuple[Scope, ...], tree: ast.Module, asked: frozenset[str] = frozenset()
) -> bool:
    if isinstance(bus, ast.Call):
        return isinstance(bus.func, ast.Attribute) and bus.func.attr == "for_swarm"
    if not isinstance(bus, ast.Name):
        return False
    for depth in range(len(inside), 0, -1):
        scope, name = inside[depth - 1], bus.id
        if isinstance(scope, ast.ClassDef):
            continue
        own = list(_own(scope))
        stored = [one for one in own if isinstance(one, ast.Name) and one.id == name and isinstance(one.ctx, ast.Store)]
        given = [
            one.value
            for one in own
            if isinstance(one, ast.Assign) and [getattr(target, "id", "") for target in one.targets] == [name]
        ]
        if name in _takes(scope):
            return not stored and _handed_one(scope, name, inside[:depth], tree, asked)
        if stored:
            return len(stored) == len(given) and all(_of_a_swarm(one, inside[:depth], tree, asked) for one in given)
    return False


def _scoped(module: ModuleType, tree: ast.Module) -> dict[str, tuple[tuple[str, ...], bool]]:
    found, scoped = dict[str, tuple[tuple[str, ...], bool]](), set(SCOPED_STATE_BUCKETS)
    names = {place: named for place, _, named in _opens(module, tree, {})}
    for call, inside in _calls(tree):
        place = f"{call.lineno}:{call.col_offset}"
        named = names.get(place, ())
        if isinstance(call.func, ast.Attribute) and call.func.attr == "state" and scoped & set(named):
            found[place] = named, _of_a_swarm(call.func.value, inside, tree)
    return found


def _hub_scoped() -> dict[str, tuple[tuple[str, ...], bool]]:
    return {f"{file}:{place}": one for file, module, tree in _hub() for place, one in _scoped(module, tree).items()}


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
def test_every_store_of_a_swarm_s_scope_is_opened_on_that_swarm_s_own_bus() -> None:
    opened = _hub_scoped()
    read = {name for names, _ in opened.values() for name in names}
    assert {presence.BUCKET, reconciler.CLAIMS, execution_events.STARTS} <= read
    assert not sorted(place for place, (_, of_a_swarm) in opened.items() if not of_a_swarm)


@pytest.mark.feature("hub-grant-names-every-reactor-store")
@pytest.mark.parametrize(
    ("source", "of_a_swarm"),
    [
        ("def f(self, s):\n    return self._bus.for_swarm(s).state('hive-presence')\n", True),
        ("def f(self, s):\n    bus = self._bus.for_swarm(s)\n    return bus.state('spoke-work')\n", True),
        (
            "class K:\n    def a(self, s):\n        bus = self._bus.for_swarm(s)\n        return self._b(bus, 1)\n\n"
            "    def _b(self, bus, n):\n        return bus.state('execution-starts')\n",
            True,
        ),
        (
            "def a(root, s):\n    return b(1, bus=root.for_swarm(s))\n\n\n"
            "def b(n, *, bus):\n    return bus.state('inbox')\n",
            True,
        ),
        (
            "def f(self, s):\n    bus = self._bus.for_swarm(s)\n\n"
            "    def read(key):\n        return bus.state('hive-presence').get(key)\n\n    return read\n",
            True,
        ),
        (
            "def a(root, s):\n    return b(root.for_swarm(s), 2)\n\n\n"
            "def b(bus, n):\n    return bus.state('hive-executions') if n else b(bus, n - 1)\n",
            True,
        ),
        ("def f(self):\n    return self._bus.state('hive-presence')\n", False),
        (
            "def a(root, s):\n    return b(root.for_swarm(s), s, 0)\n\n\n"
            "def b(bus, s, again):\n    if again:\n        bus = bus.for_swarm(s)\n"
            "    return bus.state('hive-presence')\n",
            False,
        ),
        (
            "def f(self, s):\n    bus = self._bus.for_swarm(s)\n    bus = self._bus\n"
            "    return bus.state('spoke-work')\n",
            False,
        ),
        (
            "def f(self, s):\n    bus = self._bus.for_swarm(s)\n    bus: object = self._bus\n"
            "    return bus.state('spoke-work')\n",
            False,
        ),
        ("def f(self):\n    for bus in (self._bus,):\n        return bus.state('spoke-work')\n", False),
        (
            "def a(root, s):\n    return b(root, s)\n\n\n"
            "def b(bus, s):\n    def inner():\n        bus = s.for_swarm(s)\n        return bus\n\n"
            "    return bus.state('hive-presence')\n",
            False,
        ),
        (
            "def f(self, s):\n    read = lambda bus: bus.state('hive-presence')\n"
            "    return read(self._bus.for_swarm(s))\n",
            False,
        ),
        (
            "class K:\n    def a(self, s):\n        return self._b(self._bus.for_swarm(s))\n\n"
            "    def c(self):\n        return self._b(self._bus)\n\n"
            "    def _b(self, bus):\n        return bus.state('execution-starts')\n",
            False,
        ),
        (
            "class K:\n    def c(self):\n        return self._b(bus=self._bus)\n\n"
            "    def _b(self, bus):\n        return bus.state('execution-starts')\n",
            False,
        ),
        (
            "class K:\n    def c(self):\n        return self.started(self._bus)\n\n"
            "    def started(self, bus):\n        return bus.state('execution-starts')\n\n\n"
            "def other(events, root, s):\n    return events.started(root.for_swarm(s))\n",
            False,
        ),
        (
            "import functools\n\n\nclass K:\n    def a(self, s):\n        return self._b(self._bus.for_swarm(s))\n\n"
            "    def c(self):\n        return functools.partial(self._b, self._bus)\n\n"
            "    def _b(self, bus):\n        return bus.state('execution-starts')\n",
            False,
        ),
        ("def a(root):\n    return b(*[root])\n\n\ndef b(bus):\n    return bus.state('inbox')\n", False),
    ],
)
def test_the_reader_of_the_hub_s_code_tells_a_swarm_s_own_bus_from_any_other(source: str, of_a_swarm: bool) -> None:
    opened = _scoped(ModuleType("probe"), ast.parse(source))
    assert [one for _, one in opened.values()] == [of_a_swarm]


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
