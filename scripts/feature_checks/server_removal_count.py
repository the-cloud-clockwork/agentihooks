"""Live check that a stopped message server may leave the group when three servers or more stay and not when two stay,
asked of the installed code with a made up group. No server is asked and nothing is removed."""

FEWER = "2 servers would be left, fewer than 3"


def at_least_three() -> bool:
    from scripts.events import nkey
    from scripts.hive import nats_grant, server_removal

    signer = nats_grant.Signer(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT), "", "nats://nobody", "")

    def counted(stay: int) -> list[str]:
        asked = server_removal.Asked("probe-0", tuple(f"probe-{number}" for number in range(1, stay + 1)), ())
        found = server_removal.refusals(asked, server_removal.Reading(), signer, 0)
        return [why for why in found if "would be left" in why]

    return counted(2) == [FEWER] and not any(counted(stay) for stay in (3, 4))
