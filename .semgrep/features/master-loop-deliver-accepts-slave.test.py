def _bad_deliver_check(held, wanted, named, seat):
    # ruleid: feature-master-loop-deliver-accepts-slave
    if held == (wanted, named, seat):
        return True, "sent"
    return False, "message holds another item"


def good_deliver_check(held, wanted, named, seat, accepted):
    # ok: feature-master-loop-deliver-accepts-slave
    if held[:2] == (wanted, named) and held[2] in accepted:
        return True, "sent"
    return False, "message holds another item"
