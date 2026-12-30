"""Validates feature-map.json against the feature rules, marked suite tests and live check targets."""

import argparse
import ast
import datetime
import hashlib
import json
import os
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

from scripts import locked_tests

ORIGINS = ("operator", "regression", "inventory")
PROTECTION_TESTS = ("smoke", "regression")
LEDGER_ITEM = r"ledger:[\w-]+/(tasks|phases|comments|chat)/[\w-]+"
_DECODER = json.JSONDecoder()
_TOKEN = re.compile(r"[^ \t\n\r]")
_LEAD = re.compile(r"[ \t]*")


def entry_path(map_path: Path, feature: str) -> Path:
    """Return the independently owned record path for a feature id."""
    return map_path.with_suffix(".d") / (hashlib.sha256(feature.encode()).hexdigest() + ".json")


def load(map_path: Path) -> dict[str, Any]:
    """Combine legacy entries and discovered records without a shared entry index."""
    data = json.loads(map_path.read_text())
    if data.get("fragments"):
        entries = list(data["features"])
        for path in sorted(map_path.with_suffix(".d").glob("*.json")):
            entry = json.loads(path.read_text())
            if path != entry_path(map_path, entry["id"]):
                raise ValueError(f"feature record filename does not match id: {path}")
            entries.append(entry)
        data["features"] = entries
    return data


def _token(text: str, index: int) -> int:
    """The index of the first character of ``text`` at or after ``index`` that is not JSON whitespace."""
    return next(_TOKEN.finditer(text, index)).start()


def _spans(text: str, start: int, count: int) -> list[tuple[int, int]]:
    """The first and end index of each of the ``count`` values of the JSON object or array opening at ``start``."""
    spans: list[tuple[int, int]] = []
    index = start
    for _ in range(count):
        index = _token(text, index + 1)
        if text[start] == "{":
            index = _token(text, _token(text, _DECODER.raw_decode(text, index)[1]) + 1)
        end = _DECODER.raw_decode(text, index)[1]
        spans.append((index, end))
        index = _token(text, end)
    return spans


def _encoded(text: str, index: int, value: object) -> str:
    """``value`` as JSON on one line when ``index`` is on the first line of ``text``, else indented by two under the
    leading whitespace of the line holding ``index`` and ended like that line."""
    line = text[:index].rfind("\n") + 1
    if not line:
        return json.dumps(value)
    ending = "\r\n" if text[line - 2 : line] == "\r\n" else "\n"
    return json.dumps(value, indent=2).replace("\n", ending + next(_LEAD.finditer(text, line)).group())


def with_entry(text: str, entry: dict[str, Any]) -> str:
    """``text`` of a feature map with ``entry`` in place of the feature of its id, or first in the features array when
    no feature has it, and every byte outside that entry unchanged."""
    first = _token(text, 0)
    root = _DECODER.raw_decode(text, first)[0]
    start, end = dict(zip(root, _spans(text, first, len(root))))["features"]
    spans = _spans(text, start, len(root["features"]))
    for feature, (begin, finish) in zip(root["features"], spans):
        if feature["id"] == entry["id"]:
            return text[:begin] + _encoded(text, begin, entry) + text[finish:]
    if not spans:
        return text[:start] + _encoded(text, start, [entry]) + text[end:]
    begin = spans[0][0]
    return text[:begin] + _encoded(text, begin, entry) + "," + text[start + 1 : begin] + text[begin:]


def is_test_file(name: str) -> bool:
    """Whether the validator reads ``name``, a path relative to the root, as a test module."""
    path = Path(name)
    named = path.name.startswith("test_") or path.name.endswith("_test.py")
    return path.parts[:1] == ("tests",) and path.suffix == ".py" and named


def _marked(root: Path, name: str) -> dict[str, str | None]:
    marked: dict[str, str | None] = {}
    for test_id, node in _suite_nodes(ast.parse((root / name).read_text()).body, name).items():
        marked[test_id] = None
        for decorator in filter(_is_feature, node.decorator_list):
            literal = decorator.args and isinstance(decorator.args[0], ast.Constant)
            value = decorator.args[0].value if literal else None
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{test_id}: feature marker requires an id")
            marked[test_id] = value
    return marked


def _tests(root: Path) -> dict[str, str | None]:
    marked = {}
    for path in sorted((root / "tests").rglob("*.py")):
        name = path.relative_to(root).as_posix()
        if is_test_file(name):
            marked.update(_marked(root, name))
    return marked


def _is_feature(decorator: ast.expr) -> bool:
    return isinstance(decorator, ast.Call) and ast.unparse(decorator.func) == "pytest.mark.feature"


