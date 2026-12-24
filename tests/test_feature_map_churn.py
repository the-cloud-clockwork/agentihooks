import json
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import feature_map


def _entry(name: str) -> dict[str, Any]:
    return {
        "id": name,
        "origin": "inventory",
        "seam": "The mapped command",
        "behaviour": "The café command preserves its mapping.",
        "tests": [f"tests/test_commands.py::test_{name}"],
    }


def _write(root: Path, entries: list[str], fragments: bool) -> Path:
    root.mkdir(exist_ok=True)
    path = root / "feature-map.json"
    path.write_text(
        '{"features": [' + ("" if fragments else ",".join(entries)) + '], "fragments": ' + json.dumps(fragments) + "}"
    )
    if fragments:
        directory = path.with_suffix(".d")
        directory.mkdir(exist_ok=True)
        for raw in entries:
            feature_map.entry_path(path, json.loads(raw)["id"]).write_bytes(raw.encode())
    tests = root / "tests"
    tests.mkdir(exist_ok=True)
    (tests / "test_commands.py").write_text(
        "import pytest\n"
        + "".join(
            f'@pytest.mark.feature("{json.loads(raw)["id"]}")\ndef test_{json.loads(raw)["id"]}():\n    assert True\n'
            for raw in entries
        )
    )
    return path


@pytest.mark.feature("feature-map-churn-rule")
@pytest.mark.parametrize("fragments", [False, True])
def test_adding_an_entry_keeps_existing_serialization(tmp_path: Path, fragments: bool) -> None:
    kept = json.dumps(_entry("kept"), indent=2, ensure_ascii=False)
    base = _write(tmp_path / "base", [kept], fragments)
    root = tmp_path / "head"
    path = _write(root, [kept, json.dumps(_entry("added"))], fragments)
    assert feature_map.validate(root, path, base) == 2


@pytest.mark.feature("feature-map-churn-rule")
@pytest.mark.parametrize("fragments", [False, True])
def test_a_semantic_edit_allows_new_serialization(tmp_path: Path, fragments: bool) -> None:
    kept = json.dumps(_entry("kept"), indent=2, ensure_ascii=False)
    changed = _entry("changed")
    base = _write(tmp_path / "base", [kept, json.dumps(changed)], fragments)
    changed["behaviour"] = "The command now reports the changed mapping."
    root = tmp_path / "head"
    path = _write(root, [kept, json.dumps(changed, indent=4)], fragments)
    assert feature_map.validate(root, path, base) == 2


@pytest.mark.feature("feature-map-churn-rule")
@pytest.mark.parametrize("fragments", [False, True])
def test_a_missing_base_still_accepts_the_head(tmp_path: Path, fragments: bool) -> None:
    root = tmp_path / "head"
    path = _write(root, [json.dumps(_entry("kept"))], fragments)
    assert feature_map.validate(root, path, tmp_path / "absent.json") == 1


@pytest.mark.feature("feature-map-churn-rule")
def test_moving_a_verbatim_entry_to_a_fragment_passes(tmp_path: Path) -> None:
    kept = json.dumps(_entry("kept"), indent=2, ensure_ascii=False)
    base = _write(tmp_path / "base", [kept], False)
    root = tmp_path / "head"
    path = _write(root, [kept + "\n"], True)
    assert feature_map.validate(root, path, base) == 1


def test_the_released_check_passes_an_addition_and_refuses_a_dropped_entry_without_reading_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kept, added = json.dumps(_entry("kept"), indent=2), json.dumps(_entry("added"))
    released = _write(tmp_path / "released", [kept], True).parent
    head, dropped = _write(tmp_path / "head", [kept, added], True).parent, _write(tmp_path / "dropped", [added], True)
    (head / "tests" / "test_commands.py").unlink()
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(head), "--released", str(released)])
    feature_map.main()
    assert capsys.readouterr().out == "Released feature map: 2 features keep what the release holds\n"
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(dropped.parent), "--released", str(released)])
    with pytest.raises(ValueError, match="removed feature needs a retired record"):
        feature_map.main()


@pytest.mark.feature("feature-map-churn-rule")
@pytest.mark.parametrize("fragments", [False, True])
@pytest.mark.parametrize("churn", ["indent", "keys", "escape", "newline"])
def test_an_addition_cannot_rewrite_an_unchanged_entry(tmp_path: Path, fragments: bool, churn: str) -> None:
    entry = _entry("kept")
    original = json.dumps(entry, indent=2, ensure_ascii=False)
    rewritten = {
        "indent": json.dumps(entry, indent=4, ensure_ascii=False),
        "keys": json.dumps(dict(reversed(list(entry.items()))), indent=2, ensure_ascii=False),
        "escape": json.dumps(entry, indent=2),
        "newline": original.replace("\n", "\r\n"),
    }[churn]
    base = _write(tmp_path / "base", [original], fragments)
    root = tmp_path / "head"
    path = _write(root, [rewritten, json.dumps(_entry("added"))], fragments)
    with pytest.raises(ValueError, match="serialization churn.*kept"):
        feature_map.validate(root, path, base)


@pytest.mark.feature("feature-map-churn-rule")
@pytest.mark.parametrize("fragments", [False, True])
def test_a_semantic_edit_cannot_hide_unrelated_churn(tmp_path: Path, fragments: bool) -> None:
    kept = _entry("kept")
    changed = _entry("changed")
    base = _write(tmp_path / "base", [json.dumps(kept), json.dumps(changed)], fragments)
    changed["behaviour"] = "A changed behaviour."
    root = tmp_path / "head"
    path = _write(root, [json.dumps(kept, indent=2), json.dumps(changed)], fragments)
    with pytest.raises(ValueError, match="serialization churn.*kept"):
        feature_map.validate(root, path, base)


@pytest.mark.feature("feature-map-churn-rule")
@pytest.mark.parametrize("boundary", ["leading", "terminal", "crlf"])
def test_fragment_boundary_whitespace_cannot_change(tmp_path: Path, boundary: str) -> None:
    original = json.dumps(_entry("kept")) + "\n"
    rewritten = {
        "leading": " " + original,
        "terminal": original.rstrip(),
        "crlf": original.replace("\n", "\r\n"),
    }[boundary]
    base = _write(tmp_path / "base", [original], True)
    root = tmp_path / "head"
    path = _write(root, [rewritten], True)
    with pytest.raises(ValueError, match="serialization churn.*kept"):
        feature_map.validate(root, path, base)


@pytest.mark.feature("feature-map-churn-rule")
def test_leading_root_whitespace_preserves_entry_comparison(tmp_path: Path) -> None:
    kept = json.dumps(_entry("kept"))
    base = _write(tmp_path / "base", [kept], False)
    root = tmp_path / "head"
    path = _write(root, [kept, json.dumps(_entry("added"))], False)
    for source in (base, path):
        source.write_bytes(b" \r\n\t" + source.read_bytes())
    assert feature_map.validate(root, path, base) == 2


@pytest.mark.feature("feature-map-churn-rule")
def test_cli_refuses_unchanged_entry_churn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = _entry("kept")
    base = _write(tmp_path / "base", [json.dumps(kept)], False)
    root = tmp_path / "head"
    _write(root, [json.dumps(kept, indent=2)], False)
    monkeypatch.setattr(sys, "argv", ["feature_map", "--root", str(root), "--base", str(base.parent)])
    with pytest.raises(ValueError, match="serialization churn.*kept"):
        feature_map.main()
