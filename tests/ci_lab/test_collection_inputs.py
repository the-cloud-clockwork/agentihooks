import ast

import pytest

from scripts.ci_lab.collection_inputs import NamedInputs


@pytest.mark.feature("lab-stale-test-names")
def test_named_collection_inputs_follow_folder_contents_and_ignore_unrelated_files() -> None:
    source = "tests/test_parameters.py"
    tree = {source: b"from pathlib import Path\nCASES = Path('profiles') / 'cases.json'\n"}
    blobs = {source: "source", "profiles/cases.json": "old", "docs/unrelated.md": "old"}

    before = NamedInputs(tree, blobs).of([source])
    after = NamedInputs(tree, {**blobs, "profiles/cases.json": "new"}).of([source])
    unrelated = NamedInputs(tree, {**blobs, "docs/unrelated.md": "new"}).of([source])

    assert before.keys() == {"profiles/"}
    assert before != after
    assert before == unrelated


@pytest.mark.feature("lab-stale-test-names")
def test_an_unchanged_source_is_parsed_once_for_every_head_that_holds_it(monkeypatch: pytest.MonkeyPatch) -> None:
    source, other = "tests/test_kept_parameters.py", "tests/test_changed_parameters.py"
    kept = b"CASES = 'profiles/kept-once.json'\n"
    parsed: list[bytes] = []
    parse = ast.parse

    def counted(content: bytes) -> ast.Module:
        parsed.append(content)
        return parse(content)

    monkeypatch.setattr(ast, "parse", counted)
    found = []
    for head in ("first", "second"):
        changed = f"CASES = 'profiles/{head}-head.json'\n".encode()
        tree = {source: kept, other: changed}
        blobs = {"profiles/kept-once.json": head, f"profiles/{head}-head.json": head}
        inputs = NamedInputs(tree, blobs)
        found.append([inputs.of([source, other]), inputs.of([source])])

    assert found == [
        [{"profiles/kept-once.json": head, f"profiles/{head}-head.json": head}, {"profiles/kept-once.json": head}]
        for head in ("first", "second")
    ]
    assert parsed.count(kept) == 1
    assert len(parsed) == 3
