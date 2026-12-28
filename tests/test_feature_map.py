import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from scripts import feature_map


@pytest.fixture
def mapped_repo(tmp_path):
    rules = tmp_path / ".semgrep/features"
    rules.mkdir(parents=True)
    (rules / "login.yml").write_text("rules:\n  - id: feature-login\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_login.py").write_text(
        'import pytest\n@pytest.mark.feature("login")\ndef test_shared():\n    assert True\n'
    )
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "live.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    entry = {
        "id": "login",
        "origin": "operator",
        "seam": "The front door launch command",
        "operator_words": "All front doors use the same stored login.",
        "ordered_at": "2026-10-25",
        "ledger_item": "ledger:doctor/tasks/t1",
        "behaviour": "All front doors share the preferred stored login.",
        "semgrep_rule": "feature-login",
        "behaviour_test": "tests/test_login.py::test_shared",
        "live_check": ["bash", "scripts/live.sh"],
    }
    path = tmp_path / "feature-map.json"
    path.write_text(json.dumps({"features": [entry]}))
    return tmp_path, path, entry


def _rewrite(path, *entries):
    path.write_text(json.dumps({"features": list(entries)}))


def _outside_operator(origin, **fields):
    return {
        "id": "login",
        "origin": origin,
        "ledger_item": "ledger:rig/tasks/rpin1",
        "behaviour": "Front doors share a login.",
        "seam": "launch",
        "tests": ["tests/test_login.py::test_shared"],
        **fields,
    }


def test_complete_feature_map_passes(mapped_repo):
    root, path, _ = mapped_repo
    assert feature_map.validate(root, path) == 1


def test_missing_behaviour_test_fails_with_the_feature_name(mapped_repo):
    root, path, entry = mapped_repo
    entry["behaviour_test"] = "tests/test_login.py::test_missing"
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="login.*missing behaviour test"):
        feature_map.validate(root, path)


@pytest.mark.parametrize(
    ("field", "message"),
    [
        ("id", "^feature: requires id$"),
        ("origin", "^login: origin must be one of operator, regression, inventory$"),
        ("seam", "^login: requires seam$"),
        ("operator_words", "^login: requires operator_words$"),
        ("ordered_at", "^login: requires ordered_at$"),
        ("ledger_item", "^login: requires ledger_item$"),
        ("behaviour", "^login: requires behaviour$"),
        ("semgrep_rule", "^login: requires semgrep_rule$"),
        ("behaviour_test", "^login: requires tests$"),
        ("live_check", "^login: requires live_check argument list$"),
    ],
)
def test_every_link_and_operator_provenance_is_required(mapped_repo, field, message):
    root, path, entry = mapped_repo
    del entry[field]
    _rewrite(path, entry)
    with pytest.raises(ValueError, match=message):
        feature_map.validate(root, path)


@pytest.mark.parametrize("words", ["", "   ", None, 17])
def test_a_feature_without_operator_words_is_rejected(mapped_repo, words):
    root, path, entry = mapped_repo
    entry["operator_words"] = words
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="operator_words"):
        feature_map.validate(root, path)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("ordered_at", "2026-02-30", "ordered_at"),
        ("ordered_at", "tomorrow", "ordered_at"),
        ("ledger_item", "agent memory", "ledger_item"),
        ("semgrep_rule", "feature-missing", "missing rule"),
        ("behaviour_test", "tests/gone.py::test_shared", "missing behaviour test"),
        ("live_check", ["bash", "scripts/gone.sh"], "missing live check"),
        ("live_check", ["python", "-m", "scripts.gone"], "missing live check"),
        ("live_check", ["python", "scripts/gone.py"], "missing live check"),
        ("live_check", ["made-up-check"], "missing live check"),
        ("live_check", "bash scripts/live.sh", "live_check"),
        ("live_check", [], "live_check"),
        ("live_check", ["bash", "../outside.sh"], "live check"),
    ],
)
def test_dangling_or_invalid_references_fail(mapped_repo, field, value, message):
    root, path, entry = mapped_repo
    entry[field] = value
    _rewrite(path, entry)
    with pytest.raises(ValueError, match=message):
        feature_map.validate(root, path)


def test_duplicate_feature_ids_fail(mapped_repo):
    root, path, entry = mapped_repo
    _rewrite(path, entry, entry)
    with pytest.raises(ValueError, match="^duplicate feature login$"):
        feature_map.validate(root, path)


def test_an_unmapped_feature_rule_fails_unless_the_map_lists_it(mapped_repo):
    root, path, entry = mapped_repo
    (root / ".semgrep/features/other.yaml").write_text("rules:\n  - id: feature-orphan\n  - id: feature-stray\n")
    with pytest.raises(ValueError, match=r"^unmapped rule: \['feature-orphan', 'feature-stray'\]$"):
        feature_map.validate(root, path)
    path.write_text(json.dumps({"features": [entry], "unmapped_rules": ["feature-orphan", "feature-stray"]}))
    assert feature_map.validate(root, path) == 1


@pytest.mark.parametrize("unmapped", [["feature-login"], ["feature-gone"], ["feature-gone", "feature-login"]])
def test_mapped_or_deleted_rules_must_leave_the_unmapped_list(mapped_repo, unmapped):
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "unmapped_rules": unmapped}))
    with pytest.raises(
        ValueError, match=rf"^remove mapped or deleted rules from unmapped_rules: {re.escape(str(sorted(unmapped)))}$"
    ):
        feature_map.validate(root, path)


@pytest.mark.parametrize("unmapped", ["feature-login", [17], {"feature-login": 1}])
def test_unmapped_rules_must_be_a_list_of_rule_ids(mapped_repo, unmapped):
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "unmapped_rules": unmapped}))
    with pytest.raises(ValueError, match="^unmapped_rules must be a list of rule ids$"):
        feature_map.validate(root, path)


def test_an_unmapped_feature_test_fails(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_orphan.py").write_text(
        'import pytest\n@pytest.mark.feature("orphan")\ndef test_other():\n    assert True\n'
    )
    with pytest.raises(ValueError, match=r"^unmapped feature test: \['tests/test_orphan.py::test_other'\]$"):
        feature_map.validate(root, path)


