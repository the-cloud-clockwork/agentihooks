import os

OPERATOR = "operator"


def send_notice(address: str, text: str) -> bool:
    return bool(address and text)


def master_seat(root: str) -> str:
    return f"master@{root}"


def fallback(swarm: str) -> str:
    # ruleid: feature-checkout-stuck-reaches-master
    return os.environ.get("NOTIFY") or (f"master@{swarm}" if swarm else "operator")


def plain_fallback(address: str) -> str:
    # ruleid: feature-checkout-stuck-reaches-master
    return address or "operator"


def named_fallback(address: str) -> str:
    # ruleid: feature-checkout-stuck-reaches-master
    return address or OPERATOR


def named_choice(address: str, given: bool) -> str:
    # ruleid: feature-checkout-stuck-reaches-master
    return address if given else OPERATOR


def default_address() -> list[str]:
    # ruleid: feature-checkout-stuck-reaches-master
    typed = os.environ.get("NOTIFY", "operator")
    # ruleid: feature-checkout-stuck-reaches-master
    named = os.environ.get("NOTIFY", OPERATOR)
    return [typed, named]


def direct(text: str) -> None:
    # ruleid: feature-checkout-stuck-reaches-master
    send_notice("operator", text)
    # ruleid: feature-checkout-stuck-reaches-master
    send_notice(OPERATOR, text)


def seat(address: str, root: str, text: str) -> bool:
    # ok: feature-checkout-stuck-reaches-master
    given = "" if address == OPERATOR else address
    # ok: feature-checkout-stuck-reaches-master
    found = given or master_seat(root)
    # ok: feature-checkout-stuck-reaches-master
    return bool(found) and send_notice(found, text)
