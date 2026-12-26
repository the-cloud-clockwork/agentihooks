import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts.storage import errors

pytestmark = pytest.mark.xdist_group("nats-inbox")
ROOT = Path(__file__).resolve().parents[2]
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
    (_refused, errors.StoreRefused),
    (_bad_value, errors.BadValue),
    (_changed, errors.Changed),
    (_lost_lock, errors.LockLost),
]


@pytest.mark.parametrize(("fail", "ours"), CASES)
@pytest.mark.feature("storage-own-errors")
def test_a_failed_call_raises_our_class_in_memory_and_on_a_nats_server(
    store: Store, fail: Callable[[Any], None], ours: type[Exception]
) -> None:
    client, _ = store
    client.delete("text", "lock")
    with pytest.raises(ours) as raised:
        fail(client)
    assert type(raised.value) is ours


@pytest.mark.feature("storage-own-errors")
def test_a_store_that_is_gone_raises_our_class_in_memory_and_on_a_nats_server(store: Store) -> None:
    client, cut = store
    client.set("text", "1")
    cut()
    with pytest.raises(errors.StoreGone):
        client.get("text")


@pytest.mark.feature("storage-own-errors")
def test_a_refused_login_and_a_refused_command_stay_apart() -> None:
    assert issubclass(errors.LoginRefused, errors.StoreGone) and issubclass(errors.NotPermitted, errors.StoreRefused)
    assert not issubclass(errors.StoreGone, errors.LoginRefused)
    assert not issubclass(errors.StoreRefused, errors.NotPermitted)
    assert not issubclass(errors.StoreSilent, errors.StoreGone)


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
def test_no_module_names_an_error_of_the_redis_client_or_makes_one() -> None:
    named = re.compile(r"\bredis\.exceptions\b|\bredis\.\w+Error\b|\b(?:Strict)?Redis\.from_url\(|\bredis\.Redis\(")
    assert named.search("except redis.ConnectionError:") and not named.search("from scripts.events import redis_state")
    modules = [
        found for top in ("scripts", "hooks") for kind in ("py", "sh") for found in (ROOT / top).rglob(f"*.{kind}")
    ]
    assert ROOT / "scripts/swarm/store.py" in modules
    left = {
        str(path.relative_to(ROOT)): found.group()
        for path in modules
        if (found := named.search(path.read_text(encoding="utf-8")))
    }
    assert left == {}
