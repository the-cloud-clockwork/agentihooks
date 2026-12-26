from collections.abc import Mapping
from typing import Any


def restored_over_an_older_copy(login: Any, number: int, copy: Mapping[str, str]) -> None:
    with login._locked(login.root(number)) as folder:
        if login.holders(folder):
            return
        # ruleid: slot-restore-without-set-aside
        login.restore(copy, login.home(number))


def restored_under_a_running_session(login: Any, number: int, copy: Mapping[str, str], name: str) -> None:
    with login._locked(login.root(number)) as folder:
        target = login.home(number)
        if target.is_dir() and not login._inside(folder, name):
            login._aside(folder, target)
        # ruleid: slot-restore-without-set-aside
        login.restore(copy, target)


def restored_after_setting_the_older_copy_aside(login: Any, number: int, copy: Mapping[str, str], name: str) -> None:
    with login._locked(login.root(number)) as folder:
        if login._inside(folder, name):
            return
        target = login.home(number)
        login._aside(folder, target)
        if not login.holders(folder):
            # ok: slot-restore-without-set-aside
            login.restore(copy, target)
