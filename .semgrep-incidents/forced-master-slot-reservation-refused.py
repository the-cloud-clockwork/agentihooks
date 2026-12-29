from typing import Any, Protocol


class Launch(Protocol):
    def start(self, request: Any, account: Any, execution: str) -> str: ...


class PoolsNativeLogin(Launch):
    def start(self, request: Any, account: Any, execution: str) -> str:
        # ruleid: forced-master-slot-reservation-refused
        reading = self.slots.reserve_reading(account.name, execution, account.cap, 1000)
        if not reading.accepted:
            return "account reservation is full"
        return "sent"


class KeepsNativeLogin(Launch):
    def start(self, request: Any, account: Any, execution: str) -> str:
        if selected.route_kind != placement.MASTER_LOGIN:
            # ok: forced-master-slot-reservation-refused
            reading = self.slots.reserve_reading(account.name, execution, account.cap, 1000)
            if not reading.accepted:
                return "account reservation is full"
        return "sent"


class OtherStep:
    def reserve_room(self, request: Any, account: Any, execution: str) -> str:
        # ok: forced-master-slot-reservation-refused
        reading = self.slots.reserve_reading(account.name, execution, account.cap, 1000)
        if not reading.accepted:
            return "account reservation is full"
        return "sent"
