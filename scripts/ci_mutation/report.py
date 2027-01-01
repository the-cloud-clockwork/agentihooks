import ast
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from scripts.ci_mutation.clearances import clearance_path
from scripts.ci_mutation.memory import MEMORY_EXIT
from scripts.ci_mutation.mutant_shards import shard_names


def parse_results(text: str) -> list[tuple[str, str]]:
    results = []
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"\s*(\S+__mutmut_\d+): (.+)", line)
        if match is None:
            raise ValueError(f"Unrecognised mutation result: {line}")
        results.append((match[1], match[2]))
    return results


def mutation_lines(original: str, mutated: str, start: int) -> set[int]:
    before = original.splitlines()
    after = mutated.splitlines()
    lines = set()
    for tag, first, last, _, _ in SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
        if tag != "equal":
            lines.update(range(start + first, start + max(first + 1, last)))
    return lines


def mutation_diff(path: str, original: str, mutated: str, start: int) -> str:
    before = original.splitlines()
    after = mutated.splitlines()
    lines = [f"--- {path}", "+++ mutant"]
    for group in SequenceMatcher(a=before, b=after, autojunk=False).get_grouped_opcodes(1):
        first, last = group[0], group[-1]
        lines.append(f"@@ -{start + first[1]},{last[2] - first[1]} +{start + first[3]},{last[4] - first[3]} @@")
        for tag, first, last, low, high in group:
            lines += [f"{' ' if tag == 'equal' else '-'}{line}" for line in before[first:last]]
            if tag != "equal":
                lines += [f"+{line}" for line in after[low:high]]
    return "\n".join(lines)


def mutant_identity(original: str, mutated: str) -> str:
    before = original.splitlines()
    after = mutated.splitlines()
    hunks = []
    for tag, first, last, low, high in SequenceMatcher(a=before, b=after, autojunk=False).get_opcodes():
        if tag != "equal":
            removed = before[first:last]
            anchor = removed or before[first - 1 : first]
            start = first - len(anchor) + len(removed)
            repeat = sum(before[index : index + len(anchor)] == anchor for index in range(start))
            mark = "-" if removed else " "
            hunks.append(
                "\n".join(
                    [str(repeat), *(f"{mark}{line}" for line in anchor), *(f"+{line}" for line in after[low:high])]
                )
            )
    return hashlib.sha256("\0".join(hunks).encode()).hexdigest()


def function_start(source: str, original: str, class_name: str | None) -> int:
    nodes = ast.parse(source).body
    if class_name is not None:
        nodes = next(node.body for node in nodes if isinstance(node, ast.ClassDef) and node.name == class_name)
    expected = undecorated(ast.parse(original).body[0])
    function = next(
        node
        for node in nodes
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and undecorated(node) == expected
    )
    return min([function.lineno] + [node.lineno for node in function.decorator_list])


def undecorated(node: ast.stmt) -> str:
    # The selection strips property decorators from the original copy it writes into the mutants module.
    return ast.dump(type(node)(**{**vars(node), "decorator_list": []}))


def memory_records(path: Path) -> dict[str, dict[str, int]]:
    records: dict[str, dict[str, int]] = {}
    if path.is_file():
        with path.open() as stream:
            for line in stream:
                record = json.loads(line)
                name = record.pop("name")
                previous = records.get(name, {})
                records[name] = {**previous, **{key: max(value, previous.get(key, 0)) for key, value in record.items()}}
    return records