def test_a_marked_test_no_entry_lists_is_unmapped(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_more.py").write_text('import pytest\n@pytest.mark.feature("login")\ndef test_a():\n    pass\n')
    with pytest.raises(ValueError, match=r"^unmapped feature test: \['tests/test_more.py::test_a'\]$"):
        feature_map.validate(root, path)


def test_referenced_test_must_carry_matching_feature_metadata(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_login.py").write_text("def test_shared():\n    assert True\n")
    with pytest.raises(ValueError, match="^login: behaviour test requires matching feature marker$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("origin", ["", "operators", None, "incident"])
def test_an_unknown_origin_fails(mapped_repo, origin):
    root, path, entry = mapped_repo
    _rewrite(path, {**entry, "origin": origin})
    with pytest.raises(ValueError, match="^login: origin must be one of operator, regression, inventory$"):
        feature_map.validate(root, path)


def test_an_inventory_entry_needs_only_its_behaviour_seam_and_tests(mapped_repo):
    root, path, _ = mapped_repo
    (root / ".semgrep/features/login.yml").unlink()
    entry = _outside_operator("inventory")
    del entry["ledger_item"]
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def test_a_regression_with_its_incident_passes_without_rule_or_live_check(mapped_repo):
    root, path, _ = mapped_repo
    (root / ".semgrep/features/login.yml").unlink()
    _rewrite(path, _outside_operator("regression"))
    assert feature_map.validate(root, path) == 1


@pytest.mark.parametrize("ledger_item", [None, "", "agent memory"])
def test_a_regression_needs_the_ledger_item_of_its_incident(mapped_repo, ledger_item):
    root, path, _ = mapped_repo
    entry = _outside_operator("regression", ledger_item=ledger_item)
    if ledger_item is None:
        del entry["ledger_item"]
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="^login: (requires|invalid) ledger_item$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("origin", ["regression", "inventory"])
@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("semgrep_rule", "feature-missing", "^login: missing rule feature-missing$"),
        ("semgrep_rule", "", "^login: requires semgrep_rule$"),
        ("live_check", ["bash", "scripts/gone.sh"], "^login: missing live check"),
        ("live_check", "bash scripts/live.sh", "^login: requires live_check argument list$"),
        ("ledger_item", "agent memory", "^login: invalid ledger_item$"),
    ],
)
def test_optional_links_outside_operator_are_checked_when_present(mapped_repo, origin, field, value, message):
    root, path, _ = mapped_repo
    _rewrite(path, _outside_operator(origin, **{field: value}))
    with pytest.raises(ValueError, match=message):
        feature_map.validate(root, path)


@pytest.mark.parametrize("origin", ["regression", "inventory"])
def test_present_rule_and_live_check_pass_outside_operator(mapped_repo, origin):
    root, path, _ = mapped_repo
    entry = _outside_operator(origin, semgrep_rule="feature-login", live_check=["bash", "scripts/live.sh"])
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def _incident_rules(root: Path) -> None:
    incidents = root / ".semgrep-incidents"
    incidents.mkdir()
    (incidents / "outage.yml").write_text("rules:\n  - id: outage-first\n  - id: outage-second\n")
    (incidents / "outage.test.yaml").write_text("rules:\n  - id: outage-fixture\n")


@pytest.mark.parametrize("named", [[], ["outage-first"], ["outage-second"], ["outage-first", "feature-login"]])
def test_rules_naming_declared_incident_or_feature_rules_pass(
    mapped_repo: tuple[Path, Path, dict[str, object]], named: list[str]
) -> None:
    root, path, entry = mapped_repo
    _incident_rules(root)
    entry["rules"] = named
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


@pytest.mark.parametrize("missing", ["outage-gone", "outage-fixture"])
def test_a_rules_name_no_rule_declares_fails(mapped_repo: tuple[Path, Path, dict[str, object]], missing: str) -> None:
    root, path, entry = mapped_repo
    _incident_rules(root)
    entry["rules"] = ["outage-first", missing]
    _rewrite(path, entry)
    with pytest.raises(ValueError, match=f"^login: missing rule {missing}$"):
        feature_map.validate(root, path)


def test_semgrep_rule_names_only_feature_rules(mapped_repo: tuple[Path, Path, dict[str, object]]) -> None:
    root, path, entry = mapped_repo
    _incident_rules(root)
    entry["semgrep_rule"] = "outage-first"
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="^login: missing rule outage-first$"):
        feature_map.validate(root, path)


def test_every_listed_test_must_exist_and_carry_the_marker(mapped_repo):
    root, path, entry = mapped_repo
    (root / "tests/test_more.py").write_text(
        'import pytest\n@pytest.mark.feature("login")\ndef test_a():\n    pass\ndef test_b():\n    pass\n'
    )
    _rewrite(path, {**entry, "tests": ["tests/test_more.py::test_a"]})
    assert feature_map.validate(root, path) == 1
    _rewrite(path, {**entry, "tests": ["tests/test_more.py::test_a", "tests/test_more.py::test_b"]})
    with pytest.raises(ValueError, match="^login: behaviour test requires matching feature marker$"):
        feature_map.validate(root, path)
    _rewrite(path, {**entry, "tests": ["tests/test_more.py::test_gone"]})
    with pytest.raises(ValueError, match="^login: missing behaviour test tests/test_more.py::test_gone$"):
        feature_map.validate(root, path)


def test_tests_alone_replace_the_single_behaviour_test(mapped_repo):
    root, path, entry = mapped_repo
    del entry["behaviour_test"]
    _rewrite(path, {**entry, "tests": ["tests/test_login.py::test_shared"]})
    assert feature_map.validate(root, path) == 1


@pytest.mark.parametrize("tests", ["tests/test_login.py::test_shared", [""], ["  "], [17], {"a": 1}])
def test_tests_must_be_a_list_of_node_ids(mapped_repo, tests):
    root, path, entry = mapped_repo
    _rewrite(path, {**entry, "tests": tests})
    with pytest.raises(ValueError, match="^login: tests must be a list of test node ids$"):
        feature_map.validate(root, path)


def test_an_empty_test_list_fails(mapped_repo):
    root, path, entry = mapped_repo
    del entry["behaviour_test"]
    _rewrite(path, {**entry, "tests": []})
    with pytest.raises(ValueError, match="^login: requires tests$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("command", [["python", "-m", "scripts.live"], ["python3", "scripts/live.py"]])
def test_python_live_targets_are_resolved_inside_the_repo(mapped_repo, command):
    root, path, entry = mapped_repo
    (root / "scripts/live.py").write_text("print('ok')\n")
    entry["live_check"] = command
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def test_class_test_nodes_are_resolved(mapped_repo):
    root, path, entry = mapped_repo
    (root / "tests/test_login.py").write_text(
        'import pytest\nclass TestLogin:\n    @pytest.mark.feature("login")\n'
        "    def test_shared(self):\n        assert True\n"
    )
    entry["behaviour_test"] = "tests/test_login.py::TestLogin::test_shared"
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


@pytest.mark.parametrize(
    "source",
    [
        'class Helper:\n    @pytest.mark.feature("login")\n    def test_shared(self):\n        pass\n',
        'class TestLogin:\n    def __init__(self):\n        pass\n    @pytest.mark.feature("login")\n    def test_shared(self):\n        pass\n',
        'class TestLogin:\n    __test__ = False\n    @pytest.mark.feature("login")\n    def test_shared(self):\n        pass\n',
        '__test__ = False\n@pytest.mark.feature("login")\ndef test_shared():\n    pass\n',
    ],
)
def test_noncollectable_ast_names_are_not_suite_tests(mapped_repo, source):
    root, path, entry = mapped_repo
    (root / "tests/test_login.py").write_text("import pytest\n" + source)
    if source.startswith("class"):
        entry["behaviour_test"] = "tests/test_login.py::" + source.split()[1].rstrip(":") + "::test_shared"
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="missing behaviour test"):
        feature_map.validate(root, path)


