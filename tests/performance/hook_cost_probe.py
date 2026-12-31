import json
import os
import resource
import statistics
import subprocess
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import FrameType
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
EVENTS = (
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "SubagentStart",
    "SubagentStop",
    "Notification",
    "PreCompact",
    "InstructionsLoaded",
    "PermissionRequest",
    "Elicitation",
    "PostToolUseFailure",
)


class FunctionCosts:
    def __init__(self) -> None:
        self.rows: dict[str, list[float]] = defaultdict(lambda: [0.0] * 6)
        self.local = threading.local()
        self.prefix = str(ROOT) + "/"

    def close(self) -> None:
        stack = self.local.stack
        name, cpu_start, wall_start, child_cpu, child_wall = stack.pop()
        cpu = time.thread_time() - cpu_start
        wall = time.perf_counter() - wall_start
        row = self.rows[name]
        for index, value in enumerate((1, cpu, max(0.0, cpu - child_cpu), wall, max(0.0, wall - child_wall))):
            row[index] += value
        if stack:
            stack[-1][3] += cpu
            stack[-1][4] += wall

    def trace(self, frame: FrameType, event: str, arg: Any) -> None:
        if event not in ("call", "return") or not frame.f_code.co_filename.startswith(self.prefix):
            return
        relative = frame.f_code.co_filename[len(self.prefix) :]
        if not relative.startswith(("hooks/", "scripts/")):
            return
        if not hasattr(self.local, "stack"):
            self.local.stack = []
        if event == "call":
            name = f"{relative}:{frame.f_code.co_qualname}"
            if relative == "hooks/context/conditions.py" and frame.f_code.co_name == "execute":
                entry = frame.f_locals.get("entry", {})
                name += f"[{entry.get('id', Path(entry.get('path', 'unknown')).name)}]"
            if relative == "scripts/inbox/record_client.py" and frame.f_code.co_name == "_one":
                name += f"[{frame.f_locals['call'][0]}]"
            self.local.stack.append([name, time.thread_time(), time.perf_counter(), 0.0, 0.0])
        elif self.local.stack:
            self.close()

    def waitpid(self, pid: int, options: int) -> tuple[int, int]:
        waited, status, usage = os.wait4(pid, options)
        if waited:
            stack = getattr(self.local, "stack", [])
            owner = next((item[0] for item in reversed(stack) if "conditions.py:execute[" in item[0]), None)
            owner = owner or (stack[-1][0] if stack else "unattributed-child")
            self.rows[owner][5] += usage.ru_utime + usage.ru_stime
        return waited, status

    def snapshot(self) -> dict[str, dict[str, float]]:
        while getattr(self.local, "stack", []):
            self.close()
        names = ("calls", "inclusive_cpu", "self_cpu", "inclusive_wall", "self_wall", "child_cpu")
        return {name: dict(zip(names, values)) for name, values in self.rows.items()}


def probe(output: Path, profiled: bool) -> None:
    started = time.perf_counter()
    costs = FunctionCosts()
    original_waitpid = os.waitpid
    if profiled:
        sys.setprofile(costs.trace)
        threading.setprofile(costs.trace)
        os.waitpid = costs.waitpid

    from hooks import hook_manager

    original_leave = hook_manager.leave

    def finish(code: int) -> None:
        sys.setprofile(None)
        threading.setprofile(None)
        os.waitpid = original_waitpid
        functions = costs.snapshot()
        own = resource.getrusage(resource.RUSAGE_SELF)
        children = resource.getrusage(resource.RUSAGE_CHILDREN)
        report = {
            "exit_code": code,
            "wall_seconds": time.perf_counter() - started,
            "cpu_seconds": own.ru_utime + own.ru_stime + children.ru_utime + children.ru_stime,
            "parent_cpu_seconds": own.ru_utime + own.ru_stime,
            "child_cpu_seconds": children.ru_utime + children.ru_stime,
            "functions": functions,
        }
        output.write_text(json.dumps(report, sort_keys=True))
        original_leave(code)

    hook_manager.leave = finish
    hook_manager.main()


def environment(home: Path, target: str) -> dict[str, str]:
    env = {name: os.environ[name] for name in ("PATH", "LANG", "SYSTEMROOT") if name in os.environ}
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / "config"),
            "XDG_RUNTIME_DIR": str(home / "runtime"),
            "GH_CONFIG_DIR": str(Path.home() / ".config/gh"),
            "CLAUDE_CONFIG_DIR": str(home / "claude"),
            "CODEX_HOME": str(home / "codex"),
            "COPILOT_HOME": str(home / "copilot"),
            "AGENTIHOOKS_HOME": str(home / "agentihooks"),
            "AGENTIBRAIN_HOME": str(home / "brain"),
            "AGENTIHOOKS_SWARM_HOME": str(home / "swarm"),
            "AGENTIHOOKS_SWARM_DATABASE_URL": "redis://127.0.0.1:1/0",
            "REDIS_URL": "redis://127.0.0.1:1/0",
            "AGENTIHOOKS_TARGET": target,
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "OTEL_SDK_DISABLED": "true",
        }
    )
    for folder in (home, home / "config", home / "runtime", home / "agentihooks", home / "claude", home / "codex"):
        folder.mkdir(parents=True, exist_ok=True)
    return env


