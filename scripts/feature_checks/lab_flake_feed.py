"""Live check that the installed flake budget of a swarm tick counts the flakes its CI lab stored, played against a made
up lab folder with no port and no network."""

import io
import json
import os
import time
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request

TEST, RUN, UNIT = "tests/test_probe.py::test_probe", "1", "unit"
TOKEN = "probe"


def _budget(held: str) -> dict[str, Any]:
    """The dev flake budget a tick that holds a control token reads beside a lab that stored one flake this week."""
    from scripts.ci_budget import flakes as budget
    from scripts.ci_lab import flakes, lease_api, objects
    from scripts.swarm import lab_control
    from scripts.swarm.store import SwarmConfig

    def clock() -> int:
        return int(time.time() * 1000)

    with TemporaryDirectory() as folder:
        lab = objects.LocalObjects(Path(folder))
        row = {"test": f"{TEST}[case]", "run": UNIT, "outcome": "flaky"}
        lab.write_once(f"{flakes.PREFIX}probe.jsonl", json.dumps(row).encode())
        routes = lease_api.ControlRoutes(None, TOKEN, clock, lambda: flakes.week(lab, clock))

        def ask(request: Request, timeout: float) -> io.BytesIO:
            raw, sent = request.data, request.get_header(lab_control.AUTHORIZATION)
            assert isinstance(raw, bytes)
            status, reply = lease_api.answer_control(routes, request.get_method(), request.selector, raw, sent)
            if status != 200:
                raise HTTPError(request.full_url, status, "refused", Message(), None)
            return io.BytesIO(json.dumps(reply).encode())

        artifact = {"flaky_tests": 1, "over_budget": [], "retried": [{"test": TEST, "count": 1, "runs": [RUN]}]}
        with (
            patch.object(budget, "read_budget", Mock(return_value=artifact)),
            patch.object(lab_control, "urlopen", ask),
            patch.dict(os.environ, {lab_control.TOKEN: held}),
        ):
            config = SwarmConfig("probe", "/gone", 1, 0, lab_url="https://lab")
            return cast(Any, budget).dev_budget(config, "dev", Mock())


def counted() -> bool:
    """Whether a flake the lab stored this week is counted with source lab beside the Actions run of its test, and a lab
    that refuses the token leaves the Actions budget as it is."""
    sources = [test.get("sources") for test in _budget(TOKEN)["over_budget"]]
    return sources == [{RUN: "actions", UNIT: "lab"}] and _budget("other")["over_budget"] == []


def dated() -> bool:
    """Whether a lab retry stored before the landed repair of its test is dropped, and one stored after it and one with
    no known time still count."""
    from scripts.ci_budget import flakes as budget
    from scripts.ci_lab import flakes, objects

    now_s = int(time.time())
    repaired = datetime.fromtimestamp(now_s - 60, UTC).isoformat()

    def github(command: list[str], **_: Any) -> Mock:
        return Mock(stdout=repaired if command[2].endswith("/pulls") else "sha")

    with TemporaryDirectory() as folder:
        lab = objects.LocalObjects(Path(folder))
        for unit, at in (("after", now_s), ("before", now_s - 120)):
            path = f"{flakes.PREFIX}{unit}.jsonl"
            lab.write_once(path, json.dumps({"test": TEST, "run": unit, "outcome": "flaky"}).encode())
            os.utime(lab.root / path, (at, at))
        rows = [*flakes.week(lab, lambda: now_s * 1000), {"test": TEST, "run": "undated"}]
    over = budget.with_lab({}, rows)["over_budget"]
    return [cast(Any, budget)._since_fix("/gone", "dev", test, github) for test in over] == [
        (["after", "undated"], ["before"])
    ]
