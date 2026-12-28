"""Live check that the installed refusal of a test id with a GitHub workflow command raises nothing, which would end a
parallel test worker silently, and names that one test under a plain id."""

from dataclasses import dataclass

from scripts import ci_test_ids

FILE = "tests/test_probes.py"


@dataclass
class Item:
    name: str
    _nodeid: str

    @property
    def nodeid(self) -> str:
        return self._nodeid


def one_case_refused() -> bool:
    names = ("test_text[::error title=x::boom]", "test_text[plain]")
    items = [Item(name, f"{FILE}::{name}") for name in names]
    try:
        refused = ci_test_ids.refuse(items)
    except Exception:
        return False
    left = [(item.name, item.nodeid) for item in items]
    wanted = ("test_text[__error title=x::boom]", "test_text[plain]")
    return refused == items[:1] and left == [(name, f"{FILE}::{name}") for name in wanted]
