from pathlib import Path

GATE = "gate.json"
RECORD_OWED = "record.owed"


class Forgets:
    rescue: Path

    async def open(self) -> bool:
        # ruleid: keeper-leaves-its-record-once-the-gate-is-open
        (self.rescue / GATE).unlink(missing_ok=True)
        return True


class Owes:
    rescue: Path

    async def open(self) -> bool:
        (self.rescue / RECORD_OWED).touch()
        # ok: keeper-leaves-its-record-once-the-gate-is-open
        (self.rescue / GATE).unlink(missing_ok=True)
        return True
