from scripts import master_claude_login, master_logins


def roomiest_first(offered, now):
    # ruleid: master-login-current-slot
    return sorted(offered, key=lambda number: (-master_logins.left(offered[number], now), number))


def least_used_first(offered, now):
    # ruleid: master-login-current-slot
    return sorted(offered, key=lambda number: master_logins.usage(offered[number], now)[1])


def five_hour_gate(account, now):
    # ruleid: master-login-current-slot
    return master_logins.usage(account, now)[0] >= 99.0


def current_slot_first(offered, now):
    # ok: master-login-current-slot
    return master_claude_login.in_order(offered, now)


def room(account, now):
    # ok: master-login-current-slot
    return master_logins.left(account, now)
