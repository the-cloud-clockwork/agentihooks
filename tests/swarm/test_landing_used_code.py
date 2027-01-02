"""A landing asks for a new type proof only when what a gained file reads of the landed code changed, or the type
settings did."""

import pytest

from scripts.feature_checks import landing_new_proof
from scripts.swarm import fresh_proof, landed_names, landing
from tests.swarm.test_landing import Bench, bench, commit
from tests.swarm.test_landing_new_proof import CALLER, HELPER, REMOVED, _refusal, _written

__all__ = ["bench"]

pytestmark = pytest.mark.unit

TYPES = '[project]\nversion = "1"\n\n[tool.basedpyright]\npythonVersion = "3.12"\n'


def _gained(bench: Bench, name: str, text: str) -> None:
    (bench.other / name).parent.mkdir(parents=True, exist_ok=True)
    bench.move(name, text)


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
@pytest.mark.parametrize(
    "reader",
    [
        "from helper import kept\n\nkept()\n",
        "import helper\n\nhelper.kept()\n",
        "import helper as other\n\nother.kept()\n",
        "import helper\n\n\ndef test_it(monkeypatch):\n    monkeypatch.setattr(helper, 'kept', None)\n",
    ],
    ids=["a-name", "the-module", "renamed", "patched"],
)
def test_a_test_dev_gained_that_reads_nothing_the_landing_changed_asks_for_no_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    _written(bench, monkeypatch, "helper.py", REMOVED).clear()
    _gained(bench, "tests/test_reader.py", reader)

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
@pytest.mark.parametrize(
    "reader",
    [
        "from helper import gone\n",
        "import helper\n\nhelper.gone()\n",
        "import helper\n\nhelper.kept()\nsetattr(helper, 'gone', None)\n",
        "from helper import *\n",
        "import helper\n\nhelper.kept()\nprint(helper)\n",
        "import helper\n",
    ],
    ids=["a-name", "the-module", "patched", "every-name", "handed-on", "unread"],
)
def test_a_test_dev_gained_that_can_read_what_the_landing_changed_asks_for_a_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, reader: str
) -> None:
    _written(bench, monkeypatch, "helper.py", REMOVED)
    _gained(bench, "tests/test_reader.py", reader)

    assert "tests/test_reader.py touches helper.py" in _refusal(bench)


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
@pytest.mark.parametrize(
    ("before", "after", "asks"),
    [
        ("class Row:\n    a: int\n\n\ndef read() -> list[Row]: ...\n", "a: int", True),
        ("class Row:\n    a: int\n\n\ndef read() -> 'list[Row]': ...\n", "a: int", True),
        ("def read():\n    return 1\n", "1", True),
        ("def read() -> object:\n    return 1\n", "1", False),
    ],
    ids=["through-another-name", "through-a-quoted-name", "an-undeclared-return", "only-the-body"],
)
def test_a_name_counts_as_changed_when_its_type_can_have_changed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, before: str, after: str, asks: bool
) -> None:
    bench.move("rows.py", before)
    _written(bench, monkeypatch, "rows.py", before.replace(after, after.replace("int", "str").replace("1", "'1'")))
    bench.move("reader.py", "from rows import read\n\nread()\n")

    if asks:
        assert "reader.py touches rows.py" in _refusal(bench)
    else:
        assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
@pytest.mark.parametrize(
    ("reader", "asks"),
    [
        ("from pkg import rows\n\nrows.kept()\n", False),
        ("from . import rows\n\nrows.kept()\n", False),
        ("from .rows import gone\n", True),
        ("import pkg.rows as other\n\nother.kept()\n", False),
        ("import pkg.rows\n\npkg.rows.kept()\n", True),
        ("from pkg.rows import turn\n", True),
        ("from pkg.rows import count\n", True),
    ],
    ids=["of-a-package", "relative", "relative-name", "renamed", "dotted", "asynchronous", "set-by-a-function"],
)
def test_the_reads_of_a_module_in_a_package_are_told_by_how_it_is_imported(reader: str, asks: bool) -> None:
    before = (
        "def gone() -> None: ...\n\n\ndef kept() -> None: ...\n\n\nasync def turn() -> object:\n    return 1\n\n\n"
        "def fill() -> None:\n    global count\n    count = 1\n"
    )
    after = before.replace("gone()", "gone(now: int)").replace("return 1", "yield 1").replace("count = 1", "count = ''")

    assert landed_names.reads("pkg/reader.py", reader, "pkg/rows.py", before, after, {"pkg.rows"}) is asks


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
def test_a_name_a_landed_module_passes_on_from_another_landed_module_counts_as_changed(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench.move("front.py", "from helper import gone\n")
    _written(bench, monkeypatch, "helper.py", HELPER.replace("gone()", "gone(now: int)"))
    commit(bench.root, "front.py", "from helper import gone\n\nLATE = 1\n")
    bench.move("reader.py", "from front import gone\n\ngone()\n")

    assert "reader.py touches front.py" in _refusal(bench)


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("uv.lock", "version = 2\n"),
        (".github/workflows/proofs.yml", "name: Other\n"),
        ("pyproject.toml", TYPES.replace("3.12", "3.13")),
    ],
    ids=["the-lock-file", "the-proof-workflow", "the-type-settings"],
)
def test_what_decides_every_type_proof_asks_again_once_it_changed_on_dev(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, name: str, text: str
) -> None:
    bench.move("pyproject.toml", TYPES)
    _written(bench, monkeypatch)
    _gained(bench, name, text)

    assert f"{name} touches every type proof" in _refusal(bench)


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
@pytest.mark.parametrize(
    ("mine", "gained"),
    [
        (("caller.py", CALLER), ("pyproject.toml", TYPES.replace('"1"', '"2"'))),
        (("notes.md", "words\n"), ("uv.lock", "version = 2\n")),
    ],
    ids=["another-setting", "no-python-is-landed"],
)
def test_settings_that_grade_nothing_of_the_landing_ask_for_no_proof(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, mine: tuple[str, str], gained: tuple[str, str]
) -> None:
    bench.move("pyproject.toml", TYPES)
    _written(bench, monkeypatch, *mine).clear()
    bench.move(*gained)

    assert bench.land()["head"] == bench.dev()


@pytest.mark.feature("landing-asks-type-proof-for-used-code")
def test_the_used_code_check_holds_and_fails_on_a_landing_that_always_asks_or_never_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert fresh_proof.CHECKS["landing-asks-type-proof-for-used-code"]()

    for touching in (["tests/test_reader.py touches helper.py", "uv.lock touches every type proof"], []):
        monkeypatch.setattr(landing, "_touching", lambda *_, found=touching: found)
        assert not landing_new_proof.spares()
