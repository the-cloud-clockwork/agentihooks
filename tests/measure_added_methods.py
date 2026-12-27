import faulthandler
import gc
import json
import resource
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts import ci_test_plan, dep_ahead, dep_manifest, dep_names, type_gate


def test_type_details() -> None:
    found: dict[str, list[dict[str, Any]]] = {}
    type_gate.measure(Path.cwd(), ["scripts/dep_names.py"], found)
    assert not found, json.dumps(found, indent=2)


def _explanations(
    manifest: dict[str, Any], names: dep_names.Names, selected: set[str], baseline: set[str], tree: dict[str, str]
) -> tuple[dict[str, Any], int]:
    from functools import cache

    @cache
    def handler(unit: str) -> bool:
        path, _, name = unit.partition("::")
        if path not in tree:
            return False
        module = dep_names.read(tree[path])
        while name not in module.functions and "." in name:
            name = name.rsplit(".", 1)[0]
        found = module.functions.get(name)
        texts = (
            found.texts
            if found
            else tuple(part.text for part in module.statements if not part.imports)
            if name == dep_manifest.MODULE
            else ()
        )
        return name.rsplit(".", 1)[-1] in {"__exit__", "__aexit__"} or any(
            dep_names.method_facts(text, tree[path])[2] for text in texts
        )

    units = manifest["units"]
    common: set[str] = set()
    common_handlers = sorted(unit for unit in common if handler(unit))
    common_inspections = sorted(common & names.inspections)
    common_lookups = sorted(common & names.lookups)
    folders = [path.removesuffix("conftest.py") for path in names.tests if path.endswith("/conftest.py")]
    explanations: dict[str, Any] = {}
    bound = 0
    for test in sorted(selected - baseline):
        ran = {units[index] for index in manifest["tests"][test]["units"]}
        path, _, name = test.split("|", 1)[0].partition("::")
        ran.add(f"{path}::{name.split('[', 1)[0].replace('::', '.')}")
        for unit in list(ran):
            source, _, function = unit.partition("::")
            while "." in function:
                function = function.rsplit(".", 1)[0]
                ran.add(f"{source}::{function}")
        normal = sorted(ran & names.units)
        inspected = sorted(ran & names.inspections)
        metadata = sorted(ran & names.metadata)
        looked = sorted(ran & names.lookups)
        handled = sorted(unit for unit in ran if handler(unit))
        followed = path in names.tests or any(test.startswith(folder) for folder in folders)
        local = any(handler(unit) for unit in [*looked, *common_lookups])
        only_bound = not (normal or inspected or common_inspections or followed or local or metadata)
        bound += only_bound
        explanations[test] = {
            "name_units": normal,
            "inspection_units": inspected,
            "metadata_units": metadata,
            "lookup_units": looked,
            "handlers": handled,
            "test_file_followed": followed,
            "only_cross_function_bound": only_bound,
            "common_inspections": common_inspections,
            "common_lookups": common_lookups,
            "common_handlers": common_handlers,
        }
        assert (
            normal
            or inspected
            or common_inspections
            or followed
            or ((looked or common_lookups) and (handled or common_handlers or metadata))
        ), test
    return explanations, bound


def _traced_readers(
    manifest: dict[str, Any], changed: list[tuple[str, str | None, str | None]], tree: dict[str, str]
) -> tuple[set[str], list[dict[str, Any]]]:
    traced: list[dict[str, Any]] = []
    used, use = dep_names.Names.used, dep_names.Names.use

    def record_used(
        self: dep_names.Names, path: str, statements: list[dep_names.Statement], functions: set[str]
    ) -> None:
        if path == "tests/conftest.py":
            traced.append(
                {"used": path, "statements": [found.text for found in statements], "functions": sorted(functions)}
            )
        used(self, path, statements, functions)

    def record_use(self: dep_names.Names, path: str, given: dict[str, set[str]]) -> None:
        if path == "tests/conftest.py":
            traced.append({"use": path, "given": {key: sorted(value) for key, value in given.items()}})
        use(self, path, given)

    with patch.object(dep_names.Names, "used", record_used), patch.object(dep_names.Names, "use", record_use):
        result = dep_names.readers(manifest, changed, tree)
    return result, traced


