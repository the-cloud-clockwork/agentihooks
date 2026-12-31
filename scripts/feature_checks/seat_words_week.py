"""Live check that the live run of the master's seat words borrows no login whose week is used up, asked of the
installed code over made up logins. No login is read."""

from typing import Any
from unittest.mock import patch

SPENT, ROOMY = "spent", "roomy"


def skipped() -> bool:
    """Whether a login with no week left is passed over for the next one, and refused by name when it is the only one."""
    from scripts.swarm import seat_words_smoke as smoke

    def seed(name: str) -> smoke.Seed:
        return smoke.Seed(name, 1, (), False, {"probe": {"account": name}})

    def held(_: Any) -> set[str]:
        return set()

    def drained(account: str, _: float) -> bool:
        return account == SPENT

    def lent(*names: str) -> str:
        with patch.object(smoke, "seeds", return_value=[seed(name) for name in names]):
            try:
                with smoke.lent(None, {}, 0.0) as login:
                    return str(login["probe"]["account"])
            except smoke.Refused as refused:
                return str(refused)

    with patch.object(smoke, "held", held), patch.object(smoke.login, "drained", drained):
        return lent(SPENT, ROOMY) == ROOMY and f"{SPENT} has no week left" in lent(SPENT)
