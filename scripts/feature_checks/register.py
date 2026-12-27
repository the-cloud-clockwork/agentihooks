"""The fresh session checks by name, read from the files of the registered folder.

A file is named after its check, with underscores, and holds it as ``check``."""

from collections.abc import Callable, Iterator, MutableMapping
from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules
from typing import Any

from scripts.feature_checks import registered


class Register(MutableMapping[str, Any]):
    """The registered names. Reading them imports no check; a look up imports the file of that one check, unless a
    check was set for the name. Only a read of every name lists the folder, and none is kept: a full check of dev
    reruns each test that listed it whenever a check is added."""

    def __init__(self) -> None:
        self._changed: dict[str, Any] = {}

    def __contains__(self, name: object) -> bool:
        """Whether a file is registered under name or a check was set for it, and it was not removed."""
        if not isinstance(name, str):
            return False
        if name in self._changed:
            return self._changed[name] is not None
        stem = name.replace("-", "_")
        return "_" not in name and stem.isidentifier() and Path(registered.__path__[0], f"{stem}.py").is_file()

    def __getitem__(self, name: str) -> Callable[[], bool]:
        """Return the function registered under name, or the one set for it, and raise KeyError for an unknown name."""
        if name not in self:
            raise KeyError(name)
        if (check := self._changed.get(name)) is not None:
            return check
        return import_module(f"{registered.__name__}.{name.replace('-', '_')}").check

    def __setitem__(self, name: str, check: Callable[[], bool]) -> None:
        self._changed[name] = check

    def __delitem__(self, name: str) -> None:
        if name not in self:
            raise KeyError(name)
        self._changed[name] = None

    def __iter__(self) -> Iterator[str]:
        listed = (module.name.replace("_", "-") for module in iter_modules(registered.__path__))
        return (name for name in dict.fromkeys((*listed, *self._changed)) if self._changed.get(name, name) is not None)

    def __len__(self) -> int:
        return sum(1 for _ in self)
