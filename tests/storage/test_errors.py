import ast
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import fakeredis
import pytest
from redis import exceptions as client_errors

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.storage import errors
from tests.events.nats_server import running

pytestmark = pytest.mark.xdist_group("nats-inbox")
ROOT = Path(__file__).resolve().parents[2]
BACKEND = "scripts.storage.redis_backend"
MAKES_A_CLIENT = {"from_url", "ConnectionPool"}
Store = tuple[Any, Callable[[], None]]


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("errors") / "nats") as found:
        yield found


@pytest.fixture(params=["redis", "nats"])
def store(request: pytest.FixtureRequest) -> Iterator[Store]:
    """A client of either store, and what cuts it off from its server."""
    if request.param == "redis":
        server = fakeredis.FakeServer()
        yield fakeredis.FakeRedis(server=server, decode_responses=True), lambda: setattr(server, "connected", False)
        return
    bus = open_bus(BusConfig(backend="nats", url=request.getfixturevalue("url")))
    records = Answering(bus, f"swarm-{abs(hash(request.node.name))}")
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield StoreClient(None, lambda: records), bus.close
    bus.close()


def _refused(client: Any) -> None:
    client.set("text", "1")
    client.rpush("text", "x")


def _bad_value(client: Any) -> None:
    client.set("text", object())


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


@pytest.mark.parametrize(("fail", "ours", "theirs"), CASES)
@pytest.mark.feature("storage-own-errors")
def test_a_failed_call_raises_our_class_and_still_the_redis_one_on_either_store(
    store: Store, fail: Callable[[Any], None], ours: type[Exception], theirs: type[Exception]
) -> None:
    client, _ = store
    for caught in (ours, errors.StoreError, theirs, client_errors.RedisError):
        client.delete("text", "lock")
        with pytest.raises(caught):
            fail(client)


@pytest.mark.feature("storage-own-errors")
def test_a_store_that_is_gone_raises_our_class_and_still_the_redis_one_on_either_store(store: Store) -> None:
    client, cut = store
    client.set("text", "1")
    cut()
    for caught in (errors.StoreGone, client_errors.ConnectionError):
        with pytest.raises(caught):
            client.get("text")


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
def test_the_nats_records_raise_ours_in_a_process_that_made_no_redis_client() -> None:
    code = (
        "from scripts.inbox import record_layout\n"
        "from scripts.storage.errors import StoreError\n"
        "print(issubclass(record_layout.ResponseError, StoreError))"
    )
    assert _run(code).strip() == "True"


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
    for path in [*(ROOT / "scripts").rglob("*.py"), *(ROOT / "hooks").rglob("*.py")]:
        source = path.read_text(encoding="utf-8")
        if not any(name in source for name in MAKES_A_CLIENT):
            continue
        tree = ast.parse(source)
        named = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        named |= {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        if named & MAKES_A_CLIENT:
            makers[str(path.relative_to(ROOT))] = _loads_the_backend(tree)
    assert {"hooks/_redis.py", "scripts/swarm/store.py", "scripts/hive/daemon.py"} <= makers.keys()
    assert [name for name, loads in makers.items() if not loads] == []
