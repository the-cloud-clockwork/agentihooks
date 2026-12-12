def _held_through_the_store_prompt(login, prog, pid):
    # ruleid: master-login-slot-scope
    epoch = login.claim(prog, pid, alone=True)
    return epoch


def _held_positionally_through_the_store_prompt(login, prog, pid, alive):
    # ruleid: master-login-slot-scope
    epoch = login.claim(prog, pid, alive, 0, True)
    return epoch


def _held_in_the_slot_folder_by_keyword(login, folder, prog, pid, alive):
    # ruleid: master-login-slot-scope
    epoch = login._claim(folder, prog, pid, alive, 0, alone=True)
    return epoch


def _held_in_the_slot_folder_positionally(login, folder, prog, pid, alive):
    # ruleid: master-login-slot-scope
    epoch = login._claim(folder, prog, pid, alive, 0, True)
    return epoch


def _shared_claim(login, prog, pid, alive):
    # ok: master-login-slot-scope
    epoch = login.claim(prog, pid, alive, 0, False)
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


def _held_for_the_native_login_without_the_epoch(login, prog, pid, run):
    # ok: master-login-slot-scope
    with login.holding(prog, pid, alone=True):
        run()
