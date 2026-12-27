def ordered_by_the_holder_counter(stored: dict[str, str], epoch: int, generation: int) -> bool:
    # ruleid: feature-master-login-order-by-dates
    return (int(stored.get("epoch", 0)), int(stored.get("generation", 0))) >= (epoch, generation)


def ordered_by_the_dates_of_the_login(stored: dict[str, str], grant: dict[str, object]) -> bool:
    # ok: feature-master-login-order-by-dates
    return order(stored_grant(stored)) >= order(grant)


def second_writer(bao: object, number: int, entries: dict[str, str]) -> None:
    # ruleid: feature-master-login-one-writer
    openbao_kv.merge(bao, login.creds(number), entries)


def second_claim(bao: object, number: int) -> None:
    # ruleid: feature-master-login-one-writer
    openbao_kv.update(bao, creds(number), lambda current: {"renewer": "here"})


def publish(bao: object, number: int, entries: dict[str, str]) -> None:
    # ok: feature-master-login-one-writer
    openbao_kv.update(bao, creds(number), lambda current: entries)
    # ruleid: feature-master-login-one-writer
    openbao_kv.merge(bao, creds(number), entries)


def remove(bao: object, number: int) -> None:
    # ok: feature-master-login-one-writer
    openbao_kv.merge(bao, creds(number), {}, ("grant",))


def renewal(bao: object, number: int) -> None:
    # ok: feature-master-login-one-writer
    openbao_kv.update(bao, creds(number), lambda current: {"renewer": "here"})


def codex_refresh(bao: object, path: str, entries: dict[str, str]) -> None:
    # ok: feature-master-login-one-writer
    openbao_kv.merge(bao, path, entries)


def launch_swaps_the_account(stored: dict[str, str], target: object) -> None:
    # ruleid: feature-master-login-former-login-kept-aside
    restore(stored, target, replace=True)


def recovery_swaps_the_account(stored: dict[str, str], target: object) -> None:
    # ruleid: feature-master-login-former-login-kept-aside
    login.restore(stored, target, force=True, replace=True)


def sync(stored: dict[str, str], target: object, left: bool) -> None:
    # ok: feature-master-login-former-login-kept-aside
    restore(stored, target, replace=left)


def launch_restores(stored: dict[str, str], target: object) -> None:
    # ok: feature-master-login-former-login-kept-aside
    restore(stored, target, force=True)
