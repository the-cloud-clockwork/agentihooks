def cmd_init_unified(args: object) -> None:
    install_global(args)
    # ruleid: init-deps-skips-forced-recheck
    deps_preflight.ensure()


def cmd_init_unified(args: object) -> None:
    install_global(args)
    # ruleid: init-deps-skips-forced-recheck
    deps_preflight.ensure(force=False)


def cmd_init_unified(args: object) -> None:
    install_global(args)
    # ok: init-deps-skips-forced-recheck
    deps_preflight.ensure(force=True)


def launch(args: object) -> None:
    # ok: init-deps-skips-forced-recheck
    deps_preflight.ensure()


def ensure(*, quiet: bool = False, force: bool = False) -> int:
    paths = manifest_paths()
    # ruleid: init-deps-skips-forced-recheck
    if not paths or stamp_fresh(*paths):
        return 0
    with _lock():
        # ruleid: init-deps-skips-forced-recheck
        if stamp_fresh(*paths):
            return 0
        return install_declared(quiet=quiet)


def ensure(*, quiet: bool = False, force: bool = False) -> int:
    paths = manifest_paths()
    # ok: init-deps-skips-forced-recheck
    if not paths or (not force and stamp_fresh(*paths)):
        return 0
    with _lock():
        # ok: init-deps-skips-forced-recheck
        if not force and stamp_fresh(*paths):
            return 0
        return install_declared(quiet=quiet)


def ordinary_preflight(paths: list) -> bool:
    # ok: init-deps-skips-forced-recheck
    return stamp_fresh(*paths)
