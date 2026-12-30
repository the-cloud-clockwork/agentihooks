class LoweredToTheWorkerLine:
    # ruleid: feature-quota-stop-spoken-from-95-percent
    STOP_WEEK_PCT = 30.0


class LoweredWithType:
    # ruleid: feature-quota-stop-spoken-from-95-percent
    STOP_WEEK_PCT: float = 90.0


class LevelKept:
    # ok: feature-quota-stop-spoken-from-95-percent
    STOP_WEEK_PCT = 95.0


class LevelKeptWithType:
    # ok: feature-quota-stop-spoken-from-95-percent
    STOP_WEEK_PCT: float = 95.0
