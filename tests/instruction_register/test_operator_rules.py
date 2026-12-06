import json
from pathlib import Path

import pytest

from scripts.instruction_register import operator_rules

RECORDS = """# Recorded operator orders

These are verbatim records from the seat canon and the swarm culture at recon.

## Seat canon aaaa

Never create a new GitHub App, because the operator forbade it

## Swarm culture bbbb

Operator mantra: scale and ship in priority order.

## Swarm culture cccc

Close every probe pane you open.
"""


def rule(rule_id: str, words: str, source: str, date: str | None = None) -> dict[str, object]:
    return {
        "id": rule_id,
        "words": words,
        "date": date,
        "provenance": "fixture",
        "source": {"path": source, "text": words},
        "places": [{"path": source, "text": words}],
    }


@pytest.fixture
def bundle(tmp_path: Path) -> Path:
    records = "profiles/master/operator-rule-sources.md"
    rules = [
        rule("operator-0001", "Never create a new GitHub App, because the operator forbade it", records, "2026-11-30"),
        rule("operator-0002", "Operator mantra: scale and ship in priority order.", records),
        rule("operator-0003", "Close every probe pane you open.", records),
        rule("operator-0004", "Workers run at medium by default.\nNobody runs at max.", ".claude/rules/protections.md"),
        rule(
            "operator-0005",
            "These are verbatim records from the seat canon and the swarm culture at recon.",
            records,
        ),
    ]
    (tmp_path / "operator-rules.json").write_text(json.dumps({"version": 1, "rules": rules}))
    (tmp_path / "profiles/master").mkdir(parents=True)
    (tmp_path / records).write_text(RECORDS)
    return tmp_path


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_page_lists_every_register_rule_once(bundle: Path) -> None:
    text = operator_rules.page(operator_rules.load(bundle))
    for number in range(1, 6):
        assert text.count(f"## operator-000{number}\n") == 1
    assert "Workers run at medium" not in text
    assert "Source: `.claude/rules/protections.md`. Places: `.claude/rules/protections.md`.\n" in text
    assert "Date: 2026-11-30" in text
    assert "Date: unknown" in text
    assert "parent: Reference" in text


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_page_has_no_bullet_or_table_lines(bundle: Path) -> None:
    text = operator_rules.page(operator_rules.load(bundle))
    body = text.split(operator_rules.RULES_HEADING, 1)[1]
    assert not [line for line in body.splitlines() if line.lstrip().startswith(("- ", "* ", "|"))]


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_page_masks_the_home_lab_name_in_paths() -> None:
    lab = operator_rules.Rule("operator-0009", "words", None, "manifestos/ANTON-CORE.md", ("profiles/anton-base/x.md",))
    text = operator_rules.page((lab,))
    assert "Source: `manifestos/<lab>-CORE.md`. Places: `profiles/<lab>-base/x.md`." in text
    assert "anton" not in text.casefold()
    assert operator_rules.page(operator_rules.parse(text)) == text


@pytest.mark.feature("operator-rules-docs-culture")
def test_check_names_a_rule_missing_from_the_culture(bundle: Path) -> None:
    culture = "# How this swarm works\n\n- Operator mantra: scale and ship\n  in priority order.\n"
    report = operator_rules.missing(operator_rules.recorded(bundle), culture, ())
    assert report.checked == 3
    assert report.present == ("operator-0002",)
    assert [(rule.id, kind) for rule, kind in report.missing] == [
        ("operator-0001", "canon"),
        ("operator-0003", "culture"),
    ]


@pytest.mark.feature("operator-rules-docs-culture")
def test_check_finds_rules_kept_as_canon_notes(bundle: Path) -> None:
    canon = (
        "never create a new GitHub App, because the operator forbade it",
        "Close every probe pane you open.",
    )
    report = operator_rules.missing(operator_rules.recorded(bundle), "", canon)
    assert report.present == ("operator-0001", "operator-0003")
    assert [rule.id for rule, _ in report.missing] == ["operator-0002"]


@pytest.mark.feature("operator-rules-docs-culture")
def test_only_rules_recorded_from_culture_or_canon_are_checked(bundle: Path) -> None:
    scoped = operator_rules.recorded(bundle)
    assert [(rule.id, kind) for rule, kind in scoped] == [
        ("operator-0001", "canon"),
        ("operator-0002", "culture"),
        ("operator-0003", "culture"),
    ]


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_report_prints_ids_kinds_and_words(bundle: Path) -> None:
    report = operator_rules.missing(operator_rules.recorded(bundle), "Close every probe pane you open.", ())
    assert operator_rules.as_json(report) == {
        "checked": 3,
        "present": ["operator-0003"],
        "missing": [
            {
                "id": "operator-0001",
                "kind": "canon",
                "words": "Never create a new GitHub App, because the operator forbade it",
            },
            {"id": "operator-0002", "kind": "culture", "words": "Operator mantra: scale and ship in priority order."},
        ],
    }


@pytest.mark.feature("operator-rules-docs-culture")
def test_render_writes_the_page_and_check_refuses_drift(bundle: Path, tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / "docs/reference").mkdir(parents=True)
    assert operator_rules.main(["render", "--bundle", str(bundle), "--root", str(root)]) == 0
    assert operator_rules.main(["check", "--bundle", str(bundle), "--root", str(root)]) == 0
    page = root / operator_rules.PAGE
    page.write_text(page.read_text() + "\n- a hand written rule\n")
    assert operator_rules.main(["check", "--bundle", str(bundle), "--root", str(root)]) == 1


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_bundle_without_a_register_is_refused(tmp_path: Path) -> None:
    with pytest.raises(operator_rules.RegisterError, match="operator-rules.json is missing from the bundle"):
        operator_rules.load(tmp_path)


@pytest.mark.feature("operator-rules-docs-culture")
@pytest.mark.parametrize("text", ["not json", '{"rules": [{"id": "operator-1"}]}', '{"rules": [7]}', "[]"])
def test_a_malformed_register_is_refused_by_name(tmp_path: Path, text: str) -> None:
    (tmp_path / "operator-rules.json").write_text(text)
    with pytest.raises(operator_rules.RegisterError, match="operator-rules.json is malformed"):
        operator_rules.load(tmp_path)
    assert operator_rules.main(["check", "--bundle", str(tmp_path), "--root", str(tmp_path)]) == 1


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_rule_with_empty_words_is_out_of_scope(bundle: Path) -> None:
    data = json.loads((bundle / "operator-rules.json").read_text())
    data["rules"].append(rule("operator-0006", " ", "profiles/master/operator-rule-sources.md"))
    (bundle / "operator-rules.json").write_text(json.dumps(data))
    assert "operator-0006" not in [scoped.id for scoped, _ in operator_rules.recorded(bundle)]
