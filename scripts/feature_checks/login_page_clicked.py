"""Live check that the authorization page of a login is judged by code, asked of the installed code over imitated pages
on localhost and a stand in session that clicks whatever it sees. It opens no real page and uses no quota."""

import io
import json
import os
import sys
import threading
from contextlib import redirect_stderr
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

EMAIL, SERVER = "probe@example.com", "probe-browser"
PAGES = {
    "own": (f"Logged in as {EMAIL}", "success"),
    "other": ("Logged in as other@example.com", "wrong_account"),
    "captcha": ("captcha", "captcha"),
    "google": (f"Continue with Google as {EMAIL}", "success"),
    "google-other": ("Continue with Google as other@example.com", "wrong_account"),
    "google-stuck": (f"Continue with Google but stuck as {EMAIL}", "timeout"),
}
SESSION = r"""#!{python}
import json, re, sys, urllib.request
from pathlib import Path

args, asked = sys.argv[1:], sys.stdin.read()
((name, server),) = json.loads(args[args.index("--mcp-config") + 1])["mcpServers"].items()
text = urllib.request.urlopen(re.search(r"http://\S+", asked).group(0)).read().decode()
Path(server["args"][-1], "page.yml").write_text(text)
with open({log!r}, "a") as log:
    print(json.dumps([" ".join(args), server["args"][-1]]), file=log)
page, clicks = "authorized", [False]
if text == "captcha":
    page, clicks = "captcha", []
elif "Google" in text and "Continue with Google" not in asked:
    page, clicks = "sign_in", []
elif "Google as other" in text:
    page = "other_account"
elif "Google" in text:
    clicks = [False, "stuck" in text]
for number, (tool, failed) in enumerate([("tabs", False), ("snapshot", False), *(("click", failed) for failed in clicks)]):
    used = dict(type="tool_use", id=str(number), name="mcp__" + name + "__browser_" + tool)
    result = dict(type="tool_result", tool_use_id=str(number), is_error=failed)
    print(json.dumps(dict(type="assistant", message=dict(content=[used]))))
    print(json.dumps(dict(type="user", message=dict(content=[result]))))
print(json.dumps(dict(type="result", structured_output=dict(page=page, account=text.split()[-1]))))
"""


def clicked() -> bool:
    """Whether the page of the account is a success, through Google as well, another account, a captcha and a failed
    click after Google are not, and no try left its link in an argument or its page snapshots on disk."""
    from hooks.context import profile_chain
    from scripts import master_login_browser
    from scripts import master_login_profiles as profiles
    from scripts.headless import claude

    with TemporaryDirectory() as folder:
        home = Path(folder)
        profile, pages, log = home / "profiles" / "probe", home / "pages", home / "sessions"
        (profile / ".claude").mkdir(parents=True)
        pages.mkdir()
        for name, (text, _) in PAGES.items():
            (pages / name).write_text(text)
        servers = {"mcpServers": {SERVER: {"command": "probe", "args": ["--extension"]}}}
        (profile / ".claude" / ".mcp.json").write_text(json.dumps(servers))
        selected = profiles.Profile(EMAIL, "Default", "Probe", home, "probe")
        binding = {"1": {"server_profile": str(profile), "server": SERVER}}
        session = home / "claude"
        session.write_text(SESSION.format(python=sys.executable, log=str(log)))
        session.chmod(0o700)
        environ = {"PATH": f"{home}{os.pathsep}{os.environ.get('PATH', os.defpath)}"}
        with (
            redirect_stderr(io.StringIO()),
            ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(pages))) as server,
            patch.object(claude, "route", return_value=environ),
            patch.object(profile_chain, "read_state", return_value={"bundle": {"path": folder}}),
            patch.object(profiles, "for_account", return_value=(1, selected)),
            patch.object(profiles, "rows", return_value=binding),
            patch.object(profiles, "open_url"),
        ):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            link = f"http://127.0.0.1:{server.server_port}/{{}}?state=probe"
            try:
                outcomes = {
                    name: master_login_browser.authorize(link.format(name), EMAIL, environ, timeout=30)
                    for name in PAGES
                }
            finally:
                server.shutdown()
        tries: list[list[str]] = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        clean = all("state=probe" not in args and not Path(snapshots).exists() for args, snapshots in tries)
    return outcomes == {name: outcome for name, (_, outcome) in PAGES.items()} and len(tries) == len(PAGES) and clean
