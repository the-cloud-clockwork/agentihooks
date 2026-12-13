MASTER = "master"
SLAVE = "slave"
MASTER_LANES = frozenset({MASTER, SLAVE})


def unreserved(accounts: list[str]) -> list[str]:
    return accounts


class _Runtime:
    _quota_accounts: list[str] = []

    def _bad_quota_open(self, lane: str) -> list[str]:
        # ruleid: feature-slave-lane-quota-route-parity
        return unreserved(self._quota_accounts) if lane == MASTER else self._quota_accounts

    def _ok_quota_open(self, lane: str) -> list[str]:
        # ok: feature-slave-lane-quota-route-parity
        return unreserved(self._quota_accounts) if lane in MASTER_LANES else self._quota_accounts

    def _bad_preserves_effort(self, recorded: bool, lane: str) -> bool:
        # ruleid: feature-slave-lane-quota-route-parity
        return recorded and lane != MASTER

    def _ok_preserves_effort(self, recorded: bool, lane: str) -> bool:
        # ok: feature-slave-lane-quota-route-parity
        return recorded and lane not in MASTER_LANES

    def _ok_unrelated_master_only_switch(self, lane: str) -> list[str]:
        # ok: feature-slave-lane-quota-route-parity
        return ["--title"] if lane == MASTER else []
