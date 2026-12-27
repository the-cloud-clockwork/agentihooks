import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import ci_test_plan, dep_manifest, dep_names, type_gate


def test_type_details() -> None:
    found: dict[str, list[dict[str, Any]]] = {}
    type_gate.measure(Path.cwd(), ["scripts/dep_names.py"], found)
    assert not found, json.dumps(found, indent=2)


def replay() -> None:
    root = Path.cwd()
    blob = subprocess.check_output(
        ["gh", "api", "repos/the-cloud-clockwork/agentihooks/actions/artifacts/17951936866/zip"]
    )
    manifest = ci_test_plan._manifest(blob)
    head = "4fc7242d12"
    changed = dep_manifest.changes(root, manifest["commit"], head)
    tree = dep_names.sources(root, head)
    baseline, cause = dep_manifest.invalidated(manifest, changed)
    assert cause is None, cause
    start = time.perf_counter()
    cpu = time.process_time()
    selected = dep_names.readers(manifest, changed, tree)
    wall = time.perf_counter() - start
    seconds = time.process_time() - cpu
    names = dep_names.Names(tree, set(manifest.get("loading", manifest["units"])))
    for path, old, new in changed:
        if path.endswith(".py") and path.startswith(dep_manifest.MEASURED):
            names.change(path, old, new)
    names.spread()
    with patch.object(dep_names, "gained_methods", return_value={}):
        previous = dep_names.readers(manifest, changed, tree)
    units = manifest["units"]
    explanations: dict[str, Any] = {}
    for test in sorted(selected - baseline):
        found = manifest["tests"][test]
        ran = [units[index] for index in found["units"]]
        explanations[test] = {
            "name_units": sorted(set(ran) & names.units),
            "inspection_units": sorted(set(ran) & names.inspections),
            "lookup_units": sorted(set(ran) & names.lookups),
            "handlers": [
                unit
                for unit in ran
                if unit.partition("::")[0] in tree
                and any(word in tree[unit.partition("::")[0]] for word in ("except", "raises", "suppress"))
            ],
            "test_file_followed": test.split("::", 1)[0] in names.tests,
        }
    out = root / "added-method-proof"
    out.mkdir(exist_ok=True)
    (out / "selected.json").write_text(json.dumps(sorted(selected)))
    (out / "explanations.json").write_text(json.dumps(explanations, indent=2))
    summary = {
        "record": manifest["commit"],
        "head": head,
        "tests": len(manifest["tests"]),
        "first_pass_left": len(manifest["tests"]) - len(baseline),
        "previous_reused": len(set(manifest["tests"]) - baseline - previous),
        "reused": len(set(manifest["tests"]) - baseline - selected),
        "name_reruns": len(selected - baseline),
        "cpu_seconds": seconds,
        "wall_seconds": wall,
        "gained": sorted(names.gained),
        "lookup_units": sorted(names.lookups),
        "inspection_units": sorted(names.inspections),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2), flush=True)


if __name__ == "__main__":
    replay() if len(sys.argv) == 1 else test_type_details()
