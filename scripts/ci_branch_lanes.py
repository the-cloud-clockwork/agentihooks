import argparse
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, cast

import yaml

WORKFLOWS = ".github/workflows"
PUBLIC_RUNNER = re.compile(r"anton-oss(-[\w.-]+)?|(ubuntu|windows|macos)-[\w.-]+", re.IGNORECASE)
PUBLIC_GROUPS = ("anton-oss",)
SELECTED = re.compile(r"(?:&&|\|\||\$\{\{)\s*'((?:''|[^'])*)'")
LITERAL = re.compile(r"'(?:''|[^'])*'")
NAME = re.compile(r"[A-Za-z_][\w-]*(?:\.[\w-]+)*")
FIXED_NAMES = frozenset(
    {
        "github.event.pull_request.head.repo.full_name",
        "github.event_name",
        "github.ref",
        "github.repository",
    }
)
ACTOR_TEST = re.compile(
    r"contains\(fromJSON\(\),\s*github\.(?:triggering_)?actor\)|github\.(?:triggering_)?actor\s*[!=]="
)
NEEDS_TEST = re.compile(r"needs\.[\w-]+\.outputs\.[\w-]+\s*[!=]=")
LANE = (
    "format('hosted-lane-{0}', "
    "((endsWith(github.run_id, '0') || endsWith(github.run_id, '1') || endsWith(github.run_id, '2')) && 'a') || "
    "((endsWith(github.run_id, '3') || endsWith(github.run_id, '4') || endsWith(github.run_id, '5')) && 'b') || 'c')"
)
GROUP = "${{ " + LANE + " }}"
TESTS_GROUPS = tuple(
    "${{ github.event_name == 'workflow_dispatch' && "
    + LANE
    + promotion
    + " || format('tests-{0}-{1}', github.event_name, github.event.pull_request.number || github.run_id) }}"
    for promotion in ("", " || github.event_name == 'push' && " + LANE.replace("hosted-lane", "promotion-dev"))
) + (
    "${{ github.event_name == 'workflow_dispatch' && "
    + LANE.replace("hosted-lane", "tests-dispatch-lane")
    + " || github.event_name == 'push' && "
    + LANE.replace("hosted-lane", "promotion-dev")
    + " || format('tests-{0}-{1}', github.event_name, github.event.pull_request.number || github.run_id) }}",
)
GATE_CONCURRENCY = {
    "group": "${{ github.event_name == 'workflow_dispatch' && (github.ref == 'refs/heads/dev' && 'promotion-dev' || "
    + LANE
    + ") || format('tests-{0}-{1}', github.event_name, github.event.pull_request.number || github.run_id) }}",
    "queue": "${{ github.event_name == 'workflow_dispatch' && github.ref != 'refs/heads/dev' && 'max' || 'single' }}",
    "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
}
NAMED_GATE_CONCURRENCY = {
    **GATE_CONCURRENCY,
    "group": GATE_CONCURRENCY["group"].replace("refs/heads/dev' && ", "refs/heads/dev' && inputs.head && "),
    "queue": "${{ github.event_name == 'workflow_dispatch' && (github.ref != 'refs/heads/dev' || inputs.head == '') "
    "&& 'max' || 'single' }}",
}
STARTED_GATE_CONCURRENCY = {
    **GATE_CONCURRENCY,
    "group": GATE_CONCURRENCY["group"].replace(
        "'promotion-dev'",
        "(github.actor == 'tcc-main-ci[bot]' && 'promotion-dev' || format('gate-by-hand-{0}', github.run_id))",
    ),
    "queue": "${{ github.event_name == 'workflow_dispatch' && "
    "(github.ref != 'refs/heads/dev' || github.run_attempt != 1) && 'max' || 'single' }}",
}
RESERVED_GATE_CONCURRENCY = {
    **GATE_CONCURRENCY,
    "group": GATE_CONCURRENCY["group"].replace(
        "'promotion-dev'",
        "(github.actor == 'tcc-main-ci[bot]' && github.run_attempt != 1 && 'promotion-dev' || "
        "format('gate-own-{0}', github.run_id))",
    ),
    "queue": "${{ github.event_name == 'workflow_dispatch' && "
    "(github.ref != 'refs/heads/dev' || github.triggering_actor != 'tcc-main-ci[bot]') && 'max' || 'single' }}",
}
PATH_FILTERS = ("paths", "paths-ignore")
DEV_PUSH = "github.event_name == 'push' && github.ref == 'refs/heads/dev'"
RELEASES_ON = "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/dev'"
OWN = r"[a-z0-9-]+"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def api(*args: str) -> dict[str, Any]:
    return json.loads(subprocess.run(["gh", "api", *args], capture_output=True, check=True).stdout or "{}")


