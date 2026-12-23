from collections.abc import Callable
from importlib import import_module
from typing import Any


class Hooks:
    def __init__(self) -> None:
        self._modules = dict[str, Any]()

    def _load(self, name: str, load: Callable[[], Any]) -> Any:
        if name not in self._modules:
            self._modules[name] = load()
        return self._modules[name]

    @property
    def account_sessions(self) -> Any:
        return self._load("hooks.context.account_sessions", lambda: import_module("hooks.context.account_sessions"))

    @property
    def config(self) -> Any:
        return self._load("hooks.config", lambda: import_module("hooks.config"))

    @property
    def conditions(self) -> Any:
        return self._load("hooks.context.conditions", lambda: import_module("hooks.context.conditions"))

    @property
    def filters(self) -> Any:
        return self._load("hooks.filters.check", lambda: import_module("hooks.filters.check"))

    @property
    def operator_words(self) -> Any:
        return self._load("hooks.context.operator_words", lambda: import_module("hooks.context.operator_words"))

    @property
    def classifier(self) -> Any:
        def load() -> Any:
            import_module("hooks.classifier.code_rules")
            import_module("hooks.classifier.runner")
            return import_module("hooks.classifier")

        return self._load("hooks.classifier", load)

    @property
    def profile_chain(self) -> Any:
        return self._load("hooks.context.profile_chain", lambda: import_module("hooks.context.profile_chain"))
