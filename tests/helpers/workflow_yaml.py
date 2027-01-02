"""Parses each workflow or action YAML text once per test session and hands every caller its own copy."""

from copy import deepcopy
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

import pytest
import yaml

LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@cache
def parsed(text: str) -> Any:
    """The document in text, parsed by the C loader when it is built and shared by every caller."""
    return yaml.load(text, Loader=LOADER)


recent = lru_cache(maxsize=128)(parsed.__wrapped__)
read_slowly = yaml.safe_load


def read_once(stream: object) -> Any:
    """What yaml.safe_load returns, its text parsed by the C loader the first time and copied from then on."""
    return deepcopy(recent(stream)) if isinstance(stream, str) else read_slowly(stream)


@pytest.fixture
def texts_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the code under test read a workflow it reads again and again without parsing the same text anew."""
    monkeypatch.setattr(yaml, "safe_load", read_once)


def load_yaml(path: Path) -> Any:
    """A private copy of the document at path, so a test that mutates it never changes another test's view."""
    return deepcopy(parsed(path.read_text()))
