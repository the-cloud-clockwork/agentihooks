import json
from pathlib import Path

import pytest

from scripts import locked_tests
from tests.test_locked_tests import GUARD, LOCKED

pytestmark = pytest.mark.unit

BLOCKS = f"{LOCKED}::test_blocks"
RAISES = f"{LOCKED}::TestGuard::test_raises"
REFUSES = f"{LOCKED}::TestGuard::test_refuses"
CODE, COMMAND, RAISED = "ed198a9be751aa93", "6184e37469fc43c5", "8af78b2968d96322"
CHANGED = GUARD.replace("    assert code\n", "    assert code > 0\n")
RENAMED = GUARD.replace("test_raises", "test_refuses")
GREEN = "4 locked tests on the base, 4 measured on the head, 0 errors\n"


def _texts(root: Path, key: str) -> list[str]:
    return list(locked_tests.measure(root)[key]["texts"])


def _new_text(root: Path, key: str, *known: str) -> str:
    [text] = [text for text in _texts(root, key) if text not in known]
    return text


def _record(successor: str, test: str = BLOCKS, text: str = CODE) -> dict[str, str]:
    return {
        "test": test,
        "text": text,
        "successor": successor,
        "reason": "The guard now refuses a code of zero as well.",
        "task": "t-example",
    }


def _tree(root: Path, text: str) -> Path:
    (root / LOCKED).parent.mkdir(parents=True, exist_ok=True)
    (root / LOCKED).write_text(text)
    assert locked_tests.main(["--write", "--head", str(root)]) == 0
    return root


def _retire(root: Path, *records: dict[str, str], key: str = BLOCKS) -> None:
    path = root / locked_tests.MANIFEST
    manifest = json.loads(path.read_text())
    manifest[key]["retired"] = list(records)
    path.write_text(json.dumps(manifest))


