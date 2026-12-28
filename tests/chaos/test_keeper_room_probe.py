import json
import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

from tests.chaos.test_keeper_room import KEPT, measured


@pytest.mark.timeout(240)
@pytest.mark.parametrize("repeat", range(3))
@pytest.mark.parametrize("keys", (5_000, 40_000, 80_000))
@pytest.mark.parametrize("history", (True, False))
def test_probe(tmp_path: Path, history: bool, keys: int, repeat: int) -> None:
    start = time.monotonic()
    found = measured(tmp_path, keys, replace(KEPT, history=history))
    line = found | {"history": history, "repeat": repeat, "seconds": round(time.monotonic() - start, 1)}
    out = Path(os.environ["PROOF_REPORT_DIR"])
    out.mkdir(parents=True, exist_ok=True)
    (out / f"probe-{history}-{keys}-{repeat}.json").write_text(json.dumps(line))
