import json
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch


def _renewed(sign_in: Callable[[Mapping[str, str], Path, str], str]) -> bool:
    from scripts import master_claude_login as login
    from scripts import master_login_renewal as renewal

    try:
        renewal.renew(1, {}, sign_in)
    except login.LoginRefused:
        return False
    return True


def _living(
    bao: object, target: Path, record: dict[str, str], sign_in: Callable[[Mapping[str, str], Path, str], str]
) -> bool:
    from scripts import master_claude_login as login
    from scripts import master_login_renewal as renewal
    from scripts import openbao_kv

    before = dict(record)
    if login.publish(cast("openbao_kv.OpenBao", bao), target, 0, number=1) or login.way(record, target) != login.TAKE:
        return False
    if record != before:
        return False
    with patch.object(renewal, "by_hand", sign_in):
        return _renewed(sign_in)


def _reset(record: dict[str, str], old: Mapping[str, object], account: Mapping[str, str], kind: str) -> None:
    from scripts import master_claude_login as login

    record.clear()
    record.update({"grant": json.dumps(old), "account": json.dumps(account)})
    if kind == "refused":
        record[login.REFUSED] = login.digest(old)
    elif kind == "keyless":
        record["grant"] = json.dumps({key: value for key, value in old.items() if key != login.RENEWAL})


def replaced() -> bool:
    from scripts import master_claude_login as login
    from scripts import master_login_renewal as renewal
    from scripts import openbao_kv

    old: dict[str, object] = {
        "accessToken": "old-probe-access",
        "refreshToken": "old-probe-refresh",
        "expiresAt": 200,
        "refreshTokenExpiresAt": 2000,
    }
    new = {**old, "accessToken": "new-probe-access", "refreshTokenExpiresAt": 1000}
    account = {"emailAddress": "probe@example.test"}
    record: dict[str, str] = {}
    bao = cast("openbao_kv.OpenBao", object())

    def write(target: Path, grant: Mapping[str, object]) -> None:
        (target / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
        (target / login.CONFIG).write_text(json.dumps({login.ACCOUNT: account}))

    def sign_in(environ: Mapping[str, str], target: Path, found: str) -> str:
        write(target, new)
        return ""

    def read(store: object, key: str) -> tuple[dict[str, str], int]:
        return dict(record), 1

    def update(store: object, key: str, change: Callable[[dict[str, str]], dict[str, str]]) -> None:
        record.update(change(dict(record)))

    with (
        TemporaryDirectory() as folder,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(openbao_kv, "from_env", return_value=bao),
        patch.object(openbao_kv, "read", side_effect=read),
        patch.object(openbao_kv, "update", side_effect=update),
        patch.object(login, "logins", side_effect=lambda: {1: login.login_account(1)}),
        patch.object(login, "sync", return_value=login.TAKE),
        patch.object(renewal.native_login, "check"),
        patch.object(renewal.native_login, "answered", return_value=True),
    ):
        target = login.home(1)
        target.mkdir(parents=True)
        for kind in ("refused", "keyless"):
            _reset(record, old, account, kind)
            write(target, new)
            if login.way(record, target) != login.PUBLISH or not login.publish(bao, target, 0, number=1):
                return False
            if login.stored_grant(record) != new:
                return False
            _reset(record, old, account, kind)
            write(target, old)
            if not _renewed(sign_in) or login.stored_grant(record) != new or record.get(login.REFUSED):
                return False
        _reset(record, old, account, "keyless")
        write(target, old)
        if login.way(record, target) != login.PUBLISH or not login.publish(bao, target, 0, number=1):
            return False
        _reset(record, old, account, "living")
        write(target, new)
        return _living(bao, target, record, sign_in) and login.stored_grant(record) == new
