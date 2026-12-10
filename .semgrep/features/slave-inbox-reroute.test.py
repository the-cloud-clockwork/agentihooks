def _bad_master_check(sender: str) -> bool:
    # ruleid: feature-slave-inbox-reroute
    return sender.startswith("master")


def _bad_slave_check(sender: str) -> bool:
    # ruleid: feature-slave-inbox-reroute
    return sender.startswith("slave")


def _is_bare(bare: str, lane: str) -> bool:
    # ok: feature-slave-inbox-reroute
    return bare == lane or bare.startswith(f"{lane}-")
