def values() -> dict:
    from scripts.gates import quiet, reruns
    from scripts.swarm_ledger import ledger_artifacts, ledger_bin, ledger_life, ports

    return {
        "reruns": reruns.RERUN_CAP,
        "quiet_minutes": quiet.QUIET_MINUTES,
        "overlays": ports.hooks().profile_chain.OVERLAY_CAP,
        "bin_days": ledger_bin.KEEP_DAYS,
        "home_hours": ledger_life.HOME_HOURS,
        "paused_days": ledger_life.PAUSED_DAYS,
        "archive_days": ledger_life.ARCHIVE_DAYS,
        "trash_days": ledger_artifacts.KEEP_DAYS,
    }
