import json
import os
import re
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


META_LINE = "Date: unknown. Source: `s.md`. Places: `p.md`."


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_rule_without_places_loads_with_no_places(tmp_path: Path) -> None:
    data = {"rules": [{"id": "operator-0001", "words": "w", "source": {"path": "s.md"}}]}
    (tmp_path / "operator-rules.json").write_text(json.dumps(data))
    assert operator_rules.load(tmp_path) == (operator_rules.Rule("operator-0001", "w", None, "s.md", ()),)


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_page_reads_back_every_rule_without_its_words() -> None:
    rules = (
        operator_rules.Rule("operator-0001", "first", "2026-11-30", "a.md", ("a.md", "b.md")),
        operator_rules.Rule("operator-0002", "second", None, "c.md", ()),
    )
    assert operator_rules.parse(operator_rules.page(rules)) == (
        operator_rules.Rule("operator-0001", "", "2026-11-30", "a.md", ("a.md", "b.md")),
        operator_rules.Rule("operator-0002", "", None, "c.md", ()),
    )


@pytest.mark.feature("operator-rules-docs-culture")
def test_rules_after_a_repeated_rules_heading_stay_on_the_page() -> None:
    heading = operator_rules.RULES_HEADING
    text = f"{heading}\n### operator-0001\n\n{META_LINE}\n{heading}\n### operator-0002\n\n{META_LINE}\n"
    assert [rule.id for rule in operator_rules.parse(text)] == ["operator-0001", "operator-0002"]


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_last_rule_without_a_trailing_newline_still_reads_back() -> None:
    text = f"{operator_rules.RULES_HEADING}\n### operator-0001\n\n{META_LINE}"
    assert operator_rules.parse(text) == (operator_rules.Rule("operator-0001", "", None, "s.md", ("p.md",)),)


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_rule_block_without_its_date_line_is_refused_by_rule_id() -> None:
    text = f"{operator_rules.RULES_HEADING}\n### operator-0009\n\nno date here\n"
    expected = f"^{re.escape(f'{operator_rules.PAGE}: rule operator-0009 has no date, source and places line')}$"
    with pytest.raises(operator_rules.RegisterError, match=expected):
        operator_rules.parse(text)


@pytest.mark.feature("operator-rules-docs-culture")
def test_rule_words_compare_with_whitespace_collapsed_and_case_folded() -> None:
    assert operator_rules._flat("  Keep\n  Probe   PANES\tclosed ") == "keep probe panes closed"


@pytest.mark.feature("operator-rules-docs-culture")
def test_help_names_the_module_and_its_optional_action(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        operator_rules.main(["--help"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert out.startswith("usage: python -m scripts.instruction_register.operator_rules")
    assert "[-h]" in out
    assert "[{check,render}]" in out


@pytest.mark.feature("operator-rules-docs-culture")
def test_an_unknown_action_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        operator_rules.main(["publish"])
    assert stopped.value.code == 2
    assert "invalid choice: 'publish'" in capsys.readouterr().err


@pytest.mark.feature("operator-rules-docs-culture")
def test_render_defaults_to_the_current_folder_and_check_is_the_default_action(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    (root / "docs/reference").mkdir(parents=True)
    monkeypatch.chdir(root)
    assert operator_rules.main(["render", "--bundle", str(bundle)]) == 0
    assert capsys.readouterr() == (f"{operator_rules.PAGE}\n", "")
    assert (root / operator_rules.PAGE).read_text() == operator_rules.page(operator_rules.load(bundle))
    assert operator_rules.main(["--bundle", str(bundle)]) == 0
    (root / operator_rules.PAGE).write_text("hand written\n")
    assert operator_rules.main(["--bundle", str(bundle)]) == 1


@pytest.mark.feature("operator-rules-docs-culture")
def test_check_names_the_drifted_page_and_the_register_on_stderr(
    bundle: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "repo"
    assert operator_rules.main(["check", "--bundle", str(bundle), "--root", str(root)]) == 1
    page = root / operator_rules.PAGE
    register = bundle / operator_rules.REGISTER
    assert capsys.readouterr() == ("", f"operator rules: {page} differs from {register}; run the render action\n")


@pytest.mark.feature("operator-rules-docs-culture")
def test_without_a_linked_bundle_the_command_asks_for_one(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(operator_rules, "linked_bundle", lambda: None)
    assert operator_rules.main(["check"]) == 1
    assert capsys.readouterr() == ("", "operator rules: no linked bundle; pass --bundle\n")


@pytest.mark.feature("operator-rules-docs-culture")
def test_an_empty_bundle_argument_names_the_current_folder(
    bundle: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    (root / "docs/reference").mkdir(parents=True)
    monkeypatch.setattr(operator_rules, "linked_bundle", lambda: None)
    monkeypatch.chdir(bundle)
    assert operator_rules.main(["render", "--bundle", "", "--root", str(root)]) == 0
    assert (root / operator_rules.PAGE).read_text() == operator_rules.page(operator_rules.load(bundle))


@pytest.mark.feature("operator-rules-docs-culture")
def test_a_malformed_register_is_reported_on_stderr(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "operator-rules.json").write_text("not json")
    assert operator_rules.main(["check", "--bundle", str(tmp_path), "--root", str(tmp_path)]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.startswith(f"operator rules: {tmp_path / 'operator-rules.json'} is malformed: ")


@pytest.mark.feature("operator-rules-docs-culture")
def test_the_linked_bundle_comes_from_the_install_state_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import profile_chain

    state = {"bundle": "/linked/bundle"}
    seen: list[tuple[object, object]] = []

    def bundle_path(given: object, environ: object = None) -> Path:
        seen.append((given, environ))
        return Path("/linked/bundle")

    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    monkeypatch.setattr(profile_chain, "bundle_path", bundle_path)
    assert operator_rules.linked_bundle() == Path("/linked/bundle")
    assert seen == [(state, os.environ)]
