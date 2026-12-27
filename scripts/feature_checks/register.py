"""The fresh session checks by name, read from the files of the registered folder.

A file is named after its check, with underscores, and holds it as ``check``."""

from collections import UserDict
from collections.abc import Callable
from importlib import import_module
from pkgutil import iter_modules
from typing import Any

from scripts.feature_checks import registered


class Register(UserDict[str, Any]):
    """The registered names. Reading them imports no check; a look up imports the file of that one check, unless a
    check was set for the name."""

    def __init__(self) -> None:
        names = (module.name.replace("_", "-") for module in iter_modules(registered.__path__))
        super().__init__(dict.fromkeys(names))

    def __getitem__(self, name: str) -> Callable[[], bool]:
        """Return the function registered under name, or the one set for it, and raise KeyError for an unknown name."""
        if (check := self.data[name]) is not None:
            return check
        return import_module(f"{registered.__name__}.{name.replace('-', '_')}").check
