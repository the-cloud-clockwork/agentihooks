import json
import re
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from hooks.context import account_sessions
from scripts import agents_quota
from scripts.routing import master_account


def check() -> bool:
    rows = [
        agents_quota.QuotaRow(harness, account, "OPEN", 1, 90.0, 40.0, None, "cached", cap=4)
        for harness, account in (("claude", "one"), ("claude", "two"), ("codex", "three"), ("codex", "four"))
    ]
    claude = [row for row in rows if row.agent == "claude"]
    codex = [row for row in rows if row.agent == "codex"]
    masters = [master_account.MasterAccount("claude", "one"), master_account.MasterAccount("codex", "three")]
    output = StringIO()
    with (
        patch.object(agents_quota, "_claude", return_value=claude),
        patch.object(agents_quota, "_codex", return_value=codex),
        patch.object(agents_quota, "claude_rows", return_value=claude),
        patch.object(agents_quota, "api_rows", return_value=[]),
        patch.object(agents_quota, "_masters", return_value={master.harness: master for master in masters}),
        patch.object(agents_quota, "_master_routes", return_value={}),
        patch.object(master_account, "load_live", return_value=masters),
        patch.object(account_sessions, "codex_sessions_by_account", return_value={}),
        redirect_stdout(output),
    ):
        exited = agents_quota.main(["--json"])
        balance = agents_quota.balance_table([], {}, 1000.0, observed={})
    quota = {(row["agent"], row["account"]): (row["state"], row["cap"]) for row in json.loads(output.getvalue())}
    cells = [re.split(r"\s{2,}", line.strip()) for line in balance.splitlines()[2:]]
    rendered = {(row[1], row[2].split()[0]): (row[4], int(row[7])) for row in cells}
    expected = {
        ("claude", "one"): ("CLOSED", 0),
        ("claude", "two"): ("OPEN", 4),
        ("codex", "three"): ("CLOSED", 0),
        ("codex", "four"): ("OPEN", 4),
    }
    return exited == 0 and quota == rendered == expected
