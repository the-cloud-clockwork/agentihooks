from importlib import import_module
from typing import Any


def __getattr__(name: str) -> Any:
    modules = {
        "account_sessions": "hooks.context.account_sessions",
        "config": "hooks.config",
        "conditions": "hooks.context.conditions",
        "filters": "hooks.filters.check",
        "operator_words": "hooks.context.operator_words",
        "classifier": "hooks.classifier",
        "profile_chain": "hooks.context.profile_chain",
    }
    if name not in modules:
        raise AttributeError(name)
    if name == "classifier":
        import_module("hooks.classifier.code_rules")
        import_module("hooks.classifier.runner")
    return import_module(modules[name])