def _stage(stage: str, **figures: Any) -> None:
    print(
        json.dumps({"stage": stage, "rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, **figures}),
        flush=True,
    )


def _release() -> None:
    for value in vars(dep_names).values():
        if callable(clear := getattr(value, "cache_clear", None)):
            clear()
    gc.collect()


def _inputs() -> tuple[dict[str, Any], list[tuple[str, str | None, str | None]], dict[str, str], set[str]]:
    faulthandler.dump_traceback_later(180, repeat=True)
    dep_ahead.PROCESSES = 2
    _stage("download")
    try:
        blob = subprocess.check_output(
            ["gh", "api", "repos/the-cloud-clockwork/agentihooks/actions/artifacts/17951936866/zip"], timeout=120
        )
    except subprocess.TimeoutExpired:
        _stage("download-timeout", retry=1)
        blob = subprocess.check_output(
            ["gh", "api", "repos/the-cloud-clockwork/agentihooks/actions/artifacts/17951936866/zip"], timeout=120
        )
    _stage("unpack", bytes=len(blob))
    manifest = ci_test_plan._manifest(blob)
    del blob
    _stage("manifest", tests=len(manifest["tests"]))
    changed = dep_manifest.changes(Path.cwd(), manifest["commit"], "4fc7242d12")
    tree = dep_names.sources(Path.cwd(), "4fc7242d12")
    baseline, cause = dep_manifest.invalidated(manifest, changed)
    assert cause is None, cause
    _stage("baseline", reruns=len(baseline), files=len(tree), reader_workers=2)
    return manifest, changed, tree, baseline


def audit() -> None:
    manifest, changed, tree, baseline = _inputs()
    out = Path("added-method-proof")
    selected = set(json.loads((out / "selected.json").read_text()))
    summary = json.loads((out / "summary.json").read_text())
    _stage("previous-rule")
    with patch.object(dep_names, "gained_methods", return_value={}):
        previous = dep_names.readers(manifest, changed, tree)
    summary["previous_reused"] = len(set(manifest["tests"]) - baseline - previous)
    _stage("previous-finished", previous_reused=summary["previous_reused"])
    del previous
    _release()
    _stage("source-evidence")
    names = dep_names.Names(tree, set(manifest.get("loading", manifest["units"])))
    try:
        for path, old, new in changed:
            if path.endswith(".py") and path.startswith(dep_manifest.MEASURED):
                names.change(path, old, new)
        names.spread()
    finally:
        names.reading.close()
    _stage("source-following-finished", lookups=len(names.lookups), inspections=len(names.inspections))
    explanations, bound = _explanations(manifest, names, selected, baseline, tree)
    assert set(explanations) == selected - baseline
    summary["cross_function_bound_reruns"] = bound
    summary["reused_without_cross_function_bound"] = summary["reused"] + bound
    (out / "explanations.json").write_text(json.dumps(explanations, indent=2))
    del names
    _release()
    _stage("name-evidence-finished", name_reruns=len(explanations), bound=bound)
    units = manifest["units"]
    affected = dep_manifest.affected_units(units, changed)
    paths = {path for path, _, _ in changed}
    appeared = {path for path, old, _ in changed if old is None}
    reasons: dict[str, Any] = {}
    for test in sorted(baseline):
        found = manifest["tests"][test]
        module = test.split("::", 1)[0]
        loaded = manifest.get("loaded", {}).get(module)
        reasons[test] = {
            "changed_units": [units[index] for index in found["units"] if index in affected],
            "opened_changed_files": sorted(paths & set([*found["files"], *found.get("outside", [])])),
            "escape": found["escapes"],
            "escape_reasons": found.get("reasons", []),
            "changed_test_file": module if module in paths else None,
            "loaded_changed_helpers": sorted(paths & set(loaded or [])),
            "incomplete_import_record": loaded is None,
            "newly_existing_files": sorted(appeared & set(manifest.get("absent", {}).get(module, []))),
        }
        assert any(reasons[test].values()), test
    (out / "all-reruns-with-code.json").write_text(json.dumps({"baseline": reasons, "names": explanations}, indent=2))
    (out / "all-reruns.json").write_text(json.dumps(sorted(selected | baseline)))
    summary.update(audited_reruns=len(selected | baseline), unclassified=0)
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    _stage("audit-finished", **summary)


def replay() -> None:
    manifest, changed, tree, baseline = _inputs()
    _stage("following")
    start = time.perf_counter()
    cpu = time.process_time()
    selected, traced = _traced_readers(manifest, changed, tree)
    wall = time.perf_counter() - start
    seconds = time.process_time() - cpu
    summary = {
        "record": manifest["commit"],
        "head": "4fc7242d12",
        "tests": len(manifest["tests"]),
        "first_pass_left": len(manifest["tests"]) - len(baseline),
        "reused": len(set(manifest["tests"]) - baseline - selected),
        "name_reruns": len(selected - baseline),
        "cpu_seconds": seconds,
        "wall_seconds": wall,
        "reader_workers": 2,
    }
    _stage("following-finished", **summary)
    out = Path("added-method-proof")
    out.mkdir(exist_ok=True)
    (out / "selected.json").write_text(json.dumps(sorted(selected)))
    (out / "trace.json").write_text(json.dumps(traced, indent=2))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    _release()
    _stage("saved")


if __name__ == "__main__":
    replay() if len(sys.argv) == 1 else audit() if sys.argv[1] == "audit" else test_type_details()
