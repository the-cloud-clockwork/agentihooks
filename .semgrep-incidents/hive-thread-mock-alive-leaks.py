import threading
from types import SimpleNamespace
from typing import Any
from unittest import mock
from unittest.mock import Mock, patch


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
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(recovery.threading, "Thread", Mock(return_value=worker))


def test_any_shared_thread_replacement(monkeypatch: Any, module: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(module.threading, "Thread", Mock())


def test_shared_thread_methods(monkeypatch: Any, module: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(module.threading.Thread, "start", Mock())


def test_import_alias(monkeypatch: Any) -> None:
    import threading as threads

    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(threads, "Thread", Mock())


def test_dotted_target(monkeypatch: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr("threading.Thread.start", Mock())


def test_builtin_setattr(module: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    setattr(module.threading, "Thread", Mock())


def test_class_double(monkeypatch: Any, module: Any) -> None:
    class Worker:
        def __init__(self) -> None:
            self.alive = True

        def is_alive(self) -> bool:
            return self.alive

    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr(module.threading, "Thread", Worker)


def test_qualified_dotted_target(monkeypatch: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr("scripts.hive.config_probes.threading.Thread", Mock())
    # ruleid: hive-thread-mock-alive-leaks
    monkeypatch.setattr("scripts.hive.config_probes.threading.Thread.start", Mock())


def test_mock_patch_targets(module: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    patch("threading.Thread", Mock())
    # ruleid: hive-thread-mock-alive-leaks
    mock.patch("scripts.hive.config_probes.threading.Thread", new=Mock())
    # ruleid: hive-thread-mock-alive-leaks
    patch("threading.Thread.start")
    # ruleid: hive-thread-mock-alive-leaks
    patch("scripts.hive.config_probes.threading.Thread.join", new=Mock())
    # ruleid: hive-thread-mock-alive-leaks
    patch.object(threading, "Thread", Mock())
    # ruleid: hive-thread-mock-alive-leaks
    mock.patch.object(module.threading, "Thread", new=Mock())
    # ruleid: hive-thread-mock-alive-leaks
    patch.object(threading.Thread, "start")
    # ruleid: hive-thread-mock-alive-leaks
    patch.object(module.threading.Thread, "join", new=Mock())
    # ok: hive-thread-mock-alive-leaks
    patch("scripts.hive.config_probes.threading", SimpleNamespace(Thread=Mock()))
    # ok: hive-thread-mock-alive-leaks
    patch.object(module, "threading", SimpleNamespace(Thread=Mock()))
    # ok: hive-thread-mock-alive-leaks
    patch.object(module, "Thread", Mock())
    # ok: hive-thread-mock-alive-leaks
    patch("scripts.hive.config_probes.Thread", Mock())
    # ok: hive-thread-mock-alive-leaks
    patch("threading.ThreadPoolExecutor", Mock())


def test_keyword_mock_patch_targets(module: Any) -> None:
    # ruleid: hive-thread-mock-alive-leaks
    patch(target="threading.Thread", new=Mock())
    # ruleid: hive-thread-mock-alive-leaks
    patch(target="threading.Thread.join")
    # ruleid: hive-thread-mock-alive-leaks
    patch.object(target=threading, attribute="Thread", new=Mock())
    # ruleid: hive-thread-mock-alive-leaks
    patch.object(threading.Thread, attribute="start", new=Mock())
    # ruleid: hive-thread-mock-alive-leaks
    patch.object(target=module.threading.Thread, attribute="join")
    # ok: hive-thread-mock-alive-leaks
    patch(target="scripts.hive.config_probes.threading", new=SimpleNamespace(Thread=Mock()))
    # ok: hive-thread-mock-alive-leaks
    patch.object(target=module, attribute="Thread", new=Mock())


# ruleid: hive-thread-mock-alive-leaks
@patch("threading.Thread")
def test_mock_patch_decorator(worker: Any) -> None:
    worker()


def test_mock_patch_context() -> None:
    # ruleid: hive-thread-mock-alive-leaks
    with patch.object(threading.Thread, "start"):
        pass
