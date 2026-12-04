import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

CGROUP = Path("/sys/fs/cgroup/mutation-shard")
STAT_KEYS = ("anon", "file", "file_dirty", "file_writeback", "shmem", "kernel", "sock", "slab")
COMMAND = [
    "-m",
    "scripts.ci_mutation",
    "--bases",
    "49d556f9d99ec94afffac9e06eab467b206ab977",
    "--head",
    "f214d319342380121929d48ffbd458e20ab32d93",
    "--budget",
    "1080",
    "--shard",
    "0",
    "--shards",
    "2",
    "--stats",
    ".mutation-stats",
]
SITE = """import importlib.util
spec = importlib.util.spec_from_file_location("probe_heap_child", {path!r})
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.child_hook()
"""
GIB = 2**30
MIB = 2**20


def cgroup() -> dict[str, Any]:
    values: dict[str, Any] = {
        name: int((CGROUP / name).read_text())
        for name in ("memory.current", "memory.peak", "memory.swap.current")
        if (CGROUP / name).is_file()
    }
    stat = dict(line.split() for line in (CGROUP / "memory.stat").read_text().splitlines())
    values.update({key: int(stat[key]) for key in STAT_KEYS if key in stat})
    events = dict(line.split() for line in (CGROUP / "memory.events").read_text().splitlines())
    values["oom_kill"] = int(events.get("oom_kill", 0))
    return values


def tree(parent: int) -> list[dict[str, Any]]:
    listing = subprocess.check_output(["ps", "-eo", "pid=,ppid=,rss=,args="], text=True)
    rows = [line.split(maxsplit=3) for line in listing.splitlines()]
    reached = {parent}
    while True:
        more = {int(row[0]) for row in rows if int(row[1]) in reached} - reached
        if not more:
            break
        reached |= more
    found = [
        {"pid": int(row[0]), "rss_kib": int(row[2]), "args": row[3][:120] if len(row) > 3 else ""}
        for row in rows
        if int(row[0]) in reached
    ]
    return sorted(found, key=lambda row: row["rss_kib"], reverse=True)


def digest(path: Path) -> dict[str, Any]:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1 << 24):
            hasher.update(block)
    return {"path": path.name, "bytes": path.stat().st_size, "sha256": hasher.hexdigest()}


def outputs(workload: Path) -> dict[str, Any]:
    gate = workload / ".mutation-gate"
    report_path = gate / "report.json"
    report = json.loads(report_path.read_text()) if report_path.is_file() else None
    normal = json.loads(json.dumps(report)) if report else None
    if normal and isinstance(normal.get("shard"), dict):
        normal["shard"].pop("wall_seconds", None)
    return {
        "shared_stats": [digest(path) for path in sorted(gate.glob("*/shared-stats.json"))],
        "mutmut_stats": [digest(path) for path in sorted(gate.glob("*/mutants/mutmut-stats.json"))],
        "results": [digest(path) for path in sorted(gate.glob("*/results.json"))],
        "report_sha256_without_wall_seconds": hashlib.sha256(json.dumps(normal, sort_keys=True).encode()).hexdigest()
        if normal
        else None,
        "report": report,
    }


def inputs(workload: Path) -> dict[str, Any]:
    paths = [
        workload / ".mutation-selection.json",
        workload / ".mutation-direct.json",
        *sorted((workload / ".mutation-stats").rglob("*.json")),
    ]
    return {
        "source": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=workload, text=True).strip(),
        "staged": subprocess.check_output(["git", "diff", "--cached", "--stat"], cwd=workload, text=True),
        "hashes": {str(path.relative_to(workload)): digest(path)["sha256"] for path in paths},
    }


