def backup_blocks_removal() -> bool:
    from scripts.events import nkey
    from scripts.hive import nats_grant, server_removal

    signer = nats_grant.Signer(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT), "", "nats://nobody", "")
    name = "records.py@agentihooks-swarm-records-backup"
    backup = server_removal.Backup(name, "7 * * * *")
    asked = server_removal.Asked("probe-0", ("probe-1", "probe-2", "probe-3"), (backup,))
    for connection, runs in (
        ({"name": name}, True),
        ({"name": f"{name}-29979187-frl7r", "authorized_user": "hub"}, True),
        ({"name": "other.py@agentihooks-swarm-records-backup-29979187-frl7r"}, False),
        ({"name": f"{name}-extra-29979187-frl7r"}, False),
        ({"authorized_user": f"{name}-29979187-frl7r"}, False),
    ):
        reading = server_removal.Reading(connections={"probe-1": {"connections": [connection]}})
        reasons = [
            why for why in server_removal.refusals(asked, reading, signer, 2400) if why.startswith("the backup ")
        ]
        if reasons != ([f"the backup {name} runs"] if runs else []):
            return False
    return True


check = backup_blocks_removal
