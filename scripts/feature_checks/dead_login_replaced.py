import json
from collections.abc import Callable, Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch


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

    def update(store: object, key: str, change: Callable[[dict[str, str]], dict[str, str]]) -> None:
        record.update(change(dict(record)))

    def reset(kind: str) -> None:
        record.clear()
        record.update({"grant": json.dumps(old), "account": json.dumps(account)})
        if kind == "refused":
            record[login.REFUSED] = login.digest(old)
        elif kind == "keyless":
            record["grant"] = json.dumps({key: value for key, value in old.items() if key != login.RENEWAL})

    with (
        TemporaryDirectory() as folder,
        patch.object(login.hooks_config, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(openbao_kv, "from_env", return_value=bao),
        patch.object(openbao_kv, "read", side_effect=lambda store, key: (dict(record), 1)),
        patch.object(openbao_kv, "update", side_effect=update),
        patch.object(login, "logins", side_effect=lambda: {1: login.login_account(1)}),
        patch.object(login, "sync", return_value=login.TAKE),
        patch.object(renewal.native_login, "check"),
        patch.object(renewal.native_login, "answered", return_value=True),
    ):
        target = login.home(1)
        target.mkdir(parents=True)
        for kind in ("refused", "keyless"):
            reset(kind)
            write(target, new)
            if login.way(record, target) != login.PUBLISH or not login.publish(bao, target, 0, number=1):
                return False
            if login.stored_grant(record) != new:
                return False
            reset(kind)
            write(target, old)
            try:
                renewal.renew(1, {}, sign_in)
            except login.LoginRefused:
                return False
            if login.stored_grant(record) != new or record.get(login.REFUSED):
                return False
        reset("living")
        write(target, new)
        before = dict(record)
        if login.publish(bao, target, 0, number=1) or login.way(record, target) != login.TAKE:
            return False
        if record != before:
            return False
        write(target, old)
        with patch.object(renewal, "by_hand", sign_in):
            try:
                renewal.renew(1, {}, sign_in)
            except login.LoginRefused:
                return False
        return login.stored_grant(record) == new
