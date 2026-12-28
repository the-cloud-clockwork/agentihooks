import ast
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from scripts.events import nats_names, nkey
from scripts.hive import nats_grant
from scripts.hub import outages, reconciler, slots

pytestmark = pytest.mark.unit

ROOT = Path(outages.__file__).resolve().parents[2]
HUB = Path(outages.__file__).resolve().parent
NOT_A_BUS = frozenset({("preemption.py", "self._source")})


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


def _hub_opens() -> dict[str, tuple[str, ...]]:
    found: dict[str, tuple[str, ...]] = {}
    for path in sorted(HUB.rglob("*.py")):
        file = path.relative_to(HUB).as_posix()
        dotted = ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        for place, receiver, names in _opens(import_module(dotted), ast.parse(path.read_text()), {}):
            if (file, receiver) not in NOT_A_BUS:
                found[f"{file}:{place}"] = names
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
