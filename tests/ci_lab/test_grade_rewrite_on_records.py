import time
import warnings
from functools import partial
from typing import Any

from scripts.ci_lab import scheduler
from scripts.ci_lab.grade_hash import closed_fields
from tests.ci_lab.test_grade_size_on_records import KEY, UNITS, _document, _slot
from tests.ci_lab.test_grade_size_on_records import client as client


def _rewrite(pipe: Any, fields: dict[str, str]) -> None:
    pipe.hget(scheduler.REVISIONS, "size")
    pipe.multi()
    pipe.delete(KEY)
    pipe.hset(KEY, mapping=fields)
    pipe.hdel(scheduler.REVISIONS, "size")
    pipe.hdel(scheduler.RECORDS, "size")
    pipe.expire(KEY, 3600)


def test_a_grade_written_anew_in_one_step_closes_at_production_size(client: Any) -> None:
    from scripts.inbox.record_store import sweep

    units = {f"u{number}": _slot(number) for number in range(UNITS)}
    client.transaction(partial(scheduler.stage_grade, document=_document(units)), KEY)
    fields = closed_fields(_document(units, "success"))
    began = time.monotonic()
    client.transaction(partial(_rewrite, fields=fields), KEY)
    closed_s = time.monotonic() - began
    held = client.hgetall(KEY)
    began = time.monotonic()
    swept = sweep(client.store.records)
    warnings.warn(
        f"GRADE REWRITE | close {closed_s:.2f} s | {len(held)} fields | ttl {client.ttl(KEY)} | swept {swept} in {time.monotonic() - began:.2f} s",
        stacklevel=1,
    )
    assert held == fields
    assert client.hgetall(KEY) == fields
    assert not client.hexists(scheduler.RECORDS, "size")