def stop(repo: str, run: int) -> bool:
    argv = ["gh", "api", "-X", "POST", f"repos/{repo}/actions/runs/{run}/cancel"]
    return subprocess.run(argv, capture_output=True).returncode == 0


def branch_only(head: str, root: Path, include_edits: bool = False) -> list[str]:
    listed = git("ls-tree", "-z", "--name-only", f"{head}:{WORKFLOWS}").split("\0")
    return [
        f"{WORKFLOWS}/{name}"
        for name in listed
        if name.endswith((".yml", ".yaml"))
        and (
            not (root / WORKFLOWS / name).exists()
            or include_edits
            and (root / WORKFLOWS / name).read_text() != git("show", f"{head}:{WORKFLOWS}/{name}")
        )
    ]


def lane_problem(block: object, name: object = None) -> str | None:
    if isinstance(block, dict) and called_lane(cast(dict[str, Any], block), name):
        block = {**cast(dict[str, Any], block), "group": GROUP, "queue": "max"}
    if not isinstance(block, dict) or " ".join(str(cast(dict[str, Any], block).get("group")).split()) != GROUP:
        return "has no shared hosted lane concurrency group"
    if cast(dict[str, Any], block).get("queue") != "max":
        return "queues on the lane without queue: max"
    if cast(dict[str, Any], block).get("cancel-in-progress") not in (None, False):
        return "may cancel other runs on the shared lane"
    return None


def called_lane(block: dict[str, Any], name: object) -> bool:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9 ]+", name):
        return False
    own = re.fullmatch(
        r"\$\{\{ github\.workflow == '"
        + re.escape(name)
        + r"' && "
        + re.escape(LANE)
        + r" \|\| format\('[a-z0-9-]+-\{0\}', github\.run_id\) \}\}",
        " ".join(str(block.get("group")).split()),
    )
    return own is not None and block.get("queue") == f"${{{{ github.workflow == '{name}' && 'max' || 'single' }}}}"


def events(workflow: dict[Any, Any]) -> list[Any]:
    return [workflow[key] for key in ("on", True) if key in workflow]


def unfiltered(on: object) -> object:
    if not isinstance(on, dict) or not isinstance(cast(dict[Any, Any], on).get("pull_request"), dict):
        return cast(object, on)
    kept = {key: value for key, value in cast(dict[Any, Any], on)["pull_request"].items() if key not in PATH_FILTERS}
    return {**cast(dict[Any, Any], on), "pull_request": kept or None}


def deletes_path_filters(base: object, head: object) -> bool:
    old, new = (cast(dict[Any, Any], on).get("pull_request") if isinstance(on, dict) else None for on in (base, head))
    return not isinstance(new, dict) or all(
        key not in new or isinstance(old, dict) and cast(dict[Any, Any], old).get(key) == cast(dict[Any, Any], new)[key]
        for key in PATH_FILTERS
    )


def same_events(baseline: dict[Any, Any], workflow: dict[Any, Any]) -> bool:
    allowed = (drops_dev_push, drops_pull_request, takes_head, starts_release)
    if events(baseline) == events(workflow) or any(change(baseline, workflow) for change in allowed):
        return True
    # Deleting a pull request path filter from an otherwise identical workflow only runs it on more pull requests.
    return without_path_filters(baseline) == without_path_filters(workflow) and all(
        deletes_path_filters(old, new) for old, new in zip(events(baseline), events(workflow))
    )


def drops_dev_push(baseline: dict[Any, Any], workflow: dict[Any, Any]) -> bool:
    """Whether the Tests workflow only stops running on pushes to dev, which starts fewer runs."""
    old, new = (mapping(found[0]) if len(found) == 1 else {} for found in (events(baseline), events(workflow)))
    return (
        baseline.get("name") == "Tests"
        and old.get("push") == {"branches": ["dev"]}
        and new == {event: value for event, value in old.items() if event != "push"}
    )