def test_suffix_named_feature_tests_cannot_escape_ownership(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/login_test.py").write_text(
        'import pytest\n@pytest.mark.feature("orphan")\ndef test_other():\n    pass\n'
    )
    with pytest.raises(ValueError, match="unmapped feature test.*login_test.py::test_other"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("explicit_root", [False, True])
def test_cli_reports_the_complete_validated_feature_count(mapped_repo, monkeypatch, capsys, explicit_root):
    root, _, _ = mapped_repo
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["feature-map", *(["--root", str(root)] if explicit_root else [])])
    feature_map.main()
    assert capsys.readouterr().out == "Feature map: 1 features, all rule, test and live check links exist\n"


@pytest.mark.feature("prepush-rule-ownership")
@pytest.mark.parametrize("ownership", ["owned", "unmapped", "unowned"])
def test_focused_rule_ownership_cli_reuses_ci_policy_without_scanning_tests(
    mapped_repo: tuple[Path, Path, dict],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    ownership: str,
) -> None:
    root, path, entry = mapped_repo
    if ownership != "owned":
        entry.pop("semgrep_rule")
        path.write_text(
            json.dumps({"features": [entry], "unmapped_rules": ["feature-login"] if ownership == "unmapped" else []})
        )
    monkeypatch.setattr(feature_map, "_tests", lambda root: pytest.fail("ownership must not scan tests"))
    monkeypatch.setattr(sys, "argv", ["feature-map", "--root", str(root), "--rule-ownership"])
    if ownership == "unowned":
        with pytest.raises(ValueError, match=r"^unmapped rule: \['feature-login'\]$"):
            feature_map.main()
    else:
        feature_map.main()
        assert capsys.readouterr().out == "Feature rule ownership: 1 rules covered\n"


@pytest.mark.feature("prepush-rule-ownership")
@pytest.mark.parametrize("unmapped", [["feature-login"], ["feature-gone"], "feature-login"])
def test_focused_rule_ownership_preserves_ci_exclusion_errors(
    mapped_repo: tuple[Path, Path, dict], unmapped: object
) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "unmapped_rules": unmapped}))
    with pytest.raises(ValueError) as full:
        feature_map.validate(root, path)
    with pytest.raises(ValueError) as focused:
        feature_map.check_rule_ownership(root, path)
    assert str(focused.value) == str(full.value)


def test_duplicate_rule_ids_cannot_hide_a_rule(mapped_repo):
    root, path, _ = mapped_repo
    (root / ".semgrep/features/copy.yml").write_text("rules:\n  - id: feature-login\n")
    with pytest.raises(ValueError, match="^duplicate feature rule id$"):
        feature_map.validate(root, path)


def test_duplicate_rule_ids_inside_one_rule_file_fail(mapped_repo: tuple[Path, Path, dict[str, object]]) -> None:
    root, path, _ = mapped_repo
    (root / ".semgrep/features/login.yml").write_text("rules:\n  - id: feature-login\n  - id: feature-login\n")
    with pytest.raises(ValueError, match="^duplicate feature rule id$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("entries", [[], "features"])
def test_feature_map_requires_an_entry_list(mapped_repo, entries):
    root, path, _ = mapped_repo
    path.write_text(json.dumps({"features": entries}))
    with pytest.raises(ValueError, match="^features must be a nonempty list$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize(
    "command",
    [
        ["bash"],
        ["python"],
        ["python", "-m"],
        ["python", "-m", "../foreign"],
        ["python", "-m", "scripts.missing"],
        [None],
        ["bash", ""],
    ],
)
def test_live_check_must_identify_a_repository_command(mapped_repo, command):
    root, path, entry = mapped_repo
    entry["live_check"] = command
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="live.check"):
        feature_map.validate(root, path)


def test_executable_repo_script_can_be_a_live_check(mapped_repo):
    root, path, entry = mapped_repo
    script = root / "scripts/live.sh"
    script.chmod(0o755)
    entry["live_check"] = ["./scripts/live.sh"]
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1
    script.chmod(0o644)
    with pytest.raises(ValueError, match="missing live check"):
        feature_map.validate(root, path)


def test_python_package_entry_point_can_be_a_live_check(mapped_repo):
    root, path, entry = mapped_repo
    package = root / "scripts/live"
    package.mkdir()
    (package / "__main__.py").write_text("print('ok')\n")
    entry["live_check"] = ["python3", "-m", "scripts.live"]
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def test_only_rule_documents_are_discovered_alongside_nested_fixtures(mapped_repo):
    root, path, _ = mapped_repo
    rules = root / ".semgrep/features"
    nested = rules / "nested"
    nested.mkdir()
    (rules / "README.md").write_text("Feature rules and fixtures")
    (nested / "login.test.yaml").write_text("example: regression\n---\nexample: passing\n")
    (nested / "login.test.yml").write_text("example: regression\n---\nexample: passing\n")
    assert feature_map.validate(root, path) == 1


def test_other_pytest_decorators_are_not_feature_metadata(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_login.py").write_text(
        'import pytest\n@pytest.mark.feature("login")\n@pytest.mark.parametrize("value", [1])\n'
        "@pytest.mark.unit\ndef test_shared(value):\n    assert value\n"
    )
    assert feature_map.validate(root, path) == 1


def test_uppercase_python_module_names_are_valid_live_targets(mapped_repo):
    root, path, entry = mapped_repo
    (root / "scripts/Live.py").write_text("print('ok')\n")
    entry["live_check"] = ["python", "-m", "scripts.Live"]
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def test_non_string_live_arguments_cannot_enter_the_doctor_command(mapped_repo):
    root, path, entry = mapped_repo
    entry["live_check"] = ["bash", 42]
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="live_check"):
        feature_map.validate(root, path)


