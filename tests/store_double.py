"""The swarm's store for tests: StoreDouble, a client, and StoreServer, whose keys the doubles of one server share.

tests/store_double_client.py defines both on the production client, which loads redis. A test module may import them from
here at its top: that loads no redis, which comes with the first use. The key guard is imported at once, because it names
the prefix of the test keys, which a store module reads as it loads.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

import tests.redis_key_guard  # noqa: F401


class _Loaded:
    """A class of the client module, loaded once it is called, subclassed, asked about an instance or patched."""

    def __init__(self, name: str) -> None:
        vars(self)["_name"] = name

    @property
    def _real(self) -> Any:
        return getattr(import_module("tests.store_double_client"), vars(self)["_name"])

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._real(*args, **kwargs)

    def __mro_entries__(self, bases: tuple[Any, ...]) -> tuple[type, ...]:
        return (self._real,)

    def __instancecheck__(self, instance: object) -> bool:
        return isinstance(instance, self._real)

    def __getattr__(self, name: str) -> Any:
        """pytest asks every name of a test module for private attributes, which must load nothing."""
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._real, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._real, name, value)


if TYPE_CHECKING:
    from tests.store_double_client import StoreDouble as StoreDouble
    from tests.store_double_client import StoreServer as StoreServer
else:
    StoreDouble, StoreServer = _Loaded("StoreDouble"), _Loaded("StoreServer")