def monitor(mode: str, workload: Path, output: Path) -> int:
    output.mkdir(parents=True, exist_ok=True)
    frozen = inputs(workload)
    (output / "inputs.json").write_text(json.dumps(frozen, sort_keys=True, indent=1) + "\n")
    print("PROBE_INPUTS " + json.dumps(frozen, sort_keys=True), flush=True)
    probe = Path(__file__).resolve()
    env = {**os.environ, "PYTHONHASHSEED": "0", "PYTHONUNBUFFERED": "1"}
    launch = [sys.executable, *COMMAND]
    if mode == "heap":
        site = output / "site"
        site.mkdir(exist_ok=True)
        (site / "sitecustomize.py").write_text(SITE.format(path=str(probe)))
        env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(site), env.get("PYTHONPATH", "")]))
        env["PROBE_HEAP_OUT"] = str(output)
        launch = [sys.executable, str(probe), "execute", str(output)]
    enter = f'echo $$ | sudo tee {CGROUP}/cgroup.procs >/dev/null && exec "$@"'
    started = time.monotonic()
    peak_anon = peak_tree = 0
    log = output / "command.log"
    with log.open("w") as stream, log.open() as reader, (output / "samples.jsonl").open("w") as samples:
        child = subprocess.Popen(
            ["bash", "-c", enter, "probe", *launch], cwd=workload, stdout=stream, stderr=subprocess.STDOUT, env=env
        )
        while True:
            rows = tree(child.pid)
            values = cgroup()
            peak_anon = max(peak_anon, values.get("anon", 0))
            peak_tree = max(peak_tree, sum(row["rss_kib"] for row in rows))
            sample = {"seconds": round(time.monotonic() - started, 2), **values, "processes": rows[:6]}
            samples.write(json.dumps(sample) + "\n")
            samples.flush()
            brief = {key: sample.get(key) for key in ("seconds", "memory.current", "memory.peak", "anon", "file")}
            brief["top"] = [(row["pid"], row["rss_kib"]) for row in rows[:3]]
            print("PROBE_SAMPLE " + json.dumps(brief), flush=True)
            print(reader.read(), end="", flush=True)
            if child.poll() is not None:
                break
            time.sleep(0.5)
        status = child.wait()
        print(reader.read(), end="", flush=True)
    final = cgroup()
    result = {
        "mode": mode,
        "exit": status,
        "seconds": round(time.monotonic() - started, 2),
        "cgroup_peak_bytes": final["memory.peak"],
        "cgroup_peak_gib": round(final["memory.peak"] / GIB, 3),
        "sampled_peak_anon_bytes": peak_anon,
        "sampled_peak_tree_rss_kib": peak_tree,
        "final": final,
        **outputs(workload),
    }
    (output / "result.json").write_text(json.dumps(result, sort_keys=True, indent=1) + "\n")
    print("PROBE_RESULT " + json.dumps({key: value for key, value in result.items() if key != "report"}), flush=True)
    return 0