def _rule_ids(folder: Path) -> list[str]:
    rules = []
    for path in folder.rglob("*"):
        if path.suffix in {".yaml", ".yml"} and not path.name.endswith((".test.yaml", ".test.yml")):
            data = yaml.safe_load(path.read_text())
            rules.extend(rule["id"] for rule in data["rules"])
    return rules


def _rules(root: Path) -> set[str]:
    rules = _rule_ids(root / ".semgrep/features")
    if len(rules) != len(set(rules)):
        raise ValueError("duplicate feature rule id")
    return set(rules)


def _live_target(root: Path, command: list[str]) -> bool:
    if command[0] in {"python", "python3"}:
        if len(command) < 2:
            return False
        if command[1] == "-m":
            if len(command) < 3 or not re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)*", command[2]):
                return False
            module = root / command[2].replace(".", "/")
            return module.with_suffix(".py").is_file() or (module / "__main__.py").is_file()
        target = root / command[1]
    elif command[0] == "bash":
        if len(command) < 2:
            return False
        target = root / command[1]
    else:
        target = root / command[0]
        if not os.access(target, os.X_OK):
            return False
    return target.resolve().is_relative_to(root.resolve()) and target.is_file()


def _suite_nodes(body: list[ast.stmt], prefix: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    if any(isinstance(node, ast.Assign) and ast.unparse(node) == "__test__ = False" for node in body):
        return {}
    result = {}
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            result[f"{prefix}::{node.name}"] = node
        if isinstance(node, ast.ClassDef) and any(map(_is_feature, node.decorator_list)):
            raise ValueError(f"{prefix}::{node.name}: feature marker belongs on test functions")
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            if not any(
                isinstance(item, ast.FunctionDef) and item.name in {"__init__", "__new__"} for item in node.body
            ):
                result.update(_suite_nodes(node.body, f"{prefix}::{node.name}"))
    return result


def _require(entry: dict, key: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{entry.get('id') or 'feature'}: requires {key}")
    return value


def _nodes(entry: dict, name: str) -> list[str]:
    nodes = entry.get("tests", [])
    if not isinstance(nodes, list) or not all(isinstance(node, str) and node.strip() for node in nodes):
        raise ValueError(f"{name}: tests must be a list of test node ids")
    if "behaviour_test" in entry:
        nodes = [*nodes, _require(entry, "behaviour_test")]
    if not nodes:
        raise ValueError(f"{name}: requires tests")
    return [*nodes, *(node for field in PROTECTION_TESTS for node in _protection_nodes(entry, name, field))]


def _protection_nodes(entry: Any, name: str, field: str) -> list[str]:
    if field not in entry:
        return []
    listed: Any = entry[field]
    nodes: list[object] = [*listed] if isinstance(listed, list) else []
    if not nodes or not all(isinstance(n, str) and n.strip() for n in nodes):
        raise ValueError(f"{name}: {field} must be a nonempty list of test node ids")
    return [str(n) for n in nodes]


def _behaviour_test(node_id: str, name: str, tests: dict[str, str | None]) -> None:
    if node_id not in tests:
        raise ValueError(f"{name}: missing behaviour test {node_id}")
    if tests[node_id] != name:
        raise ValueError(f"{name}: behaviour test requires matching feature marker")


def _provenance(entry: dict, name: str, origin: str) -> None:
    if origin == "operator":
        _require(entry, "operator_words")
    if origin == "operator" or "ordered_at" in entry:
        ordered_at = _require(entry, "ordered_at")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", ordered_at):
            raise ValueError(f"{name}: invalid ordered_at")
        try:
            datetime.date.fromisoformat(ordered_at)
        except ValueError as error:
            raise ValueError(f"{name}: invalid ordered_at") from error
    if origin != "inventory" or "ledger_item" in entry or "ordered_at" in entry:
        if not re.fullmatch(LEDGER_ITEM, _require(entry, "ledger_item")):
            raise ValueError(f"{name}: invalid ledger_item")


def _live_check(entry: dict, root: Path, name: str) -> None:
    command = entry.get("live_check")
    if not isinstance(command, list) or not command or not all(isinstance(arg, str) and arg for arg in command):
        raise ValueError(f"{name}: requires live_check argument list")
    if not _live_target(root, command):
        raise ValueError(f"{name}: missing live check {command}")


def _entry(
    entry: dict, root: Path, feature_rules: set[str], declared: set[str], tests: dict[str, str | None]
) -> list[str]:
    name = _require(entry, "id")
    _require(entry, "behaviour")
    _require(entry, "seam")
    origin = entry.get("origin")
    if origin not in ORIGINS:
        raise ValueError(f"{name}: origin must be one of {', '.join(ORIGINS)}")
    _provenance(entry, name, origin)
    if origin == "operator" or "semgrep_rule" in entry:
        if _require(entry, "semgrep_rule") not in feature_rules:
            raise ValueError(f"{name}: missing rule {entry['semgrep_rule']}")
    for rule in entry.get("rules", []):
        if rule not in declared:
            raise ValueError(f"{name}: missing rule {rule}")
    if origin == "operator" or "live_check" in entry:
        _live_check(entry, root, name)
    nodes = _nodes(entry, name)
    for node_id in nodes:
        _behaviour_test(node_id, name, tests)
    return nodes


def _rule_coverage(rules: set[str], owned: set[str], unmapped: object) -> None:
    if not isinstance(unmapped, list) or not all(isinstance(rule, str) for rule in unmapped):
        raise ValueError("unmapped_rules must be a list of rule ids")
    if stale := sorted((set(unmapped) & owned) | (set(unmapped) - rules)):
        raise ValueError(f"remove mapped or deleted rules from unmapped_rules: {stale}")
    if missing := sorted(rules - owned - set(unmapped)):
        raise ValueError(f"unmapped rule: {missing}")


def _disabled(root: Path, nodes: set[str]) -> None:
    modules = tuple(sorted({node.split("::")[0] for node in nodes}))
    measured = locked_tests.measure(root, modules, frozenset(nodes))
    if disabled := sorted(node for node in nodes if measured[node]["disabled"]):
        raise ValueError(f"mapped test is skipped, xfailed or returns early: {disabled}")


def _retired(data: dict, ids: set[str]) -> set[str]:
    records = data.get("retired", [])
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        raise ValueError("retired must be a list of records")
    retired = set()
    for record in records:
        name = _require(record, "id")
        _require(record, "reason")
        if not re.fullmatch(LEDGER_ITEM, _require(record, "ledger_item")):
            raise ValueError(f"{name}: invalid retired ledger_item")
        if name in retired:
            raise ValueError(f"duplicate retired feature {name}")
        retired.add(name)
    if reused := sorted(retired & ids):
        raise ValueError(f"retired feature id reused: {reused}")
    return retired


def _against_base(base: Path, ids: set[str], retired: set[str]) -> None:
    if not base.is_file():
        return
    data = load(base)
    base_ids = {entry["id"] for entry in data["features"]}
    if removed := sorted(base_ids - ids - retired):
        raise ValueError(f"removed feature needs a retired record: {removed}")
    if dropped := sorted({record["id"] for record in data.get("retired", [])} - retired):
        raise ValueError(f"retired record removed: {dropped}")


def _serialized_entries(map_path: Path) -> dict[str, tuple[dict[str, Any], str, bool]]:
    text = map_path.read_bytes().decode()
    first = _token(text, 0)
    data = _DECODER.raw_decode(text, first)[0]
    start, _ = dict(zip(data, _spans(text, first, len(data))))["features"]
    entries = {
        entry["id"]: (entry, text[begin:end], False)
        for entry, (begin, end) in zip(data["features"], _spans(text, start, len(data["features"])))
    }
    if data.get("fragments"):
        for path in sorted(map_path.with_suffix(".d").glob("*.json")):
            raw = path.read_bytes().decode()
            begin = _token(raw, 0)
            entry, _ = _DECODER.raw_decode(raw, begin)
            entries[entry["id"]] = (entry, raw, True)
    return entries


def _serialization_churn(map_path: Path, base: Path) -> None:
    if not base.is_file():
        return
    previous = _serialized_entries(base)
    changed = list[str]()
    for name, (entry, raw, fragment) in _serialized_entries(map_path).items():
        if name not in previous:
            continue
        original_entry, original_raw, original_fragment = previous[name]
        if fragment != original_fragment:
            raw, original_raw = raw.strip(), original_raw.strip()
        if entry == original_entry and raw != original_raw:
            changed.append(name)
    if changed:
        raise ValueError(f"feature map serialization churn in unchanged entries: {sorted(changed)}")


def validate(root: Path, map_path: Path, base: Path | None = None) -> int:
    data = load(map_path)
    entries = data["features"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("features must be a nonempty list")
    rules, tests = _rules(root), _tests(root)
    declared = rules.union(_rule_ids(root / ".semgrep-incidents"))
    ids, owned_tests = set(), set()
    for entry in entries:
        owned_tests.update(_entry(entry, root, rules, declared, tests))
        if entry["id"] in ids:
            raise ValueError(f"duplicate feature {entry['id']}")
        ids.add(entry["id"])
    _rule_coverage(
        rules, {entry["semgrep_rule"] for entry in entries if "semgrep_rule" in entry}, data.get("unmapped_rules", [])
    )
    if missing := {node_id for node_id, feature in tests.items() if feature is not None} - owned_tests:
        raise ValueError(f"unmapped feature test: {sorted(missing)}")
    _disabled(root, owned_tests)
    retired = _retired(data, ids)
    if base is not None:
        _against_base(base, ids, retired)
        _serialization_churn(map_path, base)
    return len(entries)


def _marked_in(root: Path, names: Iterable[str]) -> dict[str, str | None]:
    tests: dict[str, str | None] = {}
    for name in names:
        if (root / name).is_file():
            tests.update(_marked(root, name))
    return tests


def check_files(root: Path, map_path: Path, names: list[str]) -> int:
    """Give the verdicts ``validate`` gives on the tests of the named test files, reading only those files and the map.

    A named file that no longer exists holds no tests. Return the number of tests the files hold.
    """
    tests = _marked_in(root, names)
    owned: set[str] = set()
    for entry in load(map_path)["features"]:
        feature = _require(entry, "id")
        for node_id in _nodes(entry, feature):
            owned.add(node_id)
            if node_id.partition("::")[0] in names:
                _behaviour_test(node_id, feature, tests)
    if missing := sorted(node_id for node_id, marker in tests.items() if marker is not None and node_id not in owned):
        raise ValueError(f"unmapped feature test: {missing}")
    _disabled(root, owned & tests.keys())
    return len(tests)


def check_released(map_path: Path, released: Path) -> int:
    """Give the verdicts ``validate`` gives against the released map, reading the two maps and no test file.

    Return the number of features the map holds.
    """
    data = load(map_path)
    ids = {_require(entry, "id") for entry in data["features"]}
    _against_base(released, ids, _retired(data, ids))
    _serialization_churn(map_path, released)
    return len(ids)


def check_rule_ownership(root: Path, map_path: Path) -> int:
    data = load(map_path)
    rules = _rules(root)
    owned = {entry["semgrep_rule"] for entry in data["features"] if "semgrep_rule" in entry}
    _rule_coverage(rules, owned, data.get("unmapped_rules", []))
    return len(rules)


def check_changed(root: Path, map_path: Path, base: Path) -> int:
    """Give the verdicts ``validate`` gives on each entry the base map lacks or holds otherwise, reading only the test
    files those entries name. A feature rule such an entry lists must be the ``semgrep_rule`` of an entry or stand in
    ``unmapped_rules``. Return the number of entries checked."""
    held = {entry["id"]: entry for entry in load(base)["features"]} if base.is_file() else {}
    data = load(map_path)
    entries = [entry for entry in data["features"] if held.get(_require(entry, "id")) != entry]
    named = {node_id.partition("::")[0] for entry in entries for node_id in _nodes(entry, entry["id"])}
    tests = _marked_in(root, sorted(filter(is_test_file, named)))
    rules = _rules(root)
    incidents = _rule_ids(root / ".semgrep-incidents") if any("rules" in entry for entry in entries) else []
    for entry in entries:
        _entry(entry, root, rules, rules.union(incidents), tests)
    owned = {entry["semgrep_rule"] for entry in data["features"] if "semgrep_rule" in entry}
    listed = {rule for entry in entries for rule in entry.get("rules", [])} & rules
    if missing := sorted(listed - owned - set(data.get("unmapped_rules", []))):
        raise ValueError(f"unmapped rule: {missing}")
    return len(entries)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--base", type=Path)
    parser.add_argument("--record")
    parser.add_argument("--files", nargs="+")
    parser.add_argument("--released", type=Path)
    parser.add_argument("--changed", type=Path)
    parser.add_argument("--rule-ownership", action="store_true")
    args = parser.parse_args()
    if args.record:
        print(entry_path(Path("feature-map.json"), args.record).as_posix())
        return
    if args.rule_ownership:
        count = check_rule_ownership(args.root, args.root / "feature-map.json")
        print(f"Feature rule ownership: {count} rules covered")
        return
    if args.files:
        root = Path(args.root)
        names = sorted({Path(os.path.relpath(root / Path(name), root)).as_posix() for name in args.files})
        count = check_files(root, root / "feature-map.json", names)
        print(f"Feature markers: {count} tests in {len(names)} test files match the feature map")
        return
    if args.released:
        count = check_released(args.root / "feature-map.json", args.released / "feature-map.json")
        print(f"Released feature map: {count} features keep what the release holds")
        return
    if args.changed:
        count = check_changed(args.root, args.root / "feature-map.json", args.changed / "feature-map.json")
        print(f"Changed feature entries: {count} entries pass the entry checks")
        return
    base = args.base / "feature-map.json" if args.base else None
    count = validate(args.root, args.root / "feature-map.json", base)
    print(f"Feature map: {count} features, all rule, test and live check links exist")


if __name__ == "__main__":
    main()
