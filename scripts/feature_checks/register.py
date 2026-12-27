"""The fresh session checks by name, read from the files of the registered folder.

A file is named after its check, with underscores, and holds it as ``check``."""

from collections import UserDict
from importlib import import_module
from pkgutil import iter_modules
from typing import Any

from scripts.feature_checks import registered


class Register(UserDict[str, Any]):
    """Every registered name, each beside nothing until something else is set for it: a look up imports the file of
    that one check, and naming them imports none."""

    def __init__(self) -> None:
        names = (module.name.replace("_", "-") for module in iter_modules(registered.__path__))
        super().__init__(dict.fromkeys(names))

    def __getitem__(self, name: str) -> Any:
        """Return the function registered under name, or the one set for it, and raise KeyError for an unknown name."""
        if (check := self.data[name]) is not None:
            return check
        return import_module(f"{registered.__name__}.{name.replace('-', '_')}").check
