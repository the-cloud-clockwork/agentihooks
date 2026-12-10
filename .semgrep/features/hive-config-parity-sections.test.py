import os

from scripts import openbao_kv
from scripts.hive.bundle_origin import SETTINGS_PATH


def openbao(environ):
    # ruleid: feature-hive-config-parity-sections
    return [f"token={environ.get('OPENBAO_TOKEN')}"]


def address(environ):
    # ruleid: feature-hive-config-parity-sections
    return [f"address={environ['OPENBAO_URL']}"]


def settings():
    # ruleid: feature-hive-config-parity-sections
    return sorted(os.environ.values())


def record(bao):
    # ruleid: feature-hive-config-parity-sections
    return sorted(openbao_kv.read(bao, "gws")[0])


def leaked(environ):
    url, token = environ.get("OPENBAO_URL", ""), environ.get("OPENBAO_TOKEN", "")
    # ruleid: feature-hive-config-parity-sections
    return [f"token={token}"]


def assigned(environ):
    token = environ["OPENBAO_TOKEN"]
    # ruleid: feature-hive-config-parity-sections
    return [f"token={token}"]


def states(environ):
    url, token = environ.get("OPENBAO_URL", ""), environ.get("OPENBAO_TOKEN", "")
    # ok: feature-hive-config-parity-sections
    return [f"address={'set' if url else 'missing'}", f"token={'present' if token else 'missing'}"]


def catalog_names(bao):
    # ok: feature-hive-config-parity-sections
    catalog, version = openbao_kv.read(bao, SETTINGS_PATH)
    return sorted(catalog)


def crons(records: list[dict[str, str]]) -> list[str]:
    return [
        # ruleid: feature-hive-config-parity-sections
        record["owner"]
        for record in records
    ]
