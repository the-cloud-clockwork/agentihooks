import datetime


class Empty:
    def __init__(self) -> None:
        # ruleid: state-store-sweep-clock-starts-empty
        self._swept = None


class Opened:
    def __init__(self) -> None:
        # ok: state-store-sweep-clock-starts-empty
        self._swept = datetime.datetime.now(datetime.UTC)