def test_nested_suite_classes_keep_the_full_test_node_id(mapped_repo):
    root, path, entry = mapped_repo
    (root / "tests/test_login.py").write_text(
        "import pytest\nclass TestOuter:\n    class TestInner:\n"
        '        @pytest.mark.feature("login")\n        async def test_shared(self):\n            pass\n'
    )
    entry["behaviour_test"] = "tests/test_login.py::TestOuter::TestInner::test_shared"
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def test_support_modules_and_constants_do_not_hide_feature_tests(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/aaa_support.py").write_text("VALUE = 1\n")
    source = root / "tests/test_login.py"
    source.write_text("VALUE = 1\n" + source.read_text())
    assert feature_map.validate(root, path) == 1


def test_a_suffix_named_suite_node_can_be_mapped(mapped_repo):
    root, path, entry = mapped_repo
    (root / "tests/test_login.py").rename(root / "tests/login_test.py")
    entry["behaviour_test"] = "tests/login_test.py::test_shared"
    _rewrite(path, entry)
    assert feature_map.validate(root, path) == 1


def test_a_class_with_new_is_not_a_suite_test(mapped_repo):
    root, path, entry = mapped_repo
    (root / "tests/test_login.py").write_text(
        "import pytest\nclass TestLogin:\n    def __new__(cls):\n        pass\n"
        '    @pytest.mark.feature("login")\n    def test_shared(self):\n        pass\n'
    )
    entry["behaviour_test"] = "tests/test_login.py::TestLogin::test_shared"
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="missing behaviour test"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("marker", ["None", "17", '""', '"  "'])
def test_a_feature_marker_cannot_discard_its_ownership(mapped_repo, marker):
    root, path, _ = mapped_repo
    (root / "tests/test_orphan.py").write_text(
        f"import pytest\n@pytest.mark.feature({marker})\ndef test_other():\n    pass\n"
    )
    with pytest.raises(ValueError, match="feature marker requires an id"):
        feature_map.validate(root, path)


def test_unmarked_suite_tests_do_not_need_feature_entries(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_unrelated.py").write_text("def test_other():\n    pass\n")
    assert feature_map.validate(root, path) == 1


def test_the_disabled_check_measures_only_mapped_tests(
    mapped_repo: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, _ = mapped_repo
    (root / "tests/test_login.py").write_text(
        (root / "tests/test_login.py").read_text() + "\n\ndef test_unmapped():\n    assert True\n"
    )
    measure = feature_map.locked_tests.measure
    seen: list[dict] = []

    def recorded(tree: Path, modules: tuple[str, ...], wanted: frozenset[str] | None = None) -> dict[str, dict]:
        result = measure(tree, modules, wanted)
        seen.append(result)
        return result

    monkeypatch.setattr(feature_map.locked_tests, "measure", recorded)
    assert feature_map.validate(root, path) == 1
    assert "tests/test_login.py::test_unmapped" not in seen[0]


@pytest.mark.timeout(150)
def test_the_repository_feature_map_is_valid() -> None:
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))}
    result = subprocess.run(
        [sys.executable, "-m", "scripts.feature_map", "--root", str(root)],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=140,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"Feature map: [1-9]\d* features, all rule, test and live check links exist\n", result.stdout)


def test_the_repository_unmapped_rule_list_only_shrinks():
    root = Path(__file__).resolve().parents[1]
    unmapped = json.loads((root / "feature-map.json").read_text()).get("unmapped_rules", [])
    assert set(unmapped) <= {
        "feature-front-door-no-token",
        "feature-front-door-route-check",
        "feature-front-door-runtime-check",
        "feature-stale-nudge-in-tick",
        "feature-stale-nudge-recorded",
    }


