def claude_signed_in() -> bool:
    # ruleid: hive-beat-no-claude
    result = subprocess.run(["claude", "auth", "status", "--json"])
    return bool(result)


def claude_signed_in() -> bool:
    if _CLAUDE_STATUS is not None:
        previous, signed_in, retry_at = _CLAUDE_STATUS
        if previous == identity and (retry_at is None or now < retry_at):
            return signed_in
    # ok: hive-beat-no-claude
    result = subprocess.run(["claude", "auth", "status", "--json"])
    return bool(result)
