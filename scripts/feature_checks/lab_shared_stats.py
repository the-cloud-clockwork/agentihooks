"""Live check that a second CI lab worker takes the mutation statistics a first one made, played by the installed worker
and lease API with a made up runner and store, no port and no network."""

import importlib
import json
import sys
from collections.abc import Mapping
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from urllib.error import URLError

TEST = "tests/test_probe.py"
NODE = f"{TEST}::test_probe"
FUNCTION = "scripts.probe.x_probe"
RECORD: dict[str, Any] = {"status": 0, "tests": {FUNCTION: [NODE]}, "durations": {NODE: 0.1}, "cpu": 0.1}
CONTEXT = {"schema": 1, "sources": {}, "options": [], "runtime": None, "inventory": [TEST]}
TEST_ONLY = ("pytest", "scripts.ci_lab.run_mutation")


class _Lab:
    """Workers over one object store and the installed lease API, each with a tree and a folder of its own."""

    def __init__(self, root: Path, executors: Any, shared_stats: Any, stored_stats: Any) -> None:
        self.root, self.executors, self.shared_stats, self.stored_stats = root, executors, shared_stats, stored_stats
        self.objects: dict[str, bytes] = {}
        self.silent = False
        self.traced: list[str] = []

    def send(self, client: Any, path: str, body: Mapping[str, object] | None) -> dict[str, Any]:
        """Answer a worker's call from the lease API, which holds one stats unit."""
        from scripts.ci_lab import lease_api, objects

        leases: Any = SimpleNamespace(
            owns=lambda job, token: token == "token",
            queue=SimpleNamespace(job=lambda job: SimpleNamespace(unit=SimpleNamespace(kind="stats"))),
        )
        store: Any = SimpleNamespace(download_url=lambda path, _: path, upload_url=lambda path, _: path)
        return lease_api.respond(leases, objects.Uploads(store), "POST", path, json.dumps(body).encode())[1]

    def call(self, shared: Any, url: str, data: bytes | None = None) -> bytes:
        """Get or put one object of the store, which answers nothing while it is silent."""
        if self.silent:
            raise URLError("silent")
        if data is not None:
            self.objects[url] = data
        if url not in self.objects:
            raise URLError("no object")
        return self.objects[url]

    def grade(self, worker: str, text: str = "content") -> bool:
        """Run one stats request on a worker whose test file holds text; whether it answers the test's coverage."""
        from scripts.ci_lab.worker import Client

        tree, cache = self.root / worker, self.root / worker / "cache"
        (tree / TEST).parent.mkdir(parents=True, exist_ok=True)
        cache.mkdir(exist_ok=True)
        (tree / TEST).write_text(text)
        stored = self.stored_stats(tree, cache, CONTEXT, {})
        inputs = {TEST: stored.current_digest(TEST, {})}
        key = stored.identity(TEST, inputs, {}, False)

        def run(*request: Any) -> tuple[dict[str, Any], Path]:
            """Play the runner: name the record it lacks when asked to share, else trace and keep it."""
            found = stored.load(TEST)
            if found is None and request[-1].get("share"):
                return {"wanted": [{"key": key, "pointer": stored.pointer(TEST).stem, "name": key}]}, tree
            if found is None:
                self.traced.append(worker)
                stored.save(TEST, RECORD, inputs, False)
                found = RECORD
            return {"stats": [found]}, tree

        pod = SimpleNamespace(records=self.shared_stats.Shared(Client("http://lab", 1.0), 30.0))
        settings, lease = SimpleNamespace(cache=cache), SimpleNamespace(job="job", token="token")
        with (
            patch.object(self.executors, "_run", run),
            patch.object(Client, "_send", lambda client, path, body: self.send(client, path, body)),
            patch.object(
                self.shared_stats.Shared, "_send", lambda shared, url, data=None: self.call(shared, url, data)
            ),
            patch("builtins.print"),
        ):
            result, _ = self.executors._recorded(pod, settings, lease, tree, tree, tree, {})
        return [record["tests"] for record in result["stats"]] == [RECORD["tests"]]


def taken() -> bool:
    """Whether a second worker traces nothing a first one recorded, while other content, a broken object and a silent
    store each cost one trace and leave the answer as it is."""
    missing = {} if find_spec("pytest") else {name: Mock() for name in TEST_ONLY}
    with TemporaryDirectory() as folder, patch.dict(sys.modules, missing):
        executors = importlib.import_module("scripts.ci_lab.executors")
        shared_stats = importlib.import_module("scripts.ci_lab.shared_stats")
        stored = importlib.import_module("scripts.ci_mutation.stats_dependencies").StoredStats
        lab = _Lab(Path(folder), executors, shared_stats, stored)
        answers = [lab.grade("first"), lab.grade("second"), lab.grade("other", "changed")]
        lab.objects = dict.fromkeys(lab.objects, b"broken")
        answers.append(lab.grade("broken"))
        lab.silent = True
        answers.append(lab.grade("silent"))
    return all(answers) and lab.traced == ["first", "other", "broken", "silent"]
