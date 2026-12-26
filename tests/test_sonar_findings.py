import json
import subprocess
from pathlib import Path

import pytest

from scripts import sonar_findings
from scripts.sonar_findings import BLOCKING, EMPTY, SLOW

HOLE = "import re\n\nNAME = re.compile({pattern!r}{flags})\n\n\ndef read(text: str) -> object:\n    return NAME.{way}(text)\n"

SONAR_NAMED = {
    "a start inside a run of spaces": (""" *; *echo +(["']?)[\\w =:.-]*\\$\\?\\1 *\\Z""", "sub", ""),
    "digits before a mark": (r"\d*>&\d", "sub", ""),
    "a run of backslashes": (r"\\+u([0-9a-fA-F]{4})", "sub", ""),
    "a start behind an address": (r"(?<=://)[^/@\s]+@", "sub", ""),
    "two halves of a mail address": (r"\S*@\S*", "sub", ""),
    "words before a title": (r"((?:[A-Z][\w-]*\s+)*Manifesto)\s+§\s*(\d+(?:\.\d+)*)", "findall", ""),
    "a short read of a file name": (r"\S+?\.py\b", "findall", ""),
    "a heading that never closes": (
        r"^_+ (?:ERROR (?:at \w+ of|collecting) )?(\S+?)(?:\[[^\n]*)? _+\n(.*?)(?=^(?:_+ [^\n]* _+$|=+ |-+ Captured ))",
        "findall",
        ", re.MULTILINE | re.DOTALL",
    ),
}
PASSED = {
    "one start per command": (r"""; *echo (?: *(["'])[\w =:.-]*\$\?\1|[\w =:.-]*\$\?) *\Z""", "sub", ""),
    "a bounded number": (r"\d{0,10}>&\d", "sub", ""),
    "a possessive run behind a lookbehind": (r"(?<!\\)\\++u([0-9a-fA-F]{4})", "sub", ""),
    "one start per word": (r"(?<!\S)\S+?\.py\b", "findall", ""),
    "a repeat that ends the pattern": (r"account=\S+", "sub", ""),
    "a pattern matched from the start": (r"\d+;", "match", ""),
    "neighbours with no common character": (r"^\d+[a-z]+;", "search", ""),
}


def _named(source: str) -> list[tuple[int, str]]:
    return [(line, rule) for line, rule, _ in sonar_findings.findings(source)]


@pytest.mark.feature("type-proof-names-sonar-findings")
@pytest.mark.parametrize("name", SONAR_NAMED)
def test_a_pattern_that_turned_a_gate_red_is_named(name: str) -> None:
    pattern, way, flags = SONAR_NAMED[name]
    assert _named(HOLE.format(pattern=pattern, way=way, flags=flags)) == [(3, SLOW)]


@pytest.mark.feature("type-proof-names-sonar-findings")
@pytest.mark.parametrize("name", PASSED)
def test_a_pattern_that_sonar_passes_is_not_named(name: str) -> None:
    pattern, way, flags = PASSED[name]
    assert _named(HOLE.format(pattern=pattern, way=way, flags=flags)) == []


@pytest.mark.feature("type-proof-names-sonar-findings")
@pytest.mark.parametrize("pattern", [r"(?:a+)+;", r"(?:a|a)*;", r"(?:\w+\s?)*;"], ids=["nested", "alike", "optional"])
def test_a_loop_with_two_ways_through_one_text_is_named(pattern: str) -> None:
    assert _named(f"import re\nre.match({pattern!r}, text)\n") == [(2, SLOW)]


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_an_optional_part_that_matches_nothing_is_named() -> None:
    assert _named('import re\nre.match(r"\\$(\\w)(?P<close>(?=x))?", text)\n') == [(2, EMPTY)]


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_full_match_has_to_reach_the_end_of_the_text() -> None:
    assert _named('import re\nre.match(r"a*a*", text)\n') == []
    assert _named('import re\nre.fullmatch(r"a*a*", text)\n') == [(2, SLOW)]


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_line_marked_for_sonar_is_not_named() -> None:
    assert _named('import re\nre.search(r"\\d+;", text)  # NOSONAR\nre.search(r"\\d+;", text)\n') == [(3, SLOW)]


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_pattern_python_refuses_does_not_hide_the_next() -> None:
    assert _named('import re\nre.search(r"(", text)\nre.search(r"\\d+;", text)\n') == [(3, SLOW)]


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_blocking_file_call_in_an_async_function_is_named() -> None:
    source = (
        "import tempfile\nimport gzip as packed\nfrom pathlib import Path\n\n\n"
        "async def copy(name: str) -> None:\n"
        "    with tempfile.TemporaryFile() as file:\n"
        "        file.write(packed.open(name).read())\n"
        "    Path(name).open()\n"
        "    open(name)\n"
    )
    assert _named(source) == [(7, BLOCKING), (8, BLOCKING), (9, BLOCKING), (10, BLOCKING)]


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_a_file_opened_off_the_loop_is_not_named() -> None:
    source = (
        "import asyncio\nimport tempfile\n\n\n"
        "async def copy(name: str) -> None:\n"
        "    def write() -> None:\n"
        "        open(name)\n\n"
        "    await asyncio.to_thread(write)\n"
        "    await asyncio.to_thread(tempfile.TemporaryFile)\n"
        "    open(name)  # NOSONAR\n\n\n"
        "def read(name: str) -> None:\n"
        "    open(name)\n"
    )
    assert _named(source) == []


def _trees(tmp_path: Path, before: dict[str, str], after: dict[str, str]) -> tuple[Path, Path]:
    head, base = tmp_path / "head", tmp_path / "base"

    def git(*args: str) -> None:
        who = ["-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", *who, "-C", str(head), *args], check=True, capture_output=True)

    def write(files: dict[str, str]) -> None:
        for name, text in files.items():
            (head / name).parent.mkdir(parents=True, exist_ok=True)
            (head / name).write_text(text)
        git("add", ".")
        git("commit", "-q", "--allow-empty", "-m", "step")

    head.mkdir()
    git("init", "-q")
    write(before)
    git("worktree", "add", "-q", "--detach", str(base))
    write(after)
    return base, head


@pytest.mark.feature("type-proof-names-sonar-findings")
def test_only_a_pattern_new_against_the_base_is_named(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    old, new = 're.search(r"\\d+;", text)\n', 're.search(r"\\w+;", text)\n'
    before = {"scripts/a.py": f"import re\n{old}", "scripts/kept.py": f"import re\n{old}"}
    after = {
        "scripts/a.py": f"import re\n\n{old}{new}{old}",
        "scripts/broken.py": "def (\n",
        "tests/test_a.py": f"import re\n{new}",
        "scripts/note.txt": new,
    }
    base, head = _trees(tmp_path, before, after)
    sonar_findings.main(["--base", str(base), "--head", str(head)])
    found = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(item["path"], item["line"], item["rule"]) for item in found] == [
        ("scripts/a.py", 4, SLOW),
        ("scripts/a.py", 5, SLOW),
    ]
    assert "S5852" in found[0]["text"]
