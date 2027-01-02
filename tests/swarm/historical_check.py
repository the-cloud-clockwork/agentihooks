from collections.abc import Callable
from types import ModuleType


def rejects_predecessor(check: Callable[[], bool], module: ModuleType, repair: str) -> None:
    assert check() is True