def test_every_feature_marker_on_a_test_needs_a_literal_id(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_login.py").write_text(
        'import pytest\nLOGIN = "login"\n@pytest.mark.feature("login")\n@pytest.mark.feature(LOGIN)\n'
        "def test_shared():\n    pass\n"
    )
    with pytest.raises(ValueError, match="^tests/test_login.py::test_shared: feature marker requires an id$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("ordered_at", ["20261025", "2026-10-25x", " 2026-10-25"])
def test_ordered_at_takes_only_the_dashed_date_form(mapped_repo, ordered_at):
    root, path, entry = mapped_repo
    _rewrite(path, {**entry, "ordered_at": ordered_at})
    with pytest.raises(ValueError, match="^login: invalid ordered_at$"):
        feature_map.validate(root, path)


def test_an_order_date_outside_operator_needs_its_ledger_item(mapped_repo):
    root, path, _ = mapped_repo
    (root / ".semgrep/features/login.yml").unlink()
    entry = _outside_operator("inventory", ordered_at="2026-10-25")
    del entry["ledger_item"]
    _rewrite(path, entry)
    with pytest.raises(ValueError, match="^login: requires ledger_item$"):
        feature_map.validate(root, path)
    _rewrite(path, _outside_operator("inventory", ordered_at="2026-02-30"))
    with pytest.raises(ValueError, match="^login: invalid ordered_at$"):
        feature_map.validate(root, path)
    _rewrite(path, _outside_operator("inventory", ordered_at="2026-10-25"))
    assert feature_map.validate(root, path) == 1


@pytest.mark.parametrize(
    ("ledger_item", "valid"),
    [
        ("ledger:rig/phases/fmap", True),
        ("ledger:rig/comments/c-1", True),
        ("ledger:rig/chat/m_2", True),
        ("ledger:rig/tasks/t1 extra", False),
        ("see ledger:rig/tasks/t1", False),
        ("ledger:rig/notes/t1", False),
    ],
)
def test_ledger_items_take_the_whole_ledger_form(mapped_repo, ledger_item, valid):
    root, path, entry = mapped_repo
    _rewrite(path, {**entry, "ledger_item": ledger_item})
    if valid:
        assert feature_map.validate(root, path) == 1
    else:
        with pytest.raises(ValueError, match="^login: invalid ledger_item$"):
            feature_map.validate(root, path)


def test_a_live_check_outside_the_repository_fails_even_when_it_exists(mapped_repo):
    root, path, entry = mapped_repo
    (root.parent / "outside.sh").write_text("exit 0\n")
    _rewrite(path, {**entry, "live_check": ["bash", "../outside.sh"]})
    with pytest.raises(ValueError, match=r"^login: missing live check \['bash', '../outside.sh'\]$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize("marker", ["", "id='login'", "LOGIN", "'log' + 'in'"])
def test_a_feature_marker_needs_a_literal_id_argument(mapped_repo, marker):
    root, path, _ = mapped_repo
    (root / "tests/test_orphan.py").write_text(
        f"import pytest\nLOGIN = 'login'\n@pytest.mark.feature({marker})\ndef test_other():\n    pass\n"
    )
    with pytest.raises(ValueError, match="^tests/test_orphan.py::test_other: feature marker requires an id$"):
        feature_map.validate(root, path)


def test_a_feature_marker_on_a_class_is_refused(mapped_repo):
    root, path, _ = mapped_repo
    (root / "tests/test_orphan.py").write_text(
        'import pytest\n@pytest.mark.feature("login")\nclass TestOrphan:\n    def test_other(self):\n        pass\n'
    )
    with pytest.raises(
        ValueError, match="^tests/test_orphan.py::TestOrphan: feature marker belongs on test functions$"
    ):
        feature_map.validate(root, path)


def _gh(tmp_path, body):
    gh = tmp_path / "gh"
    gh.write_text(f"#!{sys.executable}\nimport json, sys\n{body}")
    gh.chmod(0o755)


def _live(tmp_path, *args):
    script = Path(__file__).resolve().parents[1] / "scripts/feature_checks/semgrep-feature-tests.sh"
    return subprocess.run(
        ["bash", str(script), *args],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=10,
    )


STEP = "Operator feature regressions and passing fixtures"


@pytest.mark.feature("semgrep-feature-tests")
@pytest.mark.parametrize(
    ("newer", "finished"),
    [([], True), (["skipped"], True), (["cancelled"], True), (["skipped"] * 60, True), (["skipped"], False)],
    ids=["normal-run", "after-a-skipped-attempt", "after-a-cancelled-run", "after-many", "only-a-skipped-attempt"],
)
def test_live_check_default_selects_the_latest_finished_gate_run_on_dev(
    tmp_path: Path, newer: list[str], finished: bool
) -> None:
    runs = [{"id": 200 + at, "run_attempt": 1, "conclusion": conclusion} for at, conclusion in enumerate(newer)]
    if finished:
        runs += [{"id": number, "run_attempt": 2, "conclusion": "success"} for number in (123, 122)]
    jobs = [{"conclusion": "success", "steps": [{"name": STEP, "conclusion": "success"}]}]
    _gh(
        tmp_path,
        "import subprocess\nfrom urllib.parse import parse_qsl\n"
        "path, _, query = sys.argv[2].partition('?')\nasked = dict(parse_qsl(query))\n"
        "root = 'repos/the-cloud-clockwork/agentihooks/actions'\n"
        "if path == f'{root}/workflows/test.yml/runs':\n"
        "    size = int(asked.pop('per_page'))\n"
        "    assert asked == {'event': 'workflow_dispatch', 'branch': 'dev', 'status': 'completed'}\n"
        f"    page = json.dumps({{'workflow_runs': {runs!r}[:size]}})\n"
        "    sys.exit(subprocess.run(['jq', '-r', sys.argv[sys.argv.index('--jq') + 1]], input=page, text=True).returncode)\n"
        "assert path == f'{root}/runs/123/jobs'\n"
        f"print(json.dumps({{'jobs': {jobs!r}}}))\n",
    )
    result = _live(tmp_path)
    assert (result.returncode, result.stdout.strip()) == ((0, "true") if finished else (5, "")), result.stderr
    assert ("No finished gate run on dev" in result.stderr) is not finished


@pytest.mark.parametrize(
    ("jobs", "success"),
    [
        ([{"conclusion": "success", "steps": [{"name": STEP, "conclusion": "success"}]}], True),
        ([], False),
        ([{"conclusion": "failure", "steps": [{"name": STEP, "conclusion": "success"}]}], False),
        ([{"conclusion": "success", "steps": [{"name": STEP, "conclusion": "skipped"}]}], False),
        ([{"conclusion": "success", "steps": [{"name": "Other check", "conclusion": "success"}]}], False),
    ],
)
def test_live_check_requires_the_deployed_feature_job_and_step(tmp_path, jobs, success):
    _gh(
        tmp_path,
        'assert sys.argv[1:] == ["api", "repos/the-cloud-clockwork/agentihooks/actions/runs/123/jobs?per_page=100", "--paginate"]\n'
        f"print({json.dumps(json.dumps({'jobs': jobs}))})\n",
    )
    result = _live(tmp_path, "123")
    assert (result.returncode == 0) is success, result.stderr


@pytest.mark.parametrize(
    "source",
    [
        '@pytest.mark.feature("login")\n@pytest.mark.skip(reason="later")\ndef test_shared():\n    assert True\n',
        '@pytest.mark.feature("login")\n@pytest.mark.skipif(True, reason="x")\ndef test_shared():\n    assert True\n',
        '@pytest.mark.feature("login")\n@pytest.mark.xfail\ndef test_shared():\n    assert True\n',
        '@pytest.mark.feature("login")\ndef test_shared():\n    pytest.importorskip("missing")\n    assert True\n',
        '@pytest.mark.feature("login")\ndef test_shared():\n    pytest.skip("later")\n',
        'pytestmark = pytest.mark.skip\n@pytest.mark.feature("login")\ndef test_shared():\n    assert True\n',
        'class TestLogin:\n    @pytest.mark.feature("login")\n    def test_shared(self):\n        self.skipTest("x")\n',
        '@pytest.mark.feature("login")\ndef test_shared():\n    return\n    assert True\n',
        '@pytest.mark.feature("login")\n@pytest.mark.parametrize("case", [])\n'
        "def test_shared(case):\n    assert case\n",
    ],
)
def test_a_disabled_mapped_test_fails(mapped_repo: tuple[Path, Path, dict], source: str) -> None:
    root, path, entry = mapped_repo
    node = "tests/test_login.py::" + ("TestLogin::test_shared" if "class" in source else "test_shared")
    _rewrite(path, {**entry, "behaviour_test": node})
    (root / "tests/test_login.py").write_text("import pytest\n" + source)
    with pytest.raises(ValueError, match=re.escape(f"mapped test is skipped, xfailed or returns early: ['{node}']")):
        feature_map.validate(root, path)
    enabled = '@pytest.mark.feature("login")\ndef test_shared(self=None):\n    assert True\n'
    if "class" in source:
        enabled = "class TestLogin:\n" + "".join(f"    {line}\n" for line in enabled.splitlines())
    (root / "tests/test_login.py").write_text("import pytest\n" + enabled)
    assert feature_map.validate(root, path) == 1


@pytest.mark.feature("prepush-feature-markers")
@pytest.mark.parametrize(
    "source",
    [
        'LOGIN = "login"\n@pytest.mark.feature(LOGIN)\ndef test_shared():\n    assert True\n',
        '@pytest.mark.feature("")\ndef test_shared():\n    assert True\n',
        '@pytest.mark.feature("login")\nclass TestLogin:\n    def test_shared(self):\n        assert True\n',
        '@pytest.mark.feature("other")\ndef test_shared():\n    assert True\n',
        '@pytest.mark.feature("login")\ndef test_moved():\n    assert True\n',
        '@pytest.mark.feature("login")\ndef test_shared():\n    assert True\n'
        '@pytest.mark.feature("login")\ndef test_extra():\n    assert True\n',
        '@pytest.mark.feature("login")\n@pytest.mark.skip\ndef test_shared():\n    assert True\n',
    ],
)
def test_the_file_check_refuses_a_test_file_with_the_verdict_of_the_full_validator(
    mapped_repo: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    root, path, _ = mapped_repo
    (root / "tests/test_login.py").write_text("import pytest\n" + source)
    with pytest.raises(ValueError) as full:
        feature_map.validate(root, path)
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--files", "tests/test_login.py"])

    with pytest.raises(ValueError) as files:
        feature_map.main()

    assert str(files.value) == str(full.value)


@pytest.mark.feature("prepush-feature-markers")
def test_the_file_check_passes_a_quoted_known_id_and_reads_only_the_named_files(
    mapped_repo: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, path, _ = mapped_repo
    login = root / "tests/test_login.py"
    login.write_text(login.read_text() + "@pytest.mark.skip\ndef test_later():\n    assert True\n")
    (root / "tests/test_other.py").write_text(
        'import pytest\nOTHER = "x"\n@pytest.mark.feature(OTHER)\ndef test_other():\n    assert True\n'
    )
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--files", "tests/test_login.py"])

    feature_map.main()

    assert capsys.readouterr().out == "Feature markers: 2 tests in 1 test files match the feature map\n"
    with pytest.raises(ValueError, match="^tests/test_other.py::test_other: feature marker requires an id$"):
        feature_map.validate(root, path)


@pytest.mark.feature("prepush-feature-markers")
def test_the_file_check_refuses_a_deleted_test_file_an_entry_lists_as_the_full_validator_does(
    mapped_repo: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, _ = mapped_repo
    (root / "tests/test_login.py").unlink()
    with pytest.raises(ValueError) as full:
        feature_map.validate(root, path)
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--files", "tests/test_login.py"])

    with pytest.raises(ValueError) as files:
        feature_map.main()

    assert str(files.value) == str(full.value) == "login: missing behaviour test tests/test_login.py::test_shared"


SPELLINGS = [
    "./tests/test_login.py",
    "tests//test_login.py",
    "tests/../tests/test_login.py",
    "{root}/tests/test_login.py",
]


@pytest.mark.feature("prepush-feature-markers")
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_file_check_reads_every_spelling_of_a_test_path_as_one_file(
    mapped_repo: tuple[Path, Path, dict],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    spelling: str,
) -> None:
    root, _, _ = mapped_repo
    names = [spelling.format(root=root), "tests/test_login.py"]
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--files", *names])

    feature_map.main()

    assert capsys.readouterr().out == "Feature markers: 1 tests in 1 test files match the feature map\n"


@pytest.mark.feature("prepush-feature-markers")
@pytest.mark.parametrize("spelling", SPELLINGS)
def test_the_file_check_refuses_a_deleted_listed_test_file_in_every_spelling(
    mapped_repo: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    root, _, _ = mapped_repo
    (root / "tests/test_login.py").unlink()
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--files", spelling.format(root=root)])

    with pytest.raises(ValueError, match=r"^login: missing behaviour test tests/test_login\.py::test_shared$"):
        feature_map.main()


@pytest.mark.feature("prepush-feature-markers")
@pytest.mark.parametrize(
    ("behaviour_test", "source", "verdict"),
    [
        (None, '@pytest.mark.feature("login")\ndef test_shared():\n    assert True\n', "login: requires tests"),
        (
            "tests/test_login.py::TestLogin::test_shared",
            'class TestLogin:\n    @pytest.mark.feature("other")\n    def test_shared(self):\n        assert True\n',
            "login: behaviour test requires matching feature marker",
        ),
    ],
)
def test_the_file_check_reads_the_entry_tests_of_the_file_as_the_full_validator_does(
    mapped_repo: tuple[Path, Path, dict],
    monkeypatch: pytest.MonkeyPatch,
    behaviour_test: str | None,
    source: str,
    verdict: str,
) -> None:
    root, path, entry = mapped_repo
    fields = {**entry, "behaviour_test": behaviour_test}
    _rewrite(path, {key: value for key, value in fields.items() if value is not None})
    (root / "tests/test_login.py").write_text("import pytest\n" + source)
    with pytest.raises(ValueError) as full:
        feature_map.validate(root, path)
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--files", "tests/test_login.py"])

    with pytest.raises(ValueError) as files:
        feature_map.main()

    assert str(files.value) == str(full.value) == verdict


@pytest.mark.wall_clock
@pytest.mark.feature("prepush-feature-markers")
def test_the_files_option_checks_one_repository_test_file_in_under_a_second() -> None:
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith(("COV_CORE_", "COVERAGE_"))}
    command = [sys.executable, "-m", "scripts.feature_map", "--root", str(root), "--files", "tests/test_feature_map.py"]
    started = time.perf_counter()

    result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=60, check=False)

    elapsed = time.perf_counter() - started
    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"Feature markers: [1-9]\d* tests in 1 test files match the feature map\n", result.stdout)
    assert elapsed < 1.0


def _check_changed(root: Path, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--changed", str(base)])
    feature_map.main()


@pytest.mark.feature("prepush-changed-map-entries")
def test_the_changed_check_refuses_a_broken_entry_only_once_the_branch_changes_it(
    mapped_repo: tuple[Path, Path, dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, entry = mapped_repo
    del entry["operator_words"]
    _rewrite(path, entry)
    base = tmp_path / "base"
    base.mkdir()
    _rewrite(base / "feature-map.json", entry)

    _check_changed(root, base, monkeypatch)

    _rewrite(path, {**entry, "behaviour": "All front doors share one login."})
    with pytest.raises(ValueError, match="^login: requires operator_words$"):
        _check_changed(root, base, monkeypatch)


@pytest.mark.feature("prepush-changed-map-entries")
@pytest.mark.parametrize(
    "fields",
    [
        {"semgrep_rule": "feature-missing"},
        {"rules": ["incident-missing"]},
        {"live_check": ["bash", "scripts/gone.sh"]},
        {"behaviour_test": "tests/test_login.py::test_gone"},
        {"behaviour_test": "tests/test_gone.py::test_shared"},
        {"behaviour_test": "scripts/tool.py::test_shared"},
    ],
    ids=["feature rule", "incident rule", "live check", "test", "test file", "no test file"],
)
def test_the_changed_check_refuses_an_added_entry_with_the_verdict_of_the_full_validator(
    mapped_repo: tuple[Path, Path, dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fields: dict[str, object]
) -> None:
    root, path, entry = mapped_repo
    (root / "scripts/tool.py").write_text((root / "tests/test_login.py").read_text())
    _rewrite(path, {**entry, **fields})
    with pytest.raises(ValueError) as full:
        feature_map.validate(root, path)

    with pytest.raises(ValueError) as changed:
        _check_changed(root, tmp_path / "absent", monkeypatch)

    assert str(changed.value) == str(full.value)


@pytest.mark.feature("prepush-changed-map-entries")
def test_the_changed_check_refuses_a_feature_rule_an_entry_lists_and_none_owns(
    mapped_repo: tuple[Path, Path, dict], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, path, entry = mapped_repo
    (root / ".semgrep/features/more.yml").write_text("rules:\n  - id: feature-more\n  - id: feature-unnamed\n")
    listing = {**entry, "rules": ["feature-login", "feature-more"]}
    _rewrite(path, listing)

    with pytest.raises(ValueError, match=re.escape("unmapped rule: ['feature-more']")):
        _check_changed(root, tmp_path / "absent", monkeypatch)

    (root / "tests/test_more.py").write_text((root / "tests/test_login.py").read_text().replace('"login"', '"more"'))
    _rewrite(
        path,
        listing,
        {**entry, "id": "more", "semgrep_rule": "feature-more", "behaviour_test": "tests/test_more.py::test_shared"},
    )
    _check_changed(root, tmp_path / "absent", monkeypatch)


@pytest.mark.feature("prepush-changed-map-entries")
def test_the_changed_check_passes_a_sound_entry_and_reads_only_the_test_files_it_names(
    mapped_repo: tuple[Path, Path, dict],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, path, entry = mapped_repo
    incidents = root / ".semgrep-incidents"
    incidents.mkdir()
    (incidents / "login.yml").write_text("rules:\n  - id: incident-login\n")
    _rewrite(path, {**entry, "rules": ["incident-login"]})
    (root / "tests/test_other.py").write_text("def broken(:\n")

    _check_changed(root, tmp_path / "absent", monkeypatch)

    assert capsys.readouterr().out == "Changed feature entries: 1 entries pass the entry checks\n"


def _base(tmp_path: Path, features: list[dict], retired: list[dict] | tuple[()] = ()) -> Path:
    base = tmp_path / "base-map.json"
    base.write_text(json.dumps({"features": features, "retired": list(retired)}))
    return base


RETIRED = {"id": "logout", "reason": "Merged into login", "ledger_item": "ledger:rig/tasks/t2"}


def test_removing_a_feature_needs_a_retired_record(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, entry = mapped_repo
    base = _base(root, [entry, {**entry, "id": "logout"}])
    with pytest.raises(ValueError, match=re.escape("removed feature needs a retired record: ['logout']")):
        feature_map.validate(root, path, base)
    path.write_text(json.dumps({"features": [entry], "retired": [RETIRED]}))
    assert feature_map.validate(root, path, base) == 1


@pytest.mark.parametrize("field", ["id", "reason", "ledger_item"])
def test_a_retired_record_needs_its_id_reason_and_ledger_item(mapped_repo: tuple[Path, Path, dict], field: str) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "retired": [{**RETIRED, field: ""}]}))
    with pytest.raises(ValueError, match=f"requires {field}$"):
        feature_map.validate(root, path)


def test_a_retired_record_takes_a_whole_ledger_item(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "retired": [{**RETIRED, "ledger_item": "t2"}]}))
    with pytest.raises(ValueError, match="^logout: invalid retired ledger_item$"):
        feature_map.validate(root, path)


@pytest.mark.parametrize(
    ("retired", "error"),
    [
        ({"id": "x"}, "retired must be a list of records"),
        (["logout"], "retired must be a list of records"),
        ([RETIRED, RETIRED], "duplicate retired feature logout"),
    ],
)
def test_retired_must_be_a_list_of_distinct_records(
    mapped_repo: tuple[Path, Path, dict], retired: object, error: str
) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "retired": retired}))
    with pytest.raises(ValueError, match=f"^{error}$"):
        feature_map.validate(root, path)


def test_a_retired_id_is_never_reused(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "retired": [{**RETIRED, "id": "login"}]}))
    with pytest.raises(ValueError, match=re.escape("retired feature id reused: ['login']")):
        feature_map.validate(root, path)