def collect_results(path: Path, shard: tuple[int, int] = (0, 1)) -> list[dict[str, Any]]:
    import libcst as cst
    from mutmut.__main__ import (
        orig_function_and_class_names_from_key,
        read_mutant_function,
        read_mutants_module,
        read_original_function,
    )
    from mutmut.utils.format_utils import get_mutant_name

    text = subprocess.check_output([sys.executable, "-m", "mutmut", "results", "--all", "true"], text=True)
    prefix = get_mutant_name(path, "")
    chosen = Path("changed-lines.json")
    selection: dict[str, dict[str, Any]] = json.loads(chosen.read_text()) if chosen.is_file() else {}
    finished: set[str] = {name for change in selection.values() for name in change.get("kept", ())}
    parsed = parse_results(text)
    owned = shard_names([key for key, _ in parsed], shard)
    results = [
        (key, status)
        for key, status in parsed
        if key in owned and key not in finished and key.rpartition(".")[0] + "." == prefix
    ]
    module = read_mutants_module(path)
    source = path.read_text()
    measured = memory_records(Path("mutation-memory.jsonl"))
    metadata = Path("mutants") / f"{path}.meta"
    exit_codes = json.loads(metadata.read_text())["exit_code_by_key"] if metadata.is_file() else {}
    rows = []
    for key, status in results:
        if exit_codes.get(key) == MEMORY_EXIT:
            status = "memory limit"
        row: dict[str, Any] = {"name": key, "status": status, "lines": [], "fingerprint": ""}
        if status != "killed":
            _, class_name = orig_function_and_class_names_from_key(key)
            original = cst.Module([read_original_function(module, key)]).code.strip()
            mutated = cst.Module([read_mutant_function(module, key)]).code.strip()
            start = function_start(source, original, class_name)
            row["lines"] = sorted(mutation_lines(original, mutated, start))
            row["fingerprint"] = hashlib.sha256((original + "\0" + mutated).encode()).hexdigest()
            row["identity"] = mutant_identity(original, mutated)
            row["diff"] = mutation_diff(path.as_posix(), original, mutated, start)
        if key in measured:
            row["memory"] = measured[key]
        rows.append(row)
    return rows


def clearance_keys(path: str, row: dict) -> list[str]:
    exact = f"{path}:{row['name']}:{row['fingerprint']}"
    if not row.get("identity"):
        return [exact]
    return [f"{path}:{row['name'].rpartition('__mutmut_')[0]}:{row['identity']}", exact]


def clearance_key(path: str, row: dict) -> str:
    return clearance_keys(path, row)[0]


def evaluate(path: str, rows: list[dict[str, Any]], changed: set[int], cleared: dict[str, Any]) -> dict[str, Any]:
    report: dict[str, Any] = {
        "path": path,
        "counts": dict(Counter(row["status"] for row in rows)),
        "failures": [],
        "untouched_survivors": [],
        "cleared": [],
    }
    for row in rows:
        status = row["status"]
        if status == "killed":
            continue
        if status not in {"survived", "no tests"}:
            report["failures"].append(row)
            continue
        if not changed.intersection(row["lines"]):
            report["untouched_survivors"].append(row)
            continue
        key = next((key for key in clearance_keys(path, row) if key in cleared), None)
        if key is not None:
            entry = cleared[key]
            if not entry.get("reader") or not entry.get("reason"):
                raise ValueError("Mutation clearance requires reader and reason")
            report["cleared"].append({**row, **entry})
        else:
            report["failures"].append(row)
    return report


def survivor_text(report: dict[str, Any]) -> str:
    blocks = []
    for row in report["failures"]:
        key = clearance_key(report["path"], row)
        lines = ", ".join(map(str, row["lines"]))
        if row["status"] in {"survived", "no tests"}:
            record = json.dumps({key: {"reader": "<reader>", "reason": "<reason>"}})
            action = f"kill it with a test or clear it in {clearance_path(Path(), key).as_posix()} as {record}"
        else:
            action = "incomplete result: rerun the mutation run"
        if row["status"] == "memory limit":
            peak = row.get("memory", {}).get("resident_tree_bytes")
            measured = f"{peak} bytes" if peak else "unknown"
            action += f"\nmutant {row['name']}; peak resident tree: {measured}"
        blocks.append(f"{row['status']} on lines {lines}: {key}\n{action}\n{row['diff']}")
    return "\n\n".join(blocks)


if __name__ == "__main__":
    shard = (int(sys.argv[2]), int(sys.argv[3]))
    rows = {path: collect_results(Path(path), shard) for path in sys.argv[4:]}
    Path(sys.argv[1]).write_text(json.dumps(rows, indent=2) + "\n")
