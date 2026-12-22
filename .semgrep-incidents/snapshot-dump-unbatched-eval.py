from collections.abc import Iterator
from typing import Any

DUMP_KEYS = "return {}"


def _batches(
    groups: list[tuple[list[str], dict[str, list[str]]]],
) -> Iterator[tuple[list[str], dict[str, list[str]]]]:
    yield from groups


def Script(text: str, keys: tuple[str, ...], args: tuple[Any, ...]) -> Any:
    return text, keys, args


def step(client: Any, body: Any, script: Any) -> Any:
    return client, body, script


def _dump_batch(redis: Any, keys: list[str], sets: dict[str, list[str]]) -> Any:
    # ok: snapshot-dump-unbatched-eval
    return step(redis, None, Script(DUMP_KEYS, (*keys, *sets), (len(keys),)))


def _dump(redis: Any, groups: list[tuple[list[str], dict[str, list[str]]]]) -> list[Any]:
    rows: list[Any] = []
    for keys, sets in _batches(groups):
        # ok: snapshot-dump-unbatched-eval
        rows.append(_dump_batch(redis, keys, sets))
    return rows


def _dump_each(redis: Any, groups: list[tuple[list[str], dict[str, list[str]]]]) -> list[Any]:
    rows: list[Any] = []
    for batch in _batches(groups):
        # ok: snapshot-dump-unbatched-eval
        rows.append(_dump_batch(redis, *batch))
    return rows


def whole_dump(redis: Any, keys: list[str]) -> Any:
    # ruleid: snapshot-dump-unbatched-eval
    return redis.eval(DUMP_KEYS, len(keys), *keys, len(keys))


def whole_step(redis: Any, keys: list[str]) -> Any:
    # ruleid: snapshot-dump-unbatched-eval
    return step(redis, None, Script(DUMP_KEYS, tuple(keys), (len(keys),)))


def registered_dump(redis: Any, keys: list[str]) -> Any:
    # ruleid: snapshot-dump-unbatched-eval
    script = redis.register_script(DUMP_KEYS)
    return script(keys=keys, args=[len(keys)])


def one_batch(redis: Any, keys: list[str]) -> Any:
    # ruleid: snapshot-dump-unbatched-eval
    return _dump_batch(redis, keys, {})


def unrelated(redis: Any, keys: list[str]) -> Any:
    # ok: snapshot-dump-unbatched-eval
    return redis.eval("return 1", len(keys), *keys)
