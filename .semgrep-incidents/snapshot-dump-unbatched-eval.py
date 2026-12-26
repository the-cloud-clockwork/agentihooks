from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any


def step(client: Any, body: Any, keys: tuple[str, ...]) -> Any:
    return client, body, keys


def _dump_batch(redis: Any, keys: list[str], sets: dict[str, list[str]]) -> Any:
    # ok: snapshot-dump-unbatched-eval
    return step(redis, None, (*keys, *sets))


def _dump(redis: Any, groups: list[tuple[list[str], dict[str, list[str]]]]) -> list[Any]:
    with ThreadPoolExecutor(16) as pool:
        # ok: snapshot-dump-unbatched-eval
        return list(pool.map(partial(_dump_batch, redis), *zip(*groups)))


def dump_in_a_loop(redis: Any, groups: list[tuple[list[str], dict[str, list[str]]]]) -> list[Any]:
    rows: list[Any] = []
    for keys, sets in groups:
        # ruleid: snapshot-dump-unbatched-eval
        rows.append(_dump_batch(redis, keys, sets))
    return rows


def one_batch(redis: Any, keys: list[str]) -> Any:
    # ruleid: snapshot-dump-unbatched-eval
    return _dump_batch(redis, keys, {})
