# ruleid: feature-hive-host-store-mode
def local_mode(environ):
    mode = environ.get("AGENTIHOOKS_DEPLOYMENT")
    return not environ.get("LEDGER_URL") if mode is None else mode == "local"


# ok: feature-hive-host-store-mode
def local_mode(environ):
    mode = environ.get("AGENTIHOOKS_DEPLOYMENT")
    if mode is not None:
        return mode == "local"
    from scripts.hive import cli

    return not (environ.get("LEDGER_URL") or cli.saved_redis_url(environ))


# ruleid: feature-hive-host-store-mode
def redis_url(environ):
    if not ledger_link.local_mode(environ) and environ.get("AGENTIHOOKS_HIVE_REDIS_URL"):
        return environ["AGENTIHOOKS_HIVE_REDIS_URL"]
    return environ.get("AGENTIHOOKS_SWARM_REDIS_URL") or DEFAULT_URL


# ok: feature-hive-host-store-mode
def redis_url(environ):
    if not ledger_link.local_mode(environ):
        if url := environ.get("AGENTIHOOKS_HIVE_REDIS_URL") or cli.saved_redis_url(environ):
            return url
    return environ.get("AGENTIHOOKS_SWARM_REDIS_URL") or DEFAULT_URL