def execute(output: Path) -> int:
    import tracemalloc

    sys.path.insert(0, os.getcwd())
    runner = __import__("scripts.ci_mutation.runner", fromlist=["runner"])
    entry = __import__("scripts.ci_mutation.__main__", fromlist=["main"])
    phases: list[dict[str, Any]] = []
    record = output / "heap-parent.json"

    def phase(name: str, before: int, extra: dict[str, Any]) -> None:
        current, peak = tracemalloc.get_traced_memory()
        phases.append({"process": "parent", "phase": name, "before": before, "after": current, "peak": peak, **extra})
        print("PROBE_HEAP " + json.dumps(phases[-1]), flush=True)
        record.write_text(json.dumps(phases, indent=1) + "\n")

    original_load = runner.load_parts

    def load_parts(folder: Path, key: str) -> Any:
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        loaded = original_load(folder, key)
        phase("load_parts", before, {"results": len(loaded[0]), "reason": loaded[1]})
        started = time.monotonic()
        table = census(loaded[0])
        phase("census", tracemalloc.get_traced_memory()[0], {"seconds": time.monotonic() - started, "fields": table})
        return loaded

    class Shim:
        def __getattr__(self, name: str) -> Any:
            return getattr(json, name)

        def dumps(self, value: Any, *args: Any, **kwargs: Any) -> str:
            tracemalloc.reset_peak()
            before = tracemalloc.get_traced_memory()[0]
            text = json.dumps(value, *args, **kwargs)
            if len(text) > 1 << 26:
                phase("json.dumps", before, {"chars": len(text)})
            return text

    original_write = Path.write_text

    def write_text(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if self.name != "shared-stats.json":
            return original_write(self, data, *args, **kwargs)
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        written = original_write(self, data, *args, **kwargs)
        phase("write_text", before, {"chars": len(data)})
        tracemalloc.stop()
        return written

    runner.load_parts = load_parts
    runner.json = Shim()
    Path.write_text = write_text  # type: ignore[method-assign]
    tracemalloc.start(1)
    sys.argv = ["scripts.ci_mutation", *COMMAND[2:]]
    return int(entry.main() or 0)


def census(results: list[dict[str, Any]]) -> dict[str, dict[str, list[int]]]:
    keys: set[int] = set()
    table: dict[str, dict[str, list[int]]] = {}

    def count(field: str, item: Any) -> None:
        slot = table.setdefault(field, {}).setdefault(type(item).__name__, [0, 0])
        slot[0] += 1
        slot[1] += sys.getsizeof(item)

    count("<list>", results)
    for result in results:
        count("<result dict>", result)
        for field, value in result.items():
            stack = [value]
            while stack:
                item = stack.pop()
                if item is None or isinstance(item, bool):
                    continue
                count(field, item)
                if isinstance(item, dict):
                    for name, inner in item.items():
                        if id(name) not in keys:
                            keys.add(id(name))
                            count(field + " keys", name)
                        stack.append(inner)
                elif isinstance(item, list):
                    stack.extend(item)
    return table


def deep_size(root: Any) -> list[int]:
    seen: set[int] = set()
    count = total = 0
    stack = [root]
    while stack:
        item = stack.pop()
        if item is None or isinstance(item, bool) or id(item) in seen:
            continue
        seen.add(id(item))
        count += 1
        total += sys.getsizeof(item)
        if isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, set, tuple, frozenset)):
            stack.extend(item)
    return [count, total]


def child_hook() -> None:
    out = os.environ.get("PROBE_HEAP_OUT", "")
    if not out or not any(argument.endswith("shared-stats.json") for argument in sys.argv):
        return
    import tracemalloc

    phases: list[dict[str, Any]] = []
    state = {"loaded": 0}
    record = Path(out) / f"heap-child-{os.getpid()}.json"

    def phase(name: str, before: int, extra: dict[str, Any]) -> None:
        current, peak = tracemalloc.get_traced_memory()
        phases.append({"process": "child", "phase": name, "before": before, "after": current, "peak": peak, **extra})
        print("PROBE_HEAP " + json.dumps(phases[-1]), flush=True)
        record.write_text(json.dumps(phases, indent=1) + "\n")

    original_read = Path.read_text

    def read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.name != "shared-stats.json":
            return original_read(self, *args, **kwargs)
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        text = original_read(self, *args, **kwargs)
        phase("read_text", before, {"chars": len(text)})
        return text

    original_loads = json.loads

    def loads(text: Any, *args: Any, **kwargs: Any) -> Any:
        if not isinstance(text, (str, bytes)) or len(text) < 1 << 26:
            return original_loads(text, *args, **kwargs)
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        value = original_loads(text, *args, **kwargs)
        phase("json.loads", before, {"results": len(value) if isinstance(value, list) else -1})
        state["loaded"] = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        return value

    original_dump = json.dump

    def dump(value: Any, stream: Any, *args: Any, **kwargs: Any) -> Any:
        if not str(getattr(stream, "name", "")).endswith("mutmut-stats.json"):
            return original_dump(value, stream, *args, **kwargs)
        mutmut = sys.modules.get("mutmut")
        sizes = {
            name: deep_size(getattr(mutmut, name, None)) for name in ("tests_by_mangled_function_name", "duration_by_test")
        }
        phase("apply_stats", state["loaded"], {"aggregate_objects_and_bytes": sizes})
        tracemalloc.reset_peak()
        before = tracemalloc.get_traced_memory()[0]
        written = original_dump(value, stream, *args, **kwargs)
        phase("json.dump", before, {})
        tracemalloc.stop()
        return written

    Path.read_text = read_text  # type: ignore[method-assign]
    json.loads = loads
    json.dump = dump
    tracemalloc.start(1)


