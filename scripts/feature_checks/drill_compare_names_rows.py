import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts.drills import work_ledger
from scripts.events.config import SCOPED_STATE_BUCKETS
from scripts.events.subjects import stream_name


def told() -> bool:
    swarm = "drill"
    lost = {"id": "lost", "kind": "inbox", "swarm": swarm, "source": "redis", "changed_ms": 7}
    resources = ("EVENTS", "DEAD", *(f"STATE_{name}" for name in SCOPED_STATE_BUCKETS))
    before: dict[str, Any] = {
        "version": 1,
        "captured_ms": 1000,
        "swarms": [swarm],
        "work": [
            {**lost, "payload": "private payload", "input_prompt": "private payload"},
            {"id": "untimed-one", "kind": "inbox", "swarm": swarm},
            {"id": "untimed-two", "kind": "inbox", "swarm": swarm},
            {"id": "between", "kind": "spoke-work", "swarm": swarm, "changed_ms": 100},
        ],
        "starts": [],
        "events": [],
        "streams": {stream_name(swarm, name): {"messages": 0, "first_seq": 0, "last_seq": 0} for name in resources},
        "buckets": {swarm: {name: {} for name in SCOPED_STATE_BUCKETS}},
        "reclaims": {swarm: {}},
        "registry": {swarm: []},
        "dead": {stream_name(swarm, "DEAD"): {"count": 0, "ids": []}},
        "observations": {
            source: {"started_ms": 100, "ended_ms": 100} for source in ("records", "bus", f"ledger:{swarm}")
        },
    }
    with TemporaryDirectory(prefix="agentihooks-drill-compare-") as folder:
        previous, current = Path(folder) / "before.json", Path(folder) / "after.json"
        previous.write_text(json.dumps(before))
        current.write_text(json.dumps({**before, "work": []}))
        output = StringIO()
        with redirect_stdout(output):
            status = work_ledger.main(["compare", str(previous), str(current), "--summary"])
    return status == 2 and json.loads(output.getvalue()) == {
        "present": 0,
        "settled": 0,
        "reclaimed": 0,
        "lost": 1,
        "duplicates": 0,
        "dead_grew": 0,
        "unproven": 3,
        "unproven_reasons": {
            "inbox: source keeps no valid last change time": 2,
            "spoke-work: last change is between source readings": 1,
        },
        "lost_rows": [lost],
        "untimed_rows": [
            {"id": "untimed-one", "kind": "inbox", "swarm": swarm},
            {"id": "untimed-two", "kind": "inbox", "swarm": swarm},
        ],
    }