def test_a_retired_record_cannot_be_dropped(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, entry = mapped_repo
    base = _base(root, [entry], [RETIRED])
    with pytest.raises(ValueError, match=re.escape("retired record removed: ['logout']")):
        feature_map.validate(root, path, base)
    path.write_text(json.dumps({"features": [entry], "retired": [RETIRED]}))
    assert feature_map.validate(root, path, base) == 1


def test_removing_a_mapped_test_without_changing_its_entry_fails(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, entry = mapped_repo
    base = _base(root, [entry])
    assert feature_map.validate(root, path, base) == 1
    (root / "tests/test_login.py").write_text("import pytest\n")
    with pytest.raises(ValueError, match="^login: missing behaviour test tests/test_login.py::test_shared$"):
        feature_map.validate(root, path, base)


def test_a_base_without_a_map_grades_the_head_alone(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, _ = mapped_repo
    assert feature_map.validate(root, path, root / "absent.json") == 1


def test_cli_grades_against_the_base_map(
    mapped_repo: tuple[Path, Path, dict], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root, path, entry = mapped_repo
    base = root / "base"
    base.mkdir()
    (base / "feature-map.json").write_text(json.dumps({"features": [entry, {**entry, "id": "logout"}]}))
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--base", str(base)])
    with pytest.raises(ValueError, match="logout"):
        feature_map.main()
    path.write_text(json.dumps({"features": [entry], "retired": [RETIRED]}))
    feature_map.main()
    assert "1 features" in capsys.readouterr().out


def test_lint_grades_the_feature_map_from_the_protected_grader_against_the_base() -> None:
    workflow = yaml.safe_load((Path(__file__).parents[1] / ".github/workflows/test.yml").read_text())
    step = next(
        step for step in workflow["jobs"]["lint"]["steps"] if step.get("name") == "Hold the mapped feature tests"
    )
    assert step["if"] == "${{ !cancelled() }}"
    assert step["run"].startswith('if ! grep -qs -- \'"--base"\' "$RUNNER_TEMP/grader/scripts/feature_map.py"; then\n')
    assert (
        step["run"]
        .strip()
        .endswith(
            'exit 1\nfi\ncd "$RUNNER_TEMP/grader"\n'
            'python -m scripts.feature_map --root "$GITHUB_WORKSPACE" --base "$RUNNER_TEMP/base"'
        )
    )


@pytest.mark.feature("independent-ci-records")
def test_feature_fragments_preserve_validation_and_retirement(
    mapped_repo: tuple[Path, Path, dict], tmp_path: Path
) -> None:
    import hashlib

    root, path, entry = mapped_repo
    directory = root / "feature-map.d"
    directory.mkdir()
    fragment = directory / (hashlib.sha256(entry["id"].encode()).hexdigest() + ".json")
    fragment.write_text(json.dumps(entry))
    path.write_text(json.dumps({"features": [], "fragments": True}))
    assert feature_map.validate(root, path) == 1
    base = tmp_path / "base"
    base.mkdir()
    (base / "feature-map.json").write_text(path.read_text())
    (base / "feature-map.d").mkdir()
    (base / "feature-map.d" / fragment.name).write_text(fragment.read_text())
    path.write_text(json.dumps({"features": [entry], "fragments": True}))
    with pytest.raises(ValueError, match="duplicate feature login"):
        feature_map.validate(root, path)
    fragment.unlink()
    renamed = {**entry, "id": "logout"}
    (root / "tests/test_login.py").write_text(
        'import pytest\n@pytest.mark.feature("logout")\ndef test_shared():\n    assert True\n'
    )
    path.write_text(json.dumps({"features": [renamed], "fragments": True}))
    with pytest.raises(ValueError, match="removed feature needs a retired record"):
        feature_map.validate(root, path, base / "feature-map.json")


def test_feature_fragment_filename_must_match_its_id(mapped_repo: tuple[Path, Path, dict]) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [], "fragments": True}))
    directory = root / "feature-map.d"
    directory.mkdir()
    (directory / "wrong.json").write_text(json.dumps(entry))
    with pytest.raises(ValueError, match="filename does not match id"):
        feature_map.load(path)


@pytest.mark.feature("feature-map-records")
def test_two_branches_adding_one_record_each_merge_clean_and_both_load(
    mapped_repo: tuple[Path, Path, dict],
) -> None:
    root, path, entry = mapped_repo
    path.write_text(json.dumps({"features": [entry], "fragments": True}, indent=2) + "\n")

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=root, text=True, capture_output=True, check=False)

    git("init", "-b", "base")
    git("config", "user.name", "Feature record proof")
    git("config", "user.email", "feature-record-proof@example.invalid")
    git("add", ".")
    git("commit", "-m", "base")
    for feature in ("left", "right"):
        git("checkout", "-b", feature, "base")
        (root / f"tests/test_{feature}.py").write_text(
            f'import pytest\n@pytest.mark.feature("{feature}")\ndef test_{feature}():\n    assert True\n'
        )
        record = feature_map.entry_path(path, feature)
        record.parent.mkdir(exist_ok=True)
        record.write_text(
            json.dumps(
                {
                    "id": feature,
                    "origin": "inventory",
                    "behaviour": f"The {feature} branch behaviour.",
                    "seam": f"The {feature} seam",
                    "tests": [f"tests/test_{feature}.py::test_{feature}"],
                }
            )
        )
        git("add", ".")
        assert git("commit", "-m", feature).returncode == 0
    git("checkout", "left")
    merged = git("merge", "--no-edit", "right")
    assert merged.returncode == 0, merged.stdout + merged.stderr
    assert "CONFLICT" not in merged.stdout
    assert [item["id"] for item in feature_map.load(path)["features"]] == ["login", "right", "left"]
    assert json.loads(path.read_text())["features"] == [entry]
    assert feature_map.validate(root, path) == 3


