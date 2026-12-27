"""Each fresh session check registers in a file of its own, and the list of them is read from those files."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.ci_prepush import fresh_checks_proof
from scripts.feature_checks import checks_own_files, register
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_tasks

pytestmark = pytest.mark.unit

NAME, FILE = "fresh-receipt-rule", "scripts.feature_checks.registered.fresh_receipt_rule"


@pytest.mark.feature("fresh-checks-own-files")
def test_naming_the_checks_imports_none_and_a_look_up_imports_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def load(name: str) -> SimpleNamespace:
        asked.append(name)
        return SimpleNamespace(check=fresh_proof.receipt_rule)

    monkeypatch.setattr(register, "import_module", load)
    checks = register.Register()

    assert NAME in checks and NAME in sorted(checks) and "nobody-registered-this" not in checks
    assert checks.get("nobody-registered-this") is None
    with pytest.raises(KeyError):
        checks["nobody-registered-this"]
    assert asked == []
    assert checks[NAME] is fresh_proof.receipt_rule
    assert asked == [FILE]


@pytest.mark.feature("fresh-checks-own-files")
def test_a_check_set_for_a_name_is_the_one_found() -> None:
    checks = register.Register()
    checks[NAME] = bool

    assert checks[NAME] is bool
    del checks[NAME]
    assert NAME not in checks


@pytest.fixture
def listings(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The folders the register listed."""
    found: list[object] = []
    listed = register.iter_modules

    def listing(path: object) -> object:
        found.append(path)
        return listed(path)

    monkeypatch.setattr(register, "iter_modules", listing)
    return found


@pytest.mark.feature("fresh-checks-own-files")
def test_only_who_asks_for_every_name_lists_the_folder_and_does_so_each_time(listings: list[object]) -> None:
    checks = register.Register()

    assert NAME in checks and "nobody-registered-this" not in checks
    assert checks[NAME] is fresh_proof.receipt_rule
    checks["made-here"] = bool
    assert listings == []

    registered = {path.stem.replace("_", "-") for path in files() if path.name != "__init__.py"}
    assert set(checks) == registered | {"made-here"}
    assert listings
    listings.clear()
    assert len(checks) == len(registered) + 1
    assert listings


@pytest.mark.feature("fresh-checks-own-files")
def test_a_ledger_write_that_names_no_check_lists_no_folder(listings: list[object]) -> None:
    closing = [{"op": "task_update", "item": "tasks/t1", "fields": {"state": "done"}}]

    ledger_tasks.ask_checks({"tasks": [{"id": "t1"}]}, closing)
    ledger_tasks.ask_checks({"tasks": [{"id": "t1", "fresh_check": NAME}]}, closing)

    assert listings == []


@pytest.mark.feature("fresh-checks-own-files")
@pytest.mark.parametrize("name", ["", "fresh_receipt_rule", "__init__", "../lane-cap", None])
def test_only_the_name_of_a_file_is_a_check(name: str | None) -> None:
    assert name not in register.Register()


@pytest.mark.feature("fresh-checks-own-files")
def test_a_changed_registration_asks_for_the_test_of_all_checks() -> None:
    assert fresh_checks_proof.touches([f"{checks_own_files.FOLDER}/fresh_receipt_rule.py"])


@pytest.mark.feature("fresh-checks-own-files")
def test_the_registered_check_fails_once_a_file_is_missing_or_empty_or_the_list_imports_a_check(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert fresh_proof.CHECKS["fresh-checks-own-files"] is checks_own_files.apart
    assert checks_own_files.apart()

    for name in (*checks_own_files.LIST, *(f"{checks_own_files.FOLDER}/{found.name}" for found in files())):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text((fresh_proof.SOURCE / name).read_text())
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    assert checks_own_files.apart()

    own, listing = tmp_path / checks_own_files.FOLDER / "fresh_receipt_rule.py", tmp_path / checks_own_files.LIST[0]
    held, listed = own.read_text(), listing.read_text()
    own.write_text("from scripts.swarm import fresh_proof\n")
    assert not checks_own_files.apart()
    own.unlink()
    assert not checks_own_files.apart()
    own.write_text(held)
    listing.write_text(f"{listed}\nfrom scripts.feature_checks import lane_cap\n")
    assert not checks_own_files.apart()


def files() -> list[Path]:
    return sorted(Path(fresh_proof.SOURCE, checks_own_files.FOLDER).glob("*.py"))