def drops_pull_request(baseline: dict[Any, Any], workflow: dict[Any, Any]) -> bool:
    """Whether the Tests workflow only stops running on pull requests, which starts fewer runs."""
    old, new = (mapping(found[0]) if len(found) == 1 else {} for found in (events(baseline), events(workflow)))
    return (
        baseline.get("name") == "Tests"
        and "pull_request" in old
        and "merge_group" in old
        and new == {event: value for event, value in old.items() if event != "pull_request"}
    )


def takes_head(baseline: dict[Any, Any], workflow: dict[Any, Any]) -> bool:
    """Whether the Tests workflow only gains the optional dispatch input that names the commit the gate grades."""
    old, new = (mapping(found[0]) if len(found) == 1 else {} for found in (events(baseline), events(workflow)))
    dispatch = mapping(new.get("workflow_dispatch"))
    inputs = mapping(dispatch.get("inputs"))
    head = mapping(inputs.get("head"))
    kept = {name: value for name, value in inputs.items() if name != "head"}
    return (
        baseline.get("name") == "Tests"
        and head.get("required") is False
        and head.get("default") == ""
        and {**new, "workflow_dispatch": {**dispatch, "inputs": kept}} == old
    )


def starts_release(baseline: dict[Any, Any], workflow: dict[Any, Any]) -> bool:
    """Whether the Promote workflow only turns from a called one into one started with the graded commit and its gate,
    while each job keeps the condition that lets it run on dev alone."""
    old, new = (mapping(found[0]) if len(found) == 1 else {} for found in (events(baseline), events(workflow)))
    inputs = mapping(mapping(new.get("workflow_dispatch")).get("inputs"))
    jobs, kept = mapping(workflow.get("jobs")), mapping(baseline.get("jobs"))
    return (
        baseline.get("name") == "Promote"
        and set(old) == {"workflow_call"}
        and set(new) == {"workflow_dispatch"}
        and set(inputs) == {"head", "gate"}
        and all(mapping(given).get("required") is True for given in inputs.values())
        and set(jobs) == set(kept)
        and all(mapping(job).get("if") == RELEASES_ON == mapping(kept[name]).get("if") for name, job in jobs.items())
    )


def with_dispatch_lanes(gate: dict[str, str]) -> dict[str, str]:
    return {**gate, "group": gate["group"].replace("hosted-lane", "tests-dispatch-lane")}


def gate_group(block: object, found_events: list[Any]) -> bool:
    hosted = (GATE_CONCURRENCY, NAMED_GATE_CONCURRENCY, STARTED_GATE_CONCURRENCY, RESERVED_GATE_CONCURRENCY)
    dispatch = [with_dispatch_lanes(gate) for gate in hosted]
    return block in (*hosted, *dispatch) and not any("push" in mapping(on) for on in found_events)


def without_path_filters(workflow: dict[Any, Any]) -> dict[Any, Any]:
    return {key: unfiltered(value) if key in ("on", True) else value for key, value in workflow.items()}


def only_concurrency_changed(name: str, job: dict[str, Any], trusted: dict[Any, Any]) -> bool:
    baseline = mapping(mapping(trusted.get("jobs")).get(name))
    return bool(baseline) and {key: value for key, value in job.items() if key != "concurrency"} == {
        key: value for key, value in baseline.items() if key != "concurrency"
    }


def flake_history_group(name: str, block: object, job: dict[str, Any], trusted: dict[Any, Any]) -> bool:
    return (
        trusted.get("name") == "Tests"
        and name == "flake-budget"
        and only_concurrency_changed(name, job, trusted)
        and block == {"group": "flake-history", "queue": "max", "cancel-in-progress": False}
    )


def hive_release_group(name: str, block: object, job: dict[str, Any], trusted: dict[Any, Any]) -> bool:
    return (
        trusted.get("name") == "Swarm worker image"
        and name == "hive"
        and only_concurrency_changed(name, job, trusted)
        and block == {"group": "hive-worker-release", "queue": "max", "cancel-in-progress": False}
    )


