def SeatCron(*args):
    return args


def _lacking_a_payload_file(place):
    return []


def _always(place):
    return []


# ruleid: feature-slave-report-cron
SLAVE_REPORT = SeatCron("9,39 * * * *", "send one report", _lacking_a_payload_file)

# ok: feature-slave-report-cron
SLAVE_REPORT = SeatCron("9,39 * * * *", "send one report", _always)
