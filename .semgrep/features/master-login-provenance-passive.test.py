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


def main(entry: object, options: object) -> object:
    # ruleid: feature-master-login-provenance-passive
    if entry.native("sign-ins"):
        return 2
    if options.provenance is not None:
        return provenance(options.provenance)


def main(entry: object, options: object) -> object:
    # ok: feature-master-login-provenance-passive
    if options.provenance is not None:
        return provenance(options.provenance)
    if entry.native("sign-ins"):
        return 2
