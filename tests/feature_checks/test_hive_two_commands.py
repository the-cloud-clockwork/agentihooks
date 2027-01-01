"""The session check of the two hive commands holds on the shipped files and fails once another way is named."""

import pytest

from scripts.feature_checks import hive_two_commands, shipped_file
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

PAGE, CYCLE = hive_two_commands.PAGE, hive_two_commands.CYCLE
REMOVAL = 'mark "command: agentihooks hive remove $name"'


@pytest.mark.feature("reproducible-hive-two-commands")
def test_the_session_check_holds_on_the_shipped_page_and_cycle() -> None:
    check = fresh_proof.CHECKS["hive-two-commands-only"]
    assert check is hive_two_commands.named_only
    assert check() is True


@pytest.mark.feature("reproducible-hive-two-commands")
@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (PAGE, "agentihooks hive create", "agentihooks hive add"),
        (PAGE, "`agentihooks hive remove`", "`agentihooks hive remove` or `hive code-names`"),
        *(
            (PAGE, "# Reproducible hive\n", f"# Reproducible hive\n\n{tool}\n")
            for tool in hive_two_commands.OTHER_TOOLS
        ),
        (CYCLE, 'make="agentihooks hive create', 'make="agentihooks hive add'),
        (CYCLE, REMOVAL, 'mark "command: agentihooks hive revoke $name"'),
        (CYCLE, REMOVAL, ""),
        (CYCLE, REMOVAL, f'{REMOVAL}\nworkstation "agentihooks hive invite $name"'),
        (CYCLE, REMOVAL, f'{REMOVAL}\nworkstation "agentihooks  hive invite $name"'),
        (CYCLE, "hive set workstation ui=yes", "hive set workstation cap=3"),
    ],
)
def test_the_session_check_fails_once_another_way_is_named(
    monkeypatch: pytest.MonkeyPatch, path: str, old: str, new: str
) -> None:
    read = shipped_file.text
    assert old in read(path)
    monkeypatch.setattr(
        shipped_file, "text", lambda asked: read(asked).replace(old, new) if asked == path else read(asked)
    )
    assert hive_two_commands.named_only() is False


@pytest.mark.feature("reproducible-hive-two-commands")
def test_a_cycle_that_lists_no_hive_still_holds() -> None:
    assert hive_two_commands.cycle_holds(shipped_file.text(CYCLE).replace("agentihooks hive list", "true"))
