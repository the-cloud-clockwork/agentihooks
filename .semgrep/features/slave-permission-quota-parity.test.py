MASTER_NAME = "master@"
SLAVE_NAME = "slave@"


def _bad_master_only(name: str) -> bool:
    # ruleid: feature-slave-permission-quota-parity
    return name.startswith(MASTER_NAME)


def good_master_and_slave(name: str) -> bool:
    # ok: feature-slave-permission-quota-parity
    return name.startswith((MASTER_NAME, SLAVE_NAME))
