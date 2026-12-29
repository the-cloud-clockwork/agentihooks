# ruleid: feature-seat-class-hub-order
def _select(self, config, lane, task):
    hives = [hive for hive in hosting(self.hives(), profile, advertised) if placement.hosts(lane, hive, (profile,))]
    if lane == SLAVE and harness == CLAUDE:
        return self._record_wait(lane, task, self._slave_selection(config))
    found = self._account_selection(placing, harness)
    return self._record_wait(lane, task, found)


# ok: feature-seat-class-hub-order
def _select(self, config, lane, task):
    held = seat_classes.settings(config, lane, profile)
    hives = placement.of_class(hosting(self.hives(), profile, advertised), seat_classes.tied(held))
    if lane == SLAVE and harness == CLAUDE:
        return self._record_wait(lane, task, self._slave_selection(config))
    found = self._class_selection(placing, held, harness) or self._account_selection(placing, harness)
    return self._record_wait(lane, task, found)


def _checks(role, harness, slot, route_kind, repo):
    return [
        # ruleid: feature-seat-class-hub-order
        (lambda hive: (role == MASTER and route_kind == MASTER_LOGIN) or advertises(hive), "no slot"),
        # ok: feature-seat-class-hub-order
        (lambda hive: route_kind == MASTER_LOGIN or advertises(hive), "no slot"),
        # ok: feature-seat-class-hub-order
        (lambda hive: role == MASTER or room(hive) > 0, "no room"),
    ]


def resolved_master_login(order, account, placement, decision):
    # ruleid: feature-seat-class-hub-order
    return order.route_kind == "master-login" and order.lane == MASTER and bool(account)


def resolved_master_login(order, account, placement, decision):
    # ok: feature-seat-class-hub-order
    return order.route_kind == "master-login" and order.lane != SLAVE and bool(account)


def class_accounts(hives, held, rows):
    # ruleid: feature-seat-class-hub-order
    closed = frozenset(row.name for row in rows if row.harness == CLAUDE and _master_closed(row))
    return hives, placement.class_logins(hives, seat_classes.slot(held.login), closed, floor)


def class_accounts(hives, held, rows):
    unheld = [row for row in capacity.unreserved(rows) if row.harness == CLAUDE]
    # ok: feature-seat-class-hub-order
    closed = frozenset(row.name for row in unheld if _master_closed(row))
    return hives, placement.class_logins(hives, seat_classes.slot(held.login), closed, floor)