def prepare_brief(session: str) -> None:
    import contextlib
    import io

    from scripts.gates.first_read import mark
    from scripts.seat_brief import main

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        code = main(["brief"])
    assert code == 0, output.getvalue()
    mark(
        {
            "session_id": session,
            "tool_name": "Bash",
            "tool_input": {"command": "agentihooks seat brief"},
            "tool_response": {"stdout": output.getvalue(), "exit_code": code},
        }
    )


def run_one(
    folder: Path,
    target: str,
    event: str,
    session: tuple[int, int],
    profiled: bool,
    refusal: str = "",
    setup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    concurrency, index = session
    name = f"{target}-{event}-{concurrency}-{index}-{int(profiled)}-{refusal or 'benign'}"
    home = folder.parent.parent / "hook-replay-homes" / f"{target}-{concurrency}-{index}-{int(profiled)}-{refusal}"
    env = environment(home, target)
    if setup is not None:
        env.update(store_settings(setup["url"]))
        env.update(AGENTIHOOKS_SWARM=setup["slug"], AGENTIHOOKS_AGENT_NAME=setup["agents"][index])
    if event == "PreToolUse" and refusal != "first-read":
        subprocess.run(
            [sys.executable, "-m", "tests.performance.hook_cost_probe", "brief", name],
            cwd=ROOT,
            env=env,
            check=True,
            timeout=30,
        )
    workspace = home / "workspace"
    workspace.mkdir(exist_ok=True)
    transcript = home / "transcript.jsonl"
    entry = {
        "type": "assistant",
        "message": {"role": "assistant", "content": [{"type": "text", "text": "synthetic replay " * 100}]},
    }
    transcript.write_text((json.dumps(entry) + "\n") * 500)
    command = "git status --short"
    if refusal == "credential":
        command = "cat .env"
    elif refusal == "protected-push":
        command = "git push origin HEAD:main"
    tool = "shell" if target == "codex" else "Bash"
    args = {"command": command}
    payload = {
        "hook_event_name": event,
        "session_id": name,
        "cwd": str(workspace),
        "transcript_path": str(transcript),
        "tool_name": tool,
        "tool_input": args,
        "tool_response": {"stdout": "", "exit_code": 0},
        "prompt": "Read repository status.",
        "source": "startup",
        "reason": "other",
        "notification_type": "idle_prompt",
    }
    output = folder / "runs" / f"{name}.json"
    output.parent.mkdir(exist_ok=True)
    call = [sys.executable, "-m", "tests.performance.hook_cost_probe", str(output), str(int(profiled))]
    result = subprocess.run(
        call, input=json.dumps(payload), text=True, capture_output=True, cwd=ROOT, env=env, timeout=90, check=False
    )
    assert output.exists(), f"No report: {name}, exit {result.returncode}, stderr {result.stderr[-2000:]}"
    row = json.loads(output.read_text())
    row.update(
        target=target,
        event=event,
        concurrency=concurrency,
        index=index,
        profiled=profiled,
        refusal=refusal,
        process_exit=result.returncode,
    )
    if row["exit_code"]:
        row["diagnostic"] = result.stderr[-3000:]
    output.write_text(json.dumps(row, sort_keys=True))
    return row


def function_table(report: dict[str, Any], folder: Path) -> None:
    import csv

    groups: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
    for row in report["runs"]:
        if row["profiled"]:
            groups[row["target"], row["event"], row["concurrency"]].append(row)
    report["function_groups"] = [list(key) for key in groups]
    with (folder / "functions.tsv").open("w") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(
            (
                "target",
                "event",
                "sessions",
                "function",
                "calls_mean",
                "self_cpu_mean",
                "inclusive_cpu_mean",
                "inclusive_wall_mean",
                "child_cpu_mean",
                "cpu_share_percent",
            )
        )
        for key, runs in groups.items():
            totals: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
            denominator = sum(row["cpu_seconds"] for row in runs)
            for row in runs:
                for name, values in row["functions"].items():
                    for metric, value in values.items():
                        totals[name][metric] += value
            for name, values in sorted(totals.items()):
                metrics = [
                    values[metric] / len(runs)
                    for metric in ("calls", "self_cpu", "inclusive_cpu", "inclusive_wall", "child_cpu")
                ]
                share = (values["self_cpu"] + values["child_cpu"]) / denominator * 100
                writer.writerow((*key, name, *metrics, share))


def table(report: dict[str, Any], folder: Path) -> None:
    text = [
        "# Hook cost controlled replay",
        "",
        "Fresh Python processes, isolated package configuration, synthetic 500 entry transcript and real local NATS records. "
        "Twenty agents means twenty concurrent hook sessions replayed on one CI runner. "
        "Twenty registered synthetic task holders use the real store protocol; no private bundle or production state is loaded. "
        "Timings include profiler overhead; unprofiled pairs give actual total CPU. "
        "Self CPU shares add; inclusive times overlap. Child CPU is measured separately.",
        "",
        "| Target | Event | Sessions | Plain CPU median s | Profile CPU median s | Profile wall median s | Child CPU median s |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for target in ("claude", "codex"):
        for event in EVENTS:
            for concurrency in (1, 20):
                rows = [
                    r
                    for r in report["runs"]
                    if (r["target"], r["event"], r["concurrency"]) == (target, event, concurrency)
                ]
                plain = [r for r in rows if not r["profiled"]]
                traced = [r for r in rows if r["profiled"]]
                values = [
                    statistics.median(r[key] for r in selected)
                    for selected, key in (
                        (plain, "cpu_seconds"),
                        (traced, "cpu_seconds"),
                        (traced, "wall_seconds"),
                        (traced, "child_cpu_seconds"),
                    )
                ]
                text.append(f"| {target} | {event} | {concurrency} | " + " | ".join(f"{v:.6f}" for v in values) + " |")
    totals: dict[str, float] = defaultdict(float)
    denominator = 0.0
    for row in report["runs"]:
        if row["profiled"]:
            denominator += row["cpu_seconds"]
            for name, values in row["functions"].items():
                totals[name] += values["self_cpu"] + values["child_cpu"]
    ranked = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    report["summary"] = [
        {"part": name, "cpu_seconds": cpu, "share_percent": cpu / denominator * 100} for name, cpu in ranked[:20]
    ]
    text += [
        "",
        "Largest additive function costs across the replay. Shares use total parent plus child CPU; "
        "uninstrumented bootstrap and profiler overhead remain in the denominator.",
        "",
        "| Part | Attributed CPU s | Share |",
        "|---|---:|---:|",
    ]
    text += [f"| {r['part']} | {r['cpu_seconds']:.6f} | {r['share_percent']:.2f}% |" for r in report["summary"]]
    text += [
        "",
        "Per handler and per guard, grouped by target, event and replay load: [functions.tsv](functions.tsv).",
        "The function table retains all observed hook and script functions; a guard that did not run has no row.",
    ]
    (folder / "table.md").write_text("\n".join(text) + "\n")


def store_settings(url: str) -> dict[str, str]:
    return {
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": url,
        "AGENTIHOOKS_STATE_BACKEND": "bus",
        "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:1/0",
    }


def seed(output: Path, url: str) -> None:
    from scripts.inbox.record_client import BUCKET
    from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
    from tests.inbox.records_backend import opened

    slug = "hook-cost-replay"
    with opened(url, BUCKET) as client:
        store = RedisStore(client)
        store.create(SwarmConfig(slug=slug, repo=str(ROOT), max_eng=20, max_ci=1))
        agents = []
        for index in range(20):
            name = store.names.next(slug, "eng")
            task = f"t-replay-{index}"
            assert store.claim(slug, task, name, 3_600_000)
            store.put_agent(slug, AgentRecord(name=name, lane="eng", task=task))
            agents.append(name)
        output.write_text(json.dumps({"slug": slug, "agents": agents, "url": url}))


def replay(folder: Path) -> dict[str, Any]:
    from tests.events.nats_server import running

    folder.mkdir(parents=True, exist_ok=True)
    home = folder.parent.parent / "hook-replay-store"
    with running(home / "nats") as url:
        env = environment(home, "claude") | store_settings(url)
        setup_file = folder / "store-setup.json"
        subprocess.run(
            [sys.executable, "-m", "tests.performance.hook_cost_probe", "seed", str(setup_file), url],
            cwd=ROOT,
            env=env,
            check=True,
            timeout=60,
            capture_output=True,
            text=True,
        )
        setup = json.loads(setup_file.read_text())
        return measured_replay(folder, setup)


def measured_replay(folder: Path, setup: dict[str, Any]) -> dict[str, Any]:
    runs = []
    for target in ("claude", "codex"):
        for event in EVENTS:
            for concurrency in (1, 20):
                for profiled in (False, True):
                    with ThreadPoolExecutor(max_workers=concurrency) as executor:
                        futures = [
                            executor.submit(run_one, folder, target, event, (concurrency, index), profiled, setup=setup)
                            for index in range(concurrency)
                        ]
                        runs.extend(future.result() for future in futures)
    refusals = [
        run_one(folder, target, "PreToolUse", (1, 0), True, refusal, setup)
        for target in ("claude", "codex")
        for refusal in ("credential", "protected-push", "first-read")
    ]
    report = {
        "events": list(EVENTS),
        "runs": runs,
        "refusals": refusals,
        "failures": [
            {key: r[key] for key in ("target", "event", "exit_code", "diagnostic")} for r in runs if r["exit_code"]
        ],
        "source_commit": os.environ.get("GITHUB_SHA", "unknown"),
    }
    function_table(report, folder)
    table(report, folder)
    (folder / "raw.json").write_text(json.dumps(report, sort_keys=True))
    return report


if __name__ == "__main__":
    if sys.argv[1] == "seed":
        seed(Path(sys.argv[2]), sys.argv[3])
    elif sys.argv[1] == "brief":
        prepare_brief(sys.argv[2])
    else:
        probe(Path(sys.argv[1]), bool(int(sys.argv[2])))
