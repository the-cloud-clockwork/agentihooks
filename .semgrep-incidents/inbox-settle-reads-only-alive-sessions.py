def get_active_sessions(cleanup: bool = False) -> dict[str, dict[str, str]]:
    return {}


def host_sessions() -> tuple[set[str], set[str]]:
    return set(), set()


def settle_unresolved_bad(names: set[str], addresses: list[str]) -> list[str]:
    # ruleid: inbox-settle-reads-only-alive-sessions
    sessions = get_active_sessions(cleanup=True)
    live = names | {row.get("name", "") for row in sessions.values()}
    return [address for address in addresses if address not in live]


def settle_unresolved_good(names: set[str], addresses: list[str]) -> list[str]:
    # ok: inbox-settle-reads-only-alive-sessions
    alive, ended = host_sessions()
    return [address for address in addresses if address not in names | alive and address in ended]
