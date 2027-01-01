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
