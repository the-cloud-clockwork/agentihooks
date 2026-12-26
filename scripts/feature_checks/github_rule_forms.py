"""Live check that the master guard on GitHub rules reads eval, split endpoints and addresses it cannot read. It hands
the guard command text and sends nothing."""

from unittest.mock import patch


def refused() -> bool:
    """Whether a change inside eval and one at a split endpoint are refused as a change, one at an address nobody can
    read is refused with the text that says so, and a read, an ordinary eval and a write to an issue pass."""
    from hooks.context import master_coding

    api = "https://api.github.com/repos/o/r"
    expected = {
        f'eval "curl -X DELETE {api}/rulesets/1"': master_coding.PROTECTION_REFUSAL,
        f'curl -X DELETE {api}/rule"sets"/1': master_coding.PROTECTION_REFUSAL,
        'gh api -X DELETE "repos/o/r/${AH_UNSET_WORD}/1"': master_coding.UNREAD_REFUSAL,
        f"curl -X DELETE {api}/$(cat word)/1": master_coding.UNREAD_REFUSAL,
        'gh api "repos/o/r/${AH_UNSET_WORD}/1"': "",
        'eval "echo hi"': "",
        'gh api -X PATCH "repos/${AH_UNSET_WORD}/issues/${AH_UNSET_WORD}" -f state=closed': "",
    }
    with patch.object(master_coding, "is_master", return_value=True):
        return all(
            master_coding.protection_refusal({"cwd": "", "tool_input": {"command": command}}) == answer
            for command, answer in expected.items()
        )
