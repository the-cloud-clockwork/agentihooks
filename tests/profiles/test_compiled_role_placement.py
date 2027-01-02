import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from hooks.doctrine.index import short_name
from hooks.doctrine.schema import parse
from scripts.doctrine.compile import compile
from scripts.profiles import doctrine, doctrine_check

DIGEST = "Keep the integration branch open while CI grades its release."
IDENTIFIER = "CI-MANIFESTO#3"


def _source(root: Path, mark: object = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "level": "role",
        "roles": ["engineer"],
        "digest": DIGEST,
        "text": "## 3. Branch model\n\nFull branch model source.\n",
    }
    if mark is not None:
        entry["compiled_only"] = mark
    found = {"version": 1, "sections": {IDENTIFIER: entry}}
    root.mkdir(exist_ok=True)
    (root / "CI-MANIFESTO.md").write_text("# CI\n\n" + entry["text"])
    (root / "doctrine.yaml").write_text(yaml.safe_dump(found))
    return found


def _plan(root: Path, home: Path, inline: bool = False) -> doctrine.Plan:
    layers = doctrine.Layers({}, [("engineer", root)], {}, [root / "CI-MANIFESTO.md"], {}, [], [root])
    start = (IDENTIFIER,) if inline else ()
    return doctrine.plan(doctrine.Disclosure(start, ()), layers, home)


@pytest.mark.feature("compiled-only-role-digests")
@pytest.mark.parametrize("inline", [False, True])
def test_uncompiled_mark_keeps_index_and_record_without_a_role_digest(tmp_path: Path, inline: bool) -> None:
    root, home = tmp_path / "source", tmp_path / "home"
    _source(root, True)
    planned = _plan(root, home, inline)
    document, number = IDENTIFIER.split("#", 1)
    lines = "\n".join(planned.parts).splitlines()
    assert f"- {short_name(document)}/" in lines
    indexed = any(line.startswith(f"  - {number} —") for line in lines)
    assert indexed == (not inline)
    assert ("Full branch model source." in "\n".join(planned.parts)) == inline
    assert DIGEST not in "\n".join(planned.parts)
    home.mkdir()
    (home / "CLAUDE.md").write_text("\n\n".join(planned.parts))
    doctrine.write(home, planned)
    record = json.loads((home / doctrine.DIR / doctrine.INDEX).read_text())
    section = record["sidecar"]["sections"][IDENTIFIER]
    assert section["level"] == "role"
    assert section["compiled_only"] is True
    assert section["digest"] == DIGEST
    assert doctrine_check.measured(home)["role"] == 0
    assert "Full branch model source." in doctrine.read(home, IDENTIFIER)


@pytest.mark.feature("compiled-only-role-digests")
@pytest.mark.parametrize("inline", [False, True])
def test_marks_preserve_the_unmarked_start_byte_for_byte(tmp_path: Path, inline: bool) -> None:
    root, home = tmp_path / "source", tmp_path / "home"
    _source(root)
    before = _plan(root, home, inline)
    for mark in (False, True):
        _source(root, mark)
        after = _plan(root, home, inline)
        assert "\n\n".join(before.parts).encode() == "\n\n".join(after.parts).encode()
        assert before.load == after.load


@pytest.mark.feature("compiled-only-role-digests")
def test_compiled_mark_places_the_digest_at_its_original_role_level(tmp_path: Path) -> None:
    found = parse(_source(tmp_path, True), tmp_path)
    assert found.sections[IDENTIFIER].level == "role"
    built = compile(found, [("engineer", "Engineer identity")], "claude")
    assert DIGEST in built.role


@pytest.mark.feature("compiled-only-role-digests")
@pytest.mark.parametrize("mark", ["true", "false", 1, 0, None, [], {}])
def test_compiled_only_rejects_nonboolean_values(tmp_path: Path, mark: object) -> None:
    source = _source(tmp_path)
    source["sections"][IDENTIFIER]["compiled_only"] = mark
    with pytest.raises(ValueError, match="compiled_only.*boolean"):
        parse(source, tmp_path)
