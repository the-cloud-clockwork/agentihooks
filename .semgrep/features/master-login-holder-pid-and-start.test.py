def holders(folder):
    held = _read(folder / OWNER).get("holders").items()
    # ruleid: master-login-holder-pid-and-start
    return {owner: pid for owner, pid in held if _alive(pid)}


# ruleid: master-login-holder-pid-and-start
def _claim(folder, name, pid, alive):
    held = _read(folder / OWNER)
    # ruleid: master-login-holder-pid-and-start
    holders = {owner: found for owner, found in held["holders"].items() if alive(found)}
    _write(folder / OWNER, {"holders": {**holders, name: pid}})


# ok: master-login-holder-pid-and-start
def _claim(folder, name, pid, alive):
    held = _read(folder / OWNER)
    # ok: master-login-holder-pid-and-start
    holders = _running(held, alive)
    starts = _starts({**held[STARTS], name: start_time(pid)}, {*holders, name})
    _write(folder / OWNER, {"holders": {**holders, name: pid}, **starts})


def _running(held, alive):
    starts = held.get(STARTS)
    # ok: master-login-holder-pid-and-start
    return {
        owner: pid
        for owner, pid in held["holders"].items()
        if alive(pid) and (owner not in starts or start_time(pid) == starts[owner])
    }
