def provenance(login: object, number: int) -> object:
    # ruleid: feature-master-login-provenance-passive
    return login.login_account(number)


def provenance(login: object, number: int) -> object:
    # ruleid: feature-master-login-provenance-passive
    return login.checked(number)


def provenance(login: object, number: int) -> object:
    # ruleid: feature-master-login-provenance-passive
    return login.stored(number)


def provenance(login: object, number: int) -> object:
    # ok: feature-master-login-provenance-passive
    return login.root(number)


def provenance(login: object, number: int) -> object:
    # ruleid: feature-master-login-provenance-passive
    return cast("Callable[..., Any]", login.login_account)(number)


def provenance(login: object, number: int) -> object:
    # ok: feature-master-login-provenance-passive
    return cast("Callable[..., Any]", login.root)(number)


# ruleid: feature-master-login-provenance-passive
def main(entry: object, options: object) -> object:
    if cast("Callable[..., Any]", entry.native)("sign-ins"):
        return 2
    if options.provenance is not None:
        return provenance(options.provenance)


# ok: feature-master-login-provenance-passive
def main(entry: object, options: object) -> object:
    if options.provenance is not None:
        return provenance(options.provenance)
    if cast("Callable[..., Any]", entry.native)("sign-ins"):
        return 2


# ruleid: feature-master-login-provenance-passive
def main(entry: object, options: object) -> object:
    if entry.native("sign-ins"):
        return 2
    if options.provenance is not None:
        return provenance(options.provenance)


# ok: feature-master-login-provenance-passive
def main(entry: object, options: object) -> object:
    if options.provenance is not None:
        return provenance(options.provenance)
    if entry.native("sign-ins"):
        return 2