def gate_required_status_group(name: str, block: object, job: dict[str, Any], trusted: dict[Any, Any]) -> bool:
    return (
        trusted.get("name") == "Gate Required status"
        and name == "report"
        and only_concurrency_changed(name, job, trusted)
        and block
        == {
            "group": "${{ format('gate-required-status-{0}', github.event.workflow_run.head_sha) }}",
            "queue": "max",
            "cancel-in-progress": False,
        }
    )


def dispatched_proofs(workflow: object) -> bool:
    found = events(mapping(workflow))
    return (
        mapping(workflow).get("name") == "Proofs"
        and len(found) == 1
        and set(mapping(found[0])) == {"workflow_dispatch"}
    )


def focused_proof_group(name: str, block: object, job: dict[str, Any], trusted: dict[Any, Any]) -> bool:
    return dispatched_proofs(trusted) and block == {
        "group": "${{ format('focused-proof-{0}', github.run_id) }}",
        "queue": "max",
        "cancel-in-progress": False,
    }


def mapping(value: object) -> dict[Any, Any]:
    return cast(dict[Any, Any], value) if isinstance(value, dict) else {}  # pragma: no mutate


def dev_push_only(workflow: object) -> bool:
    found = events(mapping(workflow))
    on = mapping(found[0]) if len(found) == 1 else {}
    push = mapping(on.get("push"))
    return set(on) == {"push"} and set(push) <= {"branches", *PATH_FILTERS} and push.get("branches") == ["dev"]


def dev_push_group(block: object, workflow: object) -> bool:
    found = mapping(block)
    if found.get("cancel-in-progress") not in (None, False):
        return False
    group = " ".join(str(found.get("group")).split())
    queue = found.get("queue")
    if dev_push_only(workflow) and queue in (None, "single", "max"):
        return (
            re.fullmatch(
                OWN + r"-\$\{\{ github\.ref \}\}|\$\{\{ format\('" + OWN + r"-\{0\}', github\.ref\) \}\}", group
            )
            is not None
        )
    return re.fullmatch(
        r"\$\{\{ "
        + re.escape(DEV_PUSH)
        + r" && format\('"
        + OWN
        + r"-\{0\}', github\.ref\) \|\| "
        + re.escape(LANE)
        + r" \}\}",
        group,
    ) is not None and queue in ("max", f"${{{{ {DEV_PUSH} && 'single' || 'max' }}}}")


def protected_executor(workflow: object) -> bool:
    from scripts.ci_executor.digests import CANDIDATE_DIGEST, PREVIOUS_DIGEST

    shape = {"on" if key is True else key: value for key, value in mapping(workflow).items() if key != "name"}
    try:
        canonical = json.dumps(shape, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError):
        return False
    return hashlib.sha256(canonical.encode()).hexdigest() in (CANDIDATE_DIGEST, PREVIOUS_DIGEST)


