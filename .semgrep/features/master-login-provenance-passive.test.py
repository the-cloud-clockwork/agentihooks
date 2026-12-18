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
