# ruleid: master-login-no-token
def launch_token(binary, args, environ, report, forced=False):
    execute("claude", account, environ, invoke, master=True)


# ok: master-login-no-token
def launch_token(slug, name):
    return minted(slug, name)


def launch_claude(binary, args, environ, report):
    prepared = prepare_launch(environ, cwd)
    if prepared is None:
        # ruleid: master-login-no-token
        return launch_token(binary, args, environ, report)


def launch_claude(binary, args, environ, report):
    try:
        child, found, number = _front(environ, cwd)
    except login.LoginRefused as exc:
        if forced:
            # ruleid: master-login-no-token
            return login.launch_token(binary, args, environ, report, forced=forced)
        raise RoutingError(str(exc)) from exc


def launch_claude(binary, args, environ, report):
    # ruleid: master-login-no-token
    decision = _overflow_credential(environ, claude_bin=binary)
    # ruleid: master-login-no-token
    child = router.launch_environment(decision, environ)


def prepare_launch(environ, cwd):
    # ruleid: master-login-no-token
    return router.select_credential(environ)


def launch_claude(binary, args, environ, report):
    try:
        target, found = prepare_launch(environ, cwd)
    except LoginRefused as exc:
        # ok: master-login-no-token
        raise RoutingError(str(exc)) from exc
    # ok: master-login-no-token
    execute("claude", found, child(environ, target, found), invoke)


def select_launch_credential(environ, **options):
    # ok: master-login-no-token
    return _overflow_credential(environ, **options)


# ruleid: master-login-no-token
MASTER_CLAUDE_LOGIN = _env_bool(SETTING, "false")


def enabled(lane, harness):
    # ruleid: master-login-no-token
    return hooks_config.MASTER_CLAUDE_LOGIN is True and lane == LANE and harness == "claude"


def signed_in(environ):
    # ruleid: master-login-no-token
    return environ.get("AGENTIHOOKS_MASTER_CLAUDE_LOGIN") == "true"


# ok: master-login-no-token
def enabled(lane, harness):
    return lane == LANE and harness == "claude"
