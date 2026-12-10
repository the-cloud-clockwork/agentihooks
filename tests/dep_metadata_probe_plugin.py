import faulthandler
import json
import os
import time

import pytest

from tests.dep_inputs import DepInputs

original_finish = DepInputs.pytest_sessionfinish


def sampled_finish(self: DepInputs, session: pytest.Session | None) -> None:
    self.folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    cpu = time.process_time()
    record = {"pid": os.getpid(), "started": started, "tests": len(self.tests)}
    destination = self.folder / f"finish-{os.getpid()}.json"
    destination.write_text(json.dumps(record))
    with (self.folder / f"finish-stacks-{os.getpid()}.txt").open("w") as stack:
        faulthandler.dump_traceback_later(2, repeat=True, file=stack)
        try:
            original_finish(self, session)
        finally:
            faulthandler.cancel_dump_traceback_later()
            record.update(seconds=time.monotonic() - started, cpu=time.process_time() - cpu)
            destination.write_text(json.dumps(record))


DepInputs.pytest_sessionfinish = sampled_finish
