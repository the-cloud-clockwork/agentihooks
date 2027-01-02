"""Throwaway: where the seconds of the slow test files and of the shared fixtures go."""

import collections
import cProfile
import json
import os
import pstats
import time
from pathlib import Path

import pytest

if "PROBE_DIR" not in os.environ:
    os.environ["PROBE_DIR"] = f"/tmp/probe-{os.getpid()}"
OUT = Path(os.environ["PROBE_DIR"])
FIX: collections.Counter = collections.Counter()
NFIX: collections.Counter = collections.Counter()
PHASE: collections.Counter = collections.Counter()
PROFS: dict[str, cProfile.Profile] = {}
STATE = {"n": 0, "on": False}


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(item, nextitem):
    STATE["n"] += 1
    STATE["on"] = STATE["n"] % 2 == 0
    path = item.nodeid.split("::")[0]
    prof = PROFS.setdefault(path, cProfile.Profile())
    if STATE["on"]:
        try:
            prof.enable()
        except ValueError:
            STATE["on"] = False
    try:
        return (yield)
    finally:
        if STATE["on"]:
            prof.disable()


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_fixture_setup(fixturedef, request):
    start = time.perf_counter()
    try:
        return (yield)
    finally:
        if not STATE["on"]:
            FIX[fixturedef.argname] += time.perf_counter() - start
            NFIX[fixturedef.argname] += 1


def pytest_runtest_logreport(report):
    PHASE[report.nodeid.split("::")[0] + " " + report.when] += report.duration


def pytest_sessionfinish(session):
    OUT.mkdir(exist_ok=True)
    name = f"{os.getpid()}"
    for index, (path, prof) in enumerate(PROFS.items()):
        try:
            prof.dump_stats(OUT / f"{name}-{index}.prof")
        except TypeError:
            continue
        (OUT / f"{name}-{index}.path").write_text(path)
    (OUT / f"{name}.fix").write_text(json.dumps([FIX, NFIX]))


@pytest.hookimpl(trylast=True)
def pytest_terminal_summary(terminalreporter):
    if hasattr(terminalreporter.config, "workerinput") or not os.environ.get("GITHUB_ACTIONS"):
        return
    w = terminalreporter.write_line
    fix: collections.Counter = collections.Counter()
    count: collections.Counter = collections.Counter()
    for part in OUT.glob("*.fix"):
        a, b = json.loads(part.read_text())
        fix.update(a)
        count.update(b)
    w("PROBE fixtures: total s, count, ms each")
    for name, secs in fix.most_common(25):
        w(f"PROBE F {secs:8.2f} {count[name]:6d} {1000 * secs / count[name]:8.2f} {name}")
    w(f"PROBE F all {sum(fix.values()):.2f}")
    for name, secs in sorted(PHASE.items()):
        w(f"PROBE P {secs:8.1f} {name}")
    functions(w)


def functions(w):
    merged: dict[str, pstats.Stats] = {}
    for part in OUT.glob("*.path"):
        prof = str(part.with_suffix(".prof"))
        path = part.read_text()
        try:
            if path in merged:
                merged[path].add(prof)
            else:
                merged[path] = pstats.Stats(prof)
        except Exception as error:
            w(f"PROBE bad {error}")
    for path, stats in sorted(merged.items()):
        w(f"PROBE == {path} profiled {stats.total_tt:.1f} s")
        for label, key in (("cum", 3), ("self", 2)):
            rows = sorted(stats.stats.items(), key=lambda kv: -kv[1][key])
            shown = 0
            for (file, line, func), row in rows:
                if label == "cum" and any(x in file for x in ("pluggy", "_pytest", "probe_prof", "pytest_timeout")):
                    continue
                w(f"PROBE {label} {row[key]:8.2f} n {row[0]:8d} {file.split('site-packages/')[-1][-70:]}:{line} {func}")
                shown += 1
                if shown >= (32 if label == "cum" else 14):
                    break
