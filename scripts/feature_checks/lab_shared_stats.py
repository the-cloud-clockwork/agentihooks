"""Live check that a second CI lab worker takes the mutation statistics a first one made, played by the installed worker
and lease API with a made up runner and store, no port and no network."""

import importlib
import json
import subprocess
from collections.abc import Generator, Mapping
from contextlib import contextmanager, suppress
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch
from urllib.error import URLError

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.mutation_traces_reaching import TEST_ONLY

TEST = "tests/test_probe.py"
NODE = f"{TEST}::test_probe"
FUNCTION = "scripts.probe.x_probe"
RECORD: dict[str, Any] = {"status": 0, "tests": {FUNCTION: [NODE]}, "durations": {NODE: 0.1}, "cpu": 0.1}
CONTEXT: dict[str, Any] = {"schema": 1, "sources": {}, "options": [], "runtime": None, "inventory": [TEST]}
LENT = (*TEST_ONLY, "scripts.ci_lab.run_mutation")


def _unsigned(path: str, expires_s: int) -> str:
    """Return an object's path as its URL."""
    return path


class _Lab:
    """Workers over one object store and the installed lease API, each with a tree and a folder of its own."""

    def __init__(self, root: Path, executors: Any, shared_stats: Any, stored_stats: Any) -> None:
        self.root, self.executors, self.shared_stats, self.stored_stats = root, executors, shared_stats, stored_stats
        self.objects: dict[str, bytes] = {}
        self.silent = self.stopped = False
        self.traced: list[str] = []

    def send(self, path: str, body: Mapping[str, object]) -> dict[str, Any]:
        """Answer a worker's call from the lease API, which holds one stats unit."""
        from scripts.ci_lab import lease_api, objects

        leases: Any = Mock()
        leases.queue.job.return_value.unit.kind = "stats"
        store: Any = Mock(download_url=_unsigned, upload_url=_unsigned)
        return lease_api.respond(leases, objects.Uploads(store), "POST", path, json.dumps(body).encode())[1]

    def call(self, url: str, data: bytes | None = None) -> bytes:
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
        stored: Any = self.stored_stats(tree, cache, CONTEXT, {})
        inputs = {TEST: stored.current_digest(TEST, {})}
        key = stored.identity(TEST, inputs, {}, False)

        def run(*request: Any) -> tuple[dict[str, Any] | None, Path]:
            """Play the runner: name the record it lacks when asked to share, else trace and keep it."""
            found = stored.load(TEST)
            if found is None and request[-1].get("share"):
                return {"wanted": [{"key": key, "pointer": stored.pointer(TEST).stem, "name": key}]}, tree
            if found is None:
                self.traced.append(worker)
                stored.save(TEST, RECORD, inputs, False)
                found = RECORD
                if self.stopped:
                    return None, tree
            return {"stats": [found]}, tree

        pod = SimpleNamespace(records=self.shared_stats.Shared(Client("https://lab", 1.0), 30.0))
        settings, lease = SimpleNamespace(cache=cache), SimpleNamespace(job="job", token="token")
        with (
            patch.object(self.executors, "_run", run),
            patch.object(Client, "_send", self.send),
            patch.object(self.shared_stats.Shared, "_send", self.call),
            patch("builtins.print"),
        ):
            result, _ = self.executors._recorded(pod, settings, lease, tree, tree, tree, {})
        return result is not None and [record["tests"] for record in result["stats"]] == [RECORD["tests"]]


@contextmanager
def _opened() -> Generator[_Lab]:
    """Open the played lab on the installed worker, with stand ins for what only a test environment holds."""
    held = find_spec("pytest") and find_spec("mutmut")
    missing: dict[str, Any] = {} if held else {name: Mock() for name in LENT}
    with TemporaryDirectory() as folder, loaded_modules.lent(missing):
        executors = importlib.import_module("scripts.ci_lab.executors")
        shared_stats = importlib.import_module("scripts.ci_lab.shared_stats")
        stored = importlib.import_module("scripts.ci_mutation.stats_dependencies").StoredStats
        yield _Lab(Path(folder), executors, shared_stats, stored)


def taken() -> bool:
    """Whether a second worker traces nothing a first one recorded, while other content, a broken object and a silent
    store each cost one trace and leave the answer as it is."""
    with _opened() as lab:
        answers = [lab.grade("first"), lab.grade("second"), lab.grade("other", "changed")]
        lab.objects = dict.fromkeys(lab.objects, b"broken")
        answers.append(lab.grade("broken"))
        lab.silent = True
        answers.append(lab.grade("silent"))
    return all(answers) and lab.traced == ["first", "other", "broken", "silent"]


def _resumed() -> bool:
    """Whether a trace that ends in its second batch keeps the first, so the next one traces only the second."""
    stats_cache: Any = importlib.import_module("scripts.ci_mutation.stats_cache")
    files = ["tests/test_one.py", "tests/test_two.py"]
    batches = stats_cache.Batches(1)
    traced: list[list[str]] = []

    def trace(chosen: list[str]) -> list[dict[str, Any]]:
        """Play one trace, whose second call ends red."""
        traced.append(chosen)
        tests = [f"{path}::test_probe" for path in chosen]
        seconds = dict.fromkeys(tests, 0.1)
        return [{"status": int(len(traced) == 2), "tests": {FUNCTION: tests}, "durations": seconds, "cpu": 0.1}]

    with TemporaryDirectory() as folder, patch.object(stats_cache, "report"):
        root = Path(folder) / "tree"
        (root / "tests").mkdir(parents=True)
        for path in files:
            (root / path).write_text("def test_probe():\n    pass\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        for _ in range(2):
            with suppress(SystemExit):
                stats_cache.collect_cached_stats(root, Path(folder) / "cache", {}, files, [], trace, batches)
    return traced == [files[:1], files[1:], files[1:]]


def kept_when_stopped() -> bool:
    """Whether a trace that ends half way keeps the batches it finished, and a second worker takes the records of a
    worker whose run was stopped."""
    with _opened() as lab:
        lab.stopped = True
        first = lab.grade("first")
        lab.stopped = False
        second = lab.grade("second")
    return not first and second and lab.traced == ["first"] and _resumed()
