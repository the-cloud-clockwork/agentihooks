from collections.abc import Mapping
from pathlib import Path

from scripts import master_claude_login as login
from scripts.routing import native_login


def _front(environ: Mapping[str, str], cwd: Path) -> tuple[dict[str, str], str]:
    target, found = login.prepare(environ, cwd)
    child = login.child(environ, target, found)
    try:
        # ruleid: front-door-check-skips-slots
        native_login.check(child, found)
    except native_login.LoginError as exc:
        login.release(target, environ)
        raise login.LoginRefused(str(exc)) from exc
    return child, found


def _front_moved(environ: Mapping[str, str], cwd: Path) -> tuple[dict[str, str], str]:
    claimed, found = login.prepare(environ, cwd)
    # ok: front-door-check-skips-slots
    usable = (claimed, found) if login.checked(claimed, environ, found) else login.move(environ, cwd, claimed)
    if usable is None:
        login.release(claimed, environ)
        raise login.LoginRefused(native_login.EXPIRED)
    target, found = usable
    return login.child(environ, target, found), found
