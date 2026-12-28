import os
import shutil
from unittest import mock

import pytest

from scripts import claude_login

SIZE = os.terminal_size((80, 24))


def refuses_a_call_the_real_function_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(claude_login.shutil, "get_terminal_size", lambda: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(claude_login.shutil, "get_terminal_size", lambda fallback: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(shutil, "get_terminal_size", lambda size=(80, 24): SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(shutil, "get_terminal_size", lambda *args: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr("shutil.get_terminal_size", lambda: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr("scripts.claude_login.shutil.get_terminal_size", lambda: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    setattr(shutil, "get_terminal_size", lambda: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    shutil.get_terminal_size = lambda: SIZE
    # ruleid: terminal-size-stub-refuses-fallback
    with mock.patch("shutil.get_terminal_size", lambda: SIZE):
        pass
    # ruleid: terminal-size-stub-refuses-fallback
    with mock.patch("shutil.get_terminal_size", new=lambda: SIZE):
        pass
    # ruleid: terminal-size-stub-refuses-fallback
    with mock.patch.object(shutil, "get_terminal_size", lambda: SIZE):
        pass
    # ruleid: terminal-size-stub-refuses-fallback
    with mock.patch.object(shutil, "get_terminal_size", new=lambda: SIZE):
        pass


def names_a_function_that_refuses_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def narrow() -> os.terminal_size:
        return SIZE

    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(shutil, "get_terminal_size", narrow)


def encoded_and_joined_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr("sh" "util.get_terminal_size", lambda: SIZE)
    # ruleid: terminal-size-stub-refuses-fallback
    monkeypatch.setattr("\x73hutil.get_terminal_size", lambda: SIZE)


def a_closure_keeps_the_narrow_terminal_function(monkeypatch: pytest.MonkeyPatch) -> None:
    def narrow() -> os.terminal_size:
        return SIZE

    def swap() -> None:
        # ruleid: terminal-size-stub-refuses-fallback
        monkeypatch.setattr(shutil, "get_terminal_size", narrow)

    swap()


def takes_what_the_real_function_takes(monkeypatch: pytest.MonkeyPatch) -> None:
    def typed(fallback: tuple[int, int] = (80, 24)) -> os.terminal_size:
        return SIZE

    def anything(*args: object, **kwargs: object) -> os.terminal_size:
        return SIZE

    # ok: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(shutil, "get_terminal_size", typed)
    # ok: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(shutil, "get_terminal_size", anything)
    # ok: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(claude_login.shutil, "get_terminal_size", lambda fallback=(80, 24): SIZE)
    # ok: terminal-size-stub-refuses-fallback
    monkeypatch.setattr("shutil.get_terminal_size", lambda *args, **kwargs: SIZE)
    # ok: terminal-size-stub-refuses-fallback
    with mock.patch("shutil.get_terminal_size", return_value=SIZE):
        pass


def replaces_another_function(monkeypatch: pytest.MonkeyPatch) -> None:
    # ok: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(os, "get_terminal_size", lambda descriptor: SIZE)
    # ok: terminal-size-stub-refuses-fallback
    monkeypatch.setattr(shutil, "which", lambda name: None)
