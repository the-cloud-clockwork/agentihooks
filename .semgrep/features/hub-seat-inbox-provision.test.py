def missing_owner_preparation(bus, swarm, address, message):
    if swarm:
        mail = SeatInbox(bus, swarm)
        try:
            # ruleid: hub-seat-inbox-provision
            mail.send(address, message)
        except SentElsewhere:
            wake(address)


def late_owner_preparation(bus, swarm, address, message):
    if swarm:
        mail = SeatInbox(bus, swarm)
        try:
            # ruleid: hub-seat-inbox-provision
            mail.send(address, message)
        except SentElsewhere:
            wake(address)
        if is_seat(address):
            mail.provision(address)


def owner_prepares_before_publication(bus, swarm, address, message):
    if swarm:
        mail = SeatInbox(bus, swarm)
        if is_seat(address):
            mail.provision(address)
        try:
            # ok: hub-seat-inbox-provision
            mail.send(address, message)
        except SentElsewhere:
            wake(address)


def owner_prepares_inside_a_guarded_send(bus, swarm, address, message):
    if swarm:
        try:
            mail = SeatInbox(bus, swarm)
            if is_seat(address):
                mail.provision(address)
            try:
                # ok: hub-seat-inbox-provision
                mail.send(address, message)
            except SentElsewhere:
                wake(address)
        except Exception as exc:
            skip(exc)


def missing_owner_preparation_inside_a_guarded_send(bus, swarm, address, message):
    if swarm:
        try:
            mail = SeatInbox(bus, swarm)
            try:
                # ruleid: hub-seat-inbox-provision
                mail.send(address, message)
            except SentElsewhere:
                wake(address)
        except Exception as exc:
            skip(exc)
