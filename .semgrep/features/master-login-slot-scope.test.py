def _held_through_the_store_prompt(login, prog, pid):
    # ruleid: master-login-slot-scope
    epoch = login.claim(prog, pid, alone=True)
    return epoch


def _held_outside_a_with(login, prog, pid):
    # ruleid: master-login-slot-scope
    scope = login.holding(prog, pid, alone=True)
    return scope


def _held_for_the_native_login_only(login, prog, pid, run):
    # ok: master-login-slot-scope
    with login.holding(prog, pid, alone=True) as epoch:
        run()
    return epoch