@pytest.mark.feature("feature-map-records")
def test_the_repository_feature_map_keeps_new_entries_as_records() -> None:
    path = Path(__file__).resolve().parents[1] / "feature-map.json"
    root_entries = json.loads(path.read_text())
    assert root_entries["fragments"] is True
    assert "feature-map-records" not in {item["id"] for item in root_entries["features"]}
    assert feature_map.entry_path(path, "feature-map-records").is_file()
    loaded = [item["id"] for item in feature_map.load(path)["features"]]
    assert loaded.count("feature-map-records") == 1
    assert loaded[: len(root_entries["features"])] == [item["id"] for item in root_entries["features"]]


@pytest.mark.feature("feature-map-records")
def test_record_option_prints_the_record_path_for_a_feature_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(tmp_path), "--record", "feature-map-records"])
    feature_map.main()
    assert capsys.readouterr().out == (
        "feature-map.d/fb5a20f7b10513784a7505dda396071a0852753a6f252e6483d1f4c0a02dc59d.json\n"
    )


def _canonical(features: list[dict[str, object]], ending: str) -> str:
    """A feature map with metadata around ``features`` in the layout of an indent two dump, lines ended by ``ending``."""
    root = {"head": [1], "features": features, "after": {"id": "x"}}
    return (json.dumps(root, indent=2) + "\n").replace("\n", ending)


