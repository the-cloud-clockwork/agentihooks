import ast
import json
import resource
import time
import warnings
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts import size_limits

pytestmark = pytest.mark.unit
_POOL = size_limits.ProcessPoolExecutor


def _clock() -> tuple[float, float]:
    own = resource.getrusage(resource.RUSAGE_SELF)
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.perf_counter(), own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime


def _parsed(source: str) -> tuple[dict, float, float, int]:
    parse = ast.parse
    count = 0

    def counted(*args: Any, **kwargs: Any) -> ast.AST:
        nonlocal count
        count += 1
        return parse(*args, **kwargs)

    start = _clock()
    with patch.object(ast, "parse", counted):
        found = size_limits.functions(source)
    end = _clock()
    return found, end[0] - start[0], end[1] - start[1], count


@pytest.mark.parametrize("round_number", range(3))
def test_profile_whole_tree_scan(round_number: int, monkeypatch: pytest.MonkeyPatch) -> None:
    report: dict[str, Any] = {"round": round_number}
    reads: Counter[str] = Counter()
    sources: dict[Path, str] = {}
    phases: dict[str, list[float]] = {}
    workers: list[tuple[float, float, int]] = []
    read_text = Path.read_text

    def read(path: Path, *args: Any, **kwargs: Any) -> str:
        start = _clock()
        source = read_text(path, *args, **kwargs)
        end = _clock()
        reads[str(path)] += 1
        sources[path] = source
        elapsed = phases.setdefault("read", [0.0, 0.0])
        elapsed[0] += end[0] - start[0]
        elapsed[1] += end[1] - start[1]
        return source

    def timed(name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            start = _clock()
            result = fn(*args, **kwargs)
            end = _clock()
            phases[name] = [end[0] - start[0], end[1] - start[1]]
            return result

        return call

    class Pool:
        def __init__(self, **kwargs: Any) -> None:
            self.pool = _POOL(**kwargs)

        def __enter__(self) -> "Pool":
            self.pool.__enter__()
            return self

        def __exit__(self, *exc: Any) -> None:
            self.pool.__exit__(*exc)

        def map(self, fn: Callable[..., Any], items: list[str]) -> Iterator[dict]:
            start = _clock()
            results = list(self.pool.map(_parsed, items))
            end = _clock()
            phases["parse_pool"] = [end[0] - start[0], sum(result[2] for result in results)]
            workers.extend((wall, cpu, count) for _, wall, cpu, count in results)
            return iter(result[0] for result in results)

    tree = Path(__file__).resolve().parents[1]
    recorded = size_limits.load(tree)
    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(size_limits, "ProcessPoolExecutor", Pool)
    for name in ("files", "_ruff", "_lengths", "_ruff_hits", "grade"):
        monkeypatch.setattr(size_limits, name, timed(name, getattr(size_limits, name)))
    start = _clock()
    measured = size_limits.measure(tree)
    errors = size_limits.grade(recorded or {}, measured, recorded)
    end = _clock()
    report.update(
        wall=end[0] - start[0],
        cpu=end[1] - start[1],
        phases=phases,
        files=len(sources),
        reads=dict(reads),
        parses=[count for _, _, count in workers],
        worker_wall=sum(wall for wall, _, _ in workers),
        worker_cpu=sum(cpu for _, cpu, _ in workers),
        errors=errors,
    )
    report["read_counts"] = dict(Counter(reads.values()))
    report["parse_counts"] = dict(Counter(report.pop("parses")))
    report.pop("reads")
    warnings.warn("SIZE_SCAN_PROFILE " + json.dumps(report), stacklevel=1)
    assert max(reads.values()) == 1
