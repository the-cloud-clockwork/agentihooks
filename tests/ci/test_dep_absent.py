"""The dependency recorder names the helpers a test module asked for that were not there."""

import json
from pathlib import Path

import pytest

from tests.ci.test_dep_loads import PACKAGE, loads

TRIED = "try:\n    {ask}\nexcept ImportError:\n    kit = None\n"
TEST = "def test_one():\n    pass\n"


def absent(root: Path, files: dict[str, str]) -> dict[str, list[str]]:
    """Run the files' test modules under the recorder and return, by test module, the helpers it names as missing."""
    loads(root, files)
    rows = [json.loads(row) for report in (root / "inputs").glob("*.jsonl") for row in report.read_text().splitlines()]
    return {row["test"].split("::")[0]: row["absent"] for row in rows if "absent" in row}


def either(place: str) -> list[str]:
    return [f"{place}.py", f"{place}/__init__.py"]


@pytest.mark.feature("missing-helper-reruns-its-askers")
@pytest.mark.parametrize(
    ("script", "asked"),
    [
        (TRIED.format(ask="from tests import gone") + TEST, either("tests/gone")),
        (TRIED.format(ask="from scripts import gone_tool") + TEST, either("scripts/gone_tool")),
        (
            "import importlib\nimport pytest\ndef test_one():\n    with pytest.raises(ImportError):\n"
            "        importlib.import_module('tests.gone')\n",
            either("tests/gone"),
        ),
        (
            "import pytest\ndef test_one():\n    with pytest.raises(ImportError):\n        from tests.gone import VALUE\n"
            "        assert VALUE\n",
            sorted([*either("tests/gone"), *either("tests/gone/VALUE")]),
        ),
    ],
    ids=["package", "source tree", "by a written name", "inside a test"],
)
def test_a_test_module_names_the_missing_helper_it_asks_for(tmp_path: Path, script: str, asked: list[str]) -> None:
    files = {**PACKAGE, "scripts/__init__.py": "", "tests/test_a.py": script, "tests/test_b.py": TEST}
    assert absent(tmp_path, files) == {"tests/test_a.py": asked}


@pytest.mark.feature("missing-helper-reruns-its-askers")
def test_a_missing_helper_a_loaded_helper_asks_for_is_named(tmp_path: Path) -> None:
    files = {
        **PACKAGE,
        "tests/outer.py": TRIED.format(ask="from tests import gone"),
        "tests/test_a.py": "from tests import outer\ndef test_one():\n    assert outer.kit is None\n",
    }
    assert absent(tmp_path, files) == {"tests/test_a.py": either("tests/gone")}


@pytest.mark.feature("missing-helper-reruns-its-askers")
def test_a_missing_helper_beside_a_test_module_without_a_package_is_named(tmp_path: Path) -> None:
    files = {
        "tests/loose/near/held.py": "VALUE = 1\n",
        "tests/loose/test_a.py": TRIED.format(ask="import near_gone") + TEST,
        "tests/loose/test_b.py": "from near import held\n" + TRIED.format(ask="import near.gone") + TEST,
    }
    assert absent(tmp_path, files) == {
        "tests/loose/test_a.py": either("tests/loose/near_gone"),
        "tests/loose/test_b.py": either("tests/loose/near/gone"),
    }


@pytest.mark.feature("missing-helper-reruns-its-askers")
def test_a_name_something_loaded_answers_is_not_a_missing_helper(tmp_path: Path) -> None:
    script = (
        "import json\nimport os.path\nimport pytest\nfrom collections.abc import Iterator\n"
        "from tests import kit\nfrom tests.kit import VALUE\nfrom tests.deep import inner, LEVEL\n"
        "from tests.deep.inner import *\n"
        "def test_one():\n    assert json and os and pytest and Iterator and kit and VALUE and inner and LEVEL\n"
    )
    files = {
        **PACKAGE,
        "tests/deep/__init__.py": "LEVEL = 1\n",
        "tests/deep/inner.py": "NAME = 1\n",
        "tests/test_a.py": script,
    }
    assert absent(tmp_path, files) == {}