@pytest.mark.feature("feature-map-stable-write")
@pytest.mark.parametrize("ending", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_with_entry_keeps_a_canonical_map_canonical(ending: str) -> None:
    old, new = {"id": "a", "tests": ["t::a"]}, {"id": "b", "tests": []}
    grown = {**old, "tests": ["t::a", "t::b"]}
    assert feature_map.with_entry(_canonical([], ending), old) == _canonical([old], ending)
    assert feature_map.with_entry(_canonical([old], ending), new) == _canonical([new, old], ending)
    assert feature_map.with_entry(_canonical([new, old], ending), grown) == _canonical([new, grown], ending)


@pytest.mark.feature("feature-map-stable-write")
def test_with_entry_writes_one_line_entries_into_a_one_line_map() -> None:
    text = '{"head":[1],"features":[{"id":"a"},{"id":"b","x":[]}],"after":{"id":"x"}}'
    inserted = '{"head":[1],"features":[{"id": "c"},{"id":"a"},{"id":"b","x":[]}],"after":{"id":"x"}}'
    replaced = '{"head":[1],"features":[{"id":"a"},{"id": "b", "x": [1]}],"after":{"id":"x"}}'
    assert feature_map.with_entry(text, {"id": "c"}) == inserted
    assert feature_map.with_entry(text, {"id": "b", "x": [1]}) == replaced
    assert feature_map.with_entry('{"features":[]}', {"id": "c"}) == '{"features":[{"id": "c"}]}'


@pytest.mark.feature("feature-map-stable-write")
def test_with_entry_indents_a_new_entry_like_the_line_of_the_first_entry() -> None:
    tabbed = '{\n"features": [\n\t{"id": "a"}\n]\n}\n'
    flush = '{\n"features": [\n{"id": "a"}\n]\n}\n'
    tabbed_after = '{\n"features": [\n\t{\n\t  "id": "b"\n\t},\n\t{"id": "a"}\n]\n}\n'
    flush_after = '{\n"features": [\n{\n  "id": "b"\n},\n{"id": "a"}\n]\n}\n'
    assert feature_map.with_entry(tabbed, {"id": "b"}) == tabbed_after
    assert feature_map.with_entry(flush, {"id": "b"}) == flush_after


@pytest.mark.feature("feature-map-stable-write")
def test_with_entry_keeps_whitespace_before_the_root() -> None:
    old: dict[str, object] = {"id": "a"}
    new: dict[str, object] = {"id": "b"}
    assert feature_map.with_entry("\n " + _canonical([old], "\n"), new) == "\n " + _canonical([new, old], "\n")


GUARD_TESTS = (
    'import pytest\n@pytest.mark.feature("login")\ndef test_smoke():\n    assert True\n'
    '@pytest.mark.feature("login")\ndef test_regression():\n    assert True\n'
    "def test_unmarked():\n    assert True\n"
)


def test_an_entry_without_smoke_or_regression_fields_still_validates(mapped_repo: tuple) -> None:
    root, path, entry = mapped_repo
    assert "smoke" not in entry and "regression" not in entry
    assert feature_map.validate(root, path) == 1


@pytest.mark.feature("regression-task-four-protections")
def test_smoke_and_regression_lists_name_marked_tests_present_in_the_tree(mapped_repo: tuple) -> None:
    root, path, entry = mapped_repo
    (root / "tests/test_guard.py").write_text(GUARD_TESTS)
    listed = {"smoke": ["tests/test_guard.py::test_smoke"], "regression": ["tests/test_guard.py::test_regression"]}
    _rewrite(path, {**entry, **listed})
    assert feature_map.validate(root, path) == 1
    for field, value, message in (
        ("smoke", [], "login: smoke must be a nonempty list of test node ids"),
        ("smoke", ["  "], "login: smoke must be a nonempty list of test node ids"),
        ("regression", "tests/test_guard.py::test_regression", "login: regression must be a nonempty list"),
        ("smoke", ["tests/test_guard.py::test_gone"], "login: missing behaviour test"),
        ("regression", ["tests/test_guard.py::test_unmarked"], "login: behaviour test requires matching"),
    ):
        _rewrite(path, {**entry, **listed, field: value})
        with pytest.raises(ValueError, match=message):
            feature_map.validate(root, path)
