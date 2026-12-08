from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock


def test_a_factory_of_live_mocks_on_the_shared_module(monkeypatch: Any, daemon: Any) -> None:
    def thread(*, target: Any, args: tuple[Any, ...], daemon: bool) -> Mock:
        worker = Mock()
        worker.start.side_effect = lambda: target(*args)
        worker.is_alive.return_value = True
        return worker

    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(daemon.threading, "Thread", thread)


def test_one_live_mock_on_the_shared_module(monkeypatch: Any, recovery: Any) -> None:
    worker = Mock()
    worker.is_alive.return_value = True
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(recovery.threading, "Thread", Mock(return_value=worker))


def test_a_factory_of_live_mocks_on_the_module_under_test(monkeypatch: Any, recovery: Any) -> None:
    def thread(*, target: Any, args: tuple[Any, ...], daemon: bool) -> Mock:
        worker = Mock()
        worker.is_alive.return_value = True
        return worker

    # ok: hive-thread-mock-alive-leaks
    monkeypatch.setattr(recovery, "threading", SimpleNamespace(Thread=thread))


def test_a_finished_mock_on_the_shared_module(monkeypatch: Any, recovery: Any) -> None:
    worker = Mock()
    worker.is_alive.return_value = False
    # ok: hive-thread-mock-alive-leaks
    monkeypatch.setattr(recovery.threading, "Thread", Mock(return_value=worker))
