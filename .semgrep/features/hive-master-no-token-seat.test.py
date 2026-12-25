# ruleid: feature-hive-master-no-token-seat
def _master_slots(hive, harness, closed):
    return [slot for slot in hive["slots"] if slot["harness"] == harness]


# ok: feature-hive-master-no-token-seat
def _master_slots(hive, harness, closed):
    """The open token slots of a hive."""
    if harness == CLAUDE:
        return []
    return [slot for slot in hive["slots"] if slot["harness"] == harness]


def place_master(harness, login, repo, hives, now, front=False, closed=frozenset()):
    for hive in hives:
        # ruleid: feature-hive-master-no-token-seat
        for slot in hive["slots"]:
            candidates.append(slot)


def place_master(harness, login, repo, hives, now, front=False, closed=frozenset()):
    for hive in hives:
        # ok: feature-hive-master-no-token-seat
        for slot in _master_slots(hive, harness, closed):
            candidates.append(slot)


def _private_master(hive, harness, front):
    # ruleid: feature-hive-master-no-token-seat
    return front and (bool(master_accounts(hive, harness)) or hive.get("master_login_enabled") == YES)


def _private_master(hive, harness, front):
    if harness == CLAUDE:
        # ok: feature-hive-master-no-token-seat
        return bool(master_accounts(hive, harness)) or hive.get("master_login_enabled") == YES
    # ok: feature-hive-master-no-token-seat
    return front and bool(master_accounts(hive, harness))


def _master_logins(hives, front):
    # ruleid: feature-hive-master-no-token-seat
    if not front:
        return hives
    return kept


def _master_logins(hives):
    # ok: feature-hive-master-no-token-seat
    return kept


class HiveLaunch:
    def _select(self, config, lane, task):
        # ruleid: feature-hive-master-no-token-seat
        if lane == "master" and not task.get("route_kind"):
            return self._master_selection(config, task)

    def _select(self, config, lane, task):
        # ok: feature-hive-master-no-token-seat
        if lane == "master" and (_master_harness(config) == CLAUDE or not task.get("route_kind")):
            return self._master_selection(config, task)


class AccountRoute:
    # ruleid: feature-hive-master-no-token-seat
    def seats(self, cap, predecessor=None, lane=""):
        rows = self.rows(cap, now)
        return offered(rows)

    # ok: feature-hive-master-no-token-seat
    def seats(self, cap, predecessor=None, lane=""):
        """Quota seats for the lane."""
        if lane == MASTER and self.harness == "claude":
            return []
        rows = self.rows(cap, now)
        return offered(rows)
