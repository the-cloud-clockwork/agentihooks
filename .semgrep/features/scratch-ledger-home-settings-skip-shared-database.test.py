def _load_user_env(*, override_file_owned: bool = False) -> None:
    blocked = {"SWARM_SECRET"}
    # ruleid: feature-scratch-ledger-home-settings-skip-shared-database
    _parse_env_file(home / ".env", blocked_keys=blocked)


def _load_user_env(*, override_file_owned: bool = False) -> None:
    blocked = {"SWARM_SECRET"}
    if _own_ledger_folder():
        blocked.add("AGENTIHOOKS_SWARM_DATABASE_URL")
        if "AGENTIHOOKS_SWARM_DATABASE_URL" in _FILE_OWNED_KEYS:
            _FILE_OWNED_KEYS.remove("AGENTIHOOKS_SWARM_DATABASE_URL")
    # ok: feature-scratch-ledger-home-settings-skip-shared-database
    multiline = _parse_env_file(home / ".env", blocked_keys=blocked)
    for extra in home.glob("*.env"):
        # ok: feature-scratch-ledger-home-settings-skip-shared-database
        multiline |= _parse_env_file(extra, blocked_keys=blocked)
