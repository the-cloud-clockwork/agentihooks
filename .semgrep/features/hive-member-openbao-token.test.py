from scripts import openbao_kv
from scripts.hive import invite

HIVE_TOKEN_PATH = invite.HIVE_TOKEN_PATH


def copies_the_shared_token(bao, url):
    token = invite._read(bao, HIVE_TOKEN_PATH).get(invite.HIVE_TOKEN_FIELD)
    # ruleid: feature-hive-member-openbao-token
    return {openbao_kv.URL_ENV: url, openbao_kv.TOKEN_ENV: token} if token else {}


def copies_it_by_module_constant(bao):
    shared = openbao_kv.read(bao, invite.HIVE_TOKEN_PATH)[0]
    settings = {}
    # ruleid: feature-hive-member-openbao-token
    settings[openbao_kv.TOKEN_ENV] = shared["token"]
    return settings


def copies_it_by_literal_record(bao, member_settings):
    found = openbao_kv.read(bao, "k8s/agentihooks-hive-openbao")[0].get("token")
    # ruleid: feature-hive-member-openbao-token
    member_settings.update(OPENBAO_TOKEN=found)


def copies_it_under_a_string_key(bao):
    token = invite._read(bao, HIVE_TOKEN_PATH)["token"]
    # ruleid: feature-hive-member-openbao-token
    return {"OPENBAO_TOKEN": token}


def mints_a_member_token(bao, label, url):
    if not invite._read(bao, HIVE_TOKEN_PATH).get(invite.HIVE_TOKEN_FIELD):
        return {}, ""
    token, accessor = openbao_kv.create_token(bao, invite.HIVE_MEMBER_ROLE, {"display_name": f"hive-{label}"})
    # ok: feature-hive-member-openbao-token
    return {openbao_kv.URL_ENV: url, openbao_kv.TOKEN_ENV: token}, accessor
