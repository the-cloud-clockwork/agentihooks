from importlib import import_module
from typing import Any


class Hooks:
    def __init__(self) -> None:
        self._modules = dict[str, Any]()

    def _load(self, name: str, *children: str) -> Any:
        if name not in self._modules:
            for child in children:
                import_module(f"{name}.{child}")
            self._modules[name] = import_module(name)
        return self._modules[name]

    @property
    def account_sessions(self) -> Any:
        return self._load("hooks.context.account_sessions")

    @property
    def config(self) -> Any:
        return self._load("hooks.config")

    @property
    def conditions(self) -> Any:
        return self._load("hooks.context.conditions")

    @property
    def filters(self) -> Any:
        return self._load("hooks.filters.check")

    @property
    def operator_words(self) -> Any:
        return self._load("hooks.context.operator_words")

    @property
    def classifier(self) -> Any:
        return self._load("hooks.classifier", "code_rules", "runner")

    @property
    def profile_chain(self) -> Any:
        return self._load("hooks.context.profile_chain")