def compare(folder: Path) -> int:
    found = {}
    for path in sorted(folder.glob("*/result.json")):
        name = path.parent.name.removeprefix("mutation-load-memory-result-")
        found[name] = json.loads(path.read_text())
    print("| case | exit | cgroup peak GiB | sampled anon peak GiB | tree RSS peak GiB | seconds | oom kills |")
    print("|---|---|---|---|---|---|---|")
    for name, result in found.items():
        print(
            f"| {name} | {result['exit']} | {result['cgroup_peak_gib']} | "
            f"{result['sampled_peak_anon_bytes'] / GIB:.3f} | {result['sampled_peak_tree_rss_kib'] / 2**20:.3f} | "
            f"{result['seconds']} | {result['final'].get('oom_kill')} |"
        )
    for path in sorted(folder.glob("*/heap-*.json")):
        print(f"\n{path.parent.name} {path.name}\n")
        print("| process | phase | before MiB | after MiB | peak MiB | held MiB | transient MiB | detail |")
        print("|---|---|---|---|---|---|---|---|")
        for row in json.loads(path.read_text()):
            detail = {key: value for key, value in row.items() if key not in ("process", "phase", "before", "after", "peak")}
            fields = detail.pop("fields", None)
            print(
                f"| {row['process']} | {row['phase']} | {row['before'] / MIB:.0f} | {row['after'] / MIB:.0f} | "
                f"{row['peak'] / MIB:.0f} | {(row['after'] - row['before']) / MIB:.0f} | "
                f"{(row['peak'] - row['after']) / MIB:.0f} | {json.dumps(detail)} |"
            )
            if fields:
                print("\n| field | type | objects | MiB |\n|---|---|---|---|")
                rows = [(field, kind, slot[0], slot[1]) for field, kinds in fields.items() for kind, slot in kinds.items()]
                for field, kind, count, size in sorted(rows, key=lambda row: row[3], reverse=True):
                    print(f"| {field} | {kind} | {count} | {size / MIB:.1f} |")
                print(f"| total | | {sum(row[2] for row in rows)} | {sum(row[3] for row in rows) / MIB:.1f} |\n")
    before, after = found.get("before-peak"), found.get("after-peak")
    if not before or not after:
        return 0
    checks = {
        "shared-stats.json sha256 equal": [row["sha256"] for row in before["shared_stats"]]
        == [row["sha256"] for row in after["shared_stats"]],
        "mutmut-stats.json sha256 equal": [row["sha256"] for row in before["mutmut_stats"]]
        == [row["sha256"] for row in after["mutmut_stats"]],
        "results.json sha256 equal": [row["sha256"] for row in before["results"]]
        == [row["sha256"] for row in after["results"]],
        "report equal without wall seconds": before["report_sha256_without_wall_seconds"]
        == after["report_sha256_without_wall_seconds"],
        "after cgroup peak under 6 GiB": after["cgroup_peak_bytes"] < 6 * GIB,
    }
    print()
    for label, passed in checks.items():
        print(f"- {label}: {passed}")
    return 0 if all(checks.values()) else 1


def main() -> int:
    mode, *rest = sys.argv[1:]
    if mode == "execute":
        return execute(Path(rest[0]))
    if mode == "compare":
        return compare(Path(rest[0]))
    return monitor(mode, Path(rest[0]).resolve(), Path(rest[1]).resolve())


if __name__ == "__main__":
    raise SystemExit(main())
