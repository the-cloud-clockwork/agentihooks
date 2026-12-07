class FleetAccounts:
    def raw(self, environ: dict[str, str], now: float, refresh: bool) -> list:
        # ruleid: fleet-accounts-without-slot-gate
        return self.route.banded_rows(self.cap, now)

    def filtered(self, environ: dict[str, str], now: float, refresh: bool) -> list:
        # ok: fleet-accounts-without-slot-gate
        return capacity.reserved_accounts(self.route.banded_rows(self.cap, now), environ)


class AccountRoute:
    # ruleid: fleet-accounts-without-slot-gate
    def seats(self, cap: int, lane: str = "") -> list[object]:
        rows = self.rows(cap)
        return offered(rows)


class AccountRoute:
    # ok: fleet-accounts-without-slot-gate
    def seats(self, cap: int, lane: str = "") -> list[object]:
        rows = self.rows(cap)
        rows = rows if lane == MASTER else reserved_accounts(rows, environ)
        return offered(rows)
