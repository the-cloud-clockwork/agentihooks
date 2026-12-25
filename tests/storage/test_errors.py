import ast
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from redis import exceptions as client_errors

from scripts.inbox.record_client import StoreClient
from scripts.storage import errors

pytestmark = pytest.mark.xdist_group("nats-inbox")
ROOT = Path(__file__).resolve().parents[2]
BACKEND = "scripts.storage.redis_backend"
MAKES_A_CLIENT = {"from_url", "ConnectionPool"}
Store = tuple[Any, Callable[[], None]]


def _refused(client: Any) -> None:
    client.set("text", "1")
    client.rpush("text", "x")


def _bad_value(client: Any) -> None:
    client.set("text", None)


def _changed(client: Any) -> None:
    with client.pipeline() as pipe:
        pipe.watch("text")
        client.set("text", "other")
        pipe.multi()
        pipe.set("text", "mine")
        pipe.execute()


def _lost_lock(client: Any) -> None:
    lock = client.lock("lock", timeout=30, blocking_timeout=1)
    assert lock.acquire()
    client.delete("lock")
    lock.release()


CASES = [
    (_refused, errors.StoreRefused, client_errors.ResponseError),
    (_bad_value, errors.BadValue, client_errors.DataError),
    (_changed, errors.Changed, client_errors.WatchError),
    (_lost_lock, errors.LockLost, client_errors.LockNotOwnedError),
]


def _raised_by(client: Any, error: BaseException, theirs: type[Exception]) -> bool:
    if isinstance(client, StoreClient):
        return not isinstance(error, client_errors.RedisError)
    return isinstance(error, theirs)


@pytest.mark.parametrize(("fail", "ours", "theirs"), CASES)
@pytest.mark.feature("storage-own-errors")
def test_a_failed_call_raises_our_class_on_either_store_and_a_redis_one_only_on_redis(
    store: Store, fail: Callable[[Any], None], ours: type[Exception], theirs: type[Exception]
) -> None:
    client, _ = store
    client.delete("text", "lock")
    with pytest.raises(ours) as raised:
        fail(client)
    assert _raised_by(client, raised.value, theirs)


@pytest.mark.feature("storage-own-errors")
def test_a_store_that_is_gone_raises_our_class_on_either_store_and_a_redis_one_only_on_redis(store: Store) -> None:
    client, cut = store
    client.set("text", "1")
    cut()
    with pytest.raises(errors.StoreGone) as raised:
        client.get("text")
    assert _raised_by(client, raised.value, client_errors.ConnectionError)


@pytest.mark.feature("storage-own-errors")
def test_a_refused_login_and_a_refused_command_stay_apart() -> None:
    assert issubclass(client_errors.AuthenticationError, errors.LoginRefused)
    assert issubclass(client_errors.NoPermissionError, errors.NotPermitted)
    assert issubclass(client_errors.TimeoutError, errors.StoreSilent)
    assert not issubclass(client_errors.ConnectionError, errors.LoginRefused)
    assert not issubclass(client_errors.ResponseError, errors.NotPermitted)
    assert not issubclass(client_errors.TimeoutError, errors.StoreGone)


def _under(base: type[Exception]) -> Iterator[type[Exception]]:
    for found in base.__subclasses__():
        yield found
        yield from _under(found)


@pytest.mark.feature("storage-own-errors")
def test_every_error_the_client_defines_is_one_of_ours_and_adopting_twice_changes_nothing() -> None:
    from scripts.storage import redis_backend

    orders = {found: found.__mro__ for found in _under(client_errors.RedisError)}
    assert [found for found in orders if not issubclass(found, errors.StoreError)] == []
    redis_backend.adopt()
    assert {found: found.__mro__ for found in _under(client_errors.RedisError)} == orders


def _run(code: str) -> str:
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=True).stdout


@pytest.mark.feature("storage-own-errors")
def test_our_classes_load_no_redis_client() -> None:
    assert _run("import sys, scripts.storage.errors; print('redis' in sys.modules)").strip() == "False"


@pytest.mark.feature("storage-own-errors")
def test_the_nats_records_raise_ours_in_a_process_that_loads_no_redis_client() -> None:
    code = (
        "import sys\n"
        "from scripts.inbox import record_client, record_commands\n"
        "from scripts.storage.errors import BadValue\n"
        "try:\n"
        "    record_commands.zadd(None, 'key', {})\n"
        "except BadValue:\n"
        "    print('redis' in sys.modules)"
    )
    assert _run(code).strip() == "False"


@pytest.mark.feature("storage-own-errors")
def test_no_module_outside_the_redis_backend_names_a_redis_error() -> None:
    names = "|".join(name for name, found in vars(client_errors).items() if isinstance(found, type))
    named = re.compile(
        rf"redis\.exceptions|\bredis\.(?:{names})\b"
        rf"|from redis[\w.]* import (?:\([^)]*|[^\n]*)\b(?:{names}|exceptions)\b"
    )
    assert named.search("from redis import (\n    Redis,\n    RedisError,\n)") and not named.search("import redis")
    backend = ROOT / f"{BACKEND.replace('.', '/')}.py"
    modules = [
        found for top in ("scripts", "hooks") for kind in ("py", "sh") for found in (ROOT / top).rglob(f"*.{kind}")
    ]
    assert backend in modules
    left = {
        str(path.relative_to(ROOT)): found.group()
        for path in modules
        if path != backend and (found := named.search(path.read_text(encoding="utf-8")))
    }
    assert left == {}


def _loads_the_backend(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and f"{node.module}.{node.names[0].name}".startswith(BACKEND):
            return True
        if isinstance(node, ast.Constant) and node.value == BACKEND:
            return True
    return False


@pytest.mark.feature("storage-own-errors")
def test_every_module_that_makes_a_redis_client_loads_the_backend() -> None:
    makers: dict[str, bool] = {}
    drill = ROOT / "tests" / "integration" / "workstation_failover"
    for path in [*(ROOT / "scripts").rglob("*.py"), *(ROOT / "hooks").rglob("*.py"), *drill.glob("*.py")]:
        source = path.read_text(encoding="utf-8")
        if not any(name in source for name in (*MAKES_A_CLIENT, "Redis(")):
            continue
        tree = ast.parse(source)
        named = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        named |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        called = {ast.unparse(node.func).rpartition(".")[2] for node in ast.walk(tree) if isinstance(node, ast.Call)}
        if named & MAKES_A_CLIENT or called & {"Redis", "StrictRedis"}:
            makers[str(path.relative_to(ROOT))] = _loads_the_backend(tree)
    host = str((drill / "host.py").relative_to(ROOT))
    assert {"hooks/_redis.py", "scripts/swarm/store.py", "scripts/hive/daemon.py", host} <= makers.keys()
    assert [name for name, loads in makers.items() if not loads] == []