def problems(workflow: object, baseline: object = None, ancestor: object = None) -> list[str]:
    from scripts.ci_runner_trust import executor_call

    title = mapping(workflow).get("name")
    proofs: dict[Any, Any] = mapping(baseline) if dispatched_proofs(workflow) else {}
    if protected_executor(workflow):
        return []
    if not isinstance(workflow, dict):
        return ["is not a workflow mapping"]
    jobs = cast(dict[Any, Any], workflow).get("jobs") or cast(dict[Any, Any], {})
    if not isinstance(jobs, dict):
        return ["has no jobs mapping"]
    found_events = events(cast(dict[Any, Any], workflow))
    on = found_events[0] if len(found_events) == 1 else None
    if (
        on == "pull_request_target"
        or isinstance(on, (list, dict))
        and list(cast("list[Any] | dict[Any, Any]", on)) == ["pull_request_target"]
    ):
        return []
    trusted = (
        cast(dict[Any, Any], baseline)
        if isinstance(baseline, dict)
        and cast(dict[Any, Any], baseline).get("name") == cast(dict[Any, Any], workflow).get("name")
        and same_events(cast(dict[Any, Any], baseline), cast(dict[Any, Any], workflow))
        else cast(dict[Any, Any], {})
    )
    inherited = (
        cast(dict[Any, Any], ancestor)
        if isinstance(ancestor, dict)
        and cast(dict[Any, Any], ancestor).get("name") == cast(dict[Any, Any], workflow).get("name")
        and same_events(cast(dict[Any, Any], ancestor), cast(dict[Any, Any], workflow))
        and cast(dict[Any, Any], ancestor).get("concurrency") == cast(dict[Any, Any], workflow).get("concurrency")
        else cast(dict[Any, Any], {})
    )
    found: list[str] = []
    for name, job in cast(dict[Any, Any], jobs).items():
        job = cast(dict[str, Any], job) if isinstance(job, dict) else cast(dict[str, Any], {})
        if name in (inherited.get("jobs") or cast(dict[Any, Any], {})) and job == inherited["jobs"][name]:
            continue
        block = job.get("concurrency", cast(dict[Any, Any], workflow).get("concurrency"))
        base_job = (trusted.get("jobs") or cast(dict[Any, Any], {})).get(name, cast(dict[Any, Any], {}))
        base_block = base_job.get("concurrency", trusted.get("concurrency"))
        if (
            flake_history_group(name, block, job, trusted)
            or hive_release_group(name, block, job, trusted)
            or gate_required_status_group(name, block, job, trusted)
            or focused_proof_group(name, block, job, proofs)
        ):
            continue
        if dev_push_group(block, cast(dict[Any, Any], workflow)):  # pragma: no mutate
            continue
        if (
            trusted.get("name") == "Tests"
            and name in (trusted.get("jobs") or cast(dict[Any, Any], {}))
            and (
                gate_group(block, found_events)
                or any(
                    block
                    == {
                        "group": group,
                        "queue": "${{ github.event_name == 'workflow_dispatch' && 'max' || 'single' }}",
                        "cancel-in-progress": "${{ github.event_name == 'pull_request' }}",
                    }
                    for group in TESTS_GROUPS
                )
            )
        ):
            continue
        if (
            trusted
            and (name in (trusted.get("jobs") or cast(dict[Any, Any], {})) or base_block is not None)
            and block == base_block
        ):
            continue
        problem = None if executor_call(job) else lane_problem(block, title)
        if problem:
            found.append(f"job {name} {problem}")
    return found


def runner_labels(runner: object) -> list[str]:
    if isinstance(runner, dict):
        group = cast(dict[Any, Any], runner).get("group")
        labels = cast(dict[Any, Any], runner).get("labels") or cast(list[Any], [])
        runner = [
            *(cast(list[Any], []) if group is None or group in PUBLIC_GROUPS else [f"group {group}"]),
            *([labels] if isinstance(labels, str) else labels),
        ]
    if isinstance(runner, str):
        runner = [runner]
    found: list[str] = []
    for item in cast(list[Any], runner) if isinstance(runner, list) else cast(list[Any], []):
        text = str(item)
        bare = NEEDS_TEST.sub("", ACTOR_TEST.sub("", LITERAL.sub("", text)))
        fixed = "[" not in bare and set(NAME.findall(bare)) <= FIXED_NAMES
        selected = SELECTED.findall(text) if "${{" in text and fixed else cast(list[Any], [])
        found += selected or [text]
    return found


def private_runners(runner: object) -> list[str]:
    return [label for label in runner_labels(runner) if not PUBLIC_RUNNER.fullmatch(label)]


def runner_problems(workflow: object) -> list[str]:
    if protected_executor(workflow):
        return []
    jobs = cast(dict[Any, Any], workflow).get("jobs") if isinstance(workflow, dict) else None
    return [
        f"job {name} asks for private runner label {', '.join(found)}"
        for name, job in (cast(dict[Any, Any], jobs).items() if isinstance(jobs, dict) else cast(list[Any], []))
        if isinstance(job, dict) and (found := private_runners(cast(dict[Any, Any], job).get("runs-on")))
    ]


def grade(text: str, baseline: str | None = None, ancestor: str | None = None) -> list[str]:
    try:
        workflow = yaml.safe_load(text)
        return problems(
            workflow,
            yaml.safe_load(baseline) if baseline is not None else None,
            yaml.safe_load(ancestor) if ancestor is not None else None,
        ) + runner_problems(workflow)
    except yaml.YAMLError:
        return ["does not parse as YAML"]


