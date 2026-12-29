"""Live check that a stored master login signs in again under a live holder, asked of the installed code over a made up
login in a folder of its own, a stand in native claude and a record in memory. It opens no page and reads no store."""

import io
import json
import os
from collections.abc import Mapping
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.request import Request

EMAIL, OTHER = "probe@example.com", "probe@example-com"
OLD: dict[str, object] = {"accessToken": "a", "refreshToken": "b", "refreshTokenExpiresAt": 1000, "expiresAt": 1}
NEW: dict[str, object] = {"accessToken": "c", "refreshToken": "d", "refreshTokenExpiresAt": 2000, "expiresAt": 2}
NATIVE = """#!/bin/sh
case "$*" in
*"auth login")
  "$BROWSER" 'https://claude.ai/oauth/authorize?state=probe'
  while [ ! -e '{home}/clicked' ]; do sleep 0.05; done
  cp '{home}/grant' "$CLAUDE_CONFIG_DIR/.credentials.json"
  cp '{home}/account' "$CLAUDE_CONFIG_DIR/.claude.json" ;;
"auth status"*) echo 'Login method: Claude account' ;;
*) echo '{{"type": "result", "is_error": false}}' ;;
esac
"""


def _files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def renewed() -> bool:
    """Whether a slot somebody holds refuses the login of another account, and one its record does not hold after the
    write, with nothing changed, then takes the later login of its own account without its renewal key, which its
    record holds, with its holder kept and no private folder left."""
    from scripts import master_claude_login as login
    from scripts import master_login_browser, master_login_profiles, master_login_renewal, openbao_kv

    records: dict[str, dict[str, str]] = {}
    keeps = False

    def answer(request: Request, timeout: float) -> io.BytesIO:
        name = request.full_url.partition("/data/")[2]
        if isinstance(request.data, bytes) and keeps:
            records[name] = json.loads(request.data)["data"]
        return io.BytesIO(json.dumps({"data": {"data": records.get(name, {}), "metadata": {"version": 1}}}).encode())

    with TemporaryDirectory() as folder:
        home = Path(folder)
        chrome = home / "chrome"
        (chrome / "Default").mkdir(parents=True)
        (chrome / "Local State").write_text(
            json.dumps({"profile": {"info_cache": {"Default": {"user_name": EMAIL, "name": "Synthetic"}}}})
        )
        native = home / "claude"
        native.write_text(NATIVE.format(home=home))
        native.chmod(0o700)
        (home / "grant").write_text(json.dumps({login.GRANT: NEW}))
        path = f"{home}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
        store = openbao_kv.OpenBao("https://probe.invalid", "probe", answer)

        def click(link: str, account: str, environ: Mapping[str, str]) -> master_login_browser.Outcome:
            (home / "clicked").touch()
            return master_login_browser.Outcome.SUCCESS

        def signed_in(email: str) -> bool:
            (home / "account").write_text(json.dumps({login.ACCOUNT: {"emailAddress": email}}))
            try:
                master_login_renewal.renew(1, {"PATH": path, "HOME": folder}, master_login_renewal.by_browser)
            except login.LoginRefused:
                return False
            return True

        with (
            patch.object(login.hooks_config, "AGENTIHOOKS_HOME", home / "ah"),
            patch.object(openbao_kv, "from_env", return_value=store),
            patch.object(master_login_browser, "authorize", click),
            patch.object(master_login_profiles, "_locations", return_value=[(chrome, "/bin/true")]),
            patch.dict(os.environ, {"PATH": path, **dict.fromkeys(login.POD_ENVS, "")}),
        ):
            login.home(1).mkdir(parents=True)
            (login.home(1) / login.CREDENTIALS).write_text(json.dumps({login.GRANT: OLD}))
            (login.home(1) / login.CONFIG).write_text(json.dumps({login.ACCOUNT: {"emailAddress": EMAIL}}))
            selected = master_login_profiles.discover({})[0]
            master_login_profiles.completed(1, selected, EMAIL, {})
            with login.holding("master@probe", os.getpid(), alone=False, number=1):
                before = _files(login.root(1))
                lost = not signed_in(EMAIL) and _files(login.root(1)) == before
                keeps = True
                refused = not signed_in(OTHER) and _files(login.root(1)) == before and not records
                taken = signed_in(EMAIL)
                kept = list(login.holders(login.root(1))) == ["master@probe"]
            held = json.loads((login.home(1) / login.CREDENTIALS).read_text())[login.GRANT]
            gone = not (login.root(1) / master_login_renewal.FOLDER).exists()
    stored = {name: json.loads(record["grant"]) for name, record in records.items()}
    keyless = {key: value for key, value in NEW.items() if key != login.RENEWAL}
    return lost and refused and taken and kept and gone and held == keyless and stored == {login.creds(1): NEW}
