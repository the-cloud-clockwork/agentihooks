"""Live check that the master guard on GitHub rules reads eval, split endpoints and addresses it cannot read. It hands
the guard command text and sends nothing."""

import tempfile
from pathlib import Path
from unittest.mock import patch


def refused() -> bool:
    """Whether a change inside eval, one at a split endpoint, one at an address nobody can read, one sent to a
    variable with a login of GitHub, in an unnamed token or in a file, and one whose method or address a settings file
    of curl holds are refused, and a read, with a settings file too, an ordinary eval, a webhook and a write to an issue
    pass."""
    from hooks.context import master_coding

    api = "https://api.github.com/repos/o/r"
    sent = 'curl -X POST "${AH_UNSET_WORD}" -d @body.json'
    expected = {
        f'eval "curl -X DELETE {api}/rulesets/1"': master_coding.PROTECTION_REFUSAL,
        f'curl -X DELETE {api}/rule"sets"/1': master_coding.PROTECTION_REFUSAL,
        'gh api -X DELETE "repos/o/r/${AH_UNSET_WORD}/1"': master_coding.PROTECTION_REFUSAL,
        f"curl -X DELETE {api}/$(cat word)/1": master_coding.PROTECTION_REFUSAL,
        f'{sent} -H "Authorization: Bearer $GH_TOKEN"': master_coding.PROTECTION_REFUSAL,
        f'{sent} -H "Authorization: Bearer $AH_UNSET_TOKEN"': master_coding.PROTECTION_REFUSAL,
        f"{sent} --netrc-file login": master_coding.PROTECTION_REFUSAL,
        f"curl -K method {api}/rulesets/1": master_coding.SETTINGS_REFUSAL,
        "curl -K address": master_coding.SETTINGS_REFUSAL,
        "curl -K missing": master_coding.SETTINGS_REFUSAL,
        "curl -K read": "",
        sent: "",
        'gh api "repos/o/r/${AH_UNSET_WORD}/1"': "",
        'eval "echo hi"': "",
        'gh api -X PATCH "repos/${AH_UNSET_WORD}/issues/${AH_UNSET_WORD}" -f state=closed': "",
    }
    settings = {
        "method": "request = DELETE\n",
        "address": f"url = {api}/rulesets/1\nrequest = DELETE\n",
        "read": f"url = {api}/rulesets/1\n",
    }
    with tempfile.TemporaryDirectory() as folder, patch.object(master_coding, "is_master", return_value=True):
        for name, text in settings.items():
            Path(folder, name).write_text(text)
        return all(
            master_coding.protection_refusal({"cwd": folder, "tool_input": {"command": command}}) == answer
            for command, answer in expected.items()
        )
