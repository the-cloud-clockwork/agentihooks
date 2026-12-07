def _openbao_access(bao, run):
    token = _read(bao, HIVE_TOKEN_PATH).get(HIVE_TOKEN_FIELD)
    # ruleid: feature-hive-invite-openbao-access
    return {openbao_kv.URL_ENV: bao.url, openbao_kv.TOKEN_ENV: token} if token else {}


def _openbao_access(bao, run):
    token = _read(bao, HIVE_TOKEN_PATH).get(HIVE_TOKEN_FIELD)
    # ok: feature-hive-invite-openbao-access
    return {openbao_kv.URL_ENV: shared_openbao_url(run), openbao_kv.TOKEN_ENV: token} if token else {}


# ruleid: feature-hive-invite-openbao-access
SETTINGS = ("AGENTIHOOKS_BUS", "AGENTIHOOKS_BUS_URL", openbao_kv.URL_ENV)

# ok: feature-hive-invite-openbao-access
SETTINGS = ("AGENTIHOOKS_BUS", "AGENTIHOOKS_BUS_URL", openbao_kv.URL_ENV, openbao_kv.TOKEN_ENV)
