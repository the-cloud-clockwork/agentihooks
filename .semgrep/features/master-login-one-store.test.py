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


def _wanted(stored: dict[str, str]) -> dict[str, object]:
    full = stored_grant(stored)
    if renews() and (stored.get("renewer") or machine()) == machine():
        # ruleid: feature-master-login-key-in-keeper-folder
        return full
    # ok: feature-master-login-key-in-keeper-folder
    return {key: value for key, value in full.items() if key != RENEWAL}


def _renew(environ: dict[str, str], number: int) -> None:
    target, folder = home(number), keeper_folder(number)
    # ruleid: feature-master-login-key-in-keeper-folder
    native_login.rejected({**child(environ, folder), SELECTORS[1]: str(target)}, login_account(number))
    # ruleid: feature-master-login-key-in-keeper-folder
    native_login.rejected(child(environ, target), login_account(number))
    # ok: feature-master-login-key-in-keeper-folder
    native_login.rejected(child(environ, keeper_folder(number)), login_account(number))


def _usable(session: dict[str, str], found: str) -> bool:
    # ok: feature-master-login-key-in-keeper-folder
    return not native_login.rejected(session, found)


def _tended(environ: dict[str, str], number: int) -> None:
    # ruleid: feature-master-login-key-in-keeper-folder
    native_login.rejected(child(environ, home(number)), login_account(number))


def a_request_on_folder_settings_built_by_hand(environ: dict[str, str], number: int) -> None:
    # ruleid: feature-master-login-key-in-keeper-folder
    native_login.rejected({**environ, SELECTORS[0]: str(keeper_folder(number))}, login_account(number))
    session = {**child(environ, keeper_folder(number)), SELECTORS[1]: str(home(number))}
    # ruleid: feature-master-login-key-in-keeper-folder
    native_login.rejected(session, login_account(number))


def a_slot_given_the_whole_stored_login(stored: dict[str, str], number: int) -> None:
    target, full = home(number), stored_grant(stored)
    # ruleid: feature-master-login-key-in-keeper-folder
    _write(target / CREDENTIALS, {GRANT: full})
    # ruleid: feature-master-login-key-in-keeper-folder
    _write(home(number) / CREDENTIALS, {**_read(home(number) / CREDENTIALS), GRANT: stored_grant(stored)})


def the_keeper_writes_the_whole_login_into_its_own_folder(asked: dict[str, str], number: int) -> None:
    folder, sent = keeper_folder(number), stored_grant(asked)
    # ok: feature-master-login-key-in-keeper-folder
    _write(folder / CREDENTIALS, {GRANT: sent})


def restore(stored: dict[str, str], target: object) -> None:
    full, grant, local = stored_grant(stored), _wanted(stored), _grant(target)
    # ok: feature-master-login-key-in-keeper-folder
    _write(target / CREDENTIALS, {**_read(target / CREDENTIALS), GRANT: grant})
    # ruleid: feature-master-login-key-in-keeper-folder
    _write(target / CREDENTIALS, {**_read(target / CREDENTIALS), GRANT: full})


def _settle(bao: object, number: int, now: float, sent: object = None) -> bool:
    folder = keeper_folder(number)
    # ruleid: feature-master-login-key-in-keeper-folder
    keep(bao, folder, 1, number)
    # ok: feature-master-login-key-in-keeper-folder
    keep(bao, folder, 1, number, renewed=True)
    return False


def _awaited(stored: dict[str, str], now: float) -> bool:
    # ruleid: feature-master-login-key-in-keeper-folder
    return _resting(stored, now) and stored.get(ASKED) != "here"


def a_launch_awaits_no_request_of_a_refused_login(stored: dict[str, str], now: float) -> bool:
    def _awaited(stored: dict[str, str], now: float) -> bool:
        # ok: feature-master-login-key-in-keeper-folder
        return _resting(stored, now) and not marked(stored) and stored.get(ASKED) != "here"

    return _awaited(stored, now)
