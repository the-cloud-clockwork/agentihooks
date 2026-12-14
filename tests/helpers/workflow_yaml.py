"""Parses each workflow or action YAML text once per test session and hands every caller its own copy."""

from copy import deepcopy
from functools import cache
from pathlib import Path
from typing import Any

import yaml

LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@cache
def parsed(text: str) -> Any:
    """The document in text, parsed by the C loader when it is built and shared by every caller."""
    return yaml.load(text, Loader=LOADER)


def load_yaml(path: Path) -> Any:
    """A private copy of the document at path, so a test that mutates it never changes another test's view."""
    return deepcopy(parsed(path.read_text()))
