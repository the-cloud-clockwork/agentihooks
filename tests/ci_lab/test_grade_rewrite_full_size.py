import threading
import time
import warnings
from typing import Any

from scripts.ci_lab.grade_hash import closed_fields, grade_fields
from tests.ci_lab.test_grade_rewrite import KEY, _save
from tests.ci_lab.test_grade_rewrite import records as records
from tests.ci_lab.test_grade_size_on_records import _slot


def test_readers_at_production_size(records: list[Any]) -> None:
    writer, reader = records
    said: list[str] = []
    for units in (3_811, 18_070):
        writer.delete(KEY)
        slots = {f"u{number}": {**_slot(number), "held": True} for number in range(units)}
        held = {"run": "large", "tier": 3, "conclusion": "", "units": slots}
        admitted = {**held, "units": {name: {**slot, "held": False} for name, slot in slots.items()}}
        closed = {**admitted, "conclusion": "success"}
        states = [grade_fields(held), grade_fields(admitted), closed_fields(closed)]
        _save(writer, held)
        seen: list[int] = []
        wrong: list[str] = []
        done = threading.Event()

        def read(states: Any = states, seen: Any = seen, wrong: Any = wrong, done: Any = done) -> None:
            while not done.is_set():
                try:
                    found = reader.hgetall(KEY)
                except Exception as error:
                    wrong.append(f"{type(error).__name__}: {error}"[:120])
                    continue
                if found in states:
                    seen.append(states.index(found))
                else:
                    wrong.append(str(len(found)))

        watching = threading.Thread(target=read)
        watching.start()
        times: list[float] = []
        try:
            for document in (admitted, closed, closed):
                began = time.monotonic()
                _save(writer, document)
                times.append(time.monotonic() - began)
                time.sleep(2)
        finally:
            done.set()
            watching.join(60)
        counts = [seen.count(state) for state in range(3)]
        said.append(
            f"{units} units: admit {times[0]:.2f} s, close {times[1]:.2f} s, close again {times[2]:.2f} s,"
            f" whole reads per state {counts}, wrong {len(wrong)} {wrong[:3]}, in order {seen == sorted(seen)}"
        )
        assert writer.hgetall(KEY) == states[2]
    warnings.warn("GRADE FULL | " + " | ".join(said), stacklevel=1)
