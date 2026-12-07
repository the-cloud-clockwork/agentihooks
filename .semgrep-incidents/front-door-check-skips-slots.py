from collections.abc import Mapping
from pathlib import Path

from scripts import master_claude_login as login
from scripts.routing import native_login


def _front(environ: Mapping[str, str], cwd: Path) -> tuple[dict[str, str], str]:
    target, found = login.prepare(environ, cwd)
    child = login.child(environ, target, found)
    # ruleid: front-door-check-skips-slots
    try:
        native_login.check(child, found)
    except native_login.LoginError as exc:
        login.release(target, environ)
        raise login.LoginRefused(str(exc)) from exc
    return child, found


def _front_moved(environ: Mapping[str, str], cwd: Path) -> tuple[dict[str, str], str]:
    target, found = login.prepare(environ, cwd)
    child = login.child(environ, target, found)
    # ok: front-door-check-skips-slots
    try:
        native_login.check(child, found)
    except native_login.LoginError as exc:
        moved = login.move(environ, cwd, target)
        if moved is None:
            login.release(target, environ)
            raise login.LoginRefused(str(exc)) from exc
        target, found = moved
        child = login.child(environ, target, found)
    return child, found