def reusable_problems(head: str, root: Path, workflow: object, seen: tuple[str, ...] = ()) -> list[str]:
    if not isinstance(workflow, dict) or not isinstance(
        cast(dict[Any, Any], workflow).get("jobs", cast(dict[Any, Any], {})), dict
    ):
        return []
    found: list[str] = []
    for name, job in (cast(dict[Any, Any], workflow).get("jobs") or cast(dict[Any, Any], {})).items():
        if not isinstance(job, dict):
            continue
        call = cast(dict[Any, Any], job).get("uses")
        if not isinstance(call, str) or not call.startswith(f"./{WORKFLOWS}/"):
            continue
        if (
            lane_problem(
                cast(dict[Any, Any], job).get("concurrency", cast(dict[Any, Any], workflow).get("concurrency")),
                cast(dict[Any, Any], workflow).get("name"),
            )
            is None
        ):
            continue
        path = call[2:]
        if path in seen:
            continue
        try:
            called = yaml.safe_load(git("show", f"{head}:{path}"))
        except yaml.YAMLError:
            found.append(f"job {name} calls {path}: does not parse as YAML")
            continue
        if isinstance(called, dict):
            called = {**cast(dict[Any, Any], called), "name": cast(dict[Any, Any], workflow).get("name")}
        issues = problems(called) if not (root / path).exists() else cast(list[str], [])
        issues.extend(reusable_problems(head, root, called, (*seen, path)))
        found.extend(f"job {name} calls {path}: {issue}" for issue in issues)
    return found


def trusted_ancestor(head: str, root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    prefix = ("-C", str(root))
    if git(*prefix, "rev-parse", "--is-shallow-repository").strip() == "true":
        git(*prefix, "fetch", "--no-tags", "--unshallow", "origin", "dev", head)
    return git(*prefix, "merge-base", "HEAD", head).strip()


def refused(head: str, root: Path) -> dict[str, list[str]]:
    paths = branch_only(head, root, include_edits=True)
    if not paths:
        return {}
    ancestor = trusted_ancestor(head, root)
    inherited = (
        set(git("ls-tree", "-r", "--name-only", ancestor, "--", WORKFLOWS).splitlines())
        if ancestor
        else cast(set[str], set())
    )
    graded = {
        path: grade(
            git("show", f"{head}:{path}"),
            (root / path).read_text() if (root / path).exists() else None,
            git("show", f"{ancestor}:{path}") if path in inherited else None,
        )
        for path in paths
    }
    for path, found in graded.items():
        if "does not parse as YAML" not in found:
            found.extend(reusable_problems(head, root, yaml.safe_load(git("show", f"{head}:{path}")), (path,)))
    return {path: found for path, found in graded.items() if found}


def fires_on_head(head: str, path: str) -> bool:
    try:
        workflow = yaml.safe_load(git("show", f"{head}:{path}"))
    except yaml.YAMLError:
        return True
    if not isinstance(workflow, dict):
        return True
    for on in events(cast(dict[Any, Any], workflow)):
        names = cast("list[Any] | dict[Any, Any]", on) if isinstance(on, (list, dict)) else [on]
        if any(name in ("push", "pull_request") for name in names):
            return True
    return False


def cancel(repo: str, head: str, paths: set[str], wait: float, step: float = 5.0) -> set[int]:
    cancelled, seen = cast(set[int], set()), cast(set[str], set())
    deadline = time.monotonic() + wait
    while True:
        live: list[int] = []
        for run in api(f"repos/{repo}/actions/runs?head_sha={head}&per_page=100").get(
            "workflow_runs", cast(list[Any], [])
        ):
            path = run["path"].split("@")[0]
            if path in paths and run.get("event") != "pull_request_target":
                seen.add(path)
                if run["status"] != "completed" and run["id"] not in cancelled:
                    live.append(run["id"])
        cancelled |= {run for run in live if stop(repo, run)}
        if (seen >= paths and cancelled.issuperset(live)) or time.monotonic() >= deadline:
            return cancelled
        time.sleep(step)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--head", required=True)
    parser.add_argument("--repo")
    parser.add_argument("--wait", type=float, default=60.0)
    args = parser.parse_args(argv)
    found = refused(args.head, Path.cwd())
    for path, reasons in found.items():
        for reason in reasons:
            print(f"Refused {path}: {reason}.")
    if not found:
        print("Every workflow that exists only on this head queues on a shared hosted lane.")
        return 0
    fired = {path for path in found if fires_on_head(args.head, path)}
    if args.repo and fired:
        for run in sorted(cancel(args.repo, args.head, fired, args.wait)):
            print(f"Cancelled run {run}.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
