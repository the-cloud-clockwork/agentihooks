from pathlib import Path

RECORD_OWED = "record.owed"


class Forgets:
    rescue: Path

    def note(self, stream: str, step: str) -> None:
        raise NotImplementedError

    async def tick(self) -> None:
        # ruleid: keeper-leaves-its-record-once-the-gate-is-open
        self.note("KV_swarm-records", "opened")


class Owes:
    rescue: Path

    def note(self, stream: str, step: str) -> None:
        raise NotImplementedError

    async def tick(self) -> None:
        (self.rescue / RECORD_OWED).touch()
        # ok: keeper-leaves-its-record-once-the-gate-is-open
        self.note("KV_swarm-records", "opened")
