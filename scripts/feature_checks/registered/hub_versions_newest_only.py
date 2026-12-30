def newest_only() -> bool:
    from scripts.events.nats import STATE_LIMITS

    return STATE_LIMITS.get("hub-versions", {}).get("history") == 1


check = newest_only
