import hooks.config
from hooks import config
from hooks import config as hooks_config
from hooks.connectors.host import connector_settings


def from_import():
    # ruleid: feature-old-brain-names-only-translated
    from hooks.config import BRAIN_URL

    # ruleid: feature-old-brain-names-only-translated
    return BRAIN_URL


def from_import_renamed():
    # ruleid: feature-old-brain-names-only-translated
    from hooks.config import BRAIN_SOURCE_PATH as place

    # ruleid: feature-old-brain-names-only-translated
    return place


def attribute():
    # ruleid: feature-old-brain-names-only-translated
    return config.BRAIN_WRITER_ENABLED


def attribute_of_renamed_module():
    # ruleid: feature-old-brain-names-only-translated
    return hooks_config.BRAIN_ENABLED


def whole_path():
    # ruleid: feature-old-brain-names-only-translated
    return hooks.config.BRAIN_CHANNEL


def by_string():
    # ruleid: feature-old-brain-names-only-translated
    return getattr(config, "BRAIN_URL", "")


def asks_connector():
    # ok: feature-old-brain-names-only-translated
    return connector_settings()["BRAIN_URL"]


def other_setting():
    # ok: feature-old-brain-names-only-translated
    return config.AGENTIHOOKS_HOME