def _grade(base: Path, head: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = locked_tests.main(["--base", str(base), "--head", str(head)])
    return code, capsys.readouterr().out


@pytest.fixture
def base(tmp_path: Path) -> Path:
    return _tree(tmp_path / "base", GUARD)


@pytest.fixture
def changed(tmp_path: Path) -> Path:
    return _tree(tmp_path / "head", CHANGED)


@pytest.mark.feature("locked-assertion-retirement")
def test_a_replaced_locked_assertion_with_its_entry_passes(
    base: Path, changed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _retire(changed, _record(_new_text(changed, BLOCKS, COMMAND)))
    assert _grade(base, changed, capsys) == (0, GREEN)


@pytest.mark.feature("locked-assertion-retirement")
def test_a_renamed_locked_test_with_an_entry_for_its_assertion_passes(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _tree(tmp_path / "head", RENAMED)
    _retire(head, _record(RAISED, RAISES, RAISED), key=REFUSES)
    assert _grade(base, head, capsys) == (0, GREEN)


@pytest.mark.feature("locked-assertion-retirement")
def test_a_test_renamed_with_an_entry_for_one_of_its_two_assertions_is_refused(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _tree(tmp_path / "head", GUARD.replace("test_blocks", "test_stops"))
    _retire(head, _record(CODE), key=f"{LOCKED}::test_stops")
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert f"::error::The locked test {BLOCKS} is deleted or renamed.\n" in out
    assert f"drops or lowers the locked assertions of {BLOCKS}.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
@pytest.mark.parametrize("field", ["test", "text", "successor", "reason", "task"])
@pytest.mark.parametrize("value", [None, "", "  ", 7], ids=["missing", "empty", "blank", "number"])
def test_an_entry_without_one_of_its_fields_is_refused(
    base: Path, changed: Path, capsys: pytest.CaptureFixture[str], field: str, value: object
) -> None:
    record: dict[str, object] = {**_record(_new_text(changed, BLOCKS, COMMAND)), field: value}
    if value is None:
        del record[field]
    path = changed / locked_tests.MANIFEST
    manifest = json.loads(path.read_text())
    manifest[BLOCKS]["retired"] = [record]
    path.write_text(json.dumps(manifest))
    code, out = _grade(base, changed, capsys)
    assert (code, out) == (
        1,
        f"::error::{locked_tests.MANIFEST} retires an assertion under {BLOCKS} without naming each of"
        " test, text, successor, reason, task.\n",
    )


@pytest.mark.feature("locked-assertion-retirement")
@pytest.mark.parametrize("retired", ["x", ["x"], [{}], {}, None], ids=["text", "texts", "empty", "mapping", "null"])
def test_entries_of_another_shape_are_refused(
    base: Path, changed: Path, capsys: pytest.CaptureFixture[str], retired: object
) -> None:
    path = changed / locked_tests.MANIFEST
    manifest = json.loads(path.read_text())
    manifest[BLOCKS]["retired"] = retired
    path.write_text(json.dumps(manifest))
    code, out = _grade(base, changed, capsys)
    assert code == 1
    assert out.startswith(f"::error::{locked_tests.MANIFEST} retires an assertion under {BLOCKS} without naming")


@pytest.mark.feature("locked-assertion-retirement")
@pytest.mark.parametrize("successor", [COMMAND, "0000000000000000"], ids=["locked before", "not measured"])
def test_a_successor_that_is_no_new_assertion_is_refused(
    base: Path, changed: Path, capsys: pytest.CaptureFixture[str], successor: str
) -> None:
    _retire(changed, _record(successor))
    code, out = _grade(base, changed, capsys)
    assert code == 1
    assert (
        f"::error::The entry that retires {CODE} of {BLOCKS} names {successor},"
        f" which is no new assertion of {BLOCKS} left to take its place.\n" in out
    )
    assert f"::error::The locked test {BLOCKS} changes or drops an assertion the base locks.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_one_entry_covers_one_changed_assertion_only(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _tree(tmp_path / "head", CHANGED.replace("    _blocked(command)\n", "    _blocked(command + 'y')\n"))
    [first, second] = _texts(head, BLOCKS)
    _retire(head, _record(first))
    refused = f"::error::The locked test {BLOCKS} changes or drops an assertion the base locks.\n"
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert refused in out
    _retire(head, _record(first), _record(second, text=COMMAND))
    assert _grade(base, head, capsys) == (0, GREEN)


@pytest.mark.feature("locked-assertion-retirement")
def test_one_successor_takes_the_place_of_one_assertion_only(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _tree(tmp_path / "head", CHANGED.replace("    _blocked(command)\n", ""))
    successor = _new_text(head, BLOCKS)
    _retire(head, _record(successor), _record(successor, text=COMMAND))
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert f"The entry that retires {COMMAND} of {BLOCKS} names {successor}, which is no new assertion" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_a_second_entry_for_the_same_assertion_is_refused(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _tree(tmp_path / "head", CHANGED.replace("code > 0\n", "code > 0\n    assert code < 9\n"))
    successors = [text for text in _texts(head, BLOCKS) if text != COMMAND]
    _retire(head, *(_record(successor) for successor in successors))
    assert _grade(base, head, capsys) == (
        1,
        "4 locked tests on the base, 4 measured on the head, 1 errors\n"
        f"::error::The entry that retires {CODE} of {BLOCKS} covers no changed assertion:"
        " it still stands or another entry covers it.\n",
    )


@pytest.mark.feature("locked-assertion-retirement")
def test_an_entry_for_an_assertion_that_still_stands_is_refused(
    base: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    head = _tree(tmp_path / "head", GUARD.replace("    assert code\n", "    assert code\n    assert code > 0\n"))
    _retire(head, _record(_new_text(head, BLOCKS, COMMAND, CODE)))
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert f"The entry that retires {CODE} of {BLOCKS} covers no changed assertion" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_an_entry_the_base_already_holds_excuses_no_later_change(
    base: Path, changed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    record = _record(_new_text(changed, BLOCKS, COMMAND))
    _retire(base, record)
    _retire(changed, record)
    code, out = _grade(base, changed, capsys)
    assert code == 1
    assert f"::error::The locked test {BLOCKS} changes or drops an assertion the base locks.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_an_entry_kept_after_its_landing_was_promoted_is_no_error(
    tmp_path: Path, changed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    promoted = _tree(tmp_path / "promoted", CHANGED)
    for root in (promoted, changed):
        _retire(root, _record(_new_text(changed, BLOCKS, COMMAND)))
    assert _grade(promoted, changed, capsys) == (0, GREEN)


@pytest.mark.feature("locked-assertion-retirement")
def test_two_landings_before_one_promotion_pass_against_either_base(
    base: Path, changed: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    between = _new_text(changed, BLOCKS, COMMAND)
    _retire(changed, _record(between))
    head = _tree(tmp_path / "second", GUARD.replace("    assert code\n", "    assert code > 1\n"))
    last = _new_text(head, BLOCKS, COMMAND)
    _retire(head, _record(last), _record(last, text=between))
    assert _grade(base, head, capsys) == (0, GREEN)
    assert _grade(changed, head, capsys) == (0, GREEN)


@pytest.mark.feature("locked-assertion-retirement")
def test_only_the_calls_inside_the_retired_assertion_leave_with_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = GUARD.replace("    assert code\n", "    str(command)\n    assert str(code)\n")
    base = _tree(tmp_path / "base", text)
    retired = _new_text(base, BLOCKS, COMMAND)
    head = _tree(tmp_path / "head", text.replace("assert str(code)", "assert code"))
    _retire(head, _record(CODE, text=retired))
    assert _grade(base, head, capsys) == (0, GREEN)
    weaker = _tree(tmp_path / "weaker", GUARD)
    _retire(weaker, _record(CODE, text=retired))
    code, out = _grade(base, weaker, capsys)
    assert code == 1
    assert f"::error::The locked test {BLOCKS} has 1 calls, the base locks 2.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_a_call_two_retired_assertions_share_leaves_once(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    text = GUARD.replace("    assert code\n", "    str(command)\n    assert _blocked(code)\n")
    base = _tree(tmp_path / "base", text)
    retired = [known for known in _texts(base, BLOCKS) if known != COMMAND]
    head = _tree(tmp_path / "head", CHANGED.replace("code > 0\n", "code > 0\n    assert code < 9\n"))
    successors = [new for new in _texts(head, BLOCKS) if new != COMMAND]
    _retire(head, *(_record(new, text=known) for new, known in zip(successors, retired, strict=True)))
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert f"::error::The locked test {BLOCKS} has 1 calls, the base locks 2.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_the_calls_of_a_successor_never_stand_in_for_a_dropped_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = GUARD.replace("    assert code\n", "    str(command)\n    assert str(code)\n")
    base = _tree(tmp_path / "base", text)
    head = _tree(tmp_path / "head", GUARD.replace("    assert code\n", "    assert str(code) > '0'\n"))
    _retire(head, _record(_new_text(head, BLOCKS, COMMAND), text=_new_text(base, BLOCKS, COMMAND)))
    code, out = _grade(base, head, capsys)
    assert code == 1
    assert f"::error::The locked test {BLOCKS} has 2 calls, the base locks 3.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
@pytest.mark.parametrize(
    "planted,message",
    [
        ("def test_new(code):\n    str(code)\n    assert code > 0\n", "has 1 cases, the base locks 2."),
        (
            "@pytest.mark.parametrize('code', [1, 2])\ndef test_new(code):\n    assert code > 0\n",
            "has 0 calls, the base locks 1.",
        ),
        ("@pytest.mark.parametrize('code', [1, 2])\ndef test_new(code):\n    str(code)\n    assert code > 0\n", ""),
    ],
    ids=["case dropped", "call dropped", "both kept"],
)
def test_a_test_retired_whole_leaves_its_cases_and_calls_to_the_successor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], planted: str, message: str
) -> None:
    old = "\n\n@pytest.mark.parametrize('code', [1, 2])\ndef test_old(code):\n    str(code)\n    assert code\n"
    base = _tree(tmp_path / "base", GUARD + old)
    head = _tree(tmp_path / "head", f"{GUARD}\n\n{planted}")
    key = f"{LOCKED}::test_new"
    _retire(head, _record(_new_text(head, key), f"{LOCKED}::test_old"), key=key)
    code, out = _grade(base, head, capsys)
    assert code == (1 if message else 0)
    assert [line for line in out.splitlines() if line.startswith("::error::The locked")] == (
        [f"::error::The locked test {key} {message}"] if message else []
    )


@pytest.mark.feature("locked-assertion-retirement")
def test_a_successor_the_manifest_does_not_record_is_refused(
    base: Path, changed: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _retire(changed, _record(_new_text(changed, BLOCKS, COMMAND)))
    path = changed / locked_tests.MANIFEST
    manifest = json.loads(path.read_text())
    manifest[BLOCKS].update(assertions=1, texts=[COMMAND])
    path.write_text(json.dumps(manifest))
    code, out = _grade(base, changed, capsys)
    assert code == 1
    assert f"drops or changes the locked assertion texts of {BLOCKS}.\n" in out


@pytest.mark.feature("locked-assertion-retirement")
def test_writing_the_manifest_keeps_its_entries(changed: Path) -> None:
    records = [_record(_new_text(changed, BLOCKS, COMMAND))]
    _retire(changed, *records)
    assert locked_tests.main(["--write", "--head", str(changed)]) == 0
    manifest = json.loads((changed / locked_tests.MANIFEST).read_text())
    assert manifest[BLOCKS]["retired"] == records
    assert [key for key, entry in manifest.items() if "retired" in entry] == [BLOCKS]
