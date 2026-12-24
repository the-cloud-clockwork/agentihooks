# ok: feature-quick-master-operator-grace
def _stop(now, environ):
    found = _member(environ)
    if not now:
        _hold(found.folder, environ)
    unregister(environ, found)


# ruleid: feature-quick-master-operator-grace
def _stop(now, environ):
    found = _member(environ)
    unregister(environ, found)


# ruleid: feature-quick-master-operator-grace
def _relaunch(args, environ):
    return launch.force(args.folder, args.seat, environ)


# ok: feature-quick-master-operator-grace
def close_master(close_argv, relaunch_argv, claim, folder, pid):
    alive = _outlast(folder, pid, claim)
    if alive:
        close_and_relaunch(close_argv, relaunch_argv, claim)


# ruleid: feature-quick-master-operator-grace
def close_master(close_argv, relaunch_argv, claim, folder, pid):
    close_and_relaunch(close_argv, relaunch_argv, claim)
