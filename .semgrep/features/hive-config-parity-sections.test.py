def openbao(environ):
    # ok: feature-hive-config-parity-sections
    return ["address=set" if environ.get("OPENBAO_URL") else "address=missing"]


def member(environ):
    # ok: feature-hive-config-parity-sections
    return bool(environ.get("AGENTIHOOKS_HIVE_ID"))


def lookup(bao):
    # ok: feature-hive-config-parity-sections
    return {"X-Vault-Token": bao.token}


def leaks_address(environ):
    # ruleid: feature-hive-config-parity-sections
    return [environ.get("OPENBAO_URL")]


def leaks_token(environ):
    # ruleid: feature-hive-config-parity-sections
    return [environ["OPENBAO_TOKEN"]]


def leaks_bao_token(bao):
    # ruleid: feature-hive-config-parity-sections
    return [f"token={bao.token}"]
