import json
import os
import sqlite3
import sys
import time

if log := os.environ.get("PLANT_LOG"):
    real = sqlite3.connect
    stall = float(os.environ.get("PLANT_STALL_S", "0"))
    gate = any(part.endswith("stop-claimstop.py") for part in sys.orig_argv)

    class Planted(sqlite3.Connection):
        where = ""
        seen = 0

        def _sync(self) -> None:
            if not self.in_transaction or self.total_changes == self.seen:
                return
            self.seen = self.total_changes
            on_disk = os.stat(os.path.dirname(self.where)).st_dev != os.stat("/dev/shm").st_dev
            with open(log, "a") as rows:
                rows.write(json.dumps({"by": sys.orig_argv[1:3], "gate": gate, "on_disk": on_disk}) + "\n")
            if gate and on_disk:
                time.sleep(stall)

        def commit(self) -> None:
            self._sync()
            super().commit()

        def __exit__(self, *failure: object) -> bool:
            if failure[0] is None:
                self._sync()
            return super().__exit__(*failure)

    def _connect(database: str, *args: object, **kwargs: object) -> sqlite3.Connection:
        kwargs.setdefault("factory", Planted)
        connection = real(database, *args, **kwargs)
        connection.where = str(database)
        return connection

    sqlite3.connect = _connect
